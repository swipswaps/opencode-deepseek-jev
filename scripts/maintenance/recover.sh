#!/usr/bin/env bash
# recover.sh — recover the opencode stack after a late/flaky /mnt/nvme mount.
# Emits timestamped telemetry every 5 s and verbatim unit/journal messages on
# failure (no silent waits). Gates on a VERIFIED mount (never mkdir a dangling
# target; OpenCode PR #58227). Resets the docker start-limit, starts Docker,
# then the user web unit, and waits for the container.
#
#   sudo maint recover            # recover now
#   sudo maint recover --boot     # same, for the boot guard (non-interactive)
set -u
M=/mnt/nvme
OWNER=owner
UID_O=$(id -u "$OWNER")
TS=$(date +%Y%m%d-%H%M%S)
LOG="/var/log/maint-recover-$TS.log"

log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"; }
run_verbatim() {
    local out rc
    printf '[%s] $ %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"
    out=$("$@" 2>&1); rc=$?
    printf '%s\n' "$out" | tee -a "$LOG"
    printf '[%s] exit=%s\n' "$(date +%H:%M:%S)" "$rc" | tee -a "$LOG"
    return "$rc"
}
die() { log "FATAL: $*"; exit 1; }
usys() { runuser -u "$OWNER" -- env XDG_RUNTIME_DIR="/run/user/$UID_O" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_O/bus" systemctl --user "$@"; }
last_line() { journalctl -u "$1" -n 1 --no-pager -o cat 2>&1 | tail -1; }
last_user_line() { journalctl --user-unit "$1" -n 1 --no-pager -o cat 2>&1 | tail -1; }

wait_unit() {  # unit seconds
    local u="$1" limit="$2" i=0 st res nr last
    while [ "$i" -lt "$limit" ]; do
        st=$(systemctl show "$u" -p ActiveState --value 2>&1)
        res=$(systemctl show "$u" -p Result --value 2>&1)
        nr=$(systemctl show "$u" -p NRestarts --value 2>&1)
        last=$(last_line "$u")
        log "wait $u ${i}s state=${st:-?} result=${res:-?} restarts=${nr:-?} last='${last:-<none>}'"
        case "$st" in active) return 0 ;; failed) break ;; esac
        sleep 5; i=$((i + 5))
    done
    log "== $u not active; verbatim =="
    systemctl status "$u" --no-pager -n 20 2>&1 | tee -a "$LOG"
    journalctl -u "$u" -n 50 --no-pager 2>&1 | tee -a "$LOG"
    return 1
}

wait_container() {  # seconds
    local limit="$1" i=0 s
    while [ "$i" -lt "$limit" ]; do
        s=$(docker ps --filter name=opencode-deepseek-web --format '{{.Status}}' 2>&1)
        log "wait container ${i}s status='${s:-<none>}'"
        case "$s" in *healthy*) return 0 ;; esac
        sleep 5; i=$((i + 5))
    done
    log "== container not healthy; verbatim =="
    docker ps -a --filter name=opencode-deepseek-web --format '{{.Names}} {{.Status}}' 2>&1 | tee -a "$LOG"
    docker logs --tail 40 opencode-deepseek-web 2>&1 | tee -a "$LOG"
    log "web unit: $(usys show opencode-web.service -p ActiveState -p Result -p NRestarts --value 2>&1 | tr '\n' ' ')"
    log "web journal: $(last_user_line opencode-web.service)"
    return 1
}

[ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "$@"
log "== pre-state =="
systemctl --failed --no-pager 2>&1 | tee -a "$LOG"
systemctl show docker docker.socket -p Id -p ActiveState -p Result -p NRestarts 2>&1 | tee -a "$LOG"
usys show opencode-web.service -p ActiveState -p SubState -p Result -p NRestarts 2>&1 | tee -a "$LOG"
log "failed-unit journal (verbatim): $(journalctl -u firewalld -n 2 --no-pager -o cat 2>&1 | tr '\n' ' ')"

log "== mount gate =="
if ! mountpoint -q "$M"; then
    log "$M not mounted; trying mount (retry 3)"
    for i in 1 2 3; do mount "$M" 2>&1 | tee -a "$LOG" && break; sleep 2; done
fi
mountpoint -q "$M" || die "not mounted. Check the USB cable/port (JMS583); do NOT mkdir the symlink target (PR #58227)."
SRC=$(findmnt -no SOURCE -T "$M")
UUID_NOW=$(blkid -s UUID -o value "$SRC" 2>&1)
UUID_FS=$(awk '$2=="/mnt/nvme" && $1 ~ /^UUID=/{sub("UUID=","",$1); print $1; exit}' /etc/fstab)
log "mount source=$SRC uuid=$UUID_NOW fstab=$UUID_FS"
[ "$UUID_NOW" = "$UUID_FS" ] || die "UUID mismatch (stale mount?); unmount and retry. Not creating target."
[ -d "$M/opencode-data" ] || die "target $M/opencode-data missing on a verified mount; not creating it (PR #58227)."

log "== pgdata bind + postgresql =="
if ! mountpoint -q /var/lib/pgsql/data; then mount /var/lib/pgsql/data 2>&1 | tee -a "$LOG" || log "warn: pgdata bind mount"; fi
systemctl reset-failed postgresql 2>&1 | tee -a "$LOG" || true
systemctl start --no-block postgresql 2>&1 | tee -a "$LOG" || true
wait_unit postgresql.service 120 || log "warn: postgresql not active (verbatim above)"
run_verbatim systemctl show postgresql -p ActiveState -p SubState -p Result -p NRestarts; log "step postgresql (verbatim above)"

log "== docker: reset start-limit; start (non-blocking) =="
systemctl start --no-block containerd 2>&1 | tee -a "$LOG" || true
systemctl reset-failed docker.socket docker 2>&1 | tee -a "$LOG" || true
systemctl start --no-block docker.socket 2>&1 | tee -a "$LOG" || true
systemctl start --no-block docker 2>&1 | tee -a "$LOG" || true
wait_unit docker.service 120 || die "Docker failed to start (verbatim above); web left down (fail closed)"
run_verbatim systemctl show docker -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts; log "step docker (verbatim above)"

log "== web: wait for user manager, reset start-limit; start (non-blocking) =="
for i in $(seq 1 30); do
    usys is-system-running >/dev/null && break
    sleep 2
done
usys reset-failed opencode-web.service 2>&1 | tee -a "$LOG" || true
usys start --no-block opencode-web.service 2>&1 | tee -a "$LOG" || true
wait_container 180 || die "container did not become healthy (verbatim above)"
run_verbatim docker ps --filter name=opencode-deepseek-web --format '{{.Names}} {{.Status}}'; log "step web (verbatim above)"
run_verbatim usys show opencode-web.service -p ActiveState -p SubState -p Result -p NRestarts; log "step web unit (verbatim above)"
log "== syswatch.timer (user) =="
usys start --no-block syswatch.timer 2>&1 | tee -a "$LOG" || log "warn: syswatch.timer"
run_verbatim usys show syswatch.timer -p ActiveState -p SubState -p Result; log "step syswatch (verbatim above)"
log "== RESULT: see $LOG =="
