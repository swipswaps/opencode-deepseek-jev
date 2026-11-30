#!/usr/bin/env bash
#
# audit-source.sh — scan any checkout for blacklisted source constructs.
#
# The 2026-11-26 foil.cfd miss: subprocess.run was written to an external
# checkout's backend/main.py, but every scanner defaulted to this repo's
# scripts/*.sh. This wrapper points the existing classifier at any tree, so a
# closeout can prove the external source is clean before it is pushed.
#
# Default mode flags code-execution constructs that bypass the reviewed
# helpers: subprocess.run/getoutput/call/check_output, os.system, shell=True.
# --all applies this repo's full shell hygiene set (2>/dev/null, sed, set -e,
# rm -rf, exit 1) to an external checkout, which is usually too strict.
#
# usage:
#   bash scripts/audit-source.sh ROOT
#   bash scripts/audit-source.sh ROOT --all --quiet
#   bash scripts/audit-source.sh --self-test
#
# Exit status: 0 clean, 1 code-level findings, 2 usage/environment error.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

SELF="${BASH_SOURCE[0]}"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
SCAN="$HERE/scan-constraints.py"
ROOT=""
QUIET=0
SELFTEST=0
ALL=0
PROCESS_PATTERN='subprocess\.run\s*\(|subprocess\.getoutput\s*\(|subprocess\.call\s*\(|subprocess\.check_output\s*\(|os\.system\s*\(|shell\s*=\s*True'

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

usage() {
    printf 'usage: %s ROOT [--all] [--quiet]\n' "$0"
    printf '       %s --self-test\n' "$0"
}

run_scan() {
    local root="$1" quiet="${2:-0}" all="${3:-0}"
    if [ ! -d "$root" ]; then say "FAIL: not a directory: $root"; return 2; fi
    local args=(--include '*.py' --include '*.sh' --include '*.mjs'
                --include '*.js' --include '*.ts')
    local d
    for d in node_modules .git dist build __pycache__ .repair-backups; do
        args+=(--exclude-dir "$d")
    done
    if [ "$all" = "0" ]; then args+=(--pattern "$PROCESS_PATTERN"); fi
    if [ "$quiet" = "1" ]; then args+=(--quiet); fi
    python3 "$SCAN" "$root" "${args[@]}"
    local rc=$?
    if [ "$rc" -eq 0 ]; then
        say 'audit-source: PASS (no code-level blacklist hits)'
    elif [ "$rc" -eq 1 ]; then
        say 'audit-source: FAIL (code-level blacklist hits; use the safer construct)'
    else
        say "audit-source: ERROR (scanner exit $rc)"
    fi
    return "$rc"
}

self_test() {
    have python3 || { say 'FAIL: python3 missing'; return 1; }
    [ -f "$SCAN" ] || { say "FAIL: scanner missing: $SCAN"; return 1; }
    local work fail=0 rc
    work=$(mktemp -d)
    printf 'import subprocess\nsubprocess.run(["true"])\n' > "$work/bad.py"
    run_scan "$work" 1 0 >/dev/null
    rc=$?
    [ "$rc" -eq 1 ] || { say "FAIL: bad.py not flagged (rc=$rc)"; fail=1; }
    printf '# subprocess.run is mentioned in prose only\nx = 1\n' > "$work/good.py"
    rm -f "$work/bad.py"
    run_scan "$work" 1 0 >/dev/null
    rc=$?
    [ "$rc" -eq 0 ] || { say "FAIL: comment/prose false positive (rc=$rc)"; fail=1; }
    rm -f "$work/good.py"
    rmdir "$work" 2>&1 || true
    if [ "$fail" -eq 0 ]; then
        say 'audit-source: self-test PASS'
    else
        say 'audit-source: self-test FAIL'
    fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --self-test) SELFTEST=1; shift ;;
            --all) ALL=1; shift ;;
            --quiet) QUIET=1; shift ;;
            -h|--help) usage; return 0 ;;
            -*) say "unknown option: $1"; usage; return 2 ;;
            *) ROOT="$1"; shift ;;
        esac
    done
    if [ "$SELFTEST" -eq 1 ]; then self_test; return "$?"; fi
    if [ -z "$ROOT" ]; then usage; return 2; fi
    run_scan "$ROOT" "$QUIET" "$ALL"
}

main "$@"
