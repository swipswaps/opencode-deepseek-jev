#!/usr/bin/env bash
# rebuild-error-index.sh - rebuild the :5099 Incident Evidence data files.
#
# Runs the two offline ETL steps that produce:
#   data/observability/error-raw.json
#   data/observability/incident-timeline.json
#   data/observability/error-index.json
#
# Usage:
#   bash scripts/maintenance/rebuild-error-index.sh
#
# Exit: 0 both steps succeeded, 2 a step failed.
#
# Constraints: no sed, no 2>/dev/null, no set -e, printf only, main() wrapper.

set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

main() {
    if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
        printf 'usage: %s\n' "$0"
        return 0
    fi
    if [ ! -d "$REPO/data/observability" ]; then
        printf 'FAIL: missing %s/data/observability\n' "$REPO"
        return 2
    fi
    cd "$REPO" || return 2

    local t0 t1 rc
    t0=$(date +%s)
    printf 'step=collect-error-evidence start=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    python3 scripts/maintenance/collect-error-evidence.py --build
    rc=$?
    t1=$(date +%s)
    printf 'step=collect-error-evidence rc=%s elapsed_s=%s\n' "$rc" "$((t1 - t0))"
    if [ "$rc" -ne 0 ]; then
        printf 'result=FAIL step=collect-error-evidence\n'
        return 2
    fi

    t0=$(date +%s)
    printf 'step=duckdb-error-index start=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    node scripts/maintenance/duckdb-error-index.mjs --build
    rc=$?
    t1=$(date +%s)
    printf 'step=duckdb-error-index rc=%s elapsed_s=%s\n' "$rc" "$((t1 - t0))"
    if [ "$rc" -ne 0 ]; then
        printf 'result=FAIL step=duckdb-error-index\n'
        return 2
    fi

    local idx="$REPO/data/observability/error-index.json"
    local tline="$REPO/data/observability/incident-timeline.json"
    if [ ! -s "$idx" ] || [ ! -s "$tline" ]; then
        printf 'FAIL: expected non-empty outputs: index=%s timeline=%s\n' "$idx" "$tline"
        return 2
    fi
    printf 'result=PASS error-index=%s incident-timeline=%s\n' "$idx" "$tline"
    return 0
}

main "$@"
exit $?
