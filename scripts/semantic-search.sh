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

build() {
    local tmp="$IDX.tmp.$$" incremental=0 rc=0
    # Incremental refresh: clone the existing index (btrfs reflink is O(1)) and
    # append only parts newer than its watermark. Rescanning the whole ~1.4 GB
    # store every 15 min saturated I/O and stalled searches on this host; the
    # part table is append-only, so appending is correct. Fall back to a full
    # build when the index is missing or its meta is unreadable.
    if [ -f "$IDX" ]; then
        if cp --reflink=auto -f "$IDX" "$tmp" && sqlite3 "$tmp" "SELECT m FROM meta;" > /dev/null 2>&1; then
            incremental=1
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
CREATE TABLE IF NOT EXISTS idx.meta(n, m);
SQL
    rc=$?
    if [ "$rc" -ne 0 ]; then
        rm -f "$tmp" "$tmp-wal" "$tmp-shm" "$tmp-journal"
        printf 'FAIL: index open returned %d\n' "$rc"
        return 1
    fi
    if [ "$incremental" -eq 1 ]; then
        sqlite3 "$DB" <<SQL
ATTACH '$tmp' AS idx;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;
.once /dev/null
PRAGMA idx.journal_mode = MEMORY;
CREATE TEMP TABLE wm AS SELECT COALESCE(MAX(m),0) m FROM idx.meta;
CREATE TEMP TABLE mm AS
    SELECT COUNT(*) n, COALESCE(MAX(time_created),0) m
    FROM main.part
    WHERE time_created > (SELECT m FROM wm)
      AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);
INSERT INTO idx.parts_fts(part_id, session_id, type, text)
    SELECT id, session_id, json_extract(data,'\$.type'),
           COALESCE(json_extract(data,'\$.text'), json_extract(data,'\$.state.input.command'), '')
    FROM main.part
    WHERE time_created > (SELECT m FROM wm)
      AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);
UPDATE idx.meta SET n = n + (SELECT n FROM mm), m = max(m, (SELECT m FROM mm));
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
CREATE TABLE idx.meta(n, m);
INSERT INTO idx.meta(n, m)
    SELECT COUNT(*), COALESCE(MAX(p.time_created),0)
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
    # Incremental refresh appends only parts newer than the watermark.
    sqlite3 "$DB" "INSERT INTO part VALUES('p4','ses_bb',4,4,'{\"type\":\"text\",\"text\":\"fresh incremental token zzzfresh\"}');" \
        || { printf 'FAIL: incremental fixture\n'; return 1; }
    build > /dev/null || { printf 'FAIL: incremental build\n'; return 1; }
    local n2
    n2=$(sqlite3 "$IDX" "SELECT n FROM meta;")
    if [ "$n2" = "4" ]; then printf 'ok incremental append\n'; else printf 'NOT OK incremental append (%s)\n' "$n2"; fails=1; fi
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
    rm -f "$tmp/src.db" "$tmp/idx.db"
    rmdir "$tmp"
    if [ "$fails" -eq 0 ]; then printf 'self-test: PASS\n'; else printf 'self-test: FAIL (%s)\n' "$fails"; fi
    return "$fails"
}

main "$@"
