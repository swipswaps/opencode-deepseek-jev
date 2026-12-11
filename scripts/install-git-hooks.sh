#!/usr/bin/env bash
# install-git-hooks.sh — symlink scripts/git-hooks/* into .git/hooks/.
# Idempotent. Re-run after pulling hook changes.
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
SRC="$REPO/scripts/git-hooks"
DST="$REPO/.git/hooks"
[ -d "$DST" ] || { printf '%s is not a git repo (no .git/hooks)\n' "$REPO" >&2; exit 2; }
fails=0
for hook in "$SRC"/*; do
    [ -f "$hook" ] || continue
    name=$(basename "$hook")
    chmod +x "$hook" || fails=$((fails + 1))
    ln -sf "$hook" "$DST/$name" || fails=$((fails + 1))
    printf 'installed %s -> %s\n' "$DST/$name" "$hook"
done
printf 'install-git-hooks: %d failure(s)\n' "$fails"
[ "$fails" -eq 0 ] || exit 2
