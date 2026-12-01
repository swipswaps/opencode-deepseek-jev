#!/usr/bin/env bash
#
# tailnet-policy.sh — print, validate, or copy the canonical foil tailnet policy.
#
# The policy is a full-file artifact, never a partial snippet. The default
# prints the absolute file path, the direct JSON editor URL, and the exact
# clipboard command before the content. --copy puts the complete file on the
# clipboard so the editor paste cannot lose the first line or include the
# surrounding status text. --raw prints only the file for a terminal copy.
#
# usage:
#   bash scripts/tailnet-policy.sh
#   bash scripts/tailnet-policy.sh --raw
#   bash scripts/tailnet-policy.sh --copy
#   bash scripts/tailnet-policy.sh --check
#
# Exit status: 0 clean, 1 validation findings, 2 usage/environment error.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
POLICY="$(cd "$HERE/../docs" && pwd)/foil-tailnet-acl-2026-11-27.json"
CHECK="${ACL_CHECK:-$HOME/.config/opencode/skills/agent-host-ops/acl_check.py}"
URL="https://console.tailscale.com/admin/acls/file"

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

meta() {
    say "file: $POLICY"
    say "editor: $URL"
    say "expected tailnet: swipswaps.github"
    say "verify key tailnet: bash scripts/tailnet-acl-check.sh --devices --prompt-key"
    say "wrong key? revoke: https://console.tailscale.com/admin/settings/keys"
    say "copy: xclip -selection clipboard < $POLICY"
}

copy_policy() {
    if have xclip && [ -n "${DISPLAY:-}" ]; then
        if xclip -selection clipboard < "$POLICY"; then
            say "copied to clipboard with xclip: $POLICY"
            return 0
        fi
        say "FAIL: xclip could not write the clipboard"
        return 2
    fi
    if have wl-copy; then
        if wl-copy < "$POLICY"; then
            say "copied to clipboard with wl-copy: $POLICY"
            return 0
        fi
        say "FAIL: wl-copy could not write the clipboard"
        return 2
    fi
    say "FAIL: no clipboard tool found; run this on the host:"
    say "  xclip -selection clipboard < $POLICY"
    return 2
}

main() {
    local mode="print"
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --check) mode="check"; shift ;;
            --raw) mode="raw"; shift ;;
            --copy) mode="copy"; shift ;;
            -h|--help)
                printf 'usage: %s [--raw|--copy|--check]\n' "$0"
                return 0 ;;
            *) printf 'unknown argument: %s\n' "$1"; return 2 ;;
        esac
    done
    if [ ! -f "$POLICY" ]; then
        printf 'FAIL: policy file missing: %s\n' "$POLICY"
        return 2
    fi
    case "$mode" in
        raw)
            cat "$POLICY"
            return 0 ;;
        check)
            if ! have python3; then printf 'FAIL: python3 required for --check\n'; return 2; fi
            if [ ! -f "$CHECK" ]; then printf 'FAIL: checker missing: %s\n' "$CHECK"; return 2; fi
            python3 "$CHECK" < "$POLICY"
            local rc=$?
            meta
            return "$rc" ;;
        copy)
            copy_policy
            local crc=$?
            meta
            return "$crc" ;;
        print)
            meta
            say "----- begin policy -----"
            cat "$POLICY"
            say "----- end policy -----"
            return 0 ;;
    esac
    return 2
}

main "$@"
