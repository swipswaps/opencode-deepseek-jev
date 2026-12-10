#!/usr/bin/env bash
# usability-browser.sh — one command to run the full browser usability layer.
#
# It fixes the failure mode seen on 2026-12-05: a blind `sleep 2` raced the
# dashboard, so eight HTTP checks returned "Connection refused" and the report
# was misleading. This wrapper:
#   1. picks a free port (never assumes 5099/5499),
#   2. builds a throwaway fixture DB (never touches data/opencode/opencode.db),
#   3. starts the dashboard with DASH_AUTH=off,
#   4. WAITS for HTTP 200 before starting the suite,
#   5. writes the JSON report into the repo and prints the failures,
#   6. treats missing Playwright as a config error (exit 2), because SKIP is
#      not PASS (RULES #37).
#
# Usage:
#   bash scripts/usability-browser.sh
#   bash scripts/usability-browser.sh --static
#   bash scripts/usability-browser.sh --headed
#   USABILITY_PORT=5300 USABILITY_REPORT=/tmp/u.json bash scripts/usability-browser.sh
#
# Exit: 0 PASS, 1 FAIL, 2 setup/config (dependency or dashboard).
set -o pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${USABILITY_PORT:-}"
REPORT="${USABILITY_REPORT:-$REPO_ROOT/data/observability/usability-browser.json}"
MODE="--browser"
HEADED=0
TMP_DIR=""
DASH_PID=""

log() {
    printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

cleanup() {
    if [ -n "$DASH_PID" ]; then
        kill -TERM "$DASH_PID" 2>&1 || true
        wait "$DASH_PID" 2>&1 || true
    fi
    if [ -n "$TMP_DIR" ]; then
        rm -f "$TMP_DIR/dashboard.log" "$TMP_DIR/fixture.log" "$TMP_DIR/curl.log" \
            "$TMP_DIR/opencode.db" "$TMP_DIR/opencode.db-wal" "$TMP_DIR/opencode.db-shm"
        rmdir "$TMP_DIR"
    fi
}

need() {
    if ! command -v "$1" >/dev/null; then
        log "FAIL: required binary '$1' is missing"
        return 1
    fi
    return 0
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --static) MODE="--static-only"; shift ;;
            --headed) HEADED=1; shift ;;
            -h|--help) printf '%s\n' "usage: bash scripts/usability-browser.sh [--static|--headed]"; return 0 ;;
            *) log "FAIL: unknown argument '$1'"; return 2 ;;
        esac
    done

    need node || return 2
    need python3 || return 2
    need curl || return 2

    if [ -z "$PORT" ]; then
        PORT="$(bash "$REPO_ROOT/scripts/free-port.sh" 5199 100)"
    fi
    if [ -z "$PORT" ]; then
        log "FAIL: no free port in 5199..5298"
        return 2
    fi

    if [ "$HEADED" -eq 1 ]; then
        if [ "$MODE" = "--static-only" ]; then
            log "FAIL: --headed is for the browser layer, not --static"
            return 2
        fi
        if [ -z "$DISPLAY" ] && [ -z "$WAYLAND_DISPLAY" ]; then
            log "FAIL: --headed needs DISPLAY or WAYLAND_DISPLAY (run on the host desktop or under xvfb-run)"
            return 2
        fi
    fi

    if [ "$MODE" = "--browser" ] && ! python3 -c 'import playwright' >/dev/null; then
        log "FAIL: python playwright is missing"
        log "      install: python3 -m pip install playwright && python3 -m playwright install chromium"
        return 2
    fi

    TMP_DIR="$(mktemp -d)"
    trap cleanup EXIT INT TERM
    if ! bash "$REPO_ROOT/scripts/test-fixture-db.sh" --out "$TMP_DIR/opencode.db" >"$TMP_DIR/fixture.log"; then
        log "FAIL: fixture DB build failed"
        cat "$TMP_DIR/fixture.log"
        return 2
    fi

    log "starting dashboard: port=$PORT db=$TMP_DIR/opencode.db"
    DASH_AUTH=off node --experimental-sqlite "$REPO_ROOT/scripts/dashboard.mjs" \
        "$TMP_DIR/opencode.db" "$PORT" 127.0.0.1 >"$TMP_DIR/dashboard.log" 2>&1 &
    DASH_PID=$!

    local ready=0
    local i=0
    while [ "$i" -lt 60 ]; do
        if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/" 2>>"$TMP_DIR/curl.log"; then
            ready=1
            break
        fi
        i=$((i + 1))
        sleep 0.5
    done
    if [ "$ready" -ne 1 ]; then
        log "FAIL: dashboard did not answer on 127.0.0.1:$PORT within 30s"
        tail -20 "$TMP_DIR/dashboard.log"
        return 2
    fi
    log "dashboard ready after $((i / 2))s; running $MODE"

    mkdir -p "$(dirname "$REPORT")"
    local suite_args=("$MODE" --axe)
    if [ "$HEADED" -eq 1 ]; then
        suite_args+=(--headed)
    fi
    python3 "$REPO_ROOT/scripts/usability-suite.py" "${suite_args[@]}" \
        --base "http://127.0.0.1:$PORT" --json >"$REPORT"
    local rc=$?

    python3 - "$REPORT" <<'PY'
import json
import sys

path = sys.argv[1]
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    print(f"FAIL: could not read report {path}: {exc}")
    raise SystemExit(2)
print(f"verdict={data.get('verdict')} fails={data.get('fail_count')} skips={data.get('skip_count')}")
for failure in data.get("failures", []):
    print(f"FAIL {failure.get('axis')} {failure.get('metric')} :: {failure.get('detail')}")
PY
    log "report=$REPORT rc=$rc"
    return "$rc"
}

main "$@"
