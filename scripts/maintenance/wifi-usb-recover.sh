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
FW40="${WIFI_FW40:-/sys/module/cfg80211/parameters/cfg80211_disable_40mhz_24ghz}"
MODPROBE_FILE="${WIFI_RTL8_MODPROBE:-/etc/modprobe.d/rtl8xxxu-test.conf}"
FW_SECS="${WIFI_FW_SECS:-300}"
FW_LOCK="${WIFI_FW_LOCK:-/tmp/wifi-fwtest.lock}"
FW_LOCKED=0
MODE=plan
KEEP=0
ORIG_ARGS=("$@")
say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }
preflight() {
    local missing=0
    command -v nmcli >/dev/null 2>&1 || { say "preflight: nmcli not found"; missing=1; }
    ip link show "$INT_IF" >/dev/null 2>&1 || { say "preflight: $INT_IF not found"; missing=1; }
    [ "$missing" -eq 0 ] || {
        say "preflight: wrong host for this tool; run it on the client (10.100.0.1)"
        return 1
    }
    return 0
}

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
lock_fw() {
    [ "$FW_LOCKED" -eq 1 ] && return 0
    command -v flock >/dev/null 2>&1 || { FW_LOCKED=1; return 0; }
    exec 8>"$FW_LOCK" || return 0
    flock -n 8 || { log "another firmware test is running; refusing to race"; return 1; }
    FW_LOCKED=1
    return 0
}
b43_ok() {
    iw dev "$INT_IF" link 2>&1 | grep -q 'Connected to' &&
        [ -n "$(ip -4 -o addr show dev "$INT_IF" 2>&1 | awk '/inet / { print $4; exit }')" ] &&
        ip route show default 2>&1 | grep -q "dev $INT_IF"
}
standby_soak() { # keep INT primary; test USB as a no-default standby
    local secs="${1:-$FW_SECS}" start now ble state sig i
    b43_ok || { log "standby soak: $INT_IF is not healthy; refusing to touch the working link"; return 1; }
    log "standby soak: keeping $INT_IF primary; USB gets ipv4.never-default=yes"
    nmcli connection modify "$USB_CONN" connection.autoconnect no ipv4.never-default yes || return 1
    nmcli connection up "$USB_CONN" ifname "$USB_IF" || { log "standby soak: USB activation failed"; return 1; }
    for i in $(seq 1 20); do
        [ -n "$(ip -4 -o addr show dev "$USB_IF" 2>&1 | awk '/inet / { print $4; exit }')" ] && break
        sleep 1
    done
    start=$(date +%s)
    while [ $(( $(date +%s) - start )) -lt "$secs" ]; do
        now=$(( $(date +%s) - start ))
        state=$(iface_state "$USB_IF")
        sig=$(iw dev "$USB_IF" station dump 2>&1 | awk '/signal:/ { print $2; exit }')
        log "standby t=${now}s state=$state signal=${sig:-na} b43=$(b43_ok && echo ok || echo bad)"
        if ! b43_ok; then
            log "standby soak: $INT_IF lost health; stopping and restoring it"
            nmcli device disconnect "$USB_IF" || true
            nmcli connection up "$INT_CONN" ifname "$INT_IF" || true
            return 1
        fi
        sleep 10
    done
    ble=$(journalctl -t wpa_supplicant --since "@$start" --no-pager 2>&1 | grep -c "$USB_IF: .*\(BEACON-LOSS\|DISCONNECTED\)" || true)
    log "standby summary: beacon_or_disconnect=$ble over ${secs}s"
    nmcli device disconnect "$USB_IF" || true
    nmcli connection modify "$USB_CONN" connection.autoconnect no ipv4.never-default yes || true
    b43_ok || { log "standby soak: restoring $INT_IF"; nmcli connection up "$INT_CONN" ifname "$INT_IF" || true; }
    [ "$ble" -eq 0 ]
}
dma_content() { printf 'options rtl8xxxu dma_aggregation=0\n'; }
test_20mhz() {
    need_root "$@"
    preflight || return 1
    lock_fw || return 1
    local secs="${1:-$FW_SECS}" orig rc
    ip link show "$USB_IF" >/dev/null 2>&1 || { log "USB $USB_IF not present; cannot soak"; return 1; }
    [ -w "$FW40" ] || { log "cannot write $FW40 (need root or module parameter absent)"; return 1; }
    orig=$(cat "$FW40")
    log "40MHz test: $FW40 $orig -> Y; soak=${secs}s"
    echo Y > "$FW40" || return 1
    standby_soak "$secs"; rc=$?
    if [ "$KEEP" -eq 0 ]; then echo "$orig" > "$FW40" || log "WARN could not restore $FW40"; fi
    log "40MHz test: $([ "$rc" -eq 0 ] && echo PASS || echo FAIL) secs=$secs keep=$KEEP"
    return "$rc"
}
test_dma() {
    need_root "$@"
    preflight || return 1
    lock_fw || return 1
    local secs="${1:-$FW_SECS}" rc i
    b43_ok || { log "dma test: $INT_IF is not healthy; refusing to reload the driver"; return 1; }
    nmcli device disconnect "$USB_IF" || true
    dma_content > "$MODPROBE_FILE" || { log "cannot write $MODPROBE_FILE"; return 1; }
    if ! modprobe -r "$DRIVER"; then
        log "modprobe -r $DRIVER failed (in use); removing test file"
        rm -f "$MODPROBE_FILE"
        return 1
    fi
    if ! modprobe "$DRIVER"; then
        log "modprobe $DRIVER failed; removing test file"
        rm -f "$MODPROBE_FILE"
        return 1
    fi
    for i in $(seq 1 20); do
        ip link show "$USB_IF" >/dev/null 2>&1 && break
        sleep 1
    done
    if ! ip link show "$USB_IF" >/dev/null 2>&1; then
        log "USB $USB_IF did not reappear after modprobe; reverting"
        rm -f "$MODPROBE_FILE"
        modprobe -r "$DRIVER" || true
        modprobe "$DRIVER" || true
        return 1
    fi
    log "dma test: dma_aggregation=0; standby soak=${secs}s"
    standby_soak "$secs"; rc=$?
    if [ "$KEEP" -eq 0 ]; then
        rm -f "$MODPROBE_FILE"
        modprobe -r "$DRIVER" || true
        modprobe "$DRIVER" || true
        log "dma test: reverted to module defaults"
    fi
    log "dma test: $([ "$rc" -eq 0 ] && echo PASS || echo FAIL) secs=$secs keep=$KEEP"
    return "$rc"
}
revert_fw() {
    need_root "$@"
    rm -f "$MODPROBE_FILE" || true
    modprobe -r "$DRIVER" || true
    modprobe "$DRIVER" || true
    if [ -w "$FW40" ]; then echo N > "$FW40" || true; fi
    if [ -f /etc/systemd/system/wifi-selfheal.service ]; then
        systemctl start wifi-selfheal.service 2>&1 || true
    fi
    log "reverted firmware/driver test settings"
}
test_all() {
    need_root "$@"
    preflight || return 1
    lock_fw || return 1
    local secs="${1:-$FW_SECS}" r20 rdma
    if ! b43_ok; then
        if [ -x /usr/local/sbin/wifi-selfheal ]; then
            /usr/local/sbin/wifi-selfheal --failback || {
                log "test-all: cannot promote $INT_IF; refusing to disturb the current primary"
                return 1
            }
        else
            log "test-all: $INT_IF not healthy and wifi-selfheal absent; refusing"
            return 1
        fi
    fi
    log "test-all: 20MHz first (${secs}s)"
    test_20mhz "$secs"; r20=$?
    log "test-all: 20MHz rc=$r20"
    log "test-all: DMA second (${secs}s)"
    test_dma "$secs"; rdma=$?
    log "test-all: DMA rc=$rdma"
    [ "$r20" -eq 0 ] && [ "$rdma" -eq 0 ]
}
recover() {
    need_root "$@"
    preflight || return 1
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
    preflight || say "WARNING: wrong host or missing radio; values below are for this machine"
    say "=== wifi-usb-recover (plan) $(ts) ==="
    say "usb_if=$USB_IF conn=$USB_CONN state=$(iface_state "$USB_IF") active_conn=$(active_conn "$USB_IF")"
    say "sysfs=${d:-absent} dev=${dev:-none} authorized=$([ -n "$d" ] && cat "$d/authorized" 2>&1 || echo na)"
    say "driver=$(lsmod 2>&1 | awk -v m="$DRIVER" '$1==m { print $1" "$3; exit }')"
    say "monitor_primary=${primary:-unknown}"
    say "fw40=$FW40 value=$(cat "$FW40" 2>&1)"
    say "rtl8_modprobe=$MODPROBE_FILE exists=$([ -f "$MODPROBE_FILE" ] && echo yes || echo no)"
    say "rtl8_parms=$(modinfo "$DRIVER" 2>&1 | grep '^parm:' | tr '\n' ' ')"
    say "firmware=$(find /lib/firmware -iname '*8188*' 2>&1 | tr '\n' ' ')"
    say "commands: --reset-usb | --reload-driver | --recover | --test-20mhz SECS | --test-dma SECS | --revert-fw | --install"
}
install_timer() {
    need_root "$@"
    preflight || return 1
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
    if dma_content | grep -q 'dma_aggregation=0'; then say "  PASS dma test file"; else say "  FAIL dma test file"; fail=1; fi
    if [ -e "$FW40" ]; then say "  PASS fw40 parameter present ($(cat "$FW40" 2>&1))"; else say "  SKIP fw40 parameter absent"; fi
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
            --test-20mhz) MODE=fw20; shift; FW_SECS="${1:-$FW_SECS}" ;;
            --test-dma) MODE=fwdma; shift; FW_SECS="${1:-$FW_SECS}" ;;
            --test-all) MODE=fwall; shift; FW_SECS="${1:-$FW_SECS}" ;;
            --revert-fw) MODE=fwrevert ;;
            --keep) KEEP=1 ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--reset-usb|--reload-driver|--recover|--check|--test-20mhz SECS|--test-dma SECS|--test-all SECS|--revert-fw|--keep|--install|--self-test]"; return 0 ;;
            *) say "wifi-usb-recover: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        reset) need_root "$@"; preflight || return 1; require_usb && reset_usb && activate_usb ;;
        reload) need_root "$@"; preflight || return 1; reload_driver && activate_usb ;;
        recover) recover "$@" ;;
        check) check "$@" ;;
        install) install_timer "$@" ;;
        fw20) test_20mhz "$FW_SECS" ;;
        fwdma) test_dma "$FW_SECS" ;;
        fwall) test_all "$FW_SECS" ;;
        fwrevert) revert_fw "$@" ;;
        self-test) self_test ;;
    esac
}
main "$@"
