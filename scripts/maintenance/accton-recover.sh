#!/usr/bin/env bash
# accton-recover.sh — keep the lighthouse Accton USB radio recoverable.
#
# Run on the lighthouse as root:
#   ssh 10.100.0.1 'sudo -n bash -s -- --once' < scripts/maintenance/accton-recover.sh
#   ssh 10.100.0.1 'sudo -n bash -s -- --install' < scripts/maintenance/accton-recover.sh
#   ssh 10.100.0.1 'sudo -n bash -s -- --fix-monitor' < scripts/maintenance/accton-recover.sh
#
# --once: if the Accton (083a:4505 / wlp0s20u1) is enumerated but missing or
#         disconnected, try nmcli connect, usbreset, then driver reload.
#         If the USB device is absent from the bus, reports physical replug.
# --hard-reset: unbind/bind the xHCI PCI controller (0000:00:14.0) when the
#         xHCI buses have no non-root USB devices, then retry recovery.
# --fix-monitor: back up wifi-monitor.service and replace its stale
#         --secondary-if wlp0s20u2 with wlp0s20u1; reload/restart the unit.
# --install: --fix-monitor + copy self to /usr/local/sbin and enable a 60s timer.
# --uninstall: remove the timer/service.
# --self-test: offline fixture test.
#
# Constraints: no sed, no 2>/dev/null, no set -e, no rm -rf, printf only,
#   main() wrapper. Exit 0 ok, 1 failure, 2 usage.
set -o pipefail

IFACE="${ACCTON_IFACE:-wlp0s20u1}"
PROFILE="${ACCTON_PROFILE:-belkin2 1}"
VENDOR="${ACCTON_VENDOR:-083a}"
PRODUCT="${ACCTON_PRODUCT:-4505}"
DRIVER="${ACCTON_DRIVER:-zd1211rw}"
PRIMARY_IF="${ACCTON_PRIMARY_IF:-wlp2s0b1}"
MONITOR_UNIT="${ACCTON_MONITOR_UNIT:-/etc/systemd/system/wifi-monitor.service}"
LOG="${ACCTON_RECOVER_LOG:-/var/log/accton-recover.log}"
USB_SYSFS_DIR="${ACCTON_USB_SYSFS_DIR:-/sys/bus/usb/devices}"
XHCI_PCI="${ACCTON_XHCI_PCI:-0000:00:14.0}"
RATE_LIST="${ACCTON_RATE_LIST:-1 2 5.5 11 6 9 12}"
RATE_DISP="${ACCTON_RATE_DISP:-/etc/NetworkManager/dispatcher.d/90-accton-ratecap}"
MODE="once"

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { printf '[%s] %s\n' "$(ts)" "$*" | tee -a "$LOG"; }
usage() { say "usage: $0 [--once|--hard-reset|--fix-monitor|--ratecap|--install|--uninstall|--self-test]"; }

need_root() {
    [ "$(id -u)" -eq 0 ] || { say "FAIL: run as root on the lighthouse"; return 2; }
}

sysfs_device() {
    local d
    for d in "$USB_SYSFS_DIR"/*; do
        [ -f "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor" 2>&1)" = "$VENDOR" ] || continue
        [ "$(cat "$d/idProduct" 2>&1)" = "$PRODUCT" ] || continue
        printf '%s' "$d"
        return 0
    done
    return 1
}

usb_dev_node() {
    local d="$1" bus dev
    [ -n "$d" ] || return 1
    bus=$(cat "$d/busnum" 2>&1) || return 1
    dev=$(cat "$d/devnum" 2>&1) || return 1
    printf '/dev/bus/usb/%03d/%03d' "$bus" "$dev"
}

iface_state() {
    nmcli -t -f DEVICE,STATE device status 2>&1 | awk -F: -v d="$IFACE" '$1==d { print $2; exit }'
}

iface_exists() { [ -d "/sys/class/net/$IFACE" ]; }

try_connect() {
    log "trying nmcli device connect $IFACE"
    timeout 12 nmcli device connect "$IFACE" >> "$LOG" 2>&1 || true
    local i
    for i in $(seq 1 12); do
        [ "$(iface_state)" = "connected" ] && { log "connected $IFACE"; return 0; }
        sleep 0.5
    done
    return 1
}

try_usbreset() {
    local d dev
    d="$(sysfs_device)" || { log "USB device $VENDOR:$PRODUCT not enumerated"; return 1; }
    dev="$(usb_dev_node "$d")" || { log "cannot derive USB device node for $d"; return 1; }
    if ! command -v usbreset >/dev/null; then
        log "usbreset missing; skipping USB reset"
        return 1
    fi
    log "usbreset $dev ($d)"
    usbreset "$dev" >> "$LOG" 2>&1 || { log "usbreset failed"; return 1; }
    sleep 3
    iface_exists || return 1
    return 0
}

try_reload_driver() {
    log "reloading driver $DRIVER"
    if modprobe -r "$DRIVER" >> "$LOG" 2>&1; then
        modprobe "$DRIVER" >> "$LOG" 2>&1 || { log "modprobe $DRIVER failed"; return 1; }
    else
        log "modprobe -r $DRIVER failed (in use)"
        return 1
    fi
    local i
    for i in $(seq 1 12); do
        iface_exists && return 0
        sleep 0.5
    done
    return 1
}

hard_reset_xhci() {
    local base="/sys/bus/pci/drivers/xhci_hcd"
    local d bus p others="" buses=() target=""
    target="$(sysfs_device)" || target=""
    if [ -n "$target" ]; then
        log "Accton enumerated at $target; xhci hard reset not needed"
        return 0
    fi
    if [ ! -d "$base/$XHCI_PCI" ]; then
        log "xhci controller $XHCI_PCI not bound to xhci_hcd"
        return 1
    fi
    for d in /sys/bus/usb/devices/usb*; do
        [ -f "$d/product" ] || continue
        if grep -q "xHCI" "$d/product" 2>&1; then
            bus=$(cat "$d/busnum" 2>&1) || continue
            buses+=("$bus")
        fi
    done
    if [ "${#buses[@]}" -eq 0 ]; then
        log "no xHCI root hubs found"
        return 1
    fi
    for bus in "${buses[@]}"; do
        for p in /sys/bus/usb/devices/"$bus"-*; do
            [ -e "$p" ] || continue
            case "${p##*/}" in
                "$bus"-0:*) continue ;;
            esac
            others="${p##*/}"
            break 2
        done
    done
    if [ -n "$others" ]; then
        log "refusing xhci hard reset: other USB device present ($others)"
        return 1
    fi
    log "hard reset xhci $XHCI_PCI (unbind/bind)"
    if ! printf '%s\n' "$XHCI_PCI" > "$base/unbind"; then
        log "xhci unbind failed"
        return 1
    fi
    sleep 2
    if ! printf '%s\n' "$XHCI_PCI" > "$base/bind"; then
        log "xhci bind failed"
        return 1
    fi
    sleep 4
    return 0
}

apply_ratecap() {
    if ! iface_exists; then
        log "rate cap skipped: $IFACE absent"
        return 1
    fi
    log "applying Accton rate cap: legacy-2.4 $RATE_LIST"
    if iw dev "$IFACE" set bitrates legacy-2.4 $RATE_LIST >> "$LOG" 2>&1; then
        log "rate cap applied on $IFACE"
        return 0
    fi
    log "rate cap apply failed on $IFACE"
    return 1
}

install_ratecap() {
    if ! command -v iw >/dev/null; then
        log "iw missing; cannot install rate cap dispatcher"
        return 1
    fi
    mkdir -p "${RATE_DISP%/*}" || return 1
    printf '%s\n' \
        '#!/usr/bin/env bash' \
        'set -u' \
        "IFACE='$IFACE'" \
        "RATES='$RATE_LIST'" \
        'if [ "${1:-}" = "$IFACE" ] && [ "${2:-}" = "up" ]; then' \
        '    iw dev "$IFACE" set bitrates legacy-2.4 $RATES >> /var/log/accton-recover.log 2>&1 || true' \
        'fi' > "$RATE_DISP" || return 1
    chmod 0755 "$RATE_DISP" || return 1
    log "installed rate cap dispatcher $RATE_DISP (legacy-2.4 $RATE_LIST)"
    return 0
}

uninstall_ratecap() {
    rm -f "$RATE_DISP"
    log "removed rate cap dispatcher $RATE_DISP"
    if iface_exists; then
        iw dev "$IFACE" set bitrates >> "$LOG" 2>&1 || true
    fi
    return 0
}

recover_once() {
    local dev=""
    dev="$(sysfs_device)" || dev=""
    if [ "$(iface_state)" = "connected" ]; then
        log "ok: $IFACE already connected (usb=${dev:-absent})"
        return 0
    fi
    if [ -n "$dev" ]; then
        log "device enumerated at $dev; iface=$IFACE state=$(iface_state)"
        if iface_exists; then
            if try_connect; then apply_ratecap || true; return 0; fi
        fi
        try_usbreset || true
        if iface_exists; then
            if try_connect; then apply_ratecap || true; return 0; fi
        fi
        try_reload_driver || true
        if iface_exists; then
            if try_connect; then apply_ratecap || true; return 0; fi
        fi
        log "FAIL: $IFACE still not connected after usbreset/driver reload"
        return 1
    fi
    log "FAIL: Accton USB $VENDOR:$PRODUCT absent from the bus; physical unplug/replug required"
    return 1
}

fix_monitor() {
    [ -f "$MONITOR_UNIT" ] || { log "monitor unit missing: $MONITOR_UNIT"; return 0; }
    local bak="${MONITOR_UNIT}.bak.$(date +%s)"
    cp -p "$MONITOR_UNIT" "$bak" || { log "backup failed: $bak"; return 1; }
    python3 - "$MONITOR_UNIT" "$IFACE" <<'PY'
import re, sys
path, iface = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
new = re.sub(r"--secondary-if\s+\S+", "--secondary-if " + iface, text)
if new == text:
    print("unchanged")
else:
    open(path, "w", encoding="utf-8").write(new)
    print("updated")
PY
    systemctl daemon-reload || true
    systemctl restart wifi-monitor.service >> "$LOG" 2>&1 || true
    log "monitor unit secondary-if set to $IFACE (backup $bak); wifi-monitor=$(systemctl is-active wifi-monitor.service 2>&1)"
    return 0
}

install_timer() {
    local svc=/etc/systemd/system/accton-recover.service
    local tim=/etc/systemd/system/accton-recover.timer
    if [ ! -f "$SELF" ] || [ "${SELF##*/}" = "bash" ] || [ "${SELF##*/}" = "sh" ]; then
        log "FAIL: --install must run from the script file (scp it first), not stdin"
        return 2
    fi
    install -m 0755 "$SELF" /usr/local/sbin/accton-recover.sh || return 1
    printf '%s\n' \
        '[Unit]' \
        'Description=Recover Accton USB Wi-Fi if enumerated and disconnected' \
        'After=NetworkManager.service' \
        '' \
        '[Service]' \
        'Type=oneshot' \
        'ExecStart=/usr/local/sbin/accton-recover.sh --once' > "$svc" || return 1
    printf '%s\n' \
        '[Unit]' \
        'Description=Run Accton recovery check every 60s' \
        '' \
        '[Timer]' \
        'OnBootSec=45s' \
        'OnUnitActiveSec=60s' \
        'AccuracySec=5s' \
        'Persistent=false' \
        '' \
        '[Install]' \
        'WantedBy=timers.target' > "$tim" || return 1
    systemctl daemon-reload || return 1
    systemctl enable --now accton-recover.timer || return 1
    install_ratecap || true
    if [ "$(iface_state)" = "connected" ]; then apply_ratecap || true; fi
    log "installed accton-recover.timer; state=$(systemctl is-active accton-recover.timer 2>&1)"
    return 0
}

uninstall_timer() {
    systemctl disable --now accton-recover.timer 2>&1 || true
    rm -f /etc/systemd/system/accton-recover.service /etc/systemd/system/accton-recover.timer
    systemctl daemon-reload || true
    uninstall_ratecap
    log "removed accton-recover timer/service"
    return 0
}

self_test() {
    local tmp fail=0 saved found
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/accton-recover.XXXXXX") || { say "FAIL mktemp"; return 1; }
    mkdir -p "$tmp/2-1"
    printf '083a\n' > "$tmp/2-1/idVendor"
    printf '4505\n' > "$tmp/2-1/idProduct"
    printf '2\n' > "$tmp/2-1/busnum"
    printf '15\n' > "$tmp/2-1/devnum"
    saved="$USB_SYSFS_DIR"
    USB_SYSFS_DIR="$tmp"
    found="$(sysfs_device)" || found=""
    if [ "${found##*/}" = "2-1" ]; then say "  PASS find USB device fixture"; else say "  FAIL find USB device fixture: $found"; fail=1; fi
    if [ "$(usb_dev_node "$found")" = "/dev/bus/usb/002/015" ]; then say "  PASS dev node format"; else say "  FAIL dev node format"; fail=1; fi
    USB_SYSFS_DIR="$saved"
    rm -f "$tmp/2-1/idVendor" "$tmp/2-1/idProduct" "$tmp/2-1/busnum" "$tmp/2-1/devnum"
    rmdir "$tmp/2-1" "$tmp" 2>&1 || true
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}

SELF=$(readlink -f "$0")
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --once) MODE=once ;;
            --hard-reset) MODE=hardreset ;;
            --ratecap) MODE=ratecap ;;
            --install) MODE=install ;;
            --uninstall) MODE=uninstall ;;
            --fix-monitor) MODE=fixmonitor ;;
            --self-test) MODE=selftest ;;
            -h|--help) usage; return 0 ;;
            *) say "FAIL: unknown argument: $1"; usage; return 2 ;;
        esac
        shift
    done
    if [ "$MODE" = "selftest" ]; then self_test; return $?; fi
    need_root || return $?
    case "$MODE" in
        once) recover_once ;;
        hardreset) hard_reset_xhci; sleep 2; recover_once ;;
        ratecap) apply_ratecap ;;
        fixmonitor) fix_monitor ;;
        install) fix_monitor; install_timer ;;
        uninstall) uninstall_timer ;;
    esac
}

main "$@"
