#!/usr/bin/env bash
# wifi-usb-recover.sh — recover the RTL8188ETV USB radio without a reboot.
#
# The driver/device can drop off the 802.11 link or the USB bus. Recovery is
# layered and reversible:
#   1. --reset-usb     usbreset the 0bda:0179 device (re-enumerates, keeps NM)
#   2. --reload-driver stop NM, modprobe -r/-i rtl8xxxu, start NM
#   3. --recover       try reset, wait for the interface, then connection up
#   4. --check         timer-safe: only acts when the USB is the active primary
#   5. --install       opt-in systemd timer that runs --check every 2 minutes
#
#   sudo bash scripts/maintenance/wifi-usb-recover.sh --plan
#   sudo bash scripts/maintenance/wifi-usb-recover.sh --reset-usb
#   sudo bash scripts/maintenance/wifi-usb-recover.sh --reload-driver
#   sudo bash scripts/maintenance/wifi-usb-recover.sh --recover
#   sudo bash scripts/maintenance/wifi-usb-recover.sh --install
#   bash scripts/maintenance/wifi-usb-recover.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
USB_IF="${WIFI_USB_IF:-wlp0s20u2}"
USB_CONN="${WIFI_USB_CONN:-belkin2 1}"
INT_IF="${WIFI_INT_IF:-wlp2s0b1}"
INT_CONN="${WIFI_INT_CONN:-belkin2}"
UNIT="${WIFI_MONITOR_UNIT:-/etc/systemd/system/wifi-monitor.service}"
DRIVER="${WIFI_USB_DRIVER:-rtl8xxxu}"
VENDOR="${WIFI_USB_VENDOR:-0bda}"
PRODUCT="${WIFI_USB_PRODUCT:-0179}"
LOG="${WIFI_USB_RECOVER_LOG:-/var/log/wifi-usb-recover.log}"
MODE=plan
say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "$@"; }

sysfs_dev() {
    local d
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor" 2>&1)" = "$VENDOR" ] || continue
        [ "$(cat "$d/idProduct" 2>&1)" = "$PRODUCT" ] || continue
        printf '%s' "$d"; return 0
    done
    return 1
}
dev_path_from_sysfs() {
    local d="$1" bus dev
    [ -n "$d" ] || return 1
    bus=$(cat "$d/busnum" 2>&1) || return 1
    dev=$(cat "$d/devnum" 2>&1) || return 1
    printf '/dev/bus/usb/%03d/%03d' "$bus" "$dev"
}
iface_state() { nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'; }
active_conn() { nmcli -t -f DEVICE,CONNECTION device status 2>&1 | awk -F: -v d="$1" '$1==d { print $2; exit }'; }
unit_primary() {
    [ -f "$UNIT" ] || return 1
    grep -E '^ExecStart=' "$UNIT" | awk '/--primary-if/ { for (i=1;i<=NF;i++) if ($i=="--primary-if") { print $(i+1); exit } }'
}
require_usb() { sysfs_dev >/dev/null || { log "USB device ${VENDOR}:${PRODUCT} is absent from the bus"; return 1; }; }
reset_usb() {
    local d dev
    d=$(sysfs_dev) || { log "USB absent; cannot reset"; return 1; }
    dev=$(dev_path_from_sysfs "$d") || { log "cannot derive device path"; return 1; }
    log "usbreset $dev ($d)"
    usbreset "$dev" || return 1
    sleep 3
    return 0
}
reload_driver() {
    log "stopping NetworkManager for ${DRIVER} reload"
    systemctl stop NetworkManager || return 1
    modprobe -r "$DRIVER" || log "WARN modprobe -r $DRIVER failed (in use); continuing"
    modprobe "$DRIVER" || { systemctl start NetworkManager; log "FAIL modprobe $DRIVER"; return 1; }
    systemctl start NetworkManager || return 1
    sleep 3
    return 0
}
activate_usb() {
    nmcli connection up "$USB_CONN" ifname "$USB_IF" || nmcli device connect "$USB_IF" || return 1
    sleep 2
    [ "$(iface_state "$USB_IF")" = connected ]
}
recover() {
    need_root "$@"
    log "=== wifi-usb-recover (recover) state=$(iface_state "$USB_IF") primary=$(unit_primary) ==="
    if reset_usb; then
        if m="$(nmcli -t -f DEVICE,STATE device status 2>&1)" && printf '%s\n' "$m" | grep -q "^${USB_IF}:"; then
            activate_usb && { log "recovered after usbreset"; return 0; }
        fi
    fi
    log "usbreset did not restore the interface; reloading ${DRIVER}"
    reload_driver || return 1
    activate_usb && { log "recovered after driver reload"; return 0; }
    log "FAIL USB did not return; check power/port or hardware"
    return 1
}
check() {
    need_root "$@"
    local primary
    primary=$(unit_primary)
    [ "$primary" = "$USB_IF" ] || { log "check: USB is not primary (primary=${primary:-unknown}); no action"; return 0; }
    if [ "$(iface_state "$USB_IF")" = connected ]; then
        log "check: USB primary is connected; no action"; return 0
    fi
    log "check: USB primary is down; attempting recover"
    recover "$@"
}
plan() {
    local d dev primary
    d=$(sysfs_dev) || d=""
    dev=""
    [ -n "$d" ] && dev=$(dev_path_from_sysfs "$d")
    primary=$(unit_primary)
    say "=== wifi-usb-recover (plan) $(ts) ==="
    say "usb_if=$USB_IF conn=$USB_CONN state=$(iface_state "$USB_IF") active_conn=$(active_conn "$USB_IF")"
    say "sysfs=${d:-absent} dev=${dev:-none} authorized=$([ -n "$d" ] && cat "$d/authorized" 2>&1 || echo na)"
    say "driver=$(lsmod 2>&1 | awk -v m="$DRIVER" '$1==m { print $1" "$3; exit }')"
    say "monitor_primary=${primary:-unknown}"
    say "commands: --reset-usb | --reload-driver | --recover | --install"
}
install_timer() {
    need_root "$@"
    local svc=/etc/systemd/system/wifi-usb-recover.service
    local tim=/etc/systemd/system/wifi-usb-recover.timer
    install -m 0755 "$SELF" /usr/local/sbin/wifi-usb-recover || return 1
    cat > "$svc" <<EOF
[Unit]
Description=Recover the RTL8188ETV USB WiFi if it is the primary and down

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/wifi-usb-recover --check
EOF
    cat > "$tim" <<EOF
[Unit]
Description=Run wifi-usb-recover every 2 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload || return 1
    systemctl enable --now wifi-usb-recover.timer || return 1
    log "installed and started wifi-usb-recover.timer"
}
self_test() {
    local fail=0 d
    if [ "$(printf '/dev/bus/usb/%03d/%03d' 2 7)" = "/dev/bus/usb/002/007" ]; then
        say "  PASS device path format"
    else
        say "  FAIL device path format"; fail=1
    fi
    d=$(sysfs_dev) || d=""
    if [ -n "$d" ]; then say "  PASS found ${VENDOR}:${PRODUCT} at $d"; else say "  SKIP ${VENDOR}:${PRODUCT} not present"; fi
    if command -v usbreset >/dev/null 2>&1; then say "  PASS usbreset present"; else say "  SKIP usbreset not installed"; fi
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --reset-usb) MODE=reset ;;
            --reload-driver) MODE=reload ;;
            --recover) MODE=recover ;;
            --check) MODE=check ;;
            --install) MODE=install ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--reset-usb|--reload-driver|--recover|--check|--install|--self-test]"; return 0 ;;
            *) say "wifi-usb-recover: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        reset) need_root "$@"; require_usb && reset_usb && activate_usb ;;
        reload) need_root "$@"; reload_driver && activate_usb ;;
        recover) recover "$@" ;;
        check) check "$@" ;;
        install) install_timer "$@" ;;
        self-test) self_test ;;
    esac
}
main "$@"
