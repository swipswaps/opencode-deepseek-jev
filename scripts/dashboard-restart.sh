#!/usr/bin/env bash
#
# dashboard-restart.sh — restart the :5099 dashboard with full segments.
#
# RUN ON THE HOST. The dashboard runs inside opencode-deepseek-web as a
# background node process. This finds it via /proc (not pgrep; the image lacks
# it), excludes itself, TERMs it, starts the new code with
# DASH_SEGMENTS=cost,activity,todos, and proves the first SSE snapshot carries
# activity and todos.
#
# Usage:
#   ./scripts/dashboard-restart.sh
#   ./scripts/dashboard-restart.sh --status
#   ./scripts/dashboard-restart.sh --dry-run
#   PORT=5099 ./scripts/dashboard-restart.sh
#
# Exit 0 verified, 1 failed, 2 usage/docker error.

SCRIPT_NAME="dashboard-restart.sh"
C="${C:-opencode-deepseek-web}"
PORT="${PORT:-5099}"
DB="/home/node/.local/share/opencode/opencode.db"
AUDIT="/workspace/scripts/audit-config.sh"
MJS="/workspace/scripts/dashboard.mjs"
LOG="${LOG:-/tmp/dashboard.log}"
MODE="apply"
PORT_BOUND="${PORT_BOUND:-15}"
START_BOUND="${START_BOUND:-30}"

log() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }
pass() { printf 'GATE PASS  %s\n' "$*"; }
fail() { printf 'GATE FAIL  %s\n' "$*" >&2; return 1; }
die() { err "$*"; exit 2; }

usage() {
  printf '%s\n' "Usage: $SCRIPT_NAME [--apply|--status|--dry-run]"
  printf '%s\n' ""
  printf '%s\n' "  --apply    restart the dashboard and verify the snapshot (default)"
  printf '%s\n' "  --status   read-only: process list + /api/resources + snapshot shape"
  printf '%s\n' "  --dry-run  print the plan"
  printf '%s\n' ""
  printf '%s\n' "  C=$C PORT=$PORT LOG=$LOG"
  printf '%s\n' "  PORT_BOUND=${PORT_BOUND}s START_BOUND=${START_BOUND}s (dashboard start measured ~18s)"
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --apply) MODE="apply" ;;
      --status) MODE="status" ;;
      --dry-run) MODE="dry-run" ;;
      --help|-h) usage; exit 0 ;;
      *) die "unknown option: $1 (try --help)" ;;
    esac
    shift
  done
}

have() { command -v "$1" >/dev/null 2>&1; }

# 2026-11-10: the dashboard now requires Basic auth whenever
# OPENCODE_SERVER_PASSWORD is set. Read it from the container env (never print
# it) so the restart gate can still assert /api/resources=200 and a live SSE
# snapshot.
DASH_PW=""
load_pw() {
  DASH_PW="$(docker exec "$C" sh -c 'printf %s "${OPENCODE_SERVER_PASSWORD:-}"' 2>&1)"
}

dashboard_pids() {
  docker exec -i "$C" sh -s <<'IN'
for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  c=$(tr '\000' ' ' < "$p/cmdline")
  case "$c" in *node*dashboard.mjs*) echo "$pid" ;; esac
done
IN
}

snapshot_check() {
  DASH_PW="$DASH_PW" python3 - "$PORT" <<'PY'
import base64, http.client, json, os, ssl, sys, time
port = int(sys.argv[1])
pw = os.environ.get("DASH_PW", "")
headers = {}
if pw:
    headers["Authorization"] = "Basic " + base64.b64encode(("opencode:" + pw).encode()).decode()
ctx = ssl._create_unverified_context()
for _ in range(20):
    try:
        c = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=ctx)
        c.request("GET", "/api/stream", headers=headers)
        r = c.getresponse()
        lines = []
        while True:
            line = r.readline()
            if not line:
                break
            lines.append(line)
            if line in (b"\n", b"\r\n") and lines:
                break
        for line in lines:
            if line.startswith(b"data: "):
                d = json.loads(line[6:])
                a, t = d.get("activity"), d.get("todos")
                if isinstance(a, list) and isinstance(t, list):
                    print("activity=%d todos=%d shed=%s" % (len(a), len(t), d.get("shed")))
                    sys.exit(0)
        time.sleep(1)
    except Exception:
        time.sleep(1)
print("dashboard snapshot missing activity/todos")
sys.exit(1)
PY
}

resources_check() {
  local auth=()
  [ -n "$DASH_PW" ] && auth=(-u "opencode:$DASH_PW")
  curl -sk -m 5 -o /dev/null -w '%{http_code}' "${auth[@]}" "https://127.0.0.1:$PORT/api/resources" 2>&1
}

container_resources() {
  docker exec "$C" sh -c "curl -s -m 3 -o /dev/null -w '%{http_code}' -u \"opencode:\$OPENCODE_SERVER_PASSWORD\" \"http://127.0.0.1:$PORT/api/resources\"" 2>&1
}

status() {
  log "=== dashboard status ==="
  load_pw
  docker top "$C" 2>&1 | grep 'dashboard.mjs' | head -3 || log "  no dashboard process"
  printf 'host resources (caddy): %s\n' "$(resources_check)"
  printf 'container resources: %s\n' "$(container_resources)"
  snapshot_check
}

apply() {
  have docker || die "docker missing (host-only)"
  load_pw
  local old_pids new_pids oldleft pid i=0 code=""
  old_pids=$(dashboard_pids)
  if [ -z "$old_pids" ]; then
    log "no running dashboard; starting a new one"
  else
    log "stopping dashboard pid(s): $(printf '%s ' $old_pids)"
    for pid in $old_pids; do docker exec "$C" sh -c "kill $pid" || fail "kill $pid"; done
    while [ "$i" -lt 10 ]; do
      new_pids=$(dashboard_pids)
      oldleft=""
      for pid in $old_pids; do
        case " $(printf '%s ' $new_pids) " in *" $pid "*) oldleft="$oldleft $pid" ;; esac
      done
      [ -z "$oldleft" ] && break
      i=$((i + 1)); sleep 1
    done
    [ -z "$oldleft" ] || { fail "dashboard pid(s) still alive:$oldleft"; return 1; }
    pass "dashboard stopped"
    # A container supervisor may relaunch the dashboard after a short sleep
    # with the new code already loaded. Wait for that relaunch before deciding
    # to start a detached copy; starting earlier causes a permanent
    # supervisor-vs-detached EADDRINUSE retry loop.
    new_pids=$(dashboard_pids)
    if [ -z "$new_pids" ]; then
      i=0
      while [ "$i" -lt 5 ]; do
        sleep 1
        new_pids=$(dashboard_pids)
        [ -n "$new_pids" ] && break
        i=$((i + 1))
      done
    fi
    if [ -n "$new_pids" ]; then
      pass "supervisor relaunched dashboard ($(printf '%s ' $new_pids)); new code loaded"
    fi
  fi
  if [ -z "$(dashboard_pids)" ]; then
    i=0
    while [ "$i" -lt "$PORT_BOUND" ]; do
      code=$(container_resources)
      printf '  port sample=%s elapsed=%ss container=%s bound=%ss\n' "$((i + 1))" "$i" "${code:-unknown}" "$PORT_BOUND"
      [ "$code" = "000" ] && break
      i=$((i + 1)); sleep 1
    done
    [ "$code" = "000" ] || { fail "container port $PORT still in use after ${PORT_BOUND}s (last=$code)"; return 1; }
    pass "container port $PORT free at ${i}s"
    docker exec -d "$C" sh -c "DASH_SEGMENTS=cost,activity,todos DASH_SSE_MS=30000 DASH_AUTO_SHED=1 exec node --no-warnings --experimental-sqlite $MJS $DB $PORT 0.0.0.0 $AUDIT >>$LOG 2>&1" \
      || die "could not start the dashboard"
  fi
  i=0
  while [ "$i" -lt "$START_BOUND" ]; do
    code=$(container_resources)
    printf '  start sample=%s elapsed=%ss container=%s bound=%ss\n' "$((i + 1))" "$i" "${code:-unknown}" "$START_BOUND"
    if [ "$code" = "200" ] && snapshot_check >/dev/null 2>&1; then
      snapshot_check
      pass "snapshot carries activity and todos at ${i}s"
      log "refresh the page; if CPU PSI > 30 the activity card says 'paused'"
      return 0
    fi
    i=$((i + 1)); sleep 1
  done
  fail "dashboard did not reach /api/resources=200 with activity/todos after ${START_BOUND}s; see $LOG"
  docker exec "$C" tail -20 "$LOG" 2>&1 || true
  return 1
}

main() {
  parse_args "$@"
  case "$MODE" in
    status) status; return $? ;;
    dry-run)
      printf '[dry-run] stop dashboard pids in %s, start %s with full segments on :%s, verify SSE\n' "$C" "$MJS" "$PORT"
      ;;
    apply) apply ;;
  esac
}

main "$@"
exit $?
