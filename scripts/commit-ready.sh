#!/usr/bin/env bash
# commit-ready.sh — reusable before-commit verifier and suggested-commit printer.
# Read-only by default; never stages, commits, or pushes.
#   ./scripts/commit-ready.sh --dry-run [--message "feat: ..."]
#   ./scripts/commit-ready.sh --verify [--with-ux|--with-ux-full] [--skip-harness]
#   ./scripts/commit-ready.sh --suggest [--message "feat: ..."]
#   ./scripts/commit-ready.sh --self-test
set -o pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
MODE=dry-run
MESSAGE=""
WITH_UX=0
WITH_UX_FULL=0
SKIP_HARNESS=0
FAILS=0

usage() {
    printf '%s\n' "usage: ./scripts/commit-ready.sh [--dry-run|--verify|--suggest|--self-test] [--with-ux|--with-ux-full] [--skip-harness] [--message TEXT]"
}

changed_paths() {
    { git -C "$REPO" diff --name-only -z
      git -C "$REPO" diff --cached --name-only -z
      git -C "$REPO" ls-files --others --exclude-standard -z
    } | sort -zu
}

quoted_paths() {
    local first=1 p
    while IFS= read -r -d '' p; do
        [ -n "$p" ] || continue
        if [ "$first" -eq 1 ]; then printf '%q' "$p"; first=0; else printf ' %q' "$p"; fi
    done
}

step() {
    local label="$1"; shift
    printf '== %s ==\n' "$label"
    if "$@"; then printf 'PASS %s\n' "$label"; else printf 'FAIL %s\n' "$label"; FAILS=$((FAILS + 1)); fi
}

dry_run() {
    printf '=== commit-ready: dry run ===\nrepo: %s\nbranch: %s\n' "$REPO" "$(git -C "$REPO" branch --show-current)"
    git -C "$REPO" status --short --branch
    printf '\nnext: ./scripts/commit-ready.sh --verify --with-ux\n'
    printf 'then: ./scripts/commit-ready.sh --suggest --message "feat(ux): ..."\n'
}

verify() {
    local f chrome shots views
    FAILS=0
    printf '=== commit-ready: verify ===\nrepo: %s\nbranch: %s\n' "$REPO" "$(git -C "$REPO" branch --show-current)"
    if ! git -C "$REPO" rev-parse --is-inside-work-tree >/dev/null; then printf 'FAIL not a git worktree\n'; return 2; fi
    step "git diff --check" git -C "$REPO" diff --check
    step "git diff --cached --check" git -C "$REPO" diff --cached --check
    while IFS= read -r -d '' f; do
        [ -n "$f" ] || continue
        case "$f" in
            *.sh) step "bash -n $f" bash -n "$REPO/$f" ;;
            *.py) step "ast.parse $f" python3 -c 'import ast,sys; ast.parse(open(sys.argv[1], encoding="utf-8").read(), filename=sys.argv[1])' "$REPO/$f" ;;
            *.mjs|*.js) step "node --check $f" node --check "$REPO/$f" ;;
            *.json) step "json.load $f" python3 -c 'import json,sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$REPO/$f" ;;
        esac
    done < <(changed_paths)
    if [ -f "$REPO/scripts/dashboard-http.mjs" ]; then step "dashboard-http self-test" node "$REPO/scripts/dashboard-http.mjs" --self-test; fi
    if [ -f "$REPO/web/src/evidenceState.test.mjs" ]; then step "evidenceState unit tests" node --test "$REPO/web/src/evidenceState.test.mjs"; fi
    if [ -f "$REPO/scripts/dashboard-api-probe.py" ]; then step "dashboard-api-probe self-test" python3 "$REPO/scripts/dashboard-api-probe.py" --self-test; fi
    if [ -f "$REPO/scripts/token-audit.py" ]; then step "token-audit self-test" python3 "$REPO/scripts/token-audit.py" --self-test; fi
    if [ -f "$REPO/scripts/doc-budget.sh" ]; then step "doc-budget --fail" bash "$REPO/scripts/doc-budget.sh" --fail; fi
    if [ -d "$REPO/web" ]; then
        step "web build" bash -c 'cd "$1/web" && npm run build' _ "$REPO"
        step "npm audit --omit=dev" bash -c 'cd "$1/web" && npm audit --omit=dev' _ "$REPO"
        if (cd "$REPO/web" && npm audit); then printf 'PASS npm audit (full)\n'; else printf 'WARN npm audit reports advisories (run: cd web && npm audit)\n'; fi
    fi
    if [ "$SKIP_HARNESS" -eq 0 ] && [ -f "$REPO/scripts/harness.sh" ]; then step "harness --fast" bash "$REPO/scripts/harness.sh" --fast; fi
    if [ "$WITH_UX" -eq 1 ]; then
        chrome="${CHROME_PATH:-$HOME/.local/bin/google-chrome}"
        if [ ! -x "$chrome" ]; then
            printf 'FAIL Chrome executable missing: %s\n' "$chrome"; FAILS=$((FAILS + 1))
        else
            views="system,evidence"
            if [ "$WITH_UX_FULL" -eq 1 ]; then views=""; fi
            shots="$REPO/logs/ux-closeout/precommit-$(date -u +%Y%m%dT%H%M%SZ)"
            if [ -n "$views" ]; then
                step "app UX audit ($views)" bash "$REPO/scripts/app-ux-audit.sh" --executable-path "$chrome" --views "$views" --shots "$shots"
            else
                step "app UX audit (all)" bash "$REPO/scripts/app-ux-audit.sh" --executable-path "$chrome" --shots "$shots"
            fi
        fi
    fi
    if [ "$FAILS" -eq 0 ]; then printf 'commit-ready: PASS\n'; return 0; fi
    printf 'commit-ready: %d failing check(s)\n' "$FAILS"; return 1
}

suggest() {
    local msg branch paths
    msg="$MESSAGE"
    [ -n "$msg" ] || msg="chore: update working tree"
    branch=$(git -C "$REPO" branch --show-current)
    paths=$(changed_paths | quoted_paths)
    if [ -z "$paths" ]; then printf 'no changed paths to stage\n'; return 0; fi
    printf '=== suggested commit (not executed) ===\n'
    printf 'review: git -C "%s" diff --stat\n' "$REPO"
    printf 'stage:  git -C "%s" add -- %s\n' "$REPO" "$paths"
    printf 'commit: git -C "%s" commit -m %q\n' "$REPO" "$msg"
    printf 'push:   git -C "%s" push origin %s\n' "$REPO" "$branch"
    printf 'verify: git -C "%s" status -sb && git -C "%s" log --oneline -1\n' "$REPO" "$REPO"
}

self_test() {
    local q
    q=$(printf '%q' 'a b')
    [ -n "$q" ] || return 1
    bash -n "$HERE/commit-ready.sh" || return 1
    printf 'PASS commit-ready self-test\n'
    return 0
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --dry-run) MODE=dry-run; shift ;;
            --verify) MODE=verify; shift ;;
            --suggest) MODE=suggest; shift ;;
            --self-test) MODE=self-test; shift ;;
            --with-ux) WITH_UX=1; shift ;;
            --with-ux-full) WITH_UX=1; WITH_UX_FULL=1; shift ;;
            --skip-harness) SKIP_HARNESS=1; shift ;;
            --message) if [ $# -lt 2 ]; then printf 'FAIL --message needs a value\n'; return 2; fi; MESSAGE="$2"; shift 2 ;;
            --help|-h) usage; return 0 ;;
            *) printf 'FAIL unknown option: %s\n' "$1"; usage; return 2 ;;
        esac
    done
    case "$MODE" in
        dry-run) dry_run; return 0 ;;
        verify) verify; return $? ;;
        suggest) suggest; return 0 ;;
        self-test) self_test; return $? ;;
    esac
    return 0
}

main "$@"
