#!/usr/bin/env bash
#
# tailnet-acl-check.sh — repo entry point for the agent-host-ops checker.
#
# Delegates to $HOME/.config/opencode/skills/agent-host-ops/tailnet-acl-check.sh.
# Use --devices before editing the ACL: it prints the key's devices and the
# expected foil tailnet, so a key scoped to the Google tailnet is caught first.
# Use --check after the ACL save. The key is read from TS_API_KEY or
# --key-file and is never printed.
#
# usage:
#   bash scripts/tailnet-acl-check.sh --devices --prompt-key
#   bash scripts/tailnet-acl-check.sh --check --prompt-key
#   bash scripts/tailnet-acl-check.sh --self-test
#
# Exit status: the delegated script's status (0 clean, 1 findings, 2 usage).
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="${AGENT_HOST_OPS:-$HOME/.config/opencode/skills/agent-host-ops}"
SKILL="$SKILL_DIR/tailnet-acl-check.sh"

main() {
    if [ ! -f "$SKILL" ]; then
        printf 'FAIL: checker missing: %s\n' "$SKILL"
        printf 'Set AGENT_HOST_OPS to the agent-host-ops skill directory.\n'
        return 2
    fi
    exec bash "$SKILL" "$@"
    return $?
}

main "$@"
