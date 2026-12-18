#!/usr/bin/env bash
# setup-rustdesk-mesh.sh — one-command RustDesk mesh setup on ws24.
# Applies RustDesk direct-IP config to owner + root configs, enables/restarts
# rustdesk.service, adds the mesh firewall port when firewalld is active,
# installs the root system-autoheal watchdog, and verifies the result.
# Re-run with --self-test, --status, or --dry-run for read-only checks.

set -u
IFS=$' \t\n'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
RUST_MESH="$REPO/scripts/maintenance/rustdesk-mesh.py"
RUST_UPDATE="$REPO/scripts/maintenance/rustdesk-update.py"
SYS_AUTOHEAL="$REPO/scripts/maintenance/system-autoheal.py"
PYTHON="$(command -v python3 || printf '/usr/bin/python3')"
PORT=21120
MESH_CIDR="10.100.0.0/24"
MODE=apply
ASSUME_YES=0
SKIP_WATCHDOG=0
HELP=0
FAILURES=0
RUN_USER=""
RUN_HOME=""
OWNER_CFG=""
ROOT_CFG="/root/.config/rustdesk/RustDesk2.toml"

say() { printf '[rustdesk-setup] %s\n' "$*"; }
problem() { say "FAIL: $*"; FAILURES=$((FAILURES + 1)); }

usage() {
    printf '%s\n' \
        "Usage: bash scripts/setup-rustdesk-mesh.sh [--apply|--update|--dry-run|--status|--self-test] [--yes] [--skip-watchdog]" \
        "" \
        "  --apply          configure both RustDesk configs, restart service, firewall, watchdog, verify (default)" \
        "  --update         check latest stable RPM, verify sha256, upgrade, restore config, restart service, verify" \
        "  --dry-run        print current state and planned steps; no changes" \
        "  --status         read-only current state" \
        "  --self-test      run script self-tests (no changes)" \
        "  --yes            skip the interactive YES confirmation" \
        "  --skip-watchdog  do not install/enable system-autoheal.timer"
}

parse_args() {
    local a
    for a in "$@"; do
        case "$a" in
            --apply) MODE=apply ;;
            --update) MODE=update ;;
            --dry-run) MODE=dry-run ;;
            --status) MODE=status ;;
            --self-test) MODE=self-test ;;
            --yes) ASSUME_YES=1 ;;
            --skip-watchdog) SKIP_WATCHDOG=1 ;;
            -h|--help) usage; HELP=1; return 0 ;;
            *) printf 'unknown argument: %s\n' "$a"; usage; return 2 ;;
        esac
    done
    return 0
}

resolve_user() {
    if [ "$(id -u)" -eq 0 ]; then
        RUN_USER="${RUSTDESK_USER:-${SUDO_USER:-owner}}"
        if [ "$RUN_USER" = "root" ] || [ -z "$RUN_USER" ]; then
            RUN_USER="owner"
        fi
        RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
    else
        RUN_USER="$(id -un)"
        RUN_HOME="$HOME"
    fi
    OWNER_CFG="$RUN_HOME/.config/rustdesk/RustDesk2.toml"
}

mesh_ip() {
    ip -4 -brief addr show nebula0 | awk '{for (i=3; i<=NF; i++) if ($i ~ /^10\.100\.0\./) {split($i, a, "/"); print a[1]; exit}}'
}

telemetry() {
    local host mesh svc_active svc_enabled fw_active listeners timer_active timer_enabled
    host="$(hostname)"
    mesh="$(mesh_ip)"
    svc_active="$(systemctl is-active rustdesk.service || true)"
    svc_enabled="$(systemctl is-enabled rustdesk.service || true)"
    fw_active="$(systemctl is-active firewalld.service || true)"
    listeners="$(ss -lnt | grep -c ":$PORT " || true)"
    timer_active="$(systemctl is-active system-autoheal.timer || true)"
    timer_enabled="$(systemctl is-enabled system-autoheal.timer || true)"
    printf 'host=%s mesh_ip=%s rustdesk=%s service_active=%s service_enabled=%s listeners_on_%s=%s firewalld=%s watchdog_timer_active=%s watchdog_timer_enabled=%s\n' \
        "$host" "${mesh:-none}" "$(command -v rustdesk || printf missing)" \
        "$svc_active" "$svc_enabled" "$PORT" "$listeners" "$fw_active" \
        "$timer_active" "$timer_enabled"
    printf 'owner=%s owner_config=%s root_config=%s\n' "$RUN_USER" "$OWNER_CFG" "$ROOT_CFG"
}

need_root_or_reexec() {
    case "$MODE" in
        apply|update) ;;
        *) return 0 ;;
    esac
    if [ "$(id -u)" -eq 0 ]; then
        return 0
    fi
    if [ -t 0 ] && [ -t 1 ]; then
        say "root privileges required; re-running with sudo..."
        exec sudo bash "$(readlink -f "$0")" "$@"
    fi
    printf 'root privileges required; run this in your terminal:\n  sudo bash %s %s\n' \
        "$(readlink -f "$0")" "$*"
    return 2
}

confirm_apply() {
    local reply
    if [ "$ASSUME_YES" -eq 1 ]; then
        return 0
    fi
    if [ ! -t 0 ]; then
        printf 'non-interactive shell; pass --yes to apply\n'
        return 2
    fi
    printf 'Apply RustDesk mesh config (%s + /root), restart rustdesk, install watchdog? type YES: ' "$OWNER_CFG"
    read -r reply
    if [ "$reply" != "YES" ]; then
        say "cancelled; no files changed"
        return 2
    fi
    return 0
}

apply_rustdesk_config() {
    if ! command -v rustdesk; then
        problem "rustdesk binary not found"
        return 1
    fi
    if [ ! -r "$OWNER_CFG" ]; then
        problem "owner config missing/unreadable: $OWNER_CFG (launch RustDesk once first)"
        return 1
    fi
    "$PYTHON" "$RUST_MESH" --config "$OWNER_CFG" --apply --also-root \
        --set-local-ip keep --port "$PORT" --mesh-cidr "$MESH_CIDR"
    if [ $? -ne 0 ]; then
        problem "rustdesk-mesh.py config update failed"
        return 1
    fi
    if [ "$(id -u)" -eq 0 ] && [ "$RUN_USER" != "root" ]; then
        chown "$RUN_USER:$(id -gn "$RUN_USER")" "$OWNER_CFG"
        chmod 600 "$OWNER_CFG"
    fi
    return 0
}

enable_rustdesk() {
    local i active listeners
    systemctl enable rustdesk.service
    systemctl restart rustdesk.service
    i=0
    while [ "$i" -lt 30 ]; do
        active="$(systemctl is-active rustdesk.service || true)"
        listeners="$(ss -lnt | grep ":$PORT " || true)"
        if [ "$active" = "active" ] && [ -n "$listeners" ]; then
            break
        fi
        sleep 1
        i=$((i + 1))
    done
    active="$(systemctl is-active rustdesk.service || true)"
    listeners="$(ss -lnt | grep ":$PORT " || true)"
    if [ "$active" != "active" ]; then
        problem "rustdesk.service is $active after restart"
        printf '%s\n' '--- journalctl -u rustdesk -n 30 ---'
        journalctl -u rustdesk -n 30 --no-pager
        return 1
    fi
    if [ -z "$listeners" ]; then
        problem "rustdesk.service active but no listener on tcp/$PORT after ${i}s"
        printf '%s\n' '--- journalctl -u rustdesk -n 30 ---'
        journalctl -u rustdesk -n 30 --no-pager
        return 1
    fi
    say "rustdesk.service active and listening on tcp/$PORT (waited ${i}s)"
    return 0
}

setup_firewall() {
    local fw rc zone_info
    fw="$(systemctl is-active firewalld.service || true)"
    if [ "$fw" != "active" ]; then
        say "WARN: firewalld=$fw; skipped host firewall rule"
        say "      RustDesk can listen on *:$PORT (all interfaces); whitelist is the only source filter"
        return 0
    fi
    zone_info="$(firewall-cmd --zone=mesh --list-all)"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        say "WARN: firewalld zone 'mesh' not found; skipped direct-port rule"
        printf '%s\n' "$zone_info"
        return 0
    fi
    firewall-cmd --permanent --zone=mesh --add-port="$PORT/tcp"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        problem "firewall-cmd could not add $PORT/tcp to mesh zone"
        return 1
    fi
    firewall-cmd --reload
    firewall-cmd --zone=mesh --list-ports
    return 0
}

install_watchdog() {
    if [ "$SKIP_WATCHDOG" -eq 1 ]; then
        say "watchdog install skipped (--skip-watchdog)"
        return 0
    fi
    "$PYTHON" "$SYS_AUTOHEAL" --install-service --yes
    if [ $? -ne 0 ]; then
        problem "system-autoheal install failed"
        return 1
    fi
    return 0
}

verify_all() {
    local svc_active svc_enabled listeners timer_active timer_enabled
    printf '%s\n' '--- verification ---'
    telemetry
    svc_active="$(systemctl is-active rustdesk.service || true)"
    svc_enabled="$(systemctl is-enabled rustdesk.service || true)"
    listeners="$(ss -lnt | grep ":$PORT " || true)"
    timer_active="$(systemctl is-active system-autoheal.timer || true)"
    timer_enabled="$(systemctl is-enabled system-autoheal.timer || true)"
    if [ "$svc_active" != "active" ]; then problem "rustdesk.service active=$svc_active"; fi
    if [ "$svc_enabled" != "enabled" ]; then problem "rustdesk.service enabled=$svc_enabled"; fi
    if [ -z "$listeners" ]; then problem "no listener on tcp/$PORT"; else printf 'listener: %s\n' "$listeners"; fi
    if [ "$SKIP_WATCHDOG" -eq 0 ]; then
        if [ "$timer_active" != "active" ]; then problem "system-autoheal.timer active=$timer_active"; fi
        if [ "$timer_enabled" != "enabled" ]; then problem "system-autoheal.timer enabled=$timer_enabled"; fi
        if [ -f /mnt/nvme/syswatch/system-autoheal.json ]; then
            ls -l /mnt/nvme/syswatch/system-autoheal.json
        else
            problem "watchdog state file missing"
        fi
    fi
    printf '%s\n' '--- rustdesk-mesh status ---'
    "$PYTHON" "$RUST_MESH" --config "$OWNER_CFG" --status
    printf '%s\n' '--- result ---'
    if [ "$FAILURES" -eq 0 ]; then
        say "PASS: rustdesk mesh setup complete"
        return 0
    fi
    say "FAIL: $FAILURES issue(s); inspect above"
    return 1
}

self_test() {
    local fails=0
    bash -n "$0"
    if [ $? -ne 0 ]; then printf 'FAIL bash -n\n'; fails=$((fails + 1)); else printf 'PASS bash -n\n'; fi
    "$PYTHON" "$RUST_MESH" --self-test
    if [ $? -ne 0 ]; then fails=$((fails + 1)); fi
    "$PYTHON" "$RUST_UPDATE" --self-test
    if [ $? -ne 0 ]; then fails=$((fails + 1)); fi
    "$PYTHON" "$SYS_AUTOHEAL" --self-test
    if [ $? -ne 0 ]; then fails=$((fails + 1)); fi
    if [ "$fails" -eq 0 ]; then
        printf 'result: PASS\n'
        return 0
    fi
    printf 'result: FAIL\n'
    return 1
}

main() {
    local rc
    parse_args "$@"
    rc=$?
    if [ "$HELP" -eq 1 ]; then
        return 0
    fi
    if [ "$MODE" = "self-test" ]; then
        self_test
        return $?
    fi
    if [ "$rc" -ne 0 ]; then
        return "$rc"
    fi
    resolve_user
    if [ "$MODE" = "apply" ] || [ "$MODE" = "update" ]; then
        need_root_or_reexec "$@"
        rc=$?
        if [ "$rc" -ne 0 ]; then
            return "$rc"
        fi
        resolve_user
    fi
    if [ "$MODE" = "update" ]; then
        if [ "$ASSUME_YES" -eq 1 ]; then
            "$PYTHON" "$RUST_UPDATE" --apply --yes
        else
            "$PYTHON" "$RUST_UPDATE" --apply
        fi
        return $?
    fi
    if [ "$MODE" = "apply" ]; then
        confirm_apply
        rc=$?
        if [ "$rc" -ne 0 ]; then
            return "$rc"
        fi
    fi
    if [ "$MODE" = "status" ] || [ "$MODE" = "dry-run" ]; then
        telemetry
        if [ "$MODE" = "dry-run" ]; then
            printf '%s\n' 'planned: apply owner+root config, enable/restart rustdesk, firewall if active, install/enable watchdog, verify'
            "$PYTHON" "$RUST_MESH" --config "$OWNER_CFG" --status
        fi
        return 0
    fi
    apply_rustdesk_config
    if [ "$FAILURES" -eq 0 ]; then
        enable_rustdesk
        setup_firewall
        install_watchdog
    fi
    verify_all
    return $?
}

main "$@"
