#!/usr/bin/env bash
# device-manager-install.sh — install the SQLite-managed device lifecycle units.
#
# Usage:
#   bash scripts/maintenance/device-manager-install.sh --dry-run [--host auto|laptop|lighthouse]
#   sudo bash scripts/maintenance/device-manager-install.sh [--host auto|laptop|lighthouse]
#   bash scripts/maintenance/device-manager-install.sh --self-test
set -o pipefail

say() { printf '%s\n' "$*"; }
usage() {
    say "usage: $0 [--dry-run] [--host auto|laptop|lighthouse] [--self-test]"
}

main() {
    local dry_run=0 host="auto" self_test=0 db="" script_dir="" src=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --dry-run) dry_run=1 ;;
            --self-test) self_test=1 ;;
            --host)
                shift
                if [ $# -eq 0 ]; then
                    say "FAIL: --host needs a value"
                    usage
                    return 2
                fi
                host="$1"
                ;;
            -h|--help) usage; return 0 ;;
            *)
                say "FAIL: unknown argument: $1"
                usage
                return 2
                ;;
        esac
        shift
    done
    script_dir="$(dirname "$(readlink -f "$0")")"
    src="$script_dir/device-manager.py"
    if [ ! -f "$src" ]; then
        say "FAIL: missing sibling $src"
        return 2
    fi
    if [ "$self_test" -eq 1 ]; then
        if ! python3 "$src" --self-test; then
            say "FAIL installer self-test"
            return 1
        fi
        say "result: PASS"
        return 0
    fi
    db="${DEVICE_MANAGER_DB:-}"
    if [ -z "$db" ]; then
        if [ -d /mnt/nvme/syswatch ] && [ -w /mnt/nvme/syswatch ]; then
            db="/mnt/nvme/syswatch/syswatch.db"
        else
            db="/var/lib/device-manager/device.db"
        fi
    fi
    if [ "$dry_run" -eq 1 ]; then
        say "installer db=$db host=$host dry_run=yes"
        if ! python3 "$src" --db "$db" install-system --host "$host" --dry-run; then
            say "FAIL installer dry-run"
            return 1
        fi
        say "verify: python3 $src --db $db list"
        return 0
    fi
    if [ "$(id -u)" -ne 0 ]; then
        say "FAIL: install requires root (use sudo)"
        return 2
    fi
    local installed="/usr/local/sbin/device-manager.py"
    if [ -f "$installed" ]; then
        local backup="${installed}.bak-$(date -u +%Y%m%dT%H%M%SZ)"
        if cp -a "$installed" "$backup"; then
            say "backup: $backup"
        else
            say "FAIL: backup $installed"
            return 1
        fi
    fi
    say "installer db=$db host=$host dry_run=no"
    if ! python3 "$src" --db "$db" install-system --host "$host"; then
        say "FAIL install-system"
        return 1
    fi
    say "verify: python3 /usr/local/sbin/device-manager.py --db $db list"
    say "verify: systemctl is-active device-manager-recover.timer"
    return 0
}

main "$@"
