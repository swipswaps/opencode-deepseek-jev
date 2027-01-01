#!/usr/bin/env bash
#
# test-dashboard.sh — end-to-end gate for the read-only observability
# dashboard (dashboard.mjs). Starts the server on a scratch port and
# asserts on the served HTML, the /api/runbooks payload, and — critically —
# that the inline browser script is syntactically valid. The parse gate
# catches escape regressions (e.g. a raw newline inside a quoted JS string)
# that a substring grep would never flag.
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

PASS=0
FAIL=0
PORT="${TEST_DASH_PORT:-5196}"
HOST="127.0.0.1"
SERVER_PID=""

# A killed gate must never orphan its scratch dashboard server (it kept
# scanning the 3.7 GB store and starved both UIs). TERM on exit/signal, KILL
# if it refuses to leave.
cleanup_server() {
    if [ -n "${SERVER_PID:-}" ] && [ -d "/proc/$SERVER_PID" ]; then
        kill -TERM "$SERVER_PID" || true
        sleep 0.2
        if [ -d "/proc/$SERVER_PID" ]; then
            kill -KILL "$SERVER_PID" || true
        fi
    fi
    SERVER_PID=""
}
trap cleanup_server EXIT
trap 'cleanup_server; exit 130' INT
trap 'cleanup_server; exit 143' TERM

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
has() { grep -qF "$1" "$2"; }

# --- diagnostic telemetry: ms= on every check line (see lint.sh) ---------
now_ms() {
    local t="${EPOCHREALTIME:-}"
    if [ -z "$t" ]; then printf '%s000' "$(date +%s)"; return; fi
    local s="${t%%.*}" us="${t#*.}"
    [ -n "$us" ] || us=0
    printf '%d' "$(( s * 1000 + 10#${us:0:3} ))"
}
LAST_MS=$(now_ms)
SLOW_MS=0
SLOW_MSG=""
_stamp() {
    local n
    n=$(now_ms)
    D=$((n - LAST_MS))
    LAST_MS=$n
    if [ "$D" -gt "$SLOW_MS" ]; then SLOW_MS=$D; SLOW_MSG="$1"; fi
}
ok()  { PASS=$((PASS+1)); _stamp "$1"; printf 'ts=%s ms=%s level=INFO  status=PASS msg=%s\n' "$(date -u +%H:%M:%S)" "$D" "$1"; }
bad() { FAIL=$((FAIL+1)); _stamp "$1"; printf 'ts=%s ms=%s level=ERROR status=FAIL msg=%s\n' "$(date -u +%H:%M:%S)" "$D" "$1"; }

main() {
    local REPO
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    [ -z "$REPO" ] && REPO=$(resolve_repo "$PWD")
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo root\n'
        return 2
    fi

    local db="${TEST_DASH_DB:-$REPO/data/opencode/opencode.db}"
    if [ ! -f "$db" ] && [ -x "$REPO/scripts/db-path.sh" ]; then
        local resolved
        resolved=$("$REPO/scripts/db-path.sh" 2>&1)
        if [ -f "$resolved" ]; then db="$resolved"; fi
    fi
    if [ ! -f "$db" ]; then
        printf 'FAIL: no database at %s\n' "$db"
        return 1
    fi
    printf 'db: %s\n' "$db"
    local t
    for t in node curl python3; do
        if ! have "$t"; then
            printf 'FAIL: %s required\n' "$t"
            return 1
        fi
    done

    local work="/tmp/dash-test-$(date -u +%H%M%S)"
    mkdir -p "$work"
    # A small fixture store for the semantic/rebuild legs only (the live 626 MB
    # DB made the index rebuild ~90s). The SERVED dashboard keeps the live store
    # so data-dependent checks (e.g. /api/overview cache-by-limit) stay meaningful.
    local fixdb=""
    if [ -x "$REPO/scripts/test-fixture-db.sh" ]; then
        if "$REPO/scripts/test-fixture-db.sh" --out "$work/opencode.db" > /dev/null 2>&1; then
            fixdb="$work/opencode.db"
        fi
    fi

    printf '=== test-dashboard.sh ===\n'
    printf 'port: %s\n' "$PORT"

    if node --check "$REPO/scripts/dashboard.mjs" 2>"$work/check.err"; then
        ok 'dashboard.mjs parses'
    else
        bad 'dashboard.mjs parses'
        cat "$work/check.err"
        return 1
    fi

    NETWORK_REQUEST_DIR="$work/netctl" DASH_AUTH=off node --no-warnings --experimental-sqlite "$REPO/scripts/dashboard.mjs" "$db" "$PORT" "$HOST" "$REPO/scripts/audit-config.sh" >"$work/server.log" 2>&1 &
    local srv=$!
    SERVER_PID="$srv"

    local code="" tries=0
    while [ "$tries" -lt 40 ]; do
        code=$(curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/" 2>&1 || true)
        [ "$code" = "200" ] && break
        tries=$((tries+1)); sleep 0.25
    done
    [ "$code" = "200" ] && ok 'server ready (200 on /)' || bad 'server ready (200 on /)'

    curl -s -D "$work/headers.txt" "http://$HOST:$PORT/" -o "$work/home.html"
    has 'href="/runbooks"' "$work/home.html" && ok 'home nav runbooks' || bad 'home nav runbooks'
    has 'href="/explore"' "$work/home.html" && ok 'home nav explore' || bad 'home nav explore'
    has 'href="/docs"' "$work/home.html" && ok 'home nav docs' || bad 'home nav docs'
    has 'name="viewport"' "$work/home.html" && ok 'responsive viewport meta' || bad 'responsive viewport meta'
    has 'Content-Security-Policy' "$work/headers.txt" && ok 'CSP header present' || bad 'CSP header present'
    if has "script-src 'self' 'unsafe-inline'" "$work/headers.txt"; then
        bad 'CSP has no unsafe-inline scripts'
    else
        ok 'CSP has no unsafe-inline scripts'
    fi
    if python3 - "$work/headers.txt" "$work/home.html" <<'PY'
import re, sys
h = open(sys.argv[1], encoding="utf-8", errors="replace").read()
b = open(sys.argv[2], encoding="utf-8", errors="replace").read()
m = re.search(r"script-src 'self' 'nonce-([^']+)'", h)
n = re.search(r'<script nonce="([^"]+)"', b)
sys.exit(0 if m and n and m.group(1) == n.group(1) else 1)
PY
    then
        ok 'CSP nonce matches the inline scripts'
    else
        bad 'CSP nonce matches the inline scripts'
    fi
    has 'X-Content-Type-Options' "$work/headers.txt" && ok 'nosniff header present' || bad 'nosniff header present'
    has 'id="rev"' "$work/home.html" && ok 'served-rev indicator' || bad 'served-rev indicator'
    curl -s "http://$HOST:$PORT/api/rev" > "$work/rev.json"
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if "served" in d and "stale" in d else 1)' "$work/rev.json" && ok 'api/rev' || bad 'api/rev'
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/favicon.ico" > "$work/fav.txt"
    has '204' "$work/fav.txt" && ok 'favicon.ico served (no console 404)' || bad 'favicon.ico served (204)'

    curl -s "http://$HOST:$PORT/explore" > "$work/explore.html"
    has '<title>opencode explore</title>' "$work/explore.html" && ok 'explore title' || bad 'explore title'
    curl -s "http://$HOST:$PORT/graph" > "$work/graph.html"
    has '<title>opencode graph</title>' "$work/graph.html" && ok 'graph title' || bad 'graph title'
    has 'id="cv"' "$work/graph.html" && ok 'graph canvas present' || bad 'graph canvas present'
    has 'id="side-body"' "$work/graph.html" && ok 'graph editor panel present' || bad 'graph editor panel present'
    has '/api/graph/edit' "$work/graph.html" && ok 'graph writes edits' || bad 'graph writes edits'
    code=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' "http://$HOST:$PORT/app/explore")
    case "$code" in 302*"/explore") ok 'app legacy path redirects (/app/explore -> /explore)' ;; *) bad "app legacy path redirect ($code)" ;; esac
    curl -s "http://$HOST:$PORT/app/" > "$work/app.html"
    app_asset=$(grep -m1 -o 'assets/index-[A-Za-z0-9_-]*\.js' "$work/app.html")
    if [ -n "$app_asset" ] && curl -s "http://$HOST:$PORT/app/$app_asset" > "$work/app.js"; then
        : > "$work/app-all.js"
        for asset in $(grep -ho 'assets/[A-Za-z0-9_-]*\.js' "$work/app.html" "$work/app.js" | sort -u); do
            curl -s "http://$HOST:$PORT/app/$asset" >> "$work/app-all.js"
        done
        if has 'pending host apply' "$work/app-all.js" && has 'Run the guided test' "$work/app-all.js"; then
            ok 'app bundle has settings + usability views'
        else
            bad 'app bundle stale (run: cd web && npm run build)'
        fi
        if has 'Link diagnosis' "$work/app-all.js" && has 'Queue an allowlisted action' "$work/app-all.js"; then
            ok 'app bundle has the network hero + controls'
        else
            bad 'app bundle missing the network hero (run: cd web && npm run build)'
        fi
    else
        bad 'app bundle asset missing'
    fi
    curl -s "http://$HOST:$PORT/api/network/request" > "$work/netreq.json"
    if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); a=[x["id"] for x in d.get("actions",[])]; sys.exit(0 if d.get("available") and "noop" in a and "nmcli_connect" in a else 1)' "$work/netreq.json"; then
        ok 'api/network/request lists allowlisted actions'
    else
        bad 'api/network/request lists allowlisted actions'
    fi
    code=$(curl -s -o "$work/netpost_bad.json" -w '%{http_code}' -X POST "http://$HOST:$PORT/api/network/request" -H 'content-type: application/json' -d '{"action":"noop","confirm":"wrong"}')
    [ "$code" = "400" ] && ok 'api/network/request rejects a wrong typed confirmation' || bad "api/network/request rejects a wrong typed confirmation ($code)"
    code=$(curl -s -o "$work/netpost_unknown.json" -w '%{http_code}' -X POST "http://$HOST:$PORT/api/network/request" -H 'content-type: application/json' -d '{"action":"shell","confirm":"shell","args":{"cmd":"id"}}')
    [ "$code" = "400" ] && ok 'api/network/request rejects a non-allowlisted action' || bad "api/network/request rejects a non-allowlisted action ($code)"
    code=$(curl -s -o "$work/netpost_ok.json" -w '%{http_code}' -X POST "http://$HOST:$PORT/api/network/request" -H 'content-type: application/json' -d '{"action":"noop","confirm":"noop","args":{}}')
    if [ "$code" = "200" ] && [ -f "$work/netctl/network-request.json" ]; then
        mode=$(stat -c '%a' "$work/netctl/network-request.json")
        [ "$mode" = "600" ] && ok 'api/network/request queues a noop request (mode 0600)' || bad "queued request mode ($mode)"
    else
        bad "api/network/request queues a noop request ($code)"
    fi
    code=$(curl -s -o "$work/netpost_dup.json" -w '%{http_code}' -X POST "http://$HOST:$PORT/api/network/request" -H 'content-type: application/json' -d '{"action":"noop","confirm":"noop"}')
    [ "$code" = "409" ] && ok 'api/network/request refuses a second pending request' || bad "api/network/request refuses a second pending request ($code)"
    rm -f "$work/netctl/network-request.json"
    curl -s "http://$HOST:$PORT/usability" > "$work/usability.html"
    has '<title>opencode usability</title>' "$work/usability.html" && ok 'usability title' || bad 'usability title'
    has 'id="u-start"' "$work/usability.html" && ok 'usability guided start' || bad 'usability guided start'
    has 'id="auto-body"' "$work/usability.html" && ok 'usability automated evidence' || bad 'usability automated evidence'
    has 'id="u-history"' "$work/usability.html" && ok 'usability history' || bad 'usability history'
    has 'id="treemap"' "$work/explore.html" && ok 'explore treemap section' || bad 'explore treemap section'
    has 'id="burn"' "$work/explore.html" && ok 'explore burn section' || bad 'explore burn section'
    has 'id="scatter"' "$work/explore.html" && ok 'explore scatter section' || bad 'explore scatter section'
    has 'id="sankey"' "$work/explore.html" && ok 'explore sankey section' || bad 'explore sankey section'
    has 'id="cloud"' "$work/explore.html" && ok 'explore word-cloud section (restored)' || bad 'explore word-cloud section (restored)'
    has 'id="q2"' "$work/explore.html" && ok 'explore search box' || bad 'explore search box'
    has 'id="stable"' "$work/explore.html" && ok 'explore sessions table' || bad 'explore sessions table'
    has 'id="integrations"' "$work/explore.html" && ok 'explore integrations' || bad 'explore integrations'
    has 'id="dmap"' "$work/explore.html" && ok 'explore db map' || bad 'explore db map'
    has 'id="ocr"' "$work/explore.html" && ok 'explore ocr section' || bad 'explore ocr section'
    has 'data-tab="charts"' "$work/explore.html" && ok 'explore tabs' || bad 'explore tabs'
    has 'id="tabs"' "$work/explore.html" && ok 'explore tabs wired (id=tabs)' || bad 'explore tabs wired (id=tabs)'
    has 'data-tab="overview"' "$work/explore.html" && ok 'explore tab is linkable (hash)' || bad 'explore tab is linkable (hash)'
    has 'id="dupes"' "$work/explore.html" && ok 'explore duplicates section' || bad 'explore duplicates section'
    has 'id="ab"' "$work/explore.html" && ok 'explore ab section' || bad 'explore ab section'
    has 'id="guard"' "$work/explore.html" && ok 'explore guard section' || bad 'explore guard section'
    has 'id="health"' "$work/explore.html" && ok 'explore session-health section' || bad 'explore session-health section'
    has 'data-tab="patterns"' "$work/explore.html" && ok 'explore patterns tab' || bad 'explore patterns tab'
    has 'id="patterns"' "$work/explore.html" && ok 'explore patterns section' || bad 'explore patterns section'
    has 'id="pivot"' "$work/explore.html" && ok 'explore pivot section' || bad 'explore pivot section'
    python3 - "$work/explore.html" <<'DRILL_EOF'
import sys
h = open(sys.argv[1]).read()
need = [
    "getElementById('health').addEventListener('click'",
    "getElementById('cloud').addEventListener('click'",
    "getElementById('pivot').addEventListener('click'",
]
sys.exit(0 if all(n in h for n in need) else 1)
DRILL_EOF
    if [ $? -eq 0 ]; then ok 'explore: remaining panels drill down (health, cloud, pivot)'; else bad 'explore: remaining panels drill down'; fi
    python3 - "$work/explore.html" <<'MARKS_EOF'
import sys
h = open(sys.argv[1]).read()
need = [
    "d.data.title+' ($'",                                  # treemap leaf name
    "role','link'",                                          # treemap leaf role
    "aria-label',function(d){return d.source.name+' to '",   # sankey link name
    "aria-label',function(d){return d.name+': '",            # sankey node name
    "focusTip(ev",                                           # keyboard tooltip
    "role','img'",                                           # focusable sankey marks
]
sys.exit(0 if all(n in h for n in need) else 1)
MARKS_EOF
    if [ $? -eq 0 ]; then ok 'chart marks: treemap/sankey keyboard + accessible names'; else bad 'chart marks: treemap/sankey keyboard + accessible names'; fi
    has '/vendor/plot.umd.min.js' "$work/explore.html" && ok 'explore loads vendored Plot' || bad 'explore loads vendored Plot'
    has 'max-height:58vh' "$work/explore.html" && ok 'explore sessions table scrolls internally (fits viewport)' || bad 'explore sessions table scrolls internally (fits viewport)'
    has 'data-tab="data"' "$work/explore.html" && ok 'explore data tab' || bad 'explore data tab'
    has 'data-tab="code"' "$work/explore.html" && ok 'explore code tab' || bad 'explore code tab'
    has 'id="code"' "$work/explore.html" && ok 'explore code section' || bad 'explore code section'
    has 'data-tab="board"' "$work/explore.html" && ok 'explore board tab' || bad 'explore board tab'
    has 'id="pane-board"' "$work/explore.html" && ok 'explore board pane' || bad 'explore board pane'
    has 'id="kanban"' "$work/explore.html" && ok 'explore board kanban container' || bad 'explore board kanban container'
    python3 - "$work/explore.html" > "$work/uxcheck.txt" <<'UX_EOF'
import sys, re
h = open(sys.argv[1]).read()
parts = re.split(r'data-pane="([a-z]+)"', h)
panes = {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}
ov = panes.get("overview", "").count("<h2")
data = panes.get("data", "").count("<h2")
tabs = h.count("data-tab=")
print("overview_sections=%d data_sections=%d tabs=%d" % (ov, data, tabs))
sys.exit(0 if (ov <= 3 and data >= 3 and tabs >= 5) else 1)
UX_EOF
    local ux_rc=$?
    if [ "$ux_rc" -eq 0 ]; then ok 'UX: overview compact (<=3 sections) + data tab holds internals'; else bad 'UX: overview compact + data tab'; cat "$work/uxcheck.txt"; fi
    has 'class="nav"' "$work/explore.html" && ok 'shared nav present' || bad 'shared nav present'
    if node "$REPO/scripts/a11y-audit.mjs" "$work/home.html" "$work/explore.html" > "$work/a11y.txt" 2>&1; then
        ok 'a11y: WCAG basics (names, headings, focus, contrast)'
    else
        bad 'a11y: WCAG basics'
        cat "$work/a11y.txt"
    fi
    # /api/trends is off the event loop: the worker imports this same body.
    if DB_PATH="$db" LIB_URL="file://$REPO/scripts/query-lib.mjs" node --input-type=module -e '
const { apiTrendsFresh } = await import(process.env.LIB_URL);
const r = apiTrendsFresh(process.env.DB_PATH);
if (!Array.isArray(r)) process.exit(1);
if (r.length && !("day" in r[0] && "n" in r[0] && "c" in r[0] && "i" in r[0])) process.exit(1);
' > "$work/trends-unit.txt" 2>&1; then
        ok 'trends: query-lib body (day/n/c/i) runs off the loop'
    else
        bad 'trends: query-lib body (day/n/c/i)'
        cat "$work/trends-unit.txt"
    fi
    # The other sync outliers now share query-lib bodies with the worker.
    if DB_PATH="$db" LIB_URL="file://$REPO/scripts/query-lib.mjs" node --input-type=module -e '
const L = await import(process.env.LIB_URL); const db = process.env.DB_PATH;
const s = L.apiSearchFresh(db, "the", 3);
if (!s || !Array.isArray(s.sessions) || !Array.isArray(s.hits)) process.exit(1);
const i = L.apiIntegrationsFresh(db);
if (!("jev" in i) || !Array.isArray(i.tools)) process.exit(1);
const c = L.apiCostFresh(db);
if (!c.totals || !Array.isArray(c.sessions)) process.exit(1);
const a = L.apiActivityFresh(db);
if (!Array.isArray(a)) process.exit(1);
if (a.length && a.some((x) => typeof x.te !== "number" || x.te < x.ts)) process.exit(1);
' > "$work/offloop-bodies.txt" 2>&1; then
        ok 'off-loop bodies: search/integrations/cost/activity'
    else
        bad 'off-loop bodies: search/integrations/cost/activity'
        cat "$work/offloop-bodies.txt"
    fi
    # FTS: new parts are APPENDED to the in-memory index, not rebuilt (the
    # 28 s full scan was re-paid every 2 min as the live store grew).
    if DB_PATH="$fixdb" LIB_URL="file://$REPO/scripts/query-lib.mjs" FTS_MIN_REBUILD_MS=0 SEMANTIC_IDX="$work/no-such-index.db" node --input-type=module -e '
import { DatabaseSync } from "node:sqlite";
const L = await import(process.env.LIB_URL); const DB = process.env.DB_PATH;
const r1 = L.apiSemanticFresh(DB, "audit", 5);
if (r1.index_mode !== "full") process.exit(10);
const con = new DatabaseSync(DB);
const m = Number(con.prepare("SELECT MAX(time_created) m FROM part").get().m) + 1000;
con.prepare("INSERT INTO part(id,message_id,session_id,time_created,time_updated,data) VALUES(?,?,?,?,?,?)")
  .run("prt_inc","msg_inc","ses_fixture1",m,m,JSON.stringify({type:"text",text:"incremental marker zzuniquezz"}));
con.close();
const r2 = L.apiSemanticFresh(DB, "zzuniquezz", 5);
if (r2.index_mode !== "incremental") process.exit(11);
if (!r2.results || !r2.results.length) process.exit(12);
' > "$work/fts-inc.txt" 2>&1; then
        ok 'semantic: incremental append (no full rebuild)'
    else
        bad 'semantic: incremental append'
        cat "$work/fts-inc.txt"
    fi
    # On-disk FTS path: the dashboard body reads the atomic index (fast first
    # hit) instead of rebuilding in memory.
    if "$REPO/scripts/semantic-search.sh" --rebuild --db "$fixdb" --idx "$work/disk-idx.db" > "$work/disk-build.txt" 2>&1 \
       && SEMANTIC_IDX="$work/disk-idx.db" DB_PATH="$fixdb" LIB_URL="file://$REPO/scripts/query-lib.mjs" node --input-type=module -e '
const L = await import(process.env.LIB_URL);
const r = L.apiSemanticFresh(process.env.DB_PATH, "audit", 5);
if (r.index_source !== "disk") process.exit(1);
if (!r.results || !r.results.length) process.exit(2);
' > "$work/disk-idx.txt" 2>&1; then
        ok 'semantic: on-disk index path (fast first hit)'
    else
        bad 'semantic: on-disk index path'
        cat "$work/disk-idx.txt"
    fi
    # Durable derived cache: atomic save + load (seeds /api/signals at startup).
    if CACHE_PATH="$work/cache.json" LIB_URL="file://$REPO/scripts/query-lib.mjs" node --input-type=module -e '
const L = await import(process.env.LIB_URL); const p = process.env.CACHE_PATH;
if (!L.saveJsonCache(p, { ok: 1 })) process.exit(1);
const j = L.loadJsonCache(p);
if (!j || j.value.ok !== 1 || typeof j.at !== "number") process.exit(2);
' > "$work/cache-rt.txt" 2>&1; then
        ok 'durable cache: atomic save + load'
    else
        bad 'durable cache: atomic save + load'
        cat "$work/cache-rt.txt"
    fi
    curl -s "http://$HOST:$PORT/api/trends" > "$work/trends.json"
    if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d,list) and (not d or set(("day","n","c","i")) <= set(d[0])) else 1)' "$work/trends.json"; then
        ok 'api/trends shape (array of day/n/c/i)'
    else
        bad 'api/trends shape'
    fi
    curl -s "http://$HOST:$PORT/docs" > "$work/docs.html"
    has '<title>opencode docs</title>' "$work/docs.html" && ok 'docs title' || bad 'docs title'
    has 'id="docsel"' "$work/docs.html" && ok 'docs selector' || bad 'docs selector'
    has 'id="docbody"' "$work/docs.html" && ok 'docs body' || bad 'docs body'
    curl -s "http://$HOST:$PORT/api/doc?name=RULES.md" > "$work/doc.txt"
    has 'Substitutions for the blacklist' "$work/doc.txt" && ok 'api/doc serves RULES.md' || bad 'api/doc serves RULES.md'
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/api/doc?name=../../etc/passwd" > "$work/doc404.txt"
    has '404' "$work/doc404.txt" && ok 'api/doc rejects non-whitelisted path' || bad 'api/doc rejects non-whitelisted path'
    has 'href="/models"' "$work/home.html" && ok 'home nav models' || bad 'home nav models'
    has 'href="/settings"' "$work/home.html" && ok 'home nav settings' || bad 'home nav settings'
    curl -s "http://$HOST:$PORT/models" > "$work/models.html"
    has '<title>opencode models</title>' "$work/models.html" && ok 'models title' || bad 'models title'
    has 'id="banner"' "$work/models.html" && ok 'models banner' || bad 'models banner'
    has '#cat{overflow-x:auto}' "$work/models.html" && ok 'models scrolls internally (390px)' || bad 'models scrolls internally (390px)'
    curl -s "http://$HOST:$PORT/api/models" > "$work/models.json"
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if "models" in d or d.get("available") is False else 1)' "$work/models.json" && ok 'api/models' || bad 'api/models'
    curl -s "http://$HOST:$PORT/settings" > "$work/settings.html"
    has '<title>opencode settings</title>' "$work/settings.html" && ok 'settings title' || bad 'settings title'
    has 'id="prov"' "$work/settings.html" && ok 'settings provider table container' || bad 'settings provider table container'
    curl -s "http://$HOST:$PORT/api/settings" > "$work/settings.json"
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); ps=d.get("providers") or []; sys.exit(0 if isinstance(ps,list) and ps and all(("id" in p and "envKey" in p and "state" in p) for p in ps) else 1)' "$work/settings.json" && ok 'api/settings shape' || bad 'api/settings shape'
    if grep -qE 'sk-[A-Za-z0-9]{10,}|apikey_[A-Za-z0-9]{10,}' "$work/settings.json"; then bad 'api/settings redacted (no key shapes)'; else ok 'api/settings redacted (no key shapes)'; fi
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/viz" > "$work/vizcode.txt"
    has '302' "$work/vizcode.txt" && ok '/viz redirects (302)' || bad '/viz redirects (302)'
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/vendor/d3.min.js" > "$work/d3code.txt"
    has '200' "$work/d3code.txt" && ok 'vendored d3 served' || bad 'vendored d3 served'
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/vendor/d3-sankey.min.js" > "$work/skcode.txt"
    has '200' "$work/skcode.txt" && ok 'vendored d3-sankey served' || bad 'vendored d3-sankey served'
    curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/vendor/plot.umd.min.js" > "$work/plotcode.txt"
    has '200' "$work/plotcode.txt" && ok 'vendored Plot served' || bad 'vendored Plot served'

    curl -s "http://$HOST:$PORT/runbooks" > "$work/runbooks.html"
    has '<title>opencode runbooks</title>' "$work/runbooks.html" && ok 'runbooks title' || bad 'runbooks title'
    has 'Operational scripts surfaced' "$work/runbooks.html" && ok 'runbooks subtitle' || bad 'runbooks subtitle'
    has 'host only' "$work/runbooks.html" && ok 'filter: host only' || bad 'filter: host only'
    has 'container only' "$work/runbooks.html" && ok 'filter: container only' || bad 'filter: container only'
    has 'id="count"' "$work/runbooks.html" && ok 'runbooks count element' || bad 'runbooks count element'
    has 'href="/manage"' "$work/home.html" && ok 'home nav manage' || bad 'home nav manage'
    curl -s "http://$HOST:$PORT/manage" > "$work/manage.html"
    has '<title>opencode manage</title>' "$work/manage.html" && ok 'manage title' || bad 'manage title'
    has 'id="list"' "$work/manage.html" && ok 'manage list element' || bad 'manage list element'
    has 'id="providers"' "$work/manage.html" && ok 'manage providers element' || bad 'manage providers element'
    has 'container only' "$work/manage.html" && ok 'manage filter' || bad 'manage filter'
    curl -s "http://$HOST:$PORT/api/tools" > "$work/tools.json"
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d,list) and d and all("id" in x and "commands" in x and "where" in x for x in d) else 1)' "$work/tools.json" && ok 'api/tools valid' || bad 'api/tools valid'

    local page pname
    for page in "$work/home.html" "$work/explore.html" "$work/graph.html" "$work/usability.html" "$work/runbooks.html" "$work/docs.html" "$work/models.html" "$work/manage.html"; do
        pname=$(basename "$page")
        python3 -c 'import sys,re; h=open(sys.argv[1]).read(); print("\n;\n".join(re.findall(r"<script>(.*?)</script>", h, re.S)))' "$page" > "$work/${pname}.js"
        if [ -s "$work/${pname}.js" ] && node --check "$work/${pname}.js" 2>"$work/${pname}.err"; then
            ok "inline script parses ($pname)"
        else
            bad "inline script parses ($pname)"
            cat "$work/${pname}.err"
        fi
    done

    curl -s "http://$HOST:$PORT/api/runbooks" > "$work/runbooks.json"
    python3 - "$work/runbooks.json" > "$work/rbcheck.txt" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
errs = []
ids = [r.get("id") for r in d] if isinstance(d, list) else []
for want in ("rotate-password", "litellm", "laya", "ux-trace"):
    if want not in ids:
        errs.append("missing runbook " + want)
if not isinstance(d, list):
    errs.append("payload is not a list")
else:
    for r in d:
        for f in ("id", "title", "purpose", "where", "commands"):
            if not r.get(f):
                errs.append("runbook %s missing %s" % (r.get("id"), f))
        if r.get("where") not in ("host", "container"):
            errs.append("runbook %s bad where=%r" % (r.get("id"), r.get("where")))
print("count=%d" % len(d))
for e in errs:
    print("  - " + e)
sys.exit(1 if errs else 0)
PY
    local rb_rc=$?
    if [ "$rb_rc" -eq 0 ]; then
        ok 'runbooks payload valid'
    else
        bad 'runbooks payload valid'
        cat "$work/rbcheck.txt"
    fi

    # RULES #54: every ./scripts/... a runbook or tool tells you to run must be
    # git-TRACKED, not merely present — an untracked helper is absent on a fresh
    # clone, so the command fails where it matters (this is how rotate-password
    # once pointed at scripts/archive/one-shot/ while the canonical script was
    # only at scripts/). SKIP (no git) is reported, never silently a pass.
    if command -v git > /dev/null && git -C "$REPO" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
        python3 - "$REPO/scripts/runbooks.json" "$REPO/scripts/tools.json" > "$work/refpaths.txt" <<'PY'
import json, re, sys
# Match both './scripts/x.sh' and 'bash scripts/x.sh' forms (the latter was
# missed by an earlier './'-only pattern).
pat = re.compile(r'scripts/[A-Za-z0-9_./-]+\.(?:sh|py|mjs)')
seen = {}
for path in sys.argv[1:]:
    try:
        d = json.load(open(path))
    except Exception:
        continue
    items = d if isinstance(d, list) else d.get("runbooks", d.get("tools", []))
    for it in items:
        blobs = []
        for k in ("commands", "command", "cmd"):
            v = it.get(k)
            if isinstance(v, str):
                blobs.append(v)
            elif isinstance(v, list):
                blobs += [x for x in v if isinstance(x, str)]
        for b in blobs:
            for m in pat.findall(b):
                seen.setdefault(m, path.split("/")[-1])
for p in sorted(seen):
    print(p)
PY
        local ref_ok=1 refp=""
        while IFS= read -r refp; do
            [ -n "$refp" ] || continue
            if ! git -C "$REPO" ls-files --error-unmatch "${refp#./}" > /dev/null 2>&1; then
                printf '  - untracked target: %s\n' "$refp"
                ref_ok=0
            fi
        done < "$work/refpaths.txt"
        if [ "$ref_ok" -eq 1 ]; then
            ok 'runbook/tool script targets are git-tracked (RULES #54)'
        else
            bad 'runbook/tool script targets are git-tracked (RULES #54)'
        fi
    else
        printf 'ts=%s level=WARN status=SKIP runbook/tool target tracking (no git worktree)\n' "$(date -u +%H:%M:%S)"
    fi

    local rb_exp=""
    if [ -f "$REPO/scripts/runbooks.json" ]; then
        rb_exp=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$REPO/scripts/runbooks.json")
    fi
    if [ -n "$rb_exp" ]; then
        has "count=$rb_exp" "$work/rbcheck.txt" && ok "runbooks count=$rb_exp (matches runbooks.json)" || bad "runbooks count != $rb_exp (runbooks.json)"
    else
        bad 'runbooks count (scripts/runbooks.json missing)'
    fi

    if [ -x "$REPO/scripts/runbook.sh" ]; then
        "$REPO/scripts/runbook.sh" --list > "$work/rblist.txt"
        local rl_rc=$?
        if [ "$rl_rc" -eq 0 ]; then ok 'runbook.sh --list exits 0'; else bad 'runbook.sh --list exits 0'; fi
        has 'rotate-password|host' "$work/rblist.txt" && ok 'runbook.sh lists rotate-password' || bad 'runbook.sh lists rotate-password'
        has 'litellm|host' "$work/rblist.txt" && ok 'runbook.sh lists litellm' || bad 'runbook.sh lists litellm'
        has 'laya|host' "$work/rblist.txt" && ok 'runbook.sh lists laya' || bad 'runbook.sh lists laya'
        has 'connect-vision|host' "$work/rblist.txt" && ok 'runbook.sh lists connect-vision' || bad 'runbook.sh lists connect-vision'
        has 'ocr-image|container' "$work/rblist.txt" && ok 'runbook.sh lists ocr-image' || bad 'runbook.sh lists ocr-image'
        has 'ux-trace|host' "$work/rblist.txt" && ok 'runbook.sh lists ux-trace' || bad 'runbook.sh lists ux-trace'
    else
        bad 'runbook.sh present and executable'
    fi

    has 'id="q"' "$work/home.html" && ok 'home search box' || bad 'home search box'
    has 'id="drill"' "$work/home.html" && ok 'home drill panel' || bad 'home drill panel'
    has 'min-height:24px' "$work/home.html" && ok 'touch targets: button min 24px (CSS)' || bad 'touch targets: button min 24px (CSS)'
    has '.ERR{' "$work/home.html" && ok 'live activity: error state styled (.ERR)' || bad 'live activity: error state styled (.ERR)'

    curl -s "http://$HOST:$PORT/api/sessions?limit=1" > "$work/s1.json"
    local sid
    sid=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d[0]["id"] if d else "")' "$work/s1.json")
    if [ -n "$sid" ]; then
        curl -s "http://$HOST:$PORT/api/session?id=$sid" > "$work/sd.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("session") and isinstance(d.get("parts"),list) else 1)' "$work/sd.json" && ok 'api/session detail' || bad 'api/session detail'
        curl -s "http://$HOST:$PORT/api/export/session?id=$sid&format=md" > "$work/exp.md"
        has '# ' "$work/exp.md" && ok 'api/export/session md' || bad 'api/export/session md'
        if grep -qE '(OPENCODE_SERVER_PASSWORD|API_KEY|PASSWORD|Bearer)[[:space:]:=]+[A-Za-z0-9_-]{16,}' "$work/exp.md"; then
            bad 'api/export/session redacts secrets'
        else
            ok 'api/export/session redacts secrets'
        fi
        curl -s "http://$HOST:$PORT/api/search?q=the&limit=3" > "$work/search.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("sessions"),list) and isinstance(d.get("hits"),list) else 1)' "$work/search.json" && ok 'api/search' || bad 'api/search'
        if [ -n "$fixdb" ]; then
            if node --no-warnings --experimental-sqlite --input-type=module -e '
const m = await import(process.argv[2]);
const db = process.argv[1];
const short = m.apiSearchFresh(db, "long-snippet-marker", 5, false).hits[0];
const full = m.apiSearchFresh(db, "long-snippet-marker", 5, true).hits[0];
if (!short || !full) { console.error("no search hit"); process.exit(1); }
if (short.snippet.length > 200 || full.snippet.length <= 200) {
  console.error("snippet lengths", short.snippet.length, full.snippet.length);
  process.exit(1);
}
' "$fixdb" "$REPO/scripts/query-lib.mjs" > "$work/search-full.txt" 2>&1; then
                ok 'api/search full=1 returns the whole part (Activity expand)'
            else
                bad 'api/search full=1 returns the whole part (Activity expand)'
                cat "$work/search-full.txt"
            fi
        fi
        curl -s "http://$HOST:$PORT/api/cost" > "$work/cost.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("totals"),dict) and isinstance(d.get("sessions"),list) and "active" in d else 1)' "$work/cost.json" && ok 'api/cost' || bad 'api/cost'
        curl -s "http://$HOST:$PORT/api/cost" > "$work/cost2.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("cached") is True and isinstance(d.get("age_ms"),int) else 1)' "$work/cost2.json" && ok 'api/cost served from cache' || bad 'api/cost served from cache'
        curl -s "http://$HOST:$PORT/api/activity" > "$work/act.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d,list) else 1)' "$work/act.json" && ok 'api/activity' || bad 'api/activity'
        # SSE snapshot must carry MATERIALIZED cost/activity. Returning the
        # promises put `{}` on the wire and froze Live activity/Todos at
        # "loading...". curl ends via --max-time after the snapshot arrives.
        curl -s --max-time 20 "http://$HOST:$PORT/api/stream" > "$work/sse.txt" || true
        python3 - "$work/sse.txt" <<'PY'
import json, sys
ev = None
try:
    fh = open(sys.argv[1], encoding="utf-8", errors="replace")
except OSError:
    raise SystemExit(1)
for line in fh:
    if line.startswith("event: "):
        ev = line[7:].strip()
    elif line.startswith("data: ") and ev == "snapshot":
        d = json.loads(line[6:])
        c, a = d.get("cost"), d.get("activity")
        ok = (isinstance(c, dict) and isinstance(c.get("totals"), dict)
              and isinstance(a, list) and isinstance(d.get("todos"), list))
        raise SystemExit(0 if ok else 1)
raise SystemExit(1)
PY
        if [ "$?" -eq 0 ]; then ok 'api/stream snapshot carries cost+activity (SSE)'; else bad 'api/stream snapshot carries cost+activity (SSE)'; fi
        curl -s "http://$HOST:$PORT/api/config" > "$work/conf.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("findings"),list) or "error" in d else 1)' "$work/conf.json" && ok 'api/config' || bad 'api/config'
        curl -s "http://$HOST:$PORT/api/semantic?q=the&limit=3" > "$work/sem.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("mode")=="fts" and isinstance(d.get("results"),list) else 1)' "$work/sem.json" && ok 'api/semantic (fts)' || bad 'api/semantic (fts)'
        curl -s "http://$HOST:$PORT/api/overview?limit=5" > "$work/ov.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("sessions"),list) and "budget" in d else 1)' "$work/ov.json" && ok 'api/overview' || bad 'api/overview'
        curl -s "http://$HOST:$PORT/api/overview?limit=5" > "$work/ov2.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("cached") is True and isinstance(d.get("age_ms"),int) else 1)' "$work/ov2.json" && ok 'api/overview served from cache' || bad 'api/overview served from cache'
        curl -s "http://$HOST:$PORT/api/overview?limit=200" > "$work/ov200.json"
        python3 - "$work/ov.json" "$work/ov200.json" <<'PY'
import json, sys
a = json.load(open(sys.argv[1])); b = json.load(open(sys.argv[2]))
# param-aware key: limit=5 and limit=200 must not share an entry. Compare the
# echoed limit, not row counts: a small store returns the same rows for both
# limits, and a count-only check would false-fail on a fixture.
sys.exit(0 if a.get("limit") == 5 and b.get("limit") == 200 else 1)
PY
        if [ "$?" -eq 0 ]; then ok 'api/overview cache keyed by limit (5 != 200)'; else bad 'api/overview cache keyed by limit (5 != 200)'; fi
        curl -s "http://$HOST:$PORT/api/schema" > "$work/schema.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("tables") and isinstance(d.get("edges"),list) else 1)' "$work/schema.json" && ok 'api/schema' || bad 'api/schema'
        curl -s "http://$HOST:$PORT/api/integrations" > "$work/integ.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if "jev" in d and "laya" in d else 1)' "$work/integ.json" && ok 'api/integrations' || bad 'api/integrations'
        curl -s "http://$HOST:$PORT/api/ab" > "$work/ab.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("runs"),list) and isinstance(d.get("summary"),dict) else 1)' "$work/ab.json" && ok 'api/ab' || bad 'api/ab'
        curl -s "http://$HOST:$PORT/api/signals" > "$work/sig.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if "signatures" in d else 1)' "$work/sig.json" && ok 'api/signals' || bad 'api/signals'
        curl -s "http://$HOST:$PORT/api/signals" > "$work/sig2.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("cached") is True and isinstance(d.get("age_ms"),int) else 1)' "$work/sig2.json" && ok 'api/signals served from cache' || bad 'api/signals served from cache'
        curl -s "http://$HOST:$PORT/api/ops" > "$work/ops.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); e=d.get("errors_by_tool") or []; g=d.get("gate_runs") or []; s=d.get("slow_endpoints") or []; gb=(d.get("guard_blocks") or {}); pm=d.get("per_model_errors") or []; sys.exit(0 if isinstance(e,list) and (not e or ("tool" in e[0] and "n" in e[0])) and isinstance(g,list) and (not g or ("verdict" in g[0] and "ts" in g[0])) and isinstance(s,list) and (not s or ("path" in s[0] and isinstance(s[0].get("ms"),int))) and isinstance(gb.get("n"),int) and isinstance(d.get("ledger_summary"),dict) and isinstance(pm,list) and (not pm or ("model" in pm[0] and "errors" in pm[0])) else 1)' "$work/ops.json" && ok 'api/ops (failures, gates, bottlenecks)' || bad 'api/ops (failures, gates, bottlenecks)'
        curl -s "http://$HOST:$PORT/api/guard" > "$work/guard.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if "count" in d and isinstance(d.get("actions"),list) else 1)' "$work/guard.json" && ok 'api/guard' || bad 'api/guard'
        curl -s "http://$HOST:$PORT/api/health" > "$work/health.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); c=d.get("counts") or {}; h=d.get("handoff") or {}; r=d.get("risks") or {}; sys.exit(0 if isinstance(d.get("findings"),list) and "running_tools" in c and "blank_tails" in c and isinstance(d.get("known_issues"),list) and isinstance(d.get("by_model"),dict) and isinstance(d.get("per_model"),list) and isinstance(d.get("live"),dict) and h.get("level") in ("ok","warn","over") and isinstance(r.get("over"),list) and isinstance(r.get("denied"),list) else 1)' "$work/health.json" && ok 'api/health' || bad 'api/health'
        curl -s "http://$HOST:$PORT/api/health" > "$work/health2.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("cached") is True and isinstance(d.get("age_ms"),int) else 1)' "$work/health2.json" && ok 'api/health served from cache (does not block the event loop)' || bad 'api/health served from cache (does not block the event loop)'
        curl -s "http://$HOST:$PORT/api/patterns" > "$work/pat.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); g=d.get("ngrams") or []; sys.exit(0 if isinstance(d.get("ngrams"),list) and "distinct" in d and (not g or ("from" in g[0] and "to" in g[0] and "example_sid" in g[0])) else 1)' "$work/pat.json" && ok 'api/patterns (drillable example_sid)' || bad 'api/patterns (drillable example_sid)'
        curl -s "http://$HOST:$PORT/api/solutions" > "$work/sol.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("issues"),list) or d.get("available") is False else 1)' "$work/sol.json" && ok 'api/solutions' || bad 'api/solutions'
        curl -s "http://$HOST:$PORT/api/code" > "$work/code.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("files"),list) and ("flags" in d) else 1)' "$work/code.json" && ok 'api/code' || bad 'api/code'
        curl -s "http://$HOST:$PORT/api/ocr" > "$work/ocr.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("runs"),list) and "count" in d else 1)' "$work/ocr.json" && ok 'api/ocr' || bad 'api/ocr'
        curl -s "http://$HOST:$PORT/api/duplicates" > "$work/dupes.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d,list) else 1)' "$work/dupes.json" && ok 'api/duplicates' || bad 'api/duplicates'
        curl -s "http://$HOST:$PORT/api/board" > "$work/board.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("cards"),list) and isinstance(d.get("sessions"),list) and isinstance(d.get("milestones"),list) and isinstance(d.get("estimates"),dict) else 1)' "$work/board.json" && ok 'api/board (kanban+gantt payload)' || bad 'api/board (kanban+gantt payload)'
        curl -s "http://$HOST:$PORT/api/board" > "$work/board2.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("cached") is True and isinstance(d.get("age_ms"),int) else 1)' "$work/board2.json" && ok 'api/board served from cache' || bad 'api/board served from cache'
        curl -s "http://$HOST:$PORT/api/graph" > "$work/graph.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); n=d.get("nodes") or []; l=d.get("links") or []; sys.exit(0 if isinstance(n,list) and isinstance(l,list) and n and "editable" in d else 1)' "$work/graph.json" && ok 'api/graph shape (real nodes+links)' || bad 'api/graph shape'
        curl -s "http://$HOST:$PORT/api/pulse" > "$work/pulse.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("available") is False or ("headline" in d and isinstance(d.get("metrics"),list)) else 1)' "$work/pulse.json" && ok 'api/pulse' || bad 'api/pulse'
        curl -s "http://$HOST:$PORT/api/benchmark" > "$work/bench.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("available") is False or isinstance(d.get("metrics"),list) else 1)' "$work/bench.json" && ok 'api/benchmark' || bad 'api/benchmark'
        curl -s "http://$HOST:$PORT/api/choices" > "$work/choices.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); c=d.get("choices") or []; sys.exit(0 if isinstance(c,list) and c and "recommended" in c[0] else 1)' "$work/choices.json" && ok 'api/choices' || bad 'api/choices'
        curl -s "http://$HOST:$PORT/api/usability" > "$work/usability.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("available") is False or (d.get("verdict") in ("PASS","FAIL") and isinstance(d.get("axes"),dict)) else 1)' "$work/usability.json" && ok 'api/usability' || bad 'api/usability'
        curl -s "http://$HOST:$PORT/api/usability/tasks" > "$work/utasks.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); t=d.get("tasks") or []; sys.exit(0 if isinstance(t,list) and len(t)>=5 and all("id" in x and "instruction" in x for x in t) else 1)' "$work/utasks.json" && ok 'api/usability/tasks' || bad 'api/usability/tasks'
        curl -s "http://$HOST:$PORT/api/usability/guided" > "$work/uguided.json"
        python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d.get("sessions"),list) else 1)' "$work/uguided.json" && ok 'api/usability/guided' || bad 'api/usability/guided'
        code=$(curl -s -o "$work/ubad.json" -w '%{http_code}' -X POST "http://$HOST:$PORT/api/usability/guided" -H 'content-type: application/json' -d '{"tasks":[{"id":"not-a-task","success":true}]}')
        if [ "$code" = "400" ] && grep -q '"ok":false' "$work/ubad.json"; then ok 'api/usability/guided rejects unknown task (400)'; else bad 'api/usability/guided validation'; fi
        curl -s "http://$HOST:$PORT/api/export/ocr" > "$work/ocr.csv"
        has 'id,ts,image' "$work/ocr.csv" && ok 'api/export/ocr csv' || bad 'api/export/ocr csv'
        curl -s "http://$HOST:$PORT/api/export/patterns" > "$work/pat.csv"
        has 'kind,key,n' "$work/pat.csv" && ok 'api/export/patterns csv' || bad 'api/export/patterns csv'
        curl -s "http://$HOST:$PORT/api/export/guard" > "$work/guard.csv"
        has 'ts,verdict' "$work/guard.csv" && ok 'api/export/guard csv' || bad 'api/export/guard csv'
    else
        bad 'found a session id for endpoint tests'
    fi

    if [ -f "$REPO/scripts/test-dashboard-ui.mjs" ]; then
        if node "$REPO/scripts/test-dashboard-ui.mjs" "http://$HOST:$PORT" > "$work/ui.txt" 2>&1; then
            ok 'headless UI: dashboard panes populate'
        else
            bad 'headless UI: dashboard panes populate'
            cat "$work/ui.txt"
        fi
        if node "$REPO/scripts/test-dashboard-ui.mjs" "http://$HOST:$PORT" explore > "$work/ui-x.txt" 2>&1; then
            ok 'headless UI: explore script executes'
        else
            bad 'headless UI: explore script executes'
            cat "$work/ui-x.txt"
        fi
        if node "$REPO/scripts/test-dashboard-ui.mjs" "http://$HOST:$PORT" graph > "$work/ui-g.txt" 2>&1; then
            ok 'headless UI: graph script executes'
        else
            bad 'headless UI: graph script executes'
            cat "$work/ui-g.txt"
        fi
        if node "$REPO/scripts/test-dashboard-ui.mjs" "http://$HOST:$PORT" usability > "$work/ui-u.txt" 2>&1; then
            ok 'headless UI: usability script executes'
        else
            bad 'headless UI: usability script executes'
            cat "$work/ui-u.txt"
        fi
        if node "$REPO/scripts/test-dashboard-ui.mjs" "http://$HOST:$PORT" settings > "$work/ui-s.txt" 2>&1; then
            ok 'headless UI: settings script executes'
        else
            bad 'headless UI: settings script executes'
            cat "$work/ui-s.txt"
        fi
    else
        bad 'test-dashboard-ui.mjs present'
    fi

    if [ -x "$REPO/scripts/cost-bottlenecks.sh" ]; then
        "$REPO/scripts/cost-bottlenecks.sh" --top 3 --db "${fixdb:-$db}" > "$work/cb.txt" 2>&1
        local cb_rc=$?
        if [ "$cb_rc" -eq 0 ] && has 'per_1k_in' "$work/cb.txt"; then ok 'cost-bottlenecks.sh runs'; else bad 'cost-bottlenecks.sh runs'; fi
    else
        bad 'cost-bottlenecks.sh present'
    fi

    if [ -x "$REPO/scripts/semantic-search.sh" ]; then
        "$REPO/scripts/semantic-search.sh" --rebuild --db "${fixdb:-$db}" --idx "$work/idx.db" > "$work/idx.txt" 2>&1
        local si_rc=$?
        if [ "$si_rc" -eq 0 ] && has 'indexed' "$work/idx.txt"; then ok 'semantic-search.sh builds index'; else bad 'semantic-search.sh builds index'; fi
    else
        bad 'semantic-search.sh present'
    fi

    if [ "${GATES_RUN_BY_PARENT:-0}" = "1" ]; then
        # The parent harness already ran lint + test-hygiene; running them again
        # here nearly DOUBLED the whole gate (~4.6 min of the ~9). Standalone runs
        # still run them.
        ok 'lint.sh + test-hygiene.sh (run by parent harness)'
    else
        if [ -x "$REPO/scripts/lint.sh" ]; then
            "$REPO/scripts/lint.sh" > "$work/lint.txt" 2>&1
            local lint_rc=$?
            if [ "$lint_rc" -eq 0 ]; then ok 'lint.sh passes'; else bad 'lint.sh passes'; tail -6 "$work/lint.txt"; fi
        else
            bad 'lint.sh present'
        fi

        if [ -x "$REPO/scripts/test-hygiene.sh" ]; then
            "$REPO/scripts/test-hygiene.sh" > "$work/hygiene.txt" 2>&1
            local hyg_rc=$?
            if [ "$hyg_rc" -eq 0 ]; then ok 'test-hygiene.sh passes'; else bad 'test-hygiene.sh passes'; tail -6 "$work/hygiene.txt"; fi
        else
            bad 'test-hygiene.sh present'
        fi
    fi

    if [ -f "$REPO/scripts/ocr-tesseractjs.mjs" ]; then
        node "$REPO/scripts/ocr-tesseractjs.mjs" --self-test > "$work/downscale.txt" 2>&1
        local ds_rc=$?
        if [ "$ds_rc" -eq 0 ] && has 'downscale' "$work/downscale.txt"; then ok 'ocr downscale self-test'; else bad 'ocr downscale self-test'; cat "$work/downscale.txt"; fi
    else
        bad 'ocr-tesseractjs.mjs present'
    fi

    if [ -f "$REPO/scripts/ux-audit.py" ]; then
        if python3 -m py_compile "$REPO/scripts/ux-audit.py"; then ok 'ux-audit.py compiles'; else bad 'ux-audit.py compiles'; fi
    else
        bad 'ux-audit.py present'
    fi

    local r404="" rcode route
    for route in / /explore /graph /usability /runbooks /manage /docs /models /api/rev /api/tools /api/graph /api/pulse /api/benchmark /api/choices /api/usability /api/usability/tasks /api/usability/guided \
        /api/providers /api/code /api/cost /api/balance /api/schema /api/integrations \
        /api/ab /api/ocr /api/duplicates /api/signals /api/guard /api/health /api/patterns \
        /api/solutions /api/runbooks /api/export /api/export/ocr /api/export/patterns \
        /api/export/guard /vendor/d3.min.js /vendor/d3-sankey.min.js /vendor/plot.umd.min.js; do
        rcode=$(curl -s -o /dev/null -w '%{http_code}' "http://$HOST:$PORT$route" 2>&1)
        if [ "$rcode" = "404" ]; then r404="$r404 $route"; fi
    done
    if [ -z "$r404" ]; then ok 'route sweep: every page + api non-404'; else bad "route sweep 404:$r404"; fi

    kill -TERM "$srv" || true
    wait "$srv" || true
    SERVER_PID=""

    # Failure-only forensics: a red gate must be learnable. Preserve the
    # whole work dir (server log + every fetched artifact) under logs/
    # (gitignored) so the next flake keeps its evidence instead of
    # vanishing into /tmp. Passes need no forensics (last-gate.json).
    if [ "$FAIL" -gt 0 ]; then
        local faildir="$REPO/logs/test-dashboard-fail-$(date -u +%Y%m%dT%H%M%SZ)-$$"
        if mkdir -p "$faildir" && cp -r "$work/." "$faildir/" 2>"$faildir/cp-stderr.log"; then
            printf 'forensics preserved: %s\n' "$faildir"
        else
            printf 'forensics FAILED to preserve (work kept at %s)\n' "$work"
        fi
    fi

    if [ -n "$SLOW_MSG" ]; then
        printf 'slowest: %s (%sms)\n' "$SLOW_MSG" "$SLOW_MS"
    fi
    printf '\n=== result: %d pass, %d fail ===\n' "$PASS" "$FAIL"
    [ "$FAIL" -eq 0 ] && return 0 || return 1
}

main "$@"
