#!/usr/bin/env bash
# lifecycle-watch.sh — record start/stop/restart timings for units, containers
# and timers into SQLite, and flag delays. Read-only w.r.t. the system; it only
# writes its own DB (data/observability/lifecycle.db).
#
#   lifecycle-watch --run      # sample + record + flag (timer)
#   lifecycle-watch --dry-run  # print what would be recorded/flags, no writes
#   lifecycle-watch --report   # recent flags, slowest starts, container restarts
set -u

SELF_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DB="${LIFECYCLE_DB:-$SELF_DIR/../data/observability/lifecycle.db}"
START_MS_THRESHOLD=${START_MS_THRESHOLD:-15000}
ACTIVATING_MS_THRESHOLD=${ACTIVATING_MS_THRESHOLD:-30000}
BASELINE_FACTOR=${BASELINE_FACTOR:-3}
CORE_UNITS="docker.service containerd.service postgresql.service NetworkManager.service wpa_supplicant.service nebula.service tailscaled.service yggdrasil.service firewalld.service websocket-broker.service journal-ingester.service opencode-web.service decision-router.service laya-serve.service deepseek-harness.service syswatch.service mesh-recover.service mesh-heal.service glances.service kde-memory-manager.service"

MODE=run
case "${1:-}" in
    ""|--run) MODE=run ;;
    --dry-run) MODE=dry ;;
    --report) MODE=report ;;
    -h|--help) printf 'usage: %s [--run|--dry-run|--report]\n' "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac

sq() { local v="${1//\'/\'\'}"; printf '%s' "$v"; }
now() { date -Iseconds; }
dbq() { sqlite3 -cmd ".timeout 5000" -cmd "PRAGMA synchronous=NORMAL;" "$DB" "$@"; }

init_db() {
    mkdir -p "$(dirname "$DB")" || return 1
    dbq "PRAGMA journal_mode=WAL;" || true
    dbq "CREATE TABLE IF NOT EXISTS units(ts TEXT,scope TEXT,unit TEXT,active TEXT,sub TEXT,result TEXT,nrestarts INTEGER,exec_start TEXT,active_enter TEXT,inactive_enter TEXT,start_ms INTEGER,activating_ms INTEGER);"
    dbq "CREATE TABLE IF NOT EXISTS containers(ts TEXT,name TEXT,state TEXT,restarts INTEGER,started TEXT,finished TEXT,health TEXT);"
    dbq "CREATE TABLE IF NOT EXISTS timers(ts TEXT,scope TEXT,unit TEXT,last_us INTEGER,next_us INTEGER);"
    dbq "CREATE TABLE IF NOT EXISTS flags(ts TEXT,kind TEXT,resource TEXT,observed INTEGER,threshold INTEGER,severity TEXT,detail TEXT);"
    dbq "CREATE INDEX IF NOT EXISTS idx_units_unit_ts ON units(unit, ts DESC);"
    dbq "CREATE INDEX IF NOT EXISTS idx_units_ts ON units(ts);"
    dbq "CREATE INDEX IF NOT EXISTS idx_containers_name_ts ON containers(name, ts DESC);"
    dbq "CREATE INDEX IF NOT EXISTS idx_timers_unit_ts ON timers(unit, ts DESC);"
    dbq "CREATE INDEX IF NOT EXISTS idx_flags_kind_resource_ts ON flags(kind, resource, ts DESC);"
    dbq "PRAGMA optimize;" || true
}

to_epoch() {
    case "$1" in ''|n/a) return 0 ;; esac
    date -d "$1" +%s
}

flag() {
    if [ "$MODE" != dry ]; then
        local recent
        recent="$(dbq "SELECT COUNT(*) FROM flags WHERE kind='$(sq "$1")' AND resource='$(sq "$2")' AND datetime(ts) > datetime('now','-30 minutes');")"
        case "$recent" in ''|*[!0-9]*) recent=0 ;; esac
        if [ "$recent" -gt 0 ]; then return 0; fi
    fi
    if [ "$MODE" = dry ]; then
        printf 'FLAG  %-16s %-32s observed=%s threshold=%s [%s] %s\n' "$1" "$2" "$3" "$4" "$5" "$6"
    else
        dbq "INSERT INTO flags VALUES('$(now)','$(sq "$1")','$(sq "$2")',$3,$4,'$(sq "$5")','$(sq "$6")');"
        printf 'FLAG  %-16s %-32s observed=%s threshold=%s [%s] %s\n' "$1" "$2" "$3" "$4" "$5" "$6"
    fi
}

median_start_ms() {
    local u="$1" vals n
    vals="$(dbq "SELECT start_ms FROM units WHERE unit='$(sq "$u")' AND start_ms>0 ORDER BY ts DESC LIMIT 20;")"
    n="$(printf '%s\n' "$vals" | awk 'NF{n++} END{print n+0}')"
    [ "$n" -gt 0 ] || { printf '0'; return 0; }
    printf '%s\n' "$vals" | sort -n | awk '{a[NR]=$1} END{m=a[1]; if (NR%2==0) m=(a[NR/2]+a[NR/2+1])/2; else m=a[(NR+1)/2]; print int(m)}'
}

sample_unit() {
    local u="$1" out active="" sub="" result="" nrestarts=0 es="" ae="" ie="" scope=system
    local s a start_ms=0 act_ms=0 base=0 thresh
    out="$(systemctl show "$u" -p ActiveState -p SubState -p Result -p NRestarts \
        -p ExecMainStartTimestamp -p ActiveEnterTimestamp -p InactiveEnterTimestamp)"
    case "$out" in
        *ActiveState=*) ;;
        *) scope=user; out="$(systemctl --user show "$u" -p ActiveState -p SubState -p Result -p NRestarts -p ExecMainStartTimestamp -p ActiveEnterTimestamp -p InactiveEnterTimestamp)" ;;
    esac
    while IFS='=' read -r k v; do
        case "$k" in
            ActiveState) active="$v" ;;
            SubState) sub="$v" ;;
            Result) result="$v" ;;
            NRestarts) nrestarts="$v" ;;
            ExecMainStartTimestamp) es="$v" ;;
            ActiveEnterTimestamp) ae="$v" ;;
            InactiveEnterTimestamp) ie="$v" ;;
        esac
    done <<< "$out"

    if [ -n "$es" ] && [ -n "$ae" ]; then
        s="$(to_epoch "$es")"; a="$(to_epoch "$ae")"
        if [ -n "$s" ] && [ -n "$a" ]; then start_ms=$(( (a - s) * 1000 )); fi
    fi
    if [ "$active" = "activating" ] && [ -n "$es" ]; then
        s="$(to_epoch "$es")"
        if [ -n "$s" ]; then act_ms=$(( ($(date +%s) - s) * 1000 )); fi
    fi

    base="$(median_start_ms "$u")"
    local prev_es="" new_start=1
    if [ "$MODE" != dry ]; then
        prev_es="$(dbq "SELECT exec_start FROM units WHERE unit='$(sq "$u")' ORDER BY ts DESC LIMIT 1;")"
        dbq "INSERT INTO units VALUES('$(now)','$(sq "$scope")','$(sq "$u")','$(sq "$active")','$(sq "$sub")','$(sq "$result")',${nrestarts:-0},'$(sq "$es")','$(sq "$ae")','$(sq "$ie")',$start_ms,$act_ms);"
    fi
    if [ -n "$prev_es" ] && [ "$es" = "$prev_es" ]; then
        new_start=0
    fi

    [ "$result" = "failed" ] && flag unit-failed "$u" 1 1 error "ActiveState=$active SubState=$sub"
    if [ "$act_ms" -gt "$ACTIVATING_MS_THRESHOLD" ]; then
        flag unit-activating "$u" "$act_ms" "$ACTIVATING_MS_THRESHOLD" error "stuck activating"
    fi
    if [ "$new_start" -eq 1 ] && [ "$start_ms" -gt "$START_MS_THRESHOLD" ]; then
        flag unit-slow-start "$u" "$start_ms" "$START_MS_THRESHOLD" warn "exec->active ${start_ms}ms (threshold ${START_MS_THRESHOLD}ms, baseline ${base}ms)"
    fi
    if [ "$new_start" -eq 1 ] && [ "${base:-0}" -gt 0 ] && [ "$start_ms" -gt $(( base * BASELINE_FACTOR )) ]; then
        flag unit-start-regression "$u" "$start_ms" $(( base * BASELINE_FACTOR )) warn "exec->active ${start_ms}ms vs baseline ${base}ms"
    fi
    if [ "$new_start" -eq 1 ] && [ "$start_ms" -gt 60000 ]; then
        flag unit-very-slow "$u" "$start_ms" 60000 warn "exec->active ${start_ms}ms (>60s)"
    fi
}

sample_container() {
    local n line state restarts started finished health prev=0
    n="$1"
    line="$(docker inspect -f '{{.State.Status}}|{{.RestartCount}}|{{.State.StartedAt}}|{{.State.FinishedAt}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$n")" || return 0
    state="$(printf '%s' "$line" | cut -d'|' -f1)"
    restarts="$(printf '%s' "$line" | cut -d'|' -f2)"
    started="$(printf '%s' "$line" | cut -d'|' -f3)"
    finished="$(printf '%s' "$line" | cut -d'|' -f4)"
    health="$(printf '%s' "$line" | cut -d'|' -f5)"
    prev="$(dbq "SELECT MAX(restarts) FROM containers WHERE name='$(sq "$n")';")"
    case "$prev" in ''|*[!0-9]*) prev=0 ;; esac
    if [ "$MODE" != dry ]; then
        dbq "INSERT INTO containers VALUES('$(now)','$(sq "$n")','$(sq "$state")',${restarts:-0},'$(sq "$started")','$(sq "$finished")','$(sq "$health")');"
    fi
    if [ "${restarts:-0}" -gt "$prev" ]; then
        flag container-restart "$n" "${restarts:-0}" "$prev" warn "RestartCount increased"
    fi
    case "$state" in restarting|dead) flag "container-$state" "$n" 1 1 error "state=$state" ;; esac
    [ "$health" = "unhealthy" ] && flag container-unhealthy "$n" 1 1 error "health=unhealthy"
}

sample_timers_for() {
    local scope="$1"; shift
    "$@" list-timers --all --output=json | python3 -c '
import sys, json
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for t in data:
    print(t.get("unit",""), int(t.get("last") or 0), int(t.get("next") or 0))
' | while read -r unit last_us next_us; do
        [ -n "$unit" ] || continue
        if [ "$MODE" != dry ]; then
            dbq "INSERT INTO timers VALUES('$(now)','$(sq "$scope")','$(sq "$unit")',${last_us:-0},${next_us:-0});"
        fi
        nxt_s=$(( ${next_us:-0} / 1000000 ))
        now_s=$(date +%s)
        if [ "$nxt_s" -gt 0 ] && [ "$nxt_s" -lt 100000000000 ] && [ "$nxt_s" -lt $((now_s - 60)) ]; then
            flag timer-overdue "$unit" $((now_s - nxt_s)) 60 warn "next was $(( now_s - nxt_s ))s ago"
        fi
    done
}
sample_timers() { sample_timers_for system systemctl; sample_timers_for user systemctl --user; }

report() {
    printf 'DB=%s\n--- recent flags ---\n' "$DB"
    sqlite3 -header -column "$DB" "SELECT ts,kind,resource,observed,threshold,severity FROM flags ORDER BY ts DESC LIMIT 20;"
    printf -- '--- slowest unit starts (recorded) ---\n'
    sqlite3 -header -column "$DB" "SELECT unit,MAX(start_ms) AS max_start_ms FROM units WHERE start_ms>0 GROUP BY unit ORDER BY max_start_ms DESC LIMIT 12;"
    printf -- '--- container restart counts ---\n'
    sqlite3 -header -column "$DB" "SELECT name,MAX(restarts) AS restarts,MAX(state) AS state FROM containers GROUP BY name ORDER BY restarts DESC LIMIT 12;"
}

init_db || { printf 'FATAL: cannot init %s\n' "$DB" >&2; exit 1; }
[ "$MODE" = report ] && { report; exit 0; }

printf 'lifecycle-watch %s (db=%s)\n' "$MODE" "$DB"

units="$CORE_UNITS"
extra="$(systemctl list-units --type=service --state=activating,failed --output=json | python3 -c '
import sys,json
try:
    for x in json.load(sys.stdin):
        print(x.get("unit",""))
except Exception:
    pass
')"
for u in $extra; do
    case " $units " in *" $u "*) ;; *) units="$units $u" ;; esac
done

for u in $units; do sample_unit "$u"; done
for n in $(docker ps -a --format '{{.Names}}'); do sample_container "$n"; done
sample_timers

printf 'done. report: %s --report\n' "$SELF_DIR/lifecycle-watch.sh"
