#!/usr/bin/env bash
#
# fix-secret-modes.sh - repair secret-file ownership/modes without sudo when safe.
#
# Uses scripts/secret-file-mode.py. It never reads or prints a secret. A
# foreign-owned empty file in a directory owned by you is reclaimed; a
# foreign-owned non-empty file is reported with the one operator command.
#
# Usage:
#   ./scripts/fix-secret-modes.sh            # check only (default)
#   ./scripts/fix-secret-modes.sh --check
#   ./scripts/fix-secret-modes.sh --apply
#
# Exit: 0 all compliant/repaired, 1 repairable findings (check), 2 error,
#       3 operator privilege required.

SCRIPT_NAME="fix-secret-modes.sh"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER="$REPO/scripts/secret-file-mode.py"
MODE="check"
RC=0

usage() {
    printf '%s\n' "Usage: $SCRIPT_NAME [--check|--apply]"
    printf '%s\n' ""
    printf '%s\n' "  --check  report only (default)"
    printf '%s\n' "  --apply  repair owner-owned modes and empty foreign-owned files"
}

have() { command -v "$1" >/dev/null 2>&1; }

bump_rc() {
    local rc="$1"
    if [ "$rc" -eq 2 ]; then
        RC=2
    elif [ "$rc" -eq 3 ] && [ "$RC" -ne 2 ]; then
        RC=3
    elif [ "$rc" -eq 1 ] && [ "$RC" -eq 0 ]; then
        RC=1
    fi
}

repair_one() {
    local path="$1" want="$2" accepted="$3" current="" rc=0
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then
        printf 'SKIP missing %s\n' "$path"
        bump_rc 1
        return
    fi
    current=$(stat -c %a "$path" 2>&1) || { printf 'ERROR cannot stat %s: %s\n' "$path" "$current"; bump_rc 2; return; }
    case " $accepted " in
        *" $current "*)
            printf 'PASS %s mode %s\n' "$path" "$current"
            return
            ;;
    esac
    if [ "$MODE" = "apply" ]; then
        python3 "$HELPER" --apply --mode "$want" "$path"
        rc=$?
    else
        python3 "$HELPER" --check --mode "$want" "$path"
        rc=$?
    fi
    bump_rc "$rc"
}

main() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --check) MODE="check" ;;
            --apply) MODE="apply" ;;
            --help|-h) usage; return 0 ;;
            *) printf 'ERROR: unknown option: %s (try --help)\n' "$1" >&2; return 2 ;;
        esac
        shift
    done
    have python3 || { printf 'ERROR: python3 required\n' >&2; return 2; }
    [ -f "$HELPER" ] || { printf 'ERROR: missing %s\n' "$HELPER" >&2; return 2; }

    repair_one "$REPO/.env.local" 600 "600"
    repair_one "$REPO/docker/litellm-db.env" 600 "600"
    repair_one "$REPO/docker/certs/opencode.key" 600 "600 640"
    repair_one "$REPO/docker/certs/ca.key" 600 "600 640"

    printf 'summary: mode=%s exit=%s\n' "$MODE" "$RC"
    return "$RC"
}

main "$@"
exit $?
