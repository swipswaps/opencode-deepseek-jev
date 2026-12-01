#!/usr/bin/env bash
#
# semantic-search.sh — on-disk FTS5 index over session parts, searchable
# across every session from the terminal. Same substrate the dashboard's
# /api/semantic builds in memory; this persists under data/search/ so it
# can be reused (for example as input to a future Laya/Jev reranker).
# FTS5 + BM25 ranking: https://www.sqlite.org/fts5.html (see especially
# the bm25() ranking function used for result ordering).
#
# Usage:
#   ./scripts/semantic-search.sh <query...>        # build if needed, then search
#   ./scripts/semantic-search.sh --rebuild         # rebuild the index only
#   ./scripts/semantic-search.sh --rebuild --idx FILE  # alternate index (tests)
#   (builds to FILE.tmp.$$ then atomically renames it over FILE)
#   ./scripts/semantic-search.sh [--limit N] <q...>
#   ./scripts/semantic-search.sh --self-test       # offline fixtures, temp DBs
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

DB=""
IDX=""
LIMIT=15
REBUILD=0
FUZZY=0
QUERY=""

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"; return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

have() { command -v "$1" >/dev/null 2>&1; }

use() { printf 'usage: %s [--rebuild] [--fuzzy] [--limit N] <query...>\n' "$0"; }

write_build_status() {
    local inc="$1" added="$2" total="$3" secs="$4" mode ts bytes=0
    if [ "$inc" -eq 1 ]; then mode=incremental; else mode=full; fi
    ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    [ -f "$IDX" ] && bytes=$(stat -c %s "$IDX")
    printf '{"ts":"%s","mode":"%s","secs":%s,"added":%s,"total":%s,"bytes":%s}\n' \
        "$ts" "$mode" "$secs" "$added" "$total" "${bytes:-0}" > "$IDX.build.json.tmp.$$" \
        && mv -f "$IDX.build.json.tmp.$$" "$IDX.build.json"
}

# Re-exec a MANUAL --rebuild under idle I/O + low CPU priority. systemd already
# does this for the timer; this covers a person typing it. The idle class takes
# no priority argument (ionice(1), systemd.exec(5)); ionice -t means an
# unsupported scheduler or insufficient privilege does not stop the build. BFQ
# honours the class, `none` ignores it, which is why the incremental volume
# reduction is the real fix.
lowprio_reexec() {
    [ "$REBUILD" -eq 1 ] || return 0
    [ "${FTS_LOWPRIO:-}" = "1" ] && return 0
    local ic="${FTS_IONICE_CLASS:-3}" ip="${FTS_IONICE_PRIO:-}"
    local -a pre=()
    if have ionice; then
        if [ -n "$ip" ]; then pre=(ionice -t -c "$ic" -n "$ip"); else pre=(ionice -t -c "$ic"); fi
    fi
    if have nice; then pre+=("nice" "-n" "${FTS_NICE:-19}"); fi
    [ "${#pre[@]}" -gt 0 ] || return 0
    export FTS_LOWPRIO=1
    exec "${pre[@]}" "$0" "$@"
}

build() {
    local tmp="$IDX.tmp.$$" incremental=0 rc=0 old_n=0 new_n=0 added=0 secs=0 start_ms=0 end_ms=0
    start_ms=$(date +%s%3N)
    # Incremental refresh: clone the existing index (btrfs reflink is O(1)) and
    # append only rows past its rowid watermark. Rescanning the whole ~1.4 GB
    # store every 15 min saturated I/O and stalled searches on this host; the
    # part table is append-only, so a rowid watermark (the implicit indexed
    # primary key) is exact and makes the refresh O(new rows). A time_created
    # watermark was still a full SCAN (no index on that column). Fall back to a
    # full build when the index is missing or its meta is unreadable.
    if [ -f "$IDX" ]; then
        if cp --reflink=auto -f "$IDX" "$tmp" && sqlite3 "$tmp" "SELECT m FROM meta;" > /dev/null; then
            incremental=1
            old_n=$(sqlite3 "$tmp" "SELECT COALESCE(MAX(n),0) FROM meta;")
        else
            rm -f "$tmp" "$tmp-wal" "$tmp-shm" "$tmp-journal"
        fi
    fi
    if [ "$incremental" -eq 1 ]; then
        printf 'updating %s (incremental)\n' "$IDX"
    else
        printf 'building %s (full)\n' "$IDX"
    fi
    sqlite3 "$DB" <<SQL
ATTACH '$tmp' AS idx;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;
.once /dev/null
PRAGMA idx.journal_mode = MEMORY;
CREATE VIRTUAL TABLE IF NOT EXISTS idx.parts_fts USING fts5(part_id UNINDEXED, session_id UNINDEXED, type UNINDEXED, text);
CREATE TABLE IF NOT EXISTS idx.meta(n, m, r);
SQL
    rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -f "$tmp" "$tmp-wal" "$tmp-shm" "$tmp-journal"
        printf 'FAIL: index open returned %d\n' "$rc"
        return 1
    fi
    if [ "$incremental" -eq 1 ]; then
        # Migrate an index built on the old time_created watermark: add the
        # rowid column and backfill it once from m, so this and every later
        # refresh is O(new rows) instead of rescanning (and re-inserting) N.
        if [ "$(sqlite3 "$tmp" "SELECT COUNT(*) FROM pragma_table_info('meta') WHERE name='r';")" != "1" ]; then
            sqlite3 "$tmp" "ALTER TABLE meta ADD COLUMN r INTEGER DEFAULT 0;" || rc=1
        fi
        if [ "$rc" -eq 0 ]; then
            sqlite3 "$DB" "ATTACH '$tmp' AS idx;
                UPDATE idx.meta SET r = COALESCE((SELECT MAX(rowid) FROM main.part WHERE time_created <= idx.meta.m),0)
                WHERE r IS NULL OR r = 0;" || rc=1
        fi
        if [ "$rc" -ne 0 ]; then
            rm -f "$tmp" "$tmp-wal" "$tmp-shm" "$tmp-journal"
            printf 'FAIL: rowid watermark migration returned %d\n' "$rc"
            return 1
        fi
        sqlite3 "$DB" <<SQL
ATTACH '$tmp' AS idx;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;
.once /dev/null
PRAGMA idx.journal_mode = MEMORY;
CREATE TEMP TABLE wm AS SELECT COALESCE(MAX(r),0) r FROM idx.meta;
CREATE TEMP TABLE mm AS
    SELECT COUNT(*) n, COALESCE(MAX(time_created),0) m
    FROM main.part
    WHERE rowid > (SELECT r FROM wm)
      AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);
CREATE TEMP TABLE nr AS
    SELECT COALESCE(MAX(rowid),0) r FROM main.part WHERE rowid > (SELECT r FROM wm);
INSERT INTO idx.parts_fts(part_id, session_id, type, text)
    SELECT id, session_id, json_extract(data,'\$.type'),
           COALESCE(json_extract(data,'\$.text'), json_extract(data,'\$.state.input.command'), '')
    FROM main.part
    WHERE rowid > (SELECT r FROM wm)
      AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);
UPDATE idx.meta SET n = n + (SELECT n FROM mm), m = max(m, (SELECT m FROM mm)), r = max(r, (SELECT r FROM nr));
SQL
    else
        sqlite3 "$DB" <<SQL
ATTACH '$tmp' AS idx;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;
.once /dev/null
PRAGMA idx.journal_mode = MEMORY;
DELETE FROM idx.parts_fts;
INSERT INTO idx.parts_fts(part_id, session_id, type, text)
    SELECT id, session_id, json_extract(data,'\$.type'),
           COALESCE(json_extract(data,'\$.text'), json_extract(data,'\$.state.input.command'), '')
    FROM main.part
    WHERE json_extract(data,'\$.text') IS NOT NULL
       OR json_extract(data,'\$.state.input.command') IS NOT NULL;
DROP TABLE IF EXISTS idx.meta;
CREATE TABLE idx.meta(n, m, r);
INSERT INTO idx.meta(n, m, r)
    SELECT COUNT(*), COALESCE(MAX(p.time_created),0),
           COALESCE((SELECT MAX(rowid) FROM main.part),0)
    FROM idx.parts_fts f JOIN main.part p ON p.id = f.part_id;
SQL
    fi
    rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -f "$tmp" "$tmp-wal" "$tmp-shm" "$tmp-journal"
        printf 'FAIL: index build returned %d\n' "$rc"
        return 1
    fi
    # Atomic swap: a concurrent dashboard reader keeps the old inode until it
    # reopens, and never sees a half-built index.
    mv -f "$tmp" "$IDX"
    new_n=$(sqlite3 "$IDX" "SELECT COALESCE(MAX(n),0) FROM meta;")
    added=$(( ${new_n:-0} - ${old_n:-0} ))
    [ "$added" -lt 0 ] && added=${new_n:-0}
    end_ms=$(date +%s%3N)
    secs=$(( (end_ms - start_ms) / 1000 ))
    [ "$secs" -lt 0 ] && secs=0
    write_build_status "$incremental" "$added" "$new_n" "$secs"
    sqlite3 "$IDX" "SELECT printf('indexed %d parts', n) FROM meta;"
}

fts_terms() {
    local out="" w
    for w in $1; do
        w=$(printf '%s' "$w" | tr -cd '[:alnum:]_')
        [ -z "$w" ] && continue
        if [ -z "$out" ]; then out="\"$w\""; else out="$out AND \"$w\""; fi
    done
    printf '%s' "$out"
}

search() {
    local terms
    terms=$(fts_terms "$QUERY")
    if [ -z "$terms" ]; then
        printf 'empty query\n'
        return 2
    fi
    sqlite3 -header -column "$IDX" "
        ATTACH '$DB' AS src;
        SELECT substr(s.title,1,36) title, f.type,
               snippet(parts_fts,3,'[',']','...',10) snippet,
               printf('%.2f', bm25(parts_fts)) score
        FROM parts_fts f JOIN src.session s ON s.id = f.session_id
        WHERE parts_fts MATCH '$terms'
        ORDER BY bm25(parts_fts) LIMIT $LIMIT;"
}

main() {
    local REPO
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    [ -z "$REPO" ] && REPO=$(resolve_repo "$PWD")
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo root\n'
        return 2
    fi
    DB=""
    [ -n "$IDX" ] || IDX="$REPO/data/search/opencode-index.db"
    case " $* " in
        *" --self-test "*) selftest; return $? ;;
    esac
    # Manual --rebuild runs at idle I/O + low CPU priority (before arg parsing
    # so "$@" is still intact; FTS_LOWPRIO guards against a re-exec loop).
    case " $* " in
        *" --rebuild "*) REBUILD=1; lowprio_reexec "$@" ;;
    esac

    while [ $# -gt 0 ]; do
        case "$1" in
            --db) DB="${2:-}"; shift 2 ;;
            --idx) IDX="${2:-}"; shift 2 ;;
            --rebuild) REBUILD=1; shift ;;
            --fuzzy) FUZZY=1; shift ;;
            --limit)
                case "${2:-}" in
                    ''|*[!0-9]*) use; return 2 ;;
                    *) LIMIT="$2"; shift 2 ;;
                esac
                ;;
            *) QUERY="$QUERY $1"; shift ;;
        esac
    done

    if [ -z "$DB" ]; then DB="$REPO/data/opencode/opencode.db"; fi
    if [ ! -f "$DB" ]; then
        printf 'FAIL: no database at %s\n' "$DB"
        return 1
    fi
    if ! have sqlite3; then
        printf 'FAIL: sqlite3 required\n'
        return 1
    fi
    mkdir -p "$(dirname "$IDX")"

    if [ "$REBUILD" -eq 1 ] || [ ! -f "$IDX" ]; then
        build || return 1
    fi

    if [ -z "$QUERY" ]; then
        if [ "$REBUILD" -eq 1 ]; then
            return 0
        fi
        use
        return 2
    fi

    if [ "$FUZZY" -eq 1 ]; then
        if [ ! -f "$REPO/scripts/fuzzy-search.py" ]; then
            printf 'FAIL: scripts/fuzzy-search.py missing\n'
            return 2
        fi
        python3 "$REPO/scripts/fuzzy-search.py" --index "$IDX" --db "$DB" --limit "$LIMIT" "$QUERY"
        return $?
    fi

    search
}

selftest() {
    # Offline fixtures in temp dirs: the real DBs are never touched.
    # Asserts build count, ranking (rare-term session first), empty
    # query handling, and determinism (same order twice).
    local tmp fails=0
    tmp=$(mktemp -d) || { printf 'FAIL: mktemp\n'; return 1; }
    DB="$tmp/src.db"
    IDX="$tmp/idx.db"
    LIMIT=15
    sqlite3 "$DB" "CREATE TABLE session(id TEXT PRIMARY KEY, title TEXT);
        CREATE TABLE part(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT);
        INSERT INTO session VALUES('ses_aa','alpha tattoo session'),('ses_bb','beta plain session');
        INSERT INTO part VALUES
          ('p1','ses_aa',1,1,'{\"type\":\"text\",\"text\":\"quokka billboard zephyr\"}'),
          ('p2','ses_aa',2,2,'{\"type\":\"tool\",\"state\":{\"input\":{\"command\":\"echo hello\"}}}'),
          ('p3','ses_bb',3,3,'{\"type\":\"text\",\"text\":\"ordinary errands list\"}');" || { printf 'FAIL: fixture\n'; return 1; }
    build > /dev/null || { printf 'FAIL: build\n'; return 1; }
    local n
    n=$(sqlite3 "$IDX" "SELECT n FROM meta;")
    if [ "$n" = "3" ]; then printf 'ok build count\n'; else printf 'NOT OK build count (%s)\n' "$n"; fails=1; fi
    # Incremental refresh appends only rows past the rowid watermark (the
    # time_created predicate used to SCAN every row and parse its JSON).
    local wr0 wplan
    wr0=$(sqlite3 "$IDX" "SELECT r FROM meta;")
    if [ -n "$wr0" ] && [ "$wr0" -ge 3 ]; then printf 'ok rowid watermark\n'; else printf 'NOT OK rowid watermark (%s)\n' "$wr0"; fails=1; fi
    wplan=$(sqlite3 "$DB" "EXPLAIN QUERY PLAN SELECT id FROM part WHERE rowid > 0 AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);")
    if printf '%s' "$wplan" | grep -q 'SEARCH part USING INTEGER PRIMARY KEY'; then printf 'ok rowid range scan\n'; else printf 'NOT OK rowid range scan\n%s\n' "$wplan"; fails=1; fi
    sqlite3 "$DB" "INSERT INTO part VALUES('p4','ses_bb',4,4,'{\"type\":\"text\",\"text\":\"fresh incremental token zzzfresh\"}');" \
        || { printf 'FAIL: incremental fixture\n'; return 1; }
    build > /dev/null || { printf 'FAIL: incremental build\n'; return 1; }
    local n2 wr1
    n2=$(sqlite3 "$IDX" "SELECT n FROM meta;")
    wr1=$(sqlite3 "$IDX" "SELECT r FROM meta;")
    if [ "$n2" = "4" ]; then printf 'ok incremental append\n'; else printf 'NOT OK incremental append (%s)\n' "$n2"; fails=1; fi
    if [ "$wr1" -gt "$wr0" ]; then printf 'ok watermark advanced\n'; else printf 'NOT OK watermark advanced (%s -> %s)\n' "$wr0" "$wr1"; fails=1; fi
    if grep -q '"mode":"incremental"' "$IDX.build.json" && grep -q '"added":1' "$IDX.build.json"; then
        printf 'ok incremental added only new\n'
    else
        printf 'NOT OK incremental added only new\n'; cat "$IDX.build.json"; fails=1
    fi
    QUERY="quokka"
    local r1 r2
    r1=$(search | head -3)
    r2=$(search | head -3)
    if printf '%s' "$r1" | grep -q 'ses_aa\|alpha tattoo'; then printf 'ok ranking\n'; else printf 'NOT OK ranking\n%s\n' "$r1"; fails=1; fi
    if [ "$r1" = "$r2" ]; then printf 'ok deterministic\n'; else printf 'NOT OK deterministic\n'; fails=1; fi
    QUERY=""
    # NOTE: capture first, grep second — `search | grep -q` misreads under
    # `set -o pipefail` because search itself returns 2 on empty input,
    # which becomes the pipeline status even when grep matches.
    out=$(search 2>&1)
    if printf '%s' "$out" | grep -q 'empty query'; then printf 'ok empty query\n'; else printf 'NOT OK empty query\n'; fails=1; fi
    QUERY="zzzqqqx"
    if [ -z "$(search)" ]; then printf 'ok no-match empty\n'; else printf 'NOT OK no-match empty\n'; fails=1; fi
    rm -f "$tmp/src.db" "$tmp/idx.db" "$tmp/idx.db.build.json"
    rmdir "$tmp"
    if [ "$fails" -eq 0 ]; then printf 'self-test: PASS\n'; else printf 'self-test: FAIL (%s)\n' "$fails"; fi
    return "$fails"
}

main "$@"
