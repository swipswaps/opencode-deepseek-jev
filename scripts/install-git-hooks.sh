#!/usr/bin/env bash
# install-git-hooks.sh — activate the repo's pre-commit gates.
#
# Two layouts are supported:
#  - core.hooksPath set (e.g. .githooks/): regenerate the managed hook via
#    scripts/secret-leak-response.sh --install, which now also chains
#    scripts/git-hooks/pre-commit.
#  - no core.hooksPath: symlink scripts/git-hooks/pre-commit into .git/hooks/.
# Idempotent. Re-run after pulling hook changes.
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
cd "$REPO" || exit 2
fails=0
HPS=$(git config --get core.hooksPath)
if [ -n "$HPS" ] && [ -f "$REPO/$HPS/pre-commit" ]; then
    if [ -x "$REPO/scripts/secret-leak-response.sh" ]; then
        bash "$REPO/scripts/secret-leak-response.sh" --install || fails=$((fails + 1))
    else
        printf 'warn: core.hooksPath=%s but scripts/secret-leak-response.sh missing\n' "$HPS" >&2
        fails=$((fails + 1))
    fi
else
    DST="$REPO/.git/hooks"
    [ -d "$DST" ] || { printf '%s is not a git repo (no .git/hooks)\n' "$REPO" >&2; exit 2; }
    for hook in "$REPO"/scripts/git-hooks/*; do
        [ -f "$hook" ] || continue
        name=$(basename "$hook")
        chmod +x "$hook" || fails=$((fails + 1))
        ln -sf "$hook" "$DST/$name" || fails=$((fails + 1))
        printf 'installed %s -> %s\n' "$DST/$name" "$hook"
    done
fi
printf 'install-git-hooks: %d failure(s)\n' "$fails"
[ "$fails" -eq 0 ] || exit 2
