#!/usr/bin/env bash
# response-gate.sh — enforce complete, correct, portable output.
# Composes the existing linters + host preflight so one command gates a draft.
#
#   maint lint /tmp/draft.md        # or: scripts/response-gate.sh FILE
#
# Exit: 0 clean, 1 any tool failed, 2 usage.
set -u
DRAFT="${1:-}"
[ -n "$DRAFT" ] && [ -f "$DRAFT" ] || { printf 'usage: %s FILE\n' "$0" >&2; exit 2; }
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
DRAFT_ABS=$(readlink -f "$DRAFT")
case "$DRAFT_ABS" in
    "$REPO"/docs/*) IS_DOC=1 ;;
    *) IS_DOC=0 ;;
esac
HOSTDRAFT="$REPO/data/observability/.response-gate-draft.md"
cp "$DRAFT" "$HOSTDRAFT" || { printf 'cannot stage draft on host\n' >&2; exit 2; }
fails=0
run() { printf '\n== %s ==\n' "$*"; "$@" || fails=$((fails + 1)); }

run python3 "$REPO/scripts/answer-audit.py" --text "$HOSTDRAFT" --strict --require-telemetry --require-deploy
if [ "$IS_DOC" = "1" ]; then
    printf '\n# gate: docs/ file — execution heuristics skipped (actionable/paths/placeholders/portability);\n'
    printf '#       historical records are not re-runnable operator advice. Answer contract + report gate still enforced.\n'
else
    run python3 "$REPO/scripts/check-command-paths.py" --target host "$HOSTDRAFT"
    run python3 "$REPO/scripts/check-placeholders.py" --file "$HOSTDRAFT"
    run python3 "$REPO/scripts/check-actionable.py" "$HOSTDRAFT"
    run python3 "$REPO/scripts/check-command-portability.py" "$HOSTDRAFT"
fi
run bash "$REPO/scripts/host-preflight.sh"

# Completeness contract for any draft that contains commands/actions.
if rg -q -e '```' -e 'sudo ' -e 'systemctl ' -e 'docker ' -e 'maint ' "$HOSTDRAFT"; then
    run python3 "$REPO/scripts/check-script-telemetry.py" --report "$HOSTDRAFT"
    if ! rg -qi 'what will fail|will fail|failure mode' "$HOSTDRAFT"; then
        printf '\n# gate: missing "What will fail" section\n'; fails=$((fails + 1))
    fi
    if ! rg -q 'https?://' "$HOSTDRAFT"; then
        printf '\n# gate: missing citation URL for outside claims\n'; fails=$((fails + 1))
    fi
    if ! rg -qi 'outstanding|unresolved' "$HOSTDRAFT"; then
        printf '\n# gate: missing outstanding items (both senses)\n'; fails=$((fails + 1))
    fi
fi

rm -f "$HOSTDRAFT"
printf '\nRESULT: %s (%d failing tool(s))\n' "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
