#!/usr/bin/env bash
# wifi-prefer.sh — keep the better WiFi link primary and revert automatically.
#
# Topology on the client (10.100.0.1):
#   preferred  wlp0s20u2  belkin2 1  (RTL8188ETV USB, 2.4 GHz)
#   fallback   wlp2s0b1  belkin2    (BCM4331 b43, 2.4 GHz)
#
# wifi-monitor.service fails over in ~30 s on its own. This script makes the
# ROLE change persistent from measured telemetry, so the monitor stops healing
# a link that is actually gone, and returns to the better link when it is
# provably healthy again:
#   - USB primary + (no link/route | loss >= 20% | monitor "failed over from USB")
#       -> stop monitor, connect b43, unit -> b43 primary, start monitor.
#   - b43 primary + USB probes healthy for STREAK probes and RECOVER_HOLD elapsed
#       -> stop monitor, connect USB, unit -> USB primary, start monitor.
# Every swap backs up the unit and rolls back unless MON:OK names the new
# primary within 30 s. A systemd timer runs --auto every 2 minutes.
#
#   sudo maint wifi-prefer --plan            # telemetry + decision, no change
#   sudo maint wifi-prefer --auto            # decide and apply
#   sudo maint wifi-prefer --install         # install + enable 2-minute timer
#   sudo maint wifi-prefer --uninstall
#   sudo maint wifi-prefer --rollback DIR
#   sudo maint wifi-prefer --force-usb
#   sudo maint wifi-prefer --force-int
#   bash scripts/maintenance/wifi-prefer.sh --self-test
#
# Env: WIFI_USB_IF, WIFI_INT_IF, WIFI_USB_CONN, WIFI_INT_CONN, WIFI_BSSID,
#      WIFI_PREFER_* thresholds. Exit: 0 ok/noop, 1 failed, 2 usage.
set -u

REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
SELF=$(readlink -f "$0")
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
USB_CONN="${WIFI_USB_CONN:-belkin2 1}"
INT_CONN="${WIFI_INT_CONN:-belkin2}"
BSSID="${WIFI_BSSID:-24:F3:E3:52:1A:06}"
UNIT="${WIFI_MONITOR_UNIT:-/etc/systemd/system/wifi-monitor.service}"
UNIT_NAME="${WIFI_MONITOR_UNIT_NAME:-$(basename "$UNIT")}"
STATE_DIR="${WIFI_PREFER_STATE_DIR:-/var/lib/wifi-prefer}"
STATE="$STATE_DIR/state"
LOG="${WIFI_PREFER_LOG:-/var/log/wifi-prefer.log}"
WINDOW_MIN="${WIFI_PREFER_WINDOW_MIN:-10}"
PINGS="${WIFI_PREFER_PINGS:-20}"
MAX_LOSS_HEALTHY="${WIFI_PREFER_MAX_LOSS_HEALTHY:-2}"
MAX_LOSS_USABLE="${WIFI_PREFER_MAX_LOSS_USABLE:-50}"
MIN_SIGNAL="${WIFI_PREFER_MIN_SIGNAL:--70}"
USB_LOSS_FAIL="${WIFI_PREFER_USB_LOSS_FAIL:-20}"
INT_DEGRADED_LOSS="${WIFI_PREFER_INT_DEGRADED_LOSS:-5}"
STREAK_REQUIRED="${WIFI_PREFER_STREAK_REQUIRED:-2}"
RECOVER_HOLD_SEC="${WIFI_PREFER_RECOVER_HOLD_SEC:-600}"
PROBE_INTERVAL="${WIFI_PREFER_PROBE_INTERVAL:-300}"
AUTO_USB="${WIFI_PREFER_AUTO_USB:-1}"
USB_SOAK_SEC="${WIFI_PREFER_SOAK_SEC:-20}"
USB_BACKOFF_SEC="${WIFI_PREFER_USB_BACKOFF_SEC:-1800}"
MONITOR_STOPPED=0

MODE=plan
ROLLBACK_DIR=""
for a in "$@"; do
    case "$a" in
        --plan|--status) MODE=plan ;;
        --auto) MODE=auto ;;
        --install) MODE=install ;;
        --uninstall) MODE=uninstall ;;
        --force-usb) MODE=force-usb ;;
        --force-int) MODE=force-int ;;
        --rollback) MODE=rollback ;;
        --self-test) MODE=self-test ;;
        --*) printf 'wifi-prefer: unknown option %s\n' "$a" >&2; exit 2 ;;
        *) ROLLBACK_DIR="$a" ;;
    esac
done

ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() {
    local msg
    msg=$(printf '[%s] %s' "$(ts)" "$*")
    printf '%s\n' "$msg"
    if [ -d "$(dirname "$LOG")" ] && { [ -w "$(dirname "$LOG")" ] || [ "$(id -u)" -eq 0 ]; }; then
        printf '%s\n' "$msg" >> "$LOG"
    fi
}
die() { log "FATAL: $*"; return 1; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "$@"; }
LOCKFILE="${WIFI_PREFER_LOCK:-/tmp/wifi-prefer.lock}"
LOCK_HELD=0
lock_take() {
    [ "$LOCK_HELD" -eq 1 ] && return 0
    command -v flock >/dev/null 2>&1 || return 0
    exec 9>"$LOCKFILE" || return 0
    if flock -n 9; then LOCK_HELD=1; return 0; fi
    log "another wifi-prefer is running (lock=$LOCKFILE); exiting"
    exit 0
}

# ---------- gates ----------
le() { awk -v a="$1" -v b="$2" 'BEGIN { exit !(a <= b) }'; }
ge() { awk -v a="$1" -v b="$2" 'BEGIN { exit !(a >= b) }'; }
healthy() { le "$1" "$MAX_LOSS_HEALTHY" || return 1; [ -n "$2" ] && ge "$2" "$MIN_SIGNAL" || return 1; return 0; }
usable() { le "$1" "$MAX_LOSS_USABLE"; }

# ---------- interface telemetry ----------
iface_connected() { iw dev "$1" link | grep -q 'Connected to'; }
iface_signal() { iw dev "$1" station dump | awk '/signal:/ { print $2; exit }'; }
iface_ip() { ip -4 -o addr show dev "$1" | awk '/inet / { print $4; exit }'; }
iface_default() { ip route show default dev "$1" | awk '/default via/ { print $3; exit }'; }
iface_stat() { iw dev "$1" station dump | awk -v k="$2" '$0 ~ k { print $NF; exit }'; }
iface_loss() {
    local if="$1" gw="$2" out
    [ -n "$gw" ] || { printf '100'; return; }
    out=$(ping -I "$if" -c "$PINGS" -i 0.2 -W 2 "$gw" | awk '/packet loss/ { for (i=1;i<=NF;i++) if ($i ~ /%/) { gsub(/%/,"",$i); print $i; exit } }')
    [ -n "$out" ] || out=100
    printf '%s' "$out"
}

unit_primary() {
    [ -f "$UNIT" ] || { printf ''; return; }
    grep -E '^ExecStart=' "$UNIT" | awk '/--primary-if/ { for (i=1;i<=NF;i++) if ($i=="--primary-if") { print $(i+1); exit } }'
}
unit_secondary() {
    [ -f "$UNIT" ] || { printf ''; return; }
    grep -E '^ExecStart=' "$UNIT" | awk '/--secondary-if/ { for (i=1;i<=NF;i++) if ($i=="--secondary-if") { print $(i+1); exit } }'
}

monitor_start_epoch() {
    local s
    s=$(journalctl -u wifi-monitor -o short-unix --no-pager | grep 'Started daemon' | tail -1 | awk '{ print int($1); exit }')
    [ -n "$s" ] || s=0
    printf '%s' "$s"
}
monitor_failover_from() {
    local s="${MON_START:-0}" since
    since=$s; [ "$since" -gt 0 ] || since=$((NOW - WINDOW_MIN * 60))
    journalctl -u wifi-monitor --since "@$since" --no-pager | grep -c "failed over from $1" || true
}
monitor_count() {
    local s="${MON_START:-0}" since
    since=$s; [ "$since" -gt 0 ] || since=$((NOW - WINDOW_MIN * 60))
    journalctl -u wifi-monitor --since "@$since" --no-pager | grep -c "$1" || true
}

state_get() {
    [ -f "$STATE" ] || { printf ''; return; }
    awk -F= -v k="$1" '$1==k { print $2; exit }' "$STATE"
}
state_write() { # streak last_revert last_probe action
    mkdir -p "$STATE_DIR" || return 1
    printf 'usb_good_streak=%s\nlast_revert_epoch=%s\nlast_probe_epoch=%s\nlast_action=%s\n' "$1" "$2" "$3" "$4" > "$STATE"
}
FAIL_COUNT_FILE="$STATE_DIR/usb_fail_count"
BACKOFF_FILE="$STATE_DIR/usb_backoff_until"
file_get() { [ -f "$1" ] && { cat "$1"; return; }; printf '0'; }
file_put() { mkdir -p "$STATE_DIR" || return 1; printf '%s' "$2" > "$1"; }
usb_fail_count() { file_get "$FAIL_COUNT_FILE"; }
usb_fail_inc() {
    local n; n=$(usb_fail_count); n=$((n + 1))
    file_put "$FAIL_COUNT_FILE" "$n" || return 1
    if [ "$n" -ge 2 ]; then file_put "$BACKOFF_FILE" "$(( $(date +%s) + USB_BACKOFF_SEC ))"; fi
    printf '%s' "$n"
}
usb_fail_reset() { file_put "$FAIL_COUNT_FILE" 0; file_put "$BACKOFF_FILE" 0; }
usb_backoff_ok() { [ "$(file_get "$BACKOFF_FILE")" -le "$(date +%s)" ]; }

# ---------- gather ----------
gather() {
    NOW=$(date +%s)
    UNIT_PRIMARY=$(unit_primary)
    UNIT_SECONDARY=$(unit_secondary)
    MON_START=$(monitor_start_epoch)
    GW=$(ip route show default | awk '/default via/ { print $3; exit }')
    F_USB=$(monitor_failover_from "$USB_IF")
    F_INT=$(monitor_failover_from "$INT_IF")
    N_HEAL=$(monitor_count 'MON:HEAL')
    N_OK=$(monitor_count 'MON:OK')

    U_CONN=0; U_SIG=""; U_IP=""; U_ROUTE=""; U_LOSS=100; U_RETRY=""; U_FAIL=""; U_BEACON=""
    I_CONN=0; I_SIG=""; I_IP=""; I_ROUTE=""; I_LOSS=100; I_RETRY=""; I_FAIL=""; I_BEACON=""
    if iface_connected "$USB_IF"; then
        U_CONN=1; U_SIG=$(iface_signal "$USB_IF"); U_IP=$(iface_ip "$USB_IF"); U_ROUTE=$(iface_default "$USB_IF")
        U_LOSS=$(iface_loss "$USB_IF" "${U_ROUTE:-$GW}")
        U_RETRY=$(iface_stat "$USB_IF" 'tx retries:'); U_FAIL=$(iface_stat "$USB_IF" 'tx failed:'); U_BEACON=$(iface_stat "$USB_IF" 'beacon loss:')
    fi
    if iface_connected "$INT_IF"; then
        I_CONN=1; I_SIG=$(iface_signal "$INT_IF"); I_IP=$(iface_ip "$INT_IF"); I_ROUTE=$(iface_default "$INT_IF")
        I_LOSS=$(iface_loss "$INT_IF" "${I_ROUTE:-$GW}")
        I_RETRY=$(iface_stat "$INT_IF" 'tx retries:'); I_FAIL=$(iface_stat "$INT_IF" 'tx failed:'); I_BEACON=$(iface_stat "$INT_IF" 'beacon loss:')
    fi

    STREAK=$(state_get usb_good_streak); [ -n "$STREAK" ] || STREAK=0
    LAST_REVERT=$(state_get last_revert_epoch); [ -n "$LAST_REVERT" ] || LAST_REVERT=0
    LAST_PROBE=$(state_get last_probe_epoch); [ -n "$LAST_PROBE" ] || LAST_PROBE=0
    LAST_ACTION=$(state_get last_action); [ -n "$LAST_ACTION" ] || LAST_ACTION=none
}

usb_failing() {
    [ "$U_CONN" -eq 1 ] || return 0
    [ -n "$U_IP" ] || return 0
    [ -n "$U_ROUTE" ] || return 0
    ge "$U_LOSS" "$USB_LOSS_FAIL" && return 0
    [ "${F_USB:-0}" -ge 1 ] && return 0
    return 1
}

decide() {
    if [ "$UNIT_PRIMARY" = "$USB_IF" ]; then
        if usb_failing; then printf 'revert-int'; else printf 'keep-usb'; fi
        return
    fi
    if [ "$UNIT_PRIMARY" = "$INT_IF" ]; then
        if [ "$AUTO_USB" = 1 ] && [ $((NOW - LAST_REVERT)) -ge "$RECOVER_HOLD_SEC" ] \
           && [ $((NOW - LAST_PROBE)) -ge "$PROBE_INTERVAL" ]; then
            printf 'probe-usb'
        else
            printf 'keep-int'
        fi
        return
    fi
    printf 'unknown-primary'
}

print_status() {
    printf '=== wifi-prefer %s host=%s mode=%s ===\n' "$(ts)" "$(hostname)" "$MODE"
    printf 'unit: primary=%s secondary=%s\n' "${UNIT_PRIMARY:-<none>}" "${UNIT_SECONDARY:-<none>}"
    printf 'gateway=%s\n' "${GW:-<none>}"
    printf 'usb %s: conn=%s ip=%s route=%s signal=%s loss=%s%% retries=%s failed=%s beacon=%s\n' \
        "$USB_IF" "$U_CONN" "${U_IP:-none}" "${U_ROUTE:-none}" "${U_SIG:-na}" "$U_LOSS" "${U_RETRY:-na}" "${U_FAIL:-na}" "${U_BEACON:-na}"
    printf 'int %s: conn=%s ip=%s route=%s signal=%s loss=%s%% retries=%s failed=%s beacon=%s\n' \
        "$INT_IF" "$I_CONN" "${I_IP:-none}" "${I_ROUTE:-none}" "${I_SIG:-na}" "$I_LOSS" "${I_RETRY:-na}" "${I_FAIL:-na}" "${I_BEACON:-na}"
    printf 'monitor since=%s OK=%s HEAL=%s failover_usb=%s failover_int=%s\n' \
        "$MON_START" "$N_OK" "$N_HEAL" "$F_USB" "$F_INT"
    printf 'state: streak=%s/%s last_revert=%s last_probe=%s hold=%ss probe_interval=%ss action=%s\n' \
        "$STREAK" "$STREAK_REQUIRED" "$LAST_REVERT" "$LAST_PROBE" "$RECOVER_HOLD_SEC" "$PROBE_INTERVAL" "$LAST_ACTION"
    printf 'decision: %s\n' "$1"
}

# ---------- monitor control ----------
stop_monitor() {
    systemctl stop wifi-monitor || return 1
    MONITOR_STOPPED=1
}
start_monitor() {
    systemctl start wifi-monitor || return 1
    MONITOR_STOPPED=0
}
cleanup_monitor() {
    [ "${MONITOR_STOPPED:-0}" -eq 1 ] && systemctl start wifi-monitor
}

# ---------- mutations ----------
backup_unit() {
    local bk
    bk="/var/tmp/wifi-prefer-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$bk" || return 1
    cp -a "$UNIT" "$bk/wifi-monitor.service" || return 1
    printf '%s' "$bk"
}
rewrite_unit() {
    python3 - "$UNIT" "$1" "$2" <<'PY'
import re, sys
p, pri, sec = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
s = re.sub(r'--primary-if\s+\S+', '--primary-if ' + pri, s)
s = re.sub(r'--secondary-if\s+\S+', '--secondary-if ' + sec, s)
open(p, 'w').write(s)
PY
}
ensure_iface() {
    local if="$1" conn="$2" i
    log "connect $if ($conn)"
    # Name the profile explicitly: `nmcli device connect IFACE` can fail with
    # "A 'wireless' setting is required if no AP path was given" when the
    # interface is disconnected and no AP path is supplied.
    nmcli connection up "$conn" ifname "$if" || nmcli device connect "$if" || true
    for i in $(seq 1 20); do
        if iface_connected "$if" && [ -n "$(iface_ip "$if")" ]; then
            log "$if connected ip=$(iface_ip "$if")"
            return 0
        fi
        sleep 1
    done
    log "$if did not associate within 20s"
    return 1
}
set_autoconnect() {
    local conn="$1" want="$2" cur
    cur=$(nmcli -g connection.autoconnect connection show "$conn" 2>&1) || return 1
    [ "$cur" = "$want" ] && return 0
    nmcli connection modify "$conn" connection.autoconnect "$want" || return 1
    log "autoconnect: $conn -> $want"
}
set_never_default() {
    local conn="$1" want="$2" cur
    cur=$(nmcli -g ipv4.never-default connection show "$conn" 2>&1) || return 1
    [ "$cur" = "$want" ] && return 0
    nmcli connection modify "$conn" ipv4.never-default "$want" || return 1
    log "never-default: $conn -> $want"
}
enforce_role() { # primary_conn secondary_conn primary_if secondary_if
    local pc="$1" sc="$2" pi="$3" si="$4"
    set_autoconnect "$pc" yes || return 1
    set_autoconnect "$sc" no || return 1
    set_never_default "$pc" no || return 1
    set_never_default "$sc" yes || return 1
    if iface_connected "$si"; then
        nmcli device disconnect "$si" || log "enforce-role: could not disconnect $si"
    fi
    return 0
}
restore_int_role() {
    set_autoconnect "$INT_CONN" yes || true
    set_autoconnect "$USB_CONN" no || true
    set_never_default "$INT_CONN" no || true
    set_never_default "$USB_CONN" yes || true
    nmcli device disconnect "$USB_IF" || true
}
usb_soak() { # returns 0 only if the USB stays associated and quiet for USB_SOAK_SEC
    local if="$1" start ble loss sig
    start=$(date +%s)
    sleep "$USB_SOAK_SEC"
    ble=$(journalctl -t wpa_supplicant --since "@$start" --no-pager 2>&1 | grep -c "$if: .*\(BEACON-LOSS\|DISCONNECTED\)" || true)
    loss=$(iface_loss "$if" "$GW")
    sig=$(iface_signal "$if")
    log "soak: if=$if secs=$USB_SOAK_SEC beacon_or_disconnect=$ble loss=${loss}% signal=${sig:-na}"
    [ "$ble" -eq 0 ] || return 1
    healthy "$loss" "$sig"
}
verify_primary() {
    local if="$1" t="${2:-30}" i since
    since=$(( $(date +%s) - t ))
    for i in $(seq 1 "$t"); do
        if journalctl -u wifi-monitor --since "@$since" --no-pager | grep -q "MON:OK.*primary=$if"; then
            return 0
        fi
        sleep 1
    done
    return 1
}
restore_unit() {
    local bk="$1"
    [ -n "$bk" ] && [ -f "$bk/wifi-monitor.service" ] || return 1
    cp -a "$bk/wifi-monitor.service" "$UNIT"
    systemctl daemon-reload
    systemctl restart wifi-monitor
    MONITOR_STOPPED=0
}

do_revert_int() {
    need_root "$@"
    lock_take
    gather
    log "revert-int: usb failing (conn=$U_CONN ip=${U_IP:-none} route=${U_ROUTE:-none} loss=$U_LOSS failover_usb=$F_USB)"
    set_never_default "$USB_CONN" yes || true
    set_autoconnect "$INT_CONN" yes || true
    set_autoconnect "$USB_CONN" no || true
    stop_monitor || { log "revert-int: cannot stop monitor"; return 1; }
    ensure_iface "$INT_IF" "$INT_CONN" || {
        start_monitor
        set_autoconnect "$USB_CONN" yes || true
        set_autoconnect "$INT_CONN" no || true
        set_never_default "$USB_CONN" no || true
        set_never_default "$INT_CONN" yes || true
        log "revert-int: fallback did not associate; keeping usb"
        return 1
    }
    I_LOSS=$(iface_loss "$INT_IF" "${I_ROUTE:-$GW}")
    I_SIG=$(iface_signal "$INT_IF")
    if ! usable "$I_LOSS"; then
        start_monitor
        set_autoconnect "$USB_CONN" yes || true
        set_autoconnect "$INT_CONN" no || true
        set_never_default "$USB_CONN" no || true
        set_never_default "$INT_CONN" yes || true
        log "revert-int: fallback loss=${I_LOSS}% > ${MAX_LOSS_USABLE}%; keeping usb"
        return 1
    fi
    BK=$(backup_unit) || { start_monitor; log "revert-int: backup failed"; return 1; }
    log "revert-int: backup=$BK"
    if ! rewrite_unit "$INT_IF" "$USB_IF"; then
        restore_unit "$BK"; log "revert-int: rewrite failed; restored"; return 1
    fi
    systemctl daemon-reload
    FAILS=$(usb_fail_inc)
    log "revert-int: usb_fail_count=$FAILS backoff_until=$(file_get "$BACKOFF_FILE")"
    start_monitor
    if verify_primary "$INT_IF" 30; then
        enforce_role "$INT_CONN" "$USB_CONN" "$INT_IF" "$USB_IF" || true
        state_write 0 "$NOW" "$LAST_PROBE" "revert-int"
        log "revert-int: PASS primary=$INT_IF secondary=$USB_IF (usb down, autoconnect off)"
        return 0
    fi
    if iface_connected "$INT_IF" && usable "$(iface_loss "$INT_IF" "${I_ROUTE:-$GW}")"; then
        enforce_role "$INT_CONN" "$USB_CONN" "$INT_IF" "$USB_IF" || true
        state_write 0 "$NOW" "$LAST_PROBE" "revert-int-weak"
        log "revert-int: no MON:OK in 30s but int is still usable; keeping int (weak)"
        return 0
    fi
    log "revert-int: FAIL no MON:OK primary=$INT_IF and fallback down; rolling back"
    restore_unit "$BK"
    set_autoconnect "$USB_CONN" yes || true
    set_autoconnect "$INT_CONN" no || true
    set_never_default "$USB_CONN" no || true
    set_never_default "$INT_CONN" yes || true
    state_write "$STREAK" "$LAST_REVERT" "$LAST_PROBE" "revert-int-rollback"
    return 1
}

do_prefer_usb() {
    need_root "$@"
    lock_take
    gather
    log "prefer-usb: stop monitor, configure usb (permanent mac, bssid, metric 50)"
    set_autoconnect "$USB_CONN" yes || true
    set_autoconnect "$INT_CONN" no || true
    set_never_default "$INT_CONN" yes || true
    stop_monitor || { log "prefer-usb: cannot stop monitor"; return 1; }
    nmcli con modify "$USB_CONN" \
        802-11-wireless.cloned-mac-address permanent \
        802-11-wireless.bssid "$BSSID" \
        ipv4.never-default no ipv4.route-metric 50 ipv6.method disabled
    nmcli con modify "$INT_CONN" ipv4.route-metric 100
    ensure_iface "$USB_IF" "$USB_CONN" || {
        restore_int_role
        start_monitor
        FAILS=$(usb_fail_inc)
        log "prefer-usb: usb did not associate; keeping int (usb_fail_count=$FAILS)"
        return 1
    }
    if ! usb_soak "$USB_IF"; then
        restore_int_role
        start_monitor
        FAILS=$(usb_fail_inc)
        log "prefer-usb: usb failed the ${USB_SOAK_SEC}s soak; keeping int (usb_fail_count=$FAILS)"
        return 1
    fi
    U_LOSS=$(iface_loss "$USB_IF" "$(iface_default "$USB_IF")")
    U_SIG=$(iface_signal "$USB_IF")
    if ! healthy "$U_LOSS" "$U_SIG"; then
        restore_int_role
        start_monitor
        FAILS=$(usb_fail_inc)
        log "prefer-usb: usb loss=${U_LOSS}% signal=${U_SIG:-na} fails healthy gate; keeping int (usb_fail_count=$FAILS)"
        return 1
    fi
    BK=$(backup_unit) || { restore_int_role; start_monitor; log "prefer-usb: backup failed"; return 1; }
    log "prefer-usb: backup=$BK"
    if ! rewrite_unit "$USB_IF" "$INT_IF"; then
        restore_unit "$BK"; restore_int_role; log "prefer-usb: rewrite failed; restored"; return 1
    fi
    systemctl daemon-reload
    start_monitor
    if verify_primary "$USB_IF" 30; then
        enforce_role "$USB_CONN" "$INT_CONN" "$USB_IF" "$INT_IF" || true
        usb_fail_reset
        state_write 0 "$LAST_REVERT" "$NOW" "prefer-usb"
        log "prefer-usb: PASS primary=$USB_IF secondary=$INT_IF (int down, autoconnect off)"
        return 0
    fi
    log "prefer-usb: FAIL no MON:OK primary=$USB_IF; rolling back to int"
    restore_unit "$BK"
    restore_int_role
    FAILS=$(usb_fail_inc)
    state_write 0 "$LAST_REVERT" "$NOW" "prefer-usb-rollback"
    log "prefer-usb: rollback; usb_fail_count=$FAILS"
    return 1
}

probe_usb() { # returns 0 if a temporary USB association survives the soak
    log "probe-usb: stop monitor, temporary association while int is primary"
    set_autoconnect "$USB_CONN" no || true
    nmcli con modify "$USB_CONN" ipv4.never-default yes
    stop_monitor || return 1
    if ! ensure_iface "$USB_IF" "$USB_CONN"; then
        nmcli device disconnect "$USB_IF" || true
        start_monitor
        FAILS=$(usb_fail_inc)
        log "probe-usb: usb did not associate (usb_fail_count=$FAILS)"
        return 1
    fi
    if ! usb_soak "$USB_IF"; then
        nmcli device disconnect "$USB_IF" || true
        start_monitor
        FAILS=$(usb_fail_inc)
        log "probe-usb: usb failed soak (usb_fail_count=$FAILS)"
        return 1
    fi
    nmcli device disconnect "$USB_IF"
    start_monitor
    usb_fail_reset
    log "probe-usb: soak PASS; usb remains standby (autoconnect off, no default)"
    return 0
}

do_auto() {
    need_root "$@"
    lock_take
    ensure_monitor_standby_off || log "monitor-standby: drop-in not applied"
    gather
    if [ "$UNIT_PRIMARY" = "$USB_IF" ]; then
        if usb_failing; then
            do_revert_int "$@"
            return $?
        fi
        enforce_role "$USB_CONN" "$INT_CONN" "$USB_IF" "$INT_IF" || log "keep-usb: role enforcement failed"
        state_write 0 "$LAST_REVERT" "$LAST_PROBE" "keep-usb"
        log "keep-usb: usb loss=$U_LOSS signal=${U_SIG:-na} failover_usb=$F_USB int_down=1"
        return 0
    fi
    if [ "$UNIT_PRIMARY" = "$INT_IF" ]; then
        enforce_role "$INT_CONN" "$USB_CONN" "$INT_IF" "$USB_IF" || log "keep-int: role enforcement failed"
        if [ "$AUTO_USB" = 1 ] && [ $((NOW - LAST_REVERT)) -ge "$RECOVER_HOLD_SEC" ] \
           && [ $((NOW - LAST_PROBE)) -ge "$PROBE_INTERVAL" ] && usb_backoff_ok; then
            if probe_usb; then STREAK=$((STREAK + 1)); else STREAK=0; fi
            LAST_PROBE=$NOW
            state_write "$STREAK" "$LAST_REVERT" "$LAST_PROBE" "probe-int"
        else
            state_write "$STREAK" "$LAST_REVERT" "$LAST_PROBE" "keep-int"
        fi
        if [ "$STREAK" -ge "$STREAK_REQUIRED" ] && [ $((NOW - LAST_REVERT)) -ge "$RECOVER_HOLD_SEC" ] \
           && ge "$I_LOSS" "$INT_DEGRADED_LOSS" && usb_backoff_ok; then
            do_prefer_usb "$@"
            return $?
        fi
        log "keep-int: int loss=$I_LOSS streak=$STREAK/$STREAK_REQUIRED hold=$((NOW - LAST_REVERT))s/${RECOVER_HOLD_SEC}s probe=${LAST_PROBE} usb_fail=$(usb_fail_count) backoff=$(file_get "$BACKOFF_FILE")"
        return 0
    fi
    log "unknown primary '${UNIT_PRIMARY}'; no action"
    return 1
}

do_rollback() {
    need_root "$@"
    lock_take
    [ -n "$ROLLBACK_DIR" ] || { die "rollback needs a /var/tmp/wifi-prefer-<ts> directory"; return 1; }
    [ -f "$ROLLBACK_DIR/wifi-monitor.service" ] || { die "no unit backup in $ROLLBACK_DIR"; return 1; }
    cp -a "$ROLLBACK_DIR/wifi-monitor.service" "$UNIT" || { die "restore failed"; return 1; }
    systemctl daemon-reload
    systemctl restart wifi-monitor
    MONITOR_STOPPED=0
    log "rollback: restored $UNIT from $ROLLBACK_DIR"
}

SERVICE=/etc/systemd/system/wifi-prefer.service
TIMER=/etc/systemd/system/wifi-prefer.timer
install_monitor_standby_off() {
    [ -f "$UNIT" ] || return 0
    local d
    d="$(dirname "$UNIT")/$(basename "$UNIT").d"
    mkdir -p "$d" || { log "install: cannot create $d"; return 1; }
    printf '[Service]\nEnvironment=WIFI_MON_KEEP_SECONDARY_STANDBY=0\n' > "$d/standby.conf" || {
        log "install: cannot write $d/standby.conf"; return 1
    }
    log "install: $d/standby.conf (secondary standby quiesce off)"
}
monitor_standby_active() {
    local d f
    [ -f "$UNIT" ] || return 0
    d="$(dirname "$UNIT")/$(basename "$UNIT").d"
    f="$d/standby.conf"
    [ -f "$f" ] && grep -q 'WIFI_MON_KEEP_SECONDARY_STANDBY=0' "$f"
}
ensure_monitor_standby_off() {
    [ -f "$UNIT" ] || return 0
    monitor_standby_active && return 0
    install_monitor_standby_off || return 1
    systemctl daemon-reload || return 1
    systemctl restart "$UNIT_NAME" || return 1
    log "monitor-standby: applied drop-in and restarted $UNIT"
}
do_install() {
    need_root "$@"
    lock_take
    if [ -e /usr/local/sbin/wifi-prefer ] && [ "$SELF" -ef /usr/local/sbin/wifi-prefer ]; then
        log "install: $SELF already is /usr/local/sbin/wifi-prefer; skipping copy"
    else
        install -m 0755 "$SELF" /usr/local/sbin/wifi-prefer || { die "install script failed"; return 1; }
    fi
    printf '%s\n' \
        '[Unit]' \
        'Description=WiFi prefer/revert guard (USB primary, b43 fallback)' \
        'After=network-online.target wifi-monitor.service' \
        'Wants=network-online.target' \
        '' \
        '[Service]' \
        'Type=oneshot' \
        'ExecStart=/usr/local/sbin/wifi-prefer --auto' \
        > "$SERVICE" || { die "write service failed"; return 1; }
    printf '%s\n' \
        '[Unit]' \
        'Description=Run wifi-prefer every 2 minutes' \
        '' \
        '[Timer]' \
        'OnBootSec=2min' \
        'OnUnitActiveSec=2min' \
        'AccuracySec=15s' \
        'Persistent=true' \
        'Unit=wifi-prefer.service' \
        '' \
        '[Install]' \
        'WantedBy=timers.target' \
        > "$TIMER" || { die "write timer failed"; return 1; }
    install_monitor_standby_off || { die "standby drop-in failed"; return 1; }
    systemctl daemon-reload || { die "daemon-reload failed"; return 1; }
    if [ -f "$UNIT" ]; then
        systemctl restart "$UNIT_NAME" || log "install: cannot restart $UNIT_NAME"
    fi
    systemctl enable --now wifi-prefer.timer || { die "enable timer failed"; return 1; }
    log "install: /usr/local/sbin/wifi-prefer + wifi-prefer.timer enabled (2 min)"
}

do_uninstall() {
    need_root "$@"
    lock_take
    systemctl disable --now wifi-prefer.timer
    rm -f "$TIMER" "$SERVICE"
    systemctl daemon-reload
    log "uninstall: wifi-prefer.timer removed (script left at /usr/local/sbin/wifi-prefer)"
}

self_test() {
    local fail=0
    le 2 2 || { printf 'FAIL le equal\n'; fail=1; }
    le 3 2 && { printf 'FAIL le greater\n'; fail=1; }
    ge -50 -70 || { printf 'FAIL ge signal\n'; fail=1; }
    ge -80 -70 && { printf 'FAIL ge weak signal\n'; fail=1; }
    healthy 0 -50 || { printf 'FAIL healthy good\n'; fail=1; }
    healthy 5 -50 && { printf 'FAIL healthy loss\n'; fail=1; }
    healthy 0 -80 && { printf 'FAIL healthy signal\n'; fail=1; }
    usable 40 || { printf 'FAIL usable\n'; fail=1; }
    usable 60 && { printf 'FAIL usable high loss\n'; fail=1; }
    bash -n "$SELF" || { printf 'FAIL bash -n\n'; fail=1; }
    if [ "$fail" -eq 0 ]; then
        printf 'wifi-prefer: self-test PASS (gates + syntax)\n'
        return 0
    fi
    printf 'wifi-prefer: self-test FAIL\n'
    return 1
}

main() {
    trap 'cleanup_monitor; exit 130' INT TERM
    trap cleanup_monitor EXIT
    case "$MODE" in
        self-test) self_test; return $? ;;
        plan) gather; D=$(decide); print_status "$D"; return 0 ;;
        auto) do_auto "$@" ;;
        force-usb) do_prefer_usb "$@" ;;
        force-int) do_revert_int "$@" ;;
        rollback) do_rollback "$@" ;;
        install) do_install "$@" ;;
        uninstall) do_uninstall "$@" ;;
        *) printf 'wifi-prefer: bad mode %s\n' "$MODE" >&2; return 2 ;;
    esac
}

main "$@"
