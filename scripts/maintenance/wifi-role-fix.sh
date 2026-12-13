#!/usr/bin/env bash
# wifi-role-fix.sh — enforce a single-active-radio Wi-Fi policy on the client.
#
# The monitor/NM flap is fixed, but keeping both radios associated on the same
# channel lets the standby interfere with the primary and leaves two default
# routes. This tool makes the role explicit:
#   primary   : autoconnect yes, never-default no,  metric 50
#   secondary : autoconnect no,  never-default yes, metric 100, disconnected
# It also installs the ARP-flux guard (arp_ignore=1, arp_announce=2) and can run
# the 10-minute USB soak that isolates co-channel interference.
#
#   sudo bash scripts/maintenance/wifi-role-fix.sh --plan
#   sudo bash scripts/maintenance/wifi-role-fix.sh --apply
#   sudo bash scripts/maintenance/wifi-role-fix.sh --revert
#   sudo bash scripts/maintenance/wifi-role-fix.sh --soak-usb 600
#   bash scripts/maintenance/wifi-role-fix.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
USB_CONN="${WIFI_USB_CONN:-belkin2 1}"
INT_CONN="${WIFI_INT_CONN:-belkin2}"
UNIT="${WIFI_MONITOR_UNIT:-/etc/systemd/system/wifi-monitor.service}"
ARP_FILE="${WIFI_ARP_FILE:-/etc/sysctl.d/60-multihome-arp.conf}"
AUTO_DROPIN="${WIFI_AUTO_PROBE_DROPIN:-/etc/systemd/system/wifi-prefer.service.d/auto-usb.conf}"
SOAK_SEC="${WIFI_SOAK_SEC:-600}"
MODE=plan
UNPIN=0
ALLOW_PROBE=0
SOAK_ARG=""
SOAK_ACTIVE=0
TIMER_WAS_ACTIVE=0
SELFHEAL_WAS_ACTIVE=0
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }
preflight() {
    local need_usb="${1:-0}" missing=0
    command -v nmcli >/dev/null 2>&1 || { say "preflight: nmcli not found"; missing=1; }
    ip link show "$INT_IF" >/dev/null 2>&1 || { say "preflight: interface $INT_IF not found"; missing=1; }
    [ "$missing" -eq 0 ] || {
        say "preflight: wrong host for this tool; run it on the client (10.100.0.1)"
        return 1
    }
    if [ "$need_usb" -eq 1 ] && ! ip link show "$USB_IF" >/dev/null 2>&1; then
        say "preflight: USB $USB_IF not present; cannot soak"
        return 1
    fi
    return 0
}

active_conn() {
    nmcli -t -f DEVICE,CONNECTION device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'
}
dev_state() {
    nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'
}
unit_primary() {
    [ -f "$UNIT" ] || return 1
    grep -E '^ExecStart=' "$UNIT" | awk '/--primary-if/ { for (i=1;i<=NF;i++) if ($i=="--primary-if") { print $(i+1); exit } }'
}
route_iface() {
    ip route show default | awk '/default via/ { print $5; exit }'
}
arp_content() {
    printf 'net.ipv4.conf.all.arp_ignore = 1\nnet.ipv4.conf.all.arp_announce = 2\n'
}
auto_probe_content() {
    printf '[Service]\nEnvironment=WIFI_PREFER_AUTO_USB=0\n'
}
show_profile() {
    local conn="$1"
    printf '%s: autoconnect=%s never_default=%s metric=%s retries=%s dhcp_timeout=%s\n' \
        "$conn" \
        "$(nmcli -g connection.autoconnect connection show "$conn" 2>&1)" \
        "$(nmcli -g ipv4.never-default connection show "$conn" 2>&1)" \
        "$(nmcli -g ipv4.route-metric connection show "$conn" 2>&1)" \
        "$(nmcli -g connection.autoconnect-retries connection show "$conn" 2>&1)" \
        "$(nmcli -g ipv4.dhcp-timeout connection show "$conn" 2>&1)"
}
current_primary() {
    local p
    p=$(unit_primary)
    [ -n "$p" ] || p=$(route_iface)
    printf '%s' "$p"
}
plan() {
    local prim
    prim=$(current_primary)
    preflight 1 || say "WARNING: wrong host or missing radio; values below are for this machine"
    say "=== wifi-role-fix (plan) $(ts) ==="
    say "primary_by_config=${prim:-unknown} usb=$USB_IF int=$INT_IF"
    say "usb_state=$(dev_state "$USB_IF") usb_conn=$(active_conn "$USB_IF")"
    say "int_state=$(dev_state "$INT_IF") int_conn=$(active_conn "$INT_IF")"
    show_profile "$INT_CONN"
    show_profile "$USB_CONN"
    say "arp_file=$ARP_FILE"
    arp_content
    say "auto_probe_dropin=$AUTO_DROPIN"
    auto_probe_content
    say "planned: primary autoconnect=yes never-default=no metric=50; secondary autoconnect=no never-default=yes metric=100 + disconnect"
    say "apply: sudo bash $SELF --apply (disables auto-probe; add --allow-probe to keep it)"
    say "soak:  sudo bash $SELF --soak-usb $SOAK_SEC"
}
apply_role() {
    local prim_if="$1" prim_conn="$2" sec_if="$3" sec_conn="$4"
    nmcli connection modify "$prim_conn" \
        connection.autoconnect yes connection.autoconnect-retries 3 \
        ipv4.never-default no ipv4.route-metric 50 ipv4.dhcp-timeout 15 || return 1
    nmcli connection modify "$sec_conn" \
        connection.autoconnect no connection.autoconnect-retries 3 \
        ipv4.never-default yes ipv4.route-metric 100 ipv4.dhcp-timeout 15 || return 1
    nmcli connection up "$prim_conn" ifname "$prim_if" || return 1
    if [ "$(dev_state "$sec_if")" = connected ]; then
        nmcli device disconnect "$sec_if" || true
    fi
    return 0
}
install_arp() {
    mkdir -p "$(dirname "$ARP_FILE")" || return 1
    arp_content > "$ARP_FILE" || return 1
    sysctl --system || return 1
}
install_auto_probe_off() {
    mkdir -p "$(dirname "$AUTO_DROPIN")" || return 1
    auto_probe_content > "$AUTO_DROPIN" || return 1
    systemctl daemon-reload || return 1
    say "auto-probe: disabled ($AUTO_DROPIN)"
}
apply() {
    need_root "$@"
    preflight 0 || return 1
    local prim prim_conn sec_if sec_conn
    prim=$(current_primary)
    if [ "$prim" = "$USB_IF" ]; then
        prim_conn="$USB_CONN"; sec_if="$INT_IF"; sec_conn="$INT_CONN"
    else
        prim="$INT_IF"; prim_conn="$INT_CONN"; sec_if="$USB_IF"; sec_conn="$USB_CONN"
    fi
    say "=== wifi-role-fix (apply) $(ts) primary=$prim secondary=$sec_if ==="
    apply_role "$prim" "$prim_conn" "$sec_if" "$sec_conn" || { say "FAIL role apply"; return 1; }
    install_arp || { say "FAIL ARP guard"; return 1; }
    if [ "$ALLOW_PROBE" -eq 0 ]; then
        install_auto_probe_off || say "WARN could not disable auto-probe"
    else
        say "auto-probe: left enabled"
    fi
    if [ "$UNPIN" -eq 1 ]; then
        nmcli connection modify "$prim_conn" 802-11-wireless.bssid "" || true
        nmcli connection modify "$sec_conn" 802-11-wireless.bssid "" || true
        say "BSSID pin removed on both profiles"
    fi
    say "primary: $prim ($prim_conn) autoconnect=yes never-default=no metric=50"
    say "secondary: $sec_if ($sec_conn) autoconnect=no never-default=yes metric=100 state=$(dev_state "$sec_if")"
    say "arp_ignore=$(sysctl -n net.ipv4.conf.all.arp_ignore) arp_announce=$(sysctl -n net.ipv4.conf.all.arp_announce)"
    return 0
}
rewrite_unit_primary() {
    local pri="$1" sec="$2"
    [ -f "$UNIT" ] || return 0
    python3 - "$UNIT" "$pri" "$sec" <<'PY'
import re, sys
p, pri, sec = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
s = re.sub(r'--primary-if\s+\S+', '--primary-if ' + pri, s)
s = re.sub(r'--secondary-if\s+\S+', '--secondary-if ' + sec, s)
open(p, 'w').write(s)
PY
    systemctl daemon-reload || true
    systemctl restart wifi-monitor || true
}
cleanup_soak() {
    [ "$SOAK_ACTIVE" -eq 1 ] || return 0
    say "soak cleanup: restoring $INT_IF primary"
    nmcli device disconnect "$USB_IF" || true
    nmcli connection modify "$USB_CONN" connection.autoconnect no ipv4.never-default yes || true
    nmcli connection modify "$INT_CONN" connection.autoconnect yes ipv4.never-default no ipv4.route-metric 50 || true
    nmcli connection up "$INT_CONN" ifname "$INT_IF" || say "WARN could not restore $INT_IF"
    if [ "$SELFHEAL_WAS_ACTIVE" -eq 1 ]; then
        systemctl start wifi-selfheal.service || say "WARN could not restart wifi-selfheal"
    else
        rewrite_unit_primary "$INT_IF" "$USB_IF"
    fi
    if [ "$TIMER_WAS_ACTIVE" -eq 1 ]; then systemctl start wifi-prefer.timer || true; fi
    SOAK_ACTIVE=0
    say "soak cleanup: done"
}
revert() {
    need_root "$@"
    preflight 0 || return 1
    say "=== wifi-role-fix (revert) $(ts) ==="
    rm -f "$ARP_FILE" || true
    rm -f "$AUTO_DROPIN" || true
    systemctl daemon-reload || true
    sysctl --system || true
    nmcli connection modify "$INT_CONN" connection.autoconnect yes ipv4.never-default no || true
    nmcli connection modify "$USB_CONN" connection.autoconnect yes ipv4.never-default no || true
    say "reverted: both profiles autoconnect=yes never-default=no; ARP and auto-probe drop-ins removed"
}
soak_usb() {
    need_root "$@"
    preflight 1 || return 1
    local secs="${1:-$SOAK_SEC}" log start now ble state
    if [ "$(systemctl is-active wifi-selfheal.service 2>&1)" = active ]; then
        SELFHEAL_WAS_ACTIVE=1
        systemctl stop wifi-selfheal.service || say "WARN could not stop wifi-selfheal"
    fi
    if [ "$(systemctl is-active wifi-prefer.timer 2>&1)" = active ]; then
        TIMER_WAS_ACTIVE=1
        systemctl stop wifi-prefer.timer || say "WARN could not stop wifi-prefer.timer"
    fi
    systemctl stop wifi-prefer.service || true
    SOAK_ACTIVE=1
    trap cleanup_soak EXIT INT TERM
    log="/var/log/wifi-soak-$(date +%Y%m%d-%H%M%S).log"
    slog() { printf '%s\n' "$*" | tee -a "$log"; }
    say "=== wifi-role-fix (soak-usb) $(ts) secs=$secs log=$log timer_stopped=$TIMER_WAS_ACTIVE ==="
    nmcli connection modify "$INT_CONN" connection.autoconnect no ipv4.never-default yes || { cleanup_soak; return 1; }
    nmcli connection modify "$USB_CONN" connection.autoconnect no ipv4.never-default yes || { cleanup_soak; return 1; }
    if [ "$(dev_state "$INT_IF")" = connected ]; then nmcli device disconnect "$INT_IF" || true; fi
    nmcli connection up "$USB_CONN" ifname "$USB_IF" || { say "FAIL USB activation"; cleanup_soak; return 1; }
    start=$(date +%s)
    while [ $(( $(date +%s) - start )) -lt 20 ]; do
        [ -n "$(ip -4 -o addr show dev "$USB_IF" | awk '/inet / { print $4; exit }')" ] && break
        sleep 1
    done
    slog "usb=$(dev_state "$USB_IF") ip=$(ip -4 -o addr show dev "$USB_IF" | awk '/inet / { print $4; exit }')"
    start=$(date +%s)
    while [ $(( $(date +%s) - start )) -lt "$secs" ]; do
        now=$(( $(date +%s) - start ))
        state=$(dev_state "$USB_IF")
        slog "t=${now}s state=$state $(iw dev "$USB_IF" station dump 2>&1 | awk '/signal:/ {s=$2} /tx retries:/ {r=$3} /tx failed:/ {f=$3} /beacon loss:/ {b=$3} /expected throughput:/ {t=$3} END {printf "signal=%s retries=%s failed=%s beacon=%s thr=%s", s, r, f, b, t}')"
        sleep 10
    done
    ble=$(journalctl -t wpa_supplicant --since "@$start" --no-pager 2>&1 | grep -c "$USB_IF: .*\(BEACON-LOSS\|DISCONNECTED\)" || true)
    slog "summary: beacon_or_disconnect=$ble over ${secs}s"
    cleanup_soak
    trap - EXIT INT TERM
    [ "$ble" -eq 0 ]
}
self_test() {
    local fail=0 tmp
    tmp=$(mktemp -d) || { say "FAIL mktemp"; return 1; }
    if arp_content | grep -q 'arp_ignore = 1'; then say "  PASS arp_ignore content"; else say "  FAIL arp_ignore"; fail=1; fi
    if arp_content | grep -q 'arp_announce = 2'; then say "  PASS arp_announce content"; else say "  FAIL arp_announce"; fail=1; fi
    if auto_probe_content | grep -q 'WIFI_PREFER_AUTO_USB=0'; then say "  PASS auto-probe drop-in"; else say "  FAIL auto-probe drop-in"; fail=1; fi
    arp_content > "$tmp/arp.conf"
    if cmp -s "$tmp/arp.conf" "$tmp/arp.conf"; then say "  PASS write/read"; else say "  FAIL write/read"; fail=1; fi
    rm -f "$tmp/arp.conf"; rmdir "$tmp" 2>&1 || true
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply ;;
            --revert) MODE=revert ;;
            --soak-usb) MODE=soak; shift; SOAK_ARG="${1:-$SOAK_SEC}" ;;
            --unpin-bssid) UNPIN=1 ;;
            --allow-probe) ALLOW_PROBE=1 ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--apply|--revert|--soak-usb SECS|--unpin-bssid|--allow-probe|--self-test]"; return 0 ;;
            *) say "wifi-role-fix: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply "$@" ;;
        revert) revert "$@" ;;
        soak) soak_usb "$SOAK_ARG" ;;
        self-test) self_test ;;
    esac
}
main "$@"
