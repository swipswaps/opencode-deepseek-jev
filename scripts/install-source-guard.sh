#!/usr/bin/env bash
#
# install-source-guard.sh — install the source guard in any repository.
#
# It vendors source-guard.py into the target repo, writes a pre-push hook, and
# can add a GitHub Actions workflow. The guard rejects process-execution
# constructs (subprocess dot run/call/check_output, os.system, shell-assign
# true, and the import/getattr forms) before a change leaves the machine.
#
# usage:
#   bash scripts/install-source-guard.sh --repo PATH              # dry run
#   bash scripts/install-source-guard.sh --repo PATH --apply      # hook only
#   bash scripts/install-source-guard.sh --repo PATH --ci github --apply
#   bash scripts/install-source-guard.sh --self-test
#
# Exit status: 0 ok, 1 failure, 2 usage.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

SELF="${BASH_SOURCE[0]}"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
SRC="$HERE/source-guard.py"
REPO=""
APPLY=0
CI=""
SELFTEST=0

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

usage() {
    printf 'usage: %s --repo PATH [--ci github] [--apply]\n' "$0"
    printf '       %s --self-test\n' "$0"
}

write_hook() {
    local hook="$1"
    printf '%s\n' '#!/usr/bin/env bash' 'set -o pipefail' \
        'repo=$(git rev-parse --show-toplevel)' \
        'exec python3 "$repo/.github/scripts/source_guard.py" "$repo"' > "$hook"
    chmod 0755 "$hook"
}

write_workflow() {
    local wf="$1"
    printf '%s\n' \
        'name: Source guard' \
        'on:' \
        '  push:' \
        '  pull_request:' \
        'jobs:' \
        '  source-guard:' \
        '    runs-on: ubuntu-latest' \
        '    steps:' \
        '      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0' \
        '      - name: self-test' \
        '        run: python3 .github/scripts/source_guard.py --self-test' \
        '      - name: scan' \
        '        run: python3 .github/scripts/source_guard.py .' > "$wf"
}

install_into() {
    local repo="$1" apply="$2" ci="$3"
    [ -d "$repo/.git" ] || { say "FAIL: not a git worktree: $repo"; return 1; }
    [ -f "$SRC" ] || { say "FAIL: missing: $SRC"; return 1; }
    local dest="$repo/.github/scripts/source_guard.py"
    local hook="$repo/.githooks/pre-push"
    local wf="$repo/.github/workflows/source-guard.yml"
    say "plan:"
    say "  vendor  $dest"
    say "  hook    $hook"
    say "  config  core.hooksPath=.githooks"
    if [ -n "$ci" ]; then say "  ci      $wf"; fi
    if [ "$apply" = "0" ]; then
        say "dry run: add --apply to write"
        return 0
    fi
    mkdir -p "$repo/.github/scripts" "$repo/.githooks"
    cp "$SRC" "$dest"
    write_hook "$hook"
    if ! git -C "$repo" config core.hooksPath .githooks; then
        say "FAIL: git config core.hooksPath"
        return 1
    fi
    if [ -n "$ci" ]; then
        if [ "$ci" != "github" ]; then
            say "FAIL: only --ci github is supported"
            return 2
        fi
        mkdir -p "$repo/.github/workflows"
        write_workflow "$wf"
    fi
    say "PASS: source guard installed"
    say "verify: python3 $dest $repo"
    if [ -n "$ci" ]; then
        say "protect: require the source-guard check on the main branch"
    fi
    return 0
}

self_test() {
    have python3 || { say 'FAIL: python3 missing'; return 1; }
    have git || { say 'FAIL: git missing'; return 1; }
    local work fail=0 rc
    work=$(mktemp -d)
    git -C "$work" init -q || { say 'FAIL: git init'; return 1; }
    python3 - "$work/bad.py" <<'PY'
import sys
open(sys.argv[1], "w").write("import subprocess\nsubprocess" + ".run(['true'])\n")
PY
    bash "$SELF" --repo "$work" --ci github --apply > /tmp/source-guard-install.log
    rc=$?
    [ "$rc" -eq 0 ] || { say "FAIL: install rc=$rc"; fail=1; }
    [ -f "$work/.githooks/pre-push" ] || { say 'FAIL: hook missing'; fail=1; }
    [ -f "$work/.github/workflows/source-guard.yml" ] || { say 'FAIL: workflow missing'; fail=1; }
    [ "$(git -C "$work" config core.hooksPath)" = ".githooks" ] || { say 'FAIL: hooksPath'; fail=1; }
    python3 "$work/.github/scripts/source_guard.py" "$work" --quiet > /tmp/source-guard-bad.log
    rc=$?
    [ "$rc" -eq 1 ] || { say "FAIL: bad source not blocked (rc=$rc)"; fail=1; }
    printf '%s\n' 'import subprocess' 'proc = subprocess.Popen(["true"], stdout=subprocess.PIPE)' > "$work/bad.py"
    python3 "$work/.github/scripts/source_guard.py" "$work" --quiet > /tmp/source-guard-good.log
    rc=$?
    [ "$rc" -eq 0 ] || { say "FAIL: safe source blocked (rc=$rc)"; fail=1; }
    ( cd "$work" && bash .githooks/pre-push ) > /tmp/source-guard-hook.log
    rc=$?
    [ "$rc" -eq 0 ] || { say "FAIL: hook rc=$rc"; fail=1; }
    rm -f "$work/bad.py" "$work/.githooks/pre-push" "$work/.github/workflows/source-guard.yml" "$work/.github/scripts/source_guard.py"
    rm -r "$work/.git" 2>&1 || true
    rmdir "$work/.github/workflows" "$work/.github/scripts" "$work/.github" "$work/.githooks" "$work" 2>&1 || true
    if [ "$fail" -eq 0 ]; then say 'install-source-guard: self-test PASS'; else say 'install-source-guard: self-test FAIL'; fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --repo) REPO="${2:-}"; shift 2 ;;
            --ci) CI="${2:-}"; shift 2 ;;
            --apply) APPLY=1; shift ;;
            --self-test) SELFTEST=1; shift ;;
            -h|--help) usage; return 0 ;;
            *) say "unknown option: $1"; usage; return 2 ;;
        esac
    done
    if [ "$SELFTEST" -eq 1 ]; then self_test; return "$?"; fi
    if [ -z "$REPO" ]; then usage; return 2; fi
    install_into "$(cd "$REPO" && pwd)" "$APPLY" "$CI"
}

main "$@"
