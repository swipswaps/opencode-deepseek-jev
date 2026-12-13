#!/usr/bin/env bash
# wifi-deploy.sh — install the WiFi toolchain on the client and optionally run
# the 20 MHz and DMA firmware soaks, detached from the SSH session.
#
# This is the single entry point. It is self-locating, dry-run by default,
# refuses the wrong host, installs from sibling files (same directory), and
# prints a verification line.
#
#   bash scripts/maintenance/wifi-deploy.sh --dry-run
#   sudo bash scripts/maintenance/wifi-deploy.sh --apply
#   sudo bash scripts/maintenance/wifi-deploy.sh --apply --test
#   bash scripts/maintenance/wifi-deploy.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
HERE=$(cd "$(dirname "$SELF")" && pwd)
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
MODE=dry-run
TEST=0
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }

preflight() {
    local missing=0 i
    command -v nmcli >/dev/null 2>&1 || { say "preflight: nmcli not found"; missing=1; }
    for i in "$INT_IF" "$USB_IF"; do
        ip link show "$i" >/dev/null 2>&1 || { say "preflight: interface $i not found"; missing=1; }
    done
    [ "$missing" -eq 0 ] || {
        say "preflight: wrong host; run this on the client (10.100.0.1)"
        return 1
    }
    return 0
}
telemetry() {
    say "host=$(hostname) user=$(id -un) here=$HERE"
    say "selfheal=$(systemctl is-active wifi-selfheal 2>&1) decisive=$(systemctl is-enabled wifi-selfheal 2>&1)"
    say "int=$INT_IF state=$(nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$INT_IF" '$1==d{print $2;exit}')"
    say "usb=$USB_IF state=$(nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$USB_IF" '$1==d{print $2;exit}')"
    say "fw40=$(cat /sys/module/cfg80211/parameters/cfg80211_disable_40mhz_24ghz 2>&1)"
}
install_one() {
    local src="$1" dst="$2"
    [ -f "$HERE/$src" ] || { say "missing payload: $HERE/$src"; return 1; }
    if [ "$MODE" = dry-run ]; then
        say "dry-run: install -m 0755 $HERE/$src /usr/local/sbin/$dst"
        return 0
    fi
    install -m 0755 "$HERE/$src" "/usr/local/sbin/$dst" || return 1
    say "installed /usr/local/sbin/$dst"
}
apply() {
    need_root "$@"
    preflight || return 1
    telemetry
    install_one wifi-selfheal.sh wifi-selfheal || return 1
    install_one wifi-role-fix.sh wifi-role-fix || return 1
    install_one wifi-usb-recover.sh wifi-usb-recover || return 1
    install_one wifi-prefer.sh wifi-prefer || return 1
    if [ -f /etc/systemd/system/wifi-selfheal.service ]; then
        systemctl daemon-reload || return 1
        systemctl restart wifi-selfheal.service || return 1
        say "restarted wifi-selfheal.service"
    else
        bash /usr/local/sbin/wifi-selfheal --install || return 1
    fi
    if [ "$TEST" -eq 1 ]; then
        systemd-run --unit=wifi-fw20 --collect /usr/local/sbin/wifi-usb-recover --test-20mhz 300 || say "WARN: could not start wifi-fw20"
        systemd-run --unit=wifi-fwdma --collect /usr/local/sbin/wifi-usb-recover --test-dma 300 || say "WARN: could not start wifi-fwdma"
        say "tests launched: journalctl -u wifi-fw20 -u wifi-fwdma"
    fi
    say "verify: systemctl status wifi-selfheal --no-pager"
    say "verify: sha256sum /usr/local/sbin/wifi-selfheal /usr/local/sbin/wifi-role-fix /usr/local/sbin/wifi-usb-recover"
}
self_test() {
    local fail=0 f
    for f in wifi-selfheal.sh wifi-role-fix.sh wifi-usb-recover.sh wifi-prefer.sh; do
        if [ -f "$HERE/$f" ]; then say "  PASS payload $f"; else say "  FAIL payload $f"; fail=1; fi
    done
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --dry-run) MODE=dry-run ;;
            --apply) MODE=apply ;;
            --test) TEST=1 ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--dry-run|--apply [--test]|--self-test]"; return 0 ;;
            *) say "wifi-deploy: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        dry-run) preflight || return 1; telemetry; install_one wifi-selfheal.sh wifi-selfheal; install_one wifi-role-fix.sh wifi-role-fix; install_one wifi-usb-recover.sh wifi-usb-recover; install_one wifi-prefer.sh wifi-prefer; say "dry-run: no changes; run with --apply" ;;
        apply) apply "$@" ;;
        self-test) self_test ;;
    esac
}
main "$@"
