#!/usr/bin/env bash
# wifi-selfheal.sh — self-healing WiFi failover for the client.
#
# Design: b43 is the stable primary; the RTL8188ETV USB is the standby. The
# daemon checks the active primary every 10 s, requires two consecutive link
# failures, tries to heal in place (including usbreset for the USB), then
# switches to the other radio. It sets autoconnect/never-default/metrics on
# every switch, disconnects the old radio, and backs off 30 min after repeated
# switches so a marginal adapter cannot flap the link.
#
#   sudo bash scripts/maintenance/wifi-selfheal.sh --plan
#   sudo bash scripts/maintenance/wifi-selfheal.sh --dry-run
#   sudo bash scripts/maintenance/wifi-selfheal.sh --once
#   sudo bash scripts/maintenance/wifi-selfheal.sh --install
#   sudo bash scripts/maintenance/wifi-selfheal.sh --uninstall
#   bash scripts/maintenance/wifi-selfheal.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
INT_CONN="${WIFI_INT_CONN:-belkin2}"
USB_CONN="${WIFI_USB_CONN:-belkin2 1}"
PREFER="${WIFI_SELFHEAL_PREFER:-int}"
STATE_DIR="${WIFI_SELFHEAL_STATE_DIR:-/var/lib/wifi-selfheal}"
LOG="${WIFI_SELFHEAL_LOG:-/var/log/wifi-selfheal.log}"
LOCK="${WIFI_SELFHEAL_LOCK:-/tmp/wifi-selfheal.lock}"
FAIL_THRESHOLD="${WIFI_SELFHEAL_FAILS:-3}"
CHECK_INTERVAL="${WIFI_SELFHEAL_INTERVAL:-10}"
HOLD_SEC="${WIFI_SELFHEAL_HOLD:-60}"
FAILBACK_INTERVAL="${WIFI_SELFHEAL_FAILBACK_INTERVAL:-300}"
SWITCH_WINDOW="${WIFI_SELFHEAL_SWITCH_WINDOW:-600}"
MAX_SWITCHES="${WIFI_SELFHEAL_MAX_SWITCHES:-4}"
BACKOFF_SEC="${WIFI_SELFHEAL_BACKOFF:-1800}"
MODE=plan
DRY=0
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() {
    local m
    m=$(printf '[%s] %s' "$(ts)" "$*")
    say "$m"
    if [ -d "$(dirname "$LOG")" ] && { [ -w "$(dirname "$LOG")" ] || [ "$(id -u)" -eq 0 ]; }; then
        printf '%s\n' "$m" >> "$LOG"
    fi
}
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }
lock_take() {
    command -v flock >/dev/null 2>&1 || return 0
    exec 9>"$LOCK" || return 0
    flock -n 9 || { log "another wifi-selfheal is running"; exit 0; }
}
preflight() {
    command -v nmcli >/dev/null 2>&1 || { say "preflight: nmcli not found"; return 1; }
    ip link show "$INT_IF" >/dev/null 2>&1 || {
        say "preflight: interface $INT_IF not found on this host"
        say "preflight: wrong host for this tool; run it on the client (10.100.0.1)"
        return 1
    }
    if ! ip link show "$USB_IF" >/dev/null 2>&1; then
        say "preflight: USB standby $USB_IF absent; continuing with $INT_IF only"
    fi
    return 0
}
fget() { [ -f "$STATE_DIR/$1" ] && { cat "$STATE_DIR/$1"; return; }; printf '0'; }
fset() { mkdir -p "$STATE_DIR" || return 1; printf '%s' "$2" > "$STATE_DIR/$1"; }
now() { date +%s; }

iface_connected() { iw dev "$1" link 2>&1 | grep -q 'Connected to'; }
iface_ip() { ip -4 -o addr show dev "$1" 2>&1 | awk '/inet / { print $4; exit }'; }
iface_gw() { ip route show default dev "$1" 2>&1 | awk '/default via/ { print $3; exit }'; }
dev_state() { nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'; }
active_conn() { nmcli -t -f DEVICE,CONNECTION device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'; }
conn_for() {
    case "$1" in
        "$USB_IF") printf '%s' "$USB_CONN" ;;
        "$INT_IF") printf '%s' "$INT_CONN" ;;
        *) printf '' ;;
    esac
}
other_if() { [ "$1" = "$USB_IF" ] && printf '%s' "$INT_IF" || printf '%s' "$USB_IF"; }
role_if() {
    local r
    r=$(ip route show default 2>&1 | awk '/default via/ { print $5; exit }')
    [ -n "$r" ] || r=$(nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: '$2=="connected" { print $1; exit }')
    printf '%s' "$r"
}
health() {
    local if="$1" gw loss
    [ -n "$if" ] || return 1
    iface_connected "$if" || return 1
    [ -n "$(iface_ip "$if")" ] || return 1
    gw=$(iface_gw "$if")
    [ -n "$gw" ] || return 1
    loss=$(ping -I "$if" -c 5 -i 0.3 -W 1 "$gw" 2>&1 | awk '/packet loss/ { for (i=1;i<=NF;i++) if ($i ~ /%/) { gsub(/%/,"",$i); print $i; exit } }')
    [ -n "$loss" ] || loss=100
    [ "$loss" -le 40 ]
}
usb_sysfs() {
    local d
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor" 2>&1)" = "0bda" ] || continue
        [ "$(cat "$d/idProduct" 2>&1)" = "0179" ] || continue
        printf '%s' "$d"; return 0
    done
    return 1
}
usb_reset_if_present() {
    local d bus dev path
    d=$(usb_sysfs) || { log "usb reset: device not present on the bus"; return 1; }
    bus=$(cat "$d/busnum" 2>&1) || return 1
    dev=$(cat "$d/devnum" 2>&1) || return 1
    path=$(printf '/dev/bus/usb/%03d/%03d' "$bus" "$dev")
    if command -v usbreset >/dev/null 2>&1; then
        log "usb reset: usbreset $path ($d)"
        usbreset "$path" || log "usb reset: usbreset failed"
        sleep 3
    else
        log "usb reset: usbreset not installed"
    fi
}
wait_ip() {
    local if="$1" secs="${2:-20}" i
    for i in $(seq 1 "$secs"); do
        if iface_connected "$if" && [ -n "$(iface_ip "$if")" ]; then return 0; fi
        sleep 1
    done
    return 1
}
try_failback_int() { # make-before-break: bring INT up while USB keeps the default
    local gw i
    [ "$PREFER" = int ] || return 1
    gw=$(ip route show default 2>&1 | awk '/default via/ { print $3; exit }')
    [ -n "$gw" ] || { log "failback: no gateway; keeping current primary"; return 1; }
    log "failback: bring $INT_IF up as a no-default standby first; USB keeps the default"
    nmcli connection modify "$INT_CONN" \
        connection.autoconnect yes ipv4.never-default yes ipv4.route-metric 100 ipv4.dhcp-timeout 15 || return 1
    if ! nmcli connection up "$INT_CONN" ifname "$INT_IF"; then
        log "failback: $INT_IF did not connect; keeping USB"
        return 1
    fi
    for i in $(seq 1 20); do
        [ -n "$(iface_ip "$INT_IF")" ] && break
        sleep 1
    done
    if ! ping -I "$INT_IF" -c 5 -i 0.3 -W 1 "$gw"; then
        log "failback: $INT_IF associated but does not pass the gateway ping; backing out"
        nmcli connection modify "$INT_CONN" ipv4.never-default yes ipv4.route-metric 100 connection.autoconnect no || true
        nmcli device disconnect "$INT_IF" || true
        return 1
    fi
    nmcli connection modify "$INT_CONN" ipv4.never-default no ipv4.route-metric 50 || true
    nmcli connection up "$INT_CONN" ifname "$INT_IF" || true
    sleep 1
    if ! ip route show default 2>&1 | grep -q "dev $INT_IF"; then
        log "failback: default route did not move to $INT_IF; restoring USB"
        nmcli connection modify "$USB_CONN" ipv4.never-default no ipv4.route-metric 50 || true
        nmcli connection modify "$INT_CONN" ipv4.never-default yes ipv4.route-metric 100 connection.autoconnect no || true
        nmcli device disconnect "$INT_IF" || true
        return 1
    fi
    nmcli connection modify "$USB_CONN" ipv4.never-default yes ipv4.route-metric 100 connection.autoconnect no || true
    nmcli device disconnect "$USB_IF" || true
    log "failback: PASS primary=$INT_IF secondary=$USB_IF (USB disconnected)"
    return 0
}
recover_if() {
    local if="$1" conn
    conn=$(conn_for "$if")
    [ -n "$conn" ] || return 1
    if iface_connected "$if" && [ -n "$(iface_ip "$if")" ]; then
        log "recover: $if is associated with an address; not bouncing a live link"
        return 1
    fi
    if [ "$if" = "$USB_IF" ] && [ "$(dev_state "$USB_IF")" != connected ]; then
        usb_reset_if_present
    fi
    log "recover: connect $if ($conn)"
    nmcli connection up "$conn" ifname "$if" || nmcli device connect "$if" || true
    wait_ip "$if" 20
}
switch_to() {
    local tgt="$1" tgt_conn other other_conn
    tgt_conn=$(conn_for "$tgt")
    other=$(other_if "$tgt")
    other_conn=$(conn_for "$other")
    [ -n "$tgt_conn" ] && [ -n "$other_conn" ] || { log "switch: unknown interface $tgt"; return 1; }
    log "switch: primary $other -> $tgt"
    [ "$DRY" -eq 1 ] && { say "dry-run: would switch to $tgt ($tgt_conn)"; return 0; }
    if [ "$tgt" = "$USB_IF" ] && [ "$(dev_state "$USB_IF")" != connected ]; then
        usb_reset_if_present
    fi
    nmcli connection modify "$tgt_conn" \
        connection.autoconnect yes ipv4.never-default no ipv4.route-metric 50 ipv4.dhcp-timeout 15 || return 1
    nmcli connection modify "$other_conn" \
        connection.autoconnect no ipv4.never-default yes ipv4.route-metric 100 ipv4.dhcp-timeout 15 || return 1
    nmcli connection up "$tgt_conn" ifname "$tgt" || return 1
    wait_ip "$tgt" 20 || { log "switch: $tgt did not get an address"; return 1; }
    if [ "$(dev_state "$other")" = connected ]; then
        nmcli device disconnect "$other" || log "switch: could not disconnect $other"
    fi
    log "switch: PASS primary=$tgt secondary=$other"
    return 0
}
enforce_roles() {
    local prim="$1" prim_conn sec sec_conn
    prim_conn=$(conn_for "$prim")
    sec=$(other_if "$prim")
    sec_conn=$(conn_for "$sec")
    [ -n "$prim_conn" ] && [ -n "$sec_conn" ] || return 1
    [ "$DRY" -eq 1 ] && { say "dry-run: roles primary=$prim secondary=$sec"; return 0; }
    nmcli connection modify "$prim_conn" connection.autoconnect yes ipv4.never-default no ipv4.route-metric 50 ipv4.dhcp-timeout 15 || return 1
    nmcli connection modify "$sec_conn" connection.autoconnect no ipv4.never-default yes ipv4.route-metric 100 ipv4.dhcp-timeout 15 || return 1
    if [ "$(dev_state "$sec")" = connected ]; then
        nmcli device disconnect "$sec" || true
    fi
    return 0
}
record_switch() {
    local n w
    n=$(fget switches); n=$((n + 1)); fset switches "$n" || true
    w=$(fget window_start)
    [ "$w" -gt 0 ] || { w=$(now); fset window_start "$w" || true; }
    if [ "$n" -ge "$MAX_SWITCHES" ] && [ $(( $(now) - w )) -le "$SWITCH_WINDOW" ]; then
        fset backoff_until "$(( $(now) + BACKOFF_SEC ))" || true
        fset switches 0 || true
        fset window_start 0 || true
        log "backoff: $n switches in <=${SWITCH_WINDOW}s; no switch for ${BACKOFF_SEC}s"
    fi
}
decide() {
    local primary backoff
    primary=$(role_if)
    [ -n "$primary" ] || primary="$INT_IF"
    backoff=$(fget backoff_until)
    if health "$primary"; then
        printf 'healthy:%s' "$primary"
        return
    fi
    if [ "$(now)" -lt "$backoff" ]; then
        printf 'backoff:%s:%s' "$primary" "$backoff"
        return
    fi
    printf 'failover:%s' "$primary"
}
cycle() {
    local primary fails backoff tgt
    primary=$(role_if)
    [ -n "$primary" ] || primary="$INT_IF"
    backoff=$(fget backoff_until)
    if health "$primary"; then
        fset fails 0 || true
        if [ "$primary" = "$USB_IF" ] && [ "$PREFER" = int ] && \
           [ $(( $(now) - $(fget last_failback) )) -ge "$FAILBACK_INTERVAL" ]; then
            fset last_failback "$(now)" || true
            if try_failback_int; then
                fset last_role "$INT_IF" || true
                return 0
            fi
        fi
        if [ "$(fget last_role)" != "$primary" ]; then
            log "healthy: primary=$primary (was $(fget last_role))"
            enforce_roles "$primary" || log "roles: enforcement failed"
            fset last_role "$primary" || true
        fi
        return 0
    fi
    fails=$(( $(fget fails) + 1 )); fset fails "$fails" || true
    log "unhealthy: primary=$primary fails=$fails/$FAIL_THRESHOLD gw=$(iface_gw "$primary")"
    [ "$fails" -ge "$FAIL_THRESHOLD" ] || return 0
    if [ "$(now)" -lt "$backoff" ]; then
        log "backoff: until $backoff; trying to heal $primary only"
        recover_if "$primary" && fset fails 0 || true
        return 0
    fi
    if recover_if "$primary"; then
        fset fails 0 || true
        log "healed in place: primary=$primary"
        return 0
    fi
    tgt=$(other_if "$primary")
    if switch_to "$tgt"; then
        fset fails 0 || true
        fset last_role "$tgt" || true
        record_switch
        return 0
    fi
    log "FAIL: $primary unhealthy and $tgt did not come up"
    return 1
}
daemon() {
    need_root "$@"
    lock_take
    preflight || return 1
    trap 'log "daemon: stopping"; exit 0' INT TERM
    log "daemon: start interval=${CHECK_INTERVAL}s prefer=$PREFER primary=$INT_IF standby=$USB_IF"
    while :; do
        cycle
        sleep "$CHECK_INTERVAL"
    done
}
plan() {
    local primary
    primary=$(role_if)
    preflight || say "WARNING: wrong host; the values below are for this machine"
    say "=== wifi-selfheal plan $(ts) ==="
    say "prefer=$PREFER primary=$INT_IF standby=$USB_IF"
    say "role=$(role_if) int_state=$(dev_state "$INT_IF") usb_state=$(dev_state "$USB_IF")"
    say "int_health=$(health "$INT_IF" && echo ok || echo down) usb_health=$(health "$USB_IF" && echo ok || echo down)"
    say "state: fails=$(fget fails) switches=$(fget switches) window_start=$(fget window_start) backoff_until=$(fget backoff_until) last_role=$(fget last_role)"
    say "decision=$(decide)"
}
once() { need_root "$@"; lock_take; preflight || return 1; cycle; }
failback() { need_root "$@"; lock_take; preflight || return 1; try_failback_int; }
install_tools() {
    need_root "$@"
    local dir s
    preflight || return 1
    dir=$(dirname "$SELF")
    install -m 0755 "$SELF" /usr/local/sbin/wifi-selfheal || return 1
    say "installed /usr/local/sbin/wifi-selfheal"
    for s in wifi-role-fix.sh wifi-usb-recover.sh wifi-prefer.sh; do
        [ -f "$dir/$s" ] || continue
        install -m 0755 "$dir/$s" "/usr/local/sbin/${s%.sh}" || return 1
        say "installed /usr/local/sbin/${s%.sh}"
    done
    if systemctl is-active --quiet wifi-selfheal.service; then
        systemctl restart wifi-selfheal.service || say "WARN could not restart wifi-selfheal"
    fi
}
install_self() {
    need_root "$@"
    local svc=/etc/systemd/system/wifi-selfheal.service
    preflight || return 1
    install -m 0755 "$SELF" /usr/local/sbin/wifi-selfheal || return 1
    cat > "$svc" <<EOF
[Unit]
Description=Self-healing WiFi failover (b43 primary, USB standby)
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/wifi-selfheal --daemon
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload || return 1
    log "install: validate with a one-shot before replacing the old controller"
    if ! /usr/local/sbin/wifi-selfheal --once; then
        log "install: one-shot failed; leaving wifi-monitor and wifi-prefer in place"
        return 1
    fi
    log "install: stop old monitor/prefer to avoid two controllers"
    systemctl disable --now wifi-monitor.service 2>&1 || true
    systemctl stop wifi-prefer.service 2>&1 || true
    systemctl disable --now wifi-prefer.timer 2>&1 || true
    systemctl enable --now wifi-selfheal.service || return 1
    sleep 3
    systemctl --no-pager --lines=6 status wifi-selfheal.service 2>&1 || true
    log "install: wifi-selfheal active; old wifi-monitor/prefer stopped"
}
uninstall_self() {
    need_root "$@"
    log "uninstall: stop selfheal; restore wifi-monitor and wifi-prefer.timer"
    systemctl disable --now wifi-selfheal.service 2>&1 || true
    systemctl enable --now wifi-monitor.service 2>&1 || true
    systemctl enable --now wifi-prefer.timer 2>&1 || true
    nmcli connection modify "$INT_CONN" connection.autoconnect yes ipv4.never-default no 2>&1 || true
    nmcli connection modify "$USB_CONN" connection.autoconnect yes ipv4.never-default no 2>&1 || true
    log "uninstall: done (selfheal service file kept, disabled)"
}
self_test() {
    local fail=0 tmp
    if [ "$(conn_for "$USB_IF")" = "$USB_CONN" ]; then say "  PASS conn_for usb"; else say "  FAIL conn_for usb"; fail=1; fi
    if [ "$(conn_for "$INT_IF")" = "$INT_CONN" ]; then say "  PASS conn_for int"; else say "  FAIL conn_for int"; fail=1; fi
    if [ "$(other_if "$INT_IF")" = "$USB_IF" ]; then say "  PASS other_if"; else say "  FAIL other_if"; fail=1; fi
    tmp=$(mktemp -d) || { say "FAIL mktemp"; return 1; }
    STATE_DIR="$tmp"
    fset fails 3; fset last_role test
    if [ "$(fget fails)" = 3 ] && [ "$(fget last_role)" = test ]; then say "  PASS state roundtrip"; else say "  FAIL state roundtrip"; fail=1; fi
    rm -f "$tmp/fails" "$tmp/last_role"; rmdir "$tmp" 2>&1 || true
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --dry-run) MODE=once; DRY=1 ;;
            --once) MODE=once ;;
            --failback) MODE=failback ;;
            --daemon) MODE=daemon ;;
            --install) MODE=install ;;
            --install-tools) MODE=install-tools ;;
            --uninstall) MODE=uninstall ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--dry-run|--once|--failback|--daemon|--install|--install-tools|--uninstall|--self-test]"; return 0 ;;
            *) say "wifi-selfheal: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        once) once "$@" ;;
        failback) failback "$@" ;;
        daemon) daemon "$@" ;;
        install) install_self "$@" ;;
        install-tools) install_tools "$@" ;;
        uninstall) uninstall_self "$@" ;;
        self-test) self_test ;;
    esac
}
main "$@"
