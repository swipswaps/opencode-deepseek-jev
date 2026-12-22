#!/usr/bin/env bash
# wifi-standby-fix.sh — stop the secondary-WiFi flap on the client.
#
# Evidence: wifi-monitor's enforce_secondary_standby runs
#   ip link set dev wlp2s0b1 down
# whenever the primary is healthy, while NetworkManager has the b43 profile
# (belkin2) set to autoconnect. NM brings b43 back, DHCP fails, and the cycle
# repeats every ~52 s. The repeated b43 re-association collides with the USB
# client on the same AP and shows up as USB supplicant-timeout/deauth.
#
# The monitor already exposes the switch: WIFI_MON_KEEP_SECONDARY_STANDBY=0
# disables the quiesce step. A systemd drop-in sets it and restarts the unit.
#
#   bash scripts/maintenance/wifi-standby-fix.sh --plan      # default, read-only
#   sudo bash scripts/maintenance/wifi-standby-fix.sh --apply
#   sudo bash scripts/maintenance/wifi-standby-fix.sh --revert
#   bash scripts/maintenance/wifi-standby-fix.sh --self-test
#
# Exit: 0 ok, 1 failed/usage.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
UNIT="${WIFI_STANDBY_UNIT:-wifi-monitor.service}"
DROPIN_DIR="${WIFI_STANDBY_DROPIN_DIR:-/etc/systemd/system/$UNIT.d}"
DROPIN="$DROPIN_DIR/standby.conf"
MODE=plan

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "$@"; }

dropin_content() {
    printf '[Service]\nEnvironment=WIFI_MON_KEEP_SECONDARY_STANDBY=0\n'
}

write_dropin() {
    local dir="$1" f="$2"
    mkdir -p "$dir" || return 1
    dropin_content > "$f" || return 1
    return 0
}

current_env() {
    systemctl show -p Environment "$UNIT" 2>&1 || true
}

standby_count() {
    journalctl -u "$UNIT" --since today --no-pager 2>&1 | grep -c STANDBY || true
}

plan() {
    say "=== wifi-standby-fix (plan) $(ts) ==="
    say "unit: $UNIT"
    say "drop-in: $DROPIN"
    say "current environment: $(current_env)"
    say "MON:STANDBY events today: $(standby_count)"
    say "planned drop-in:"
    dropin_content
    say "apply: sudo bash $SELF --apply"
}

verify() {
    local fail=0 env active
    env=$(current_env)
    active=$(systemctl is-active "$UNIT" 2>&1)
    if printf '%s\n' "$env" | grep -q 'WIFI_MON_KEEP_SECONDARY_STANDBY=0'; then
        say "PASS drop-in environment is active"
    else
        say "FAIL drop-in environment not visible in $UNIT"
        fail=1
    fi
    if [ "$active" = active ]; then
        say "PASS $UNIT is active"
    else
        say "FAIL $UNIT state=$active"
        fail=1
    fi
    say "watch for 60 s: journalctl -u $UNIT --since '-2 min' | grep -c STANDBY (expect 0 new)"
    return "$fail"
}

apply() {
    need_root "$@"
    say "=== wifi-standby-fix (apply) $(ts) ==="
    say "before: $(current_env)"
    write_dropin "$DROPIN_DIR" "$DROPIN" || { say "FAIL cannot write $DROPIN"; return 1; }
    say "wrote $DROPIN"
    systemctl daemon-reload || { say "FAIL daemon-reload"; return 1; }
    systemctl restart "$UNIT" || { say "FAIL restart $UNIT"; return 1; }
    verify
}

revert() {
    need_root "$@"
    say "=== wifi-standby-fix (revert) $(ts) ==="
    rm -f "$DROPIN" || { say "FAIL cannot remove $DROPIN"; return 1; }
    rmdir "$DROPIN_DIR" 2>&1 || true
    systemctl daemon-reload || { say "FAIL daemon-reload"; return 1; }
    systemctl restart "$UNIT" || { say "FAIL restart $UNIT"; return 1; }
    say "reverted; $(current_env)"
}

self_test() {
    local fail=0 work
    work=$(mktemp -d) || { say "FAIL mktemp"; return 1; }
    if write_dropin "$work/unit.d" "$work/unit.d/standby.conf"; then
        if grep -q 'WIFI_MON_KEEP_SECONDARY_STANDBY=0' "$work/unit.d/standby.conf"; then
            say "  PASS drop-in content"
        else
            say "  FAIL drop-in content"; fail=1
        fi
    else
        say "  FAIL write_dropin"; fail=1
    fi
    if dropin_content | grep -q '^\[Service\]$'; then
        say "  PASS section header"
    else
        say "  FAIL section header"; fail=1
    fi
    rm -f "$work/unit.d/standby.conf"
    rmdir "$work/unit.d" "$work" 2>&1 || true
    if [ "$fail" -eq 0 ]; then say "result: PASS"; else say "result: FAIL"; fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply ;;
            --revert) MODE=revert ;;
            --self-test) MODE=self-test ;;
            -h|--help) say "usage: $SELF [--plan|--apply|--revert|--self-test]"; return 0 ;;
            *) say "wifi-standby-fix: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply "$@" ;;
        revert) revert "$@" ;;
        self-test) self_test ;;
    esac
}

main "$@"
