#!/usr/bin/env bash
# wifi-dual-active.sh — split-second failover by keeping both radios up.
#
# Both interfaces get a default route with different metrics (b43=50, USB=100).
# The kernel uses the lower metric; `ignore_routes_with_linkdown=1` makes it
# skip a down link immediately, so the other default is used without waiting
# for NetworkManager. A repair-only linkkeeper reconnects a down link but never
# disconnects the working one.
#
#   bash scripts/maintenance/wifi-dual-active.sh --plan
#   sudo bash scripts/maintenance/wifi-dual-active.sh --apply
#   sudo bash scripts/maintenance/wifi-dual-active.sh --rollback
#   bash scripts/maintenance/wifi-dual-active.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
HERE=$(cd "$(dirname "$SELF")" && pwd)
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
INT_CONN="${WIFI_INT_CONN:-belkin2}"
USB_CONN="${WIFI_USB_CONN:-belkin2 1}"
SYSCTL_FILE="${WIFI_DUAL_SYSCTL:-/etc/sysctl.d/61-wifi-dual-active.conf}"
GATEWAY="${WIFI_GATEWAY:-192.168.4.1}"
MODE=plan
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }
iface_ip() { ip -4 -o addr show dev "$1" 2>&1 | awk '/inet / { print $4; exit }'; }
iface_state() { nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'; }

sysctl_content() {
    printf 'net.ipv4.conf.all.ignore_routes_with_linkdown = 1\n'
    printf 'net.ipv6.conf.all.ignore_routes_with_linkdown = 1\n'
    printf 'net.ipv4.conf.default.ignore_routes_with_linkdown = 1\n'
    printf 'net.ipv6.conf.default.ignore_routes_with_linkdown = 1\n'
    printf 'net.ipv4.conf.all.arp_ignore = 1\n'
    printf 'net.ipv4.conf.all.arp_announce = 2\n'
    printf 'net.ipv4.conf.default.arp_ignore = 1\n'
    printf 'net.ipv4.conf.default.arp_announce = 2\n'
}

preflight() {
    command -v nmcli >/dev/null 2>&1 || { say "preflight: nmcli not found"; return 1; }
    ip link show "$INT_IF" >/dev/null 2>&1 || {
        say "preflight: $INT_IF not found; run this on the client (10.100.0.1)"
        return 1
    }
    return 0
}

plan() {
    preflight || say "WARNING: wrong host or missing radio"
    say "=== wifi-dual-active plan $(ts) ==="
    say "int=$INT_IF state=$(iface_state "$INT_IF") ip=$(iface_ip "$INT_IF")"
    say "usb=$USB_IF state=$(iface_state "$USB_IF") ip=$(iface_ip "$USB_IF")"
    say "defaults:"; ip route show default
    say "ignore_routes_with_linkdown=$(sysctl -n net.ipv4.conf.all.ignore_routes_with_linkdown 2>&1)"
    say "planned: b43 metric 50, USB metric 100, both never-default=no/autoconnect=yes; install sysctl; stop selfheal (repair-only linkkeeper)"
    say "apply: sudo bash $SELF --apply"
}

apply() {
    need_root "$@"
    preflight || return 1
    log "dual-active: make b43 primary while USB keeps the default"
    systemctl disable --now wifi-selfheal.service 2>&1 || true
    nmcli connection modify "$INT_CONN" \
        connection.autoconnect yes connection.autoconnect-retries 0 \
        ipv4.never-default yes ipv4.route-metric 50 ipv4.dhcp-timeout 15 \
        ipv6.never-default yes ipv6.route-metric 50 || return 1
    if ! nmcli connection up "$INT_CONN" ifname "$INT_IF"; then
        log "dual-active: b43 did not connect; keeping USB only"
        nmcli connection modify "$INT_CONN" ipv4.never-default yes ipv4.route-metric 100 ipv6.never-default yes ipv6.route-metric 100 || true
        return 1
    fi
    for i in $(seq 1 20); do [ -n "$(iface_ip "$INT_IF")" ] && break; sleep 1; done
    if ! ping -I "$INT_IF" -c 5 -i 0.3 -W 1 "$GATEWAY"; then
        log "dual-active: b43 did not pass the gateway ping; keeping USB only"
        nmcli connection modify "$INT_CONN" ipv4.never-default yes ipv4.route-metric 100 ipv6.never-default yes ipv6.route-metric 100 || true
        return 1
    fi
    nmcli connection modify "$INT_CONN" ipv4.never-default no ipv4.route-metric 50 ipv6.never-default no ipv6.route-metric 50 || true
    nmcli connection up "$INT_CONN" ifname "$INT_IF" || true
    sleep 1
    if ! ip route show default 2>&1 | grep -q "dev $INT_IF"; then
        log "dual-active: default route did not move to b43; keeping USB only"
        return 1
    fi
    log "dual-active: b43 is primary; adding USB as the instant backup"
    nmcli connection modify "$USB_CONN" \
        connection.autoconnect yes connection.autoconnect-retries 0 \
        ipv4.never-default no ipv4.route-metric 100 ipv4.dhcp-timeout 15 \
        ipv6.never-default no ipv6.route-metric 100 || return 1
    if [ "$(iface_state "$USB_IF")" = connected ]; then
        nmcli connection up "$USB_CONN" ifname "$USB_IF" || log "WARN: could not reapply USB metric"
    else
        nmcli connection up "$USB_CONN" ifname "$USB_IF" || log "WARN: USB backup did not connect"
    fi
    mkdir -p "$(dirname "$SYSCTL_FILE")" || return 1
    sysctl_content > "$SYSCTL_FILE" || return 1
    sysctl --system || return 1
    log "dual-active: defaults"; ip route show default
    log "dual-active: route lookup $(ip route get 1.1.1.1 2>&1 | head -1)"
    say "VERIFY: ping -I $INT_IF -c 3 $GATEWAY; ping -I $USB_IF -c 3 $GATEWAY"
    say "VERIFY: ip route show default    # expect b43 metric 50 and USB metric 100"
    return 0
}

rollback() {
    need_root "$@"
    preflight || return 1
    log "rollback: restore b43 primary / USB standby and selfheal"
    rm -f "$SYSCTL_FILE" || true
    sysctl --system || true
    sysctl -w \
        net.ipv4.conf.all.ignore_routes_with_linkdown=0 \
        net.ipv6.conf.all.ignore_routes_with_linkdown=0 \
        net.ipv4.conf.default.ignore_routes_with_linkdown=0 \
        net.ipv6.conf.default.ignore_routes_with_linkdown=0 \
        net.ipv4.conf.all.arp_ignore=0 \
        net.ipv4.conf.all.arp_announce=0 \
        net.ipv4.conf.default.arp_ignore=0 \
        net.ipv4.conf.default.arp_announce=0 || true
    nmcli connection modify "$INT_CONN" connection.autoconnect yes ipv4.never-default no ipv4.route-metric 50 ipv6.never-default no ipv6.route-metric 50 || true
    nmcli connection modify "$USB_CONN" connection.autoconnect no ipv4.never-default yes ipv4.route-metric 100 ipv6.never-default yes ipv6.route-metric 100 || true
    nmcli device disconnect "$USB_IF" || true
    systemctl enable --now wifi-selfheal.service 2>&1 || true
    log "rollback: done"
}

self_test() {
    local fail=0
    if sysctl_content | grep -q 'ignore_routes_with_linkdown = 1'; then say "  PASS sysctl content"; else say "  FAIL sysctl content"; fail=1; fi
    if sysctl_content | grep -q 'arp_announce = 2'; then say "  PASS arp content"; else say "  FAIL arp content"; fail=1; fi
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply ;;
            --rollback) MODE=rollback ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--apply|--rollback|--self-test]"; return 0 ;;
            *) say "wifi-dual-active: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply "$@" ;;
        rollback) rollback "$@" ;;
        self-test) self_test ;;
    esac
}
main "$@"
