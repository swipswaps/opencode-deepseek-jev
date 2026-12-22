#!/usr/bin/env bash
# install-local-bin.sh — symlink repo operator scripts into ~/bin so the same
# command works on the shell host (SQL over SSH) and on a client that has copies.
#
#   bash scripts/install-local-bin.sh
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
BIN="${BIN:-$HOME/bin}"
mkdir -p "$BIN" || exit 2
for f in diagnose-client-scroll.sh terminal-guard-install.sh; do
    [ -f "$REPO/scripts/$f" ] || { printf 'missing %s\n' "$REPO/scripts/$f" >&2; exit 2; }
    ln -sf "$REPO/scripts/$f" "$BIN/$f" || exit 2
    printf 'linked %s -> %s\n' "$BIN/$f" "$REPO/scripts/$f"
done
