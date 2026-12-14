#!/usr/bin/env bash
# fix-touchpad-psmouse.sh — re-probe the PS/2 touchpad with the right protocol.
#
# The Toshiba L75D-A touchpad reports firmware_id "ETD0804 SYN1000 SYN0002",
# but psmouse probed it as a generic "PS/2 Logitech Wheel Mouse", so libinput
# exposes button-scroll only. This sets psmouse.proto (elantech/synaptics/alps),
# unbinds/rebinds serio2, and installs a libinput two-finger config.
#
#   bash scripts/maintenance/fix-touchpad-psmouse.sh --plan
#   sudo bash scripts/maintenance/fix-touchpad-psmouse.sh --apply elantech
#   sudo bash scripts/maintenance/fix-touchpad-psmouse.sh --apply synaptics
#   sudo bash scripts/maintenance/fix-touchpad-psmouse.sh --rollback
#   bash scripts/maintenance/fix-touchpad-psmouse.sh --self-test
#
# Exit: 0 ok, 1 failed, 2 usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
SERIO="${WIFI_TOUCHPAD_SERIO:-serio2}"
SYS="${WIFI_SYSROOT:-}"
PROTO="${WIFI_PSMOUSE_PROTO:-elantech}"
MODE=plan
ORIG_ARGS=("$@")
PROTO_FILE=/sys/module/psmouse/parameters/proto
BIND=/sys/bus/serio/drivers/psmouse/bind
UNBIND=/sys/bus/serio/drivers/psmouse/unbind
XORG_CONF=/etc/X11/xorg.conf.d/30-touchpad.conf
BACKUP=/var/tmp/psmouse-proto.bak

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }

current_proto() { cat "$PROTO_FILE" 2>&1; }
device_dir() { printf '%s/sys/bus/serio/devices/%s' "$SYS" "$SERIO"; }
firmware_id() { cat "$(device_dir)/firmware_id" 2>&1; }
input_name() {
    grep -B3 -A1 "platform/i8042/$SERIO" /proc/bus/input/devices 2>&1 |
        awk -F= '/Name=/{print $2; exit}' | tr -d '"'
}
input_props() {
    grep -B3 -A6 "platform/i8042/$SERIO" /proc/bus/input/devices 2>&1 | awk -F= '/PROP=/{print $2; exit}'
}
is_touchpad() {
    local name props
    name=$(input_name)
    props=$(input_props)
    case "$name" in *[Tt]ouch*|*[Tt]rack*|*Elan*|*Synaptics*|*ALPS*) return 0 ;; esac
    case "${props:-}" in *5*|*2*) return 0 ;; esac
    return 1
}
xorg_content() {
    cat <<'EOF'
Section "InputClass"
    Identifier "touchpad"
    MatchIsTouchpad "on"
    Driver "libinput"
    Option "Tapping" "on"
    Option "ScrollMethod" "twofinger"
    Option "NaturalScrolling" "false"
EndSection
EOF
}
preflight() {
    [ -w "$PROTO_FILE" ] || { say "preflight: $PROTO_FILE is not writable (need root)"; return 1; }
    [ -w "$UNBIND" ] && [ -w "$BIND" ] || { say "preflight: psmouse bind/unbind not writable"; return 1; }
    [ -e "$(device_dir)" ] || { say "preflight: $SERIO not found"; return 1; }
    return 0
}
unbind_rebind() {
    log "rebind: $SERIO with psmouse.proto=$(current_proto)"
    printf '%s' "$SERIO" > "$UNBIND" || true
    sleep 1
    printf '%s' "$SERIO" > "$BIND" || log "WARN: re-bind returned non-zero"
    sleep 2
}
show_state() {
    say "proto=$(current_proto) firmware=$(firmware_id) name=$(input_name) props=$(input_props)"
    command -v xinput >/dev/null 2>&1 && [ -n "${DISPLAY:-}" ] && xinput list 2>&1 | grep -iE 'touch|track|elan|synaptics|alps|mouse' | head -5
}
plan() {
    say "=== fix-touchpad-psmouse plan $(ts) ==="
    say "serio=$SERIO proto=$(current_proto) firmware=$(firmware_id)"
    say "current input: name=$(input_name) props=$(input_props)"
    say "planned: set proto=$PROTO, unbind/rebind $SERIO, write $XORG_CONF"
    say "apply: sudo bash $SELF --apply $PROTO"
    say "if no touchpad appears, try: synaptics, alps, imps"
}
apply() {
    need_root "$@"
    preflight || return 1
    local old
    old=$(current_proto)
    printf '%s' "$old" > "$BACKUP" || return 1
    log "apply: proto $old -> $PROTO"
    printf '%s' "$PROTO" > "$PROTO_FILE" || return 1
    unbind_rebind
    mkdir -p "$(dirname "$XORG_CONF")" || return 1
    xorg_content > "$XORG_CONF" || return 1
    log "wrote $XORG_CONF (libinput, Tapping, two-finger)"
    show_state
    if is_touchpad; then
        log "PASS: touchpad exposed; log out/in or restart X if the two-finger setting is not live"
        return 0
    fi
    log "FAIL: still generic; next try: sudo bash $SELF --apply synaptics (then alps, imps)"
    return 1
}
rollback() {
    need_root "$@"
    preflight || return 1
    local old=auto
    [ -f "$BACKUP" ] && old=$(cat "$BACKUP")
    log "rollback: proto -> $old"
    printf '%s' "$old" > "$PROTO_FILE" || true
    unbind_rebind
    rm -f "$XORG_CONF" || true
    show_state
}
self_test() {
    local fail=0 tmp saved="$SYS"
    tmp=$(mktemp -d) || { say "  FAIL mktemp"; return 1; }
    mkdir -p "$tmp/sys/bus/serio/devices/$SERIO" || { say "  FAIL fixture dir"; return 1; }
    printf 'ETD0804 SYN1000 SYN0002\n' > "$tmp/sys/bus/serio/devices/$SERIO/firmware_id"
    SYS="$tmp"
    if [ -e "$(device_dir)" ]; then say "  PASS $SERIO present (fixture)"; else say "  FAIL $SERIO absent (fixture)"; fail=1; fi
    if [ -s "$(device_dir)/firmware_id" ]; then say "  PASS firmware_id readable (fixture)"; else say "  FAIL firmware_id unreadable (fixture)"; fail=1; fi
    SYS="$saved"
    if xorg_content | grep -q 'ScrollMethod.*twofinger'; then say "  PASS xorg content"; else say "  FAIL xorg content"; fail=1; fi
    rm -f "$tmp/sys/bus/serio/devices/$SERIO/firmware_id"
    rmdir "$tmp/sys/bus/serio/devices/$SERIO" "$tmp/sys/bus/serio/devices" "$tmp/sys/bus/serio" "$tmp/sys/bus" "$tmp/sys" "$tmp" 2>&1
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply; shift; [ $# -gt 0 ] && PROTO="$1" ;;
            --proto) shift; PROTO="${1:-$PROTO}" ;;
            --rollback) MODE=rollback ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--apply [proto]|--proto NAME|--rollback|--self-test]"; return 0 ;;
            *) say "fix-touchpad-psmouse: unknown option $1"; return 2 ;;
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
