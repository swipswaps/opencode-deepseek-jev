#!/usr/bin/env bash
# bootstrap-opencode-f45.sh — one-click install + verification for Fedora 45.
#
# The desktop "Install OpenCode (Fedora 45)" launcher runs this. It installs
# OpenCode/config/plugin cache/repo/RAG, links the existing database, fixes
# the WiFi default route, creates the opencode/OpenCode launchers, and prints
# the resolved command, hash, data path, and session count.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
PAYLOAD=$(cd "$(dirname "$SELF")" && pwd)
INSTALL="$PAYLOAD/install-opencode-jev.sh"

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }

main() {
say "=== OpenCode bootstrap $(ts) ==="
if [ ! -f "$INSTALL" ]; then
    say "FAIL: payload not mounted at $PAYLOAD"
    say "mount: sudo mkdir -p /mnt/nvme && sudo mount -o subvol=@opencode /dev/disk/by-uuid/b481d3f6-a121-491b-a19e-fb6d31b78c9b /mnt/nvme"
    return 1
fi
if ! bash "$INSTALL" --apply; then
    say "FAIL: install-opencode-jev.sh --apply returned non-zero"
    return 1
fi

export PATH="$HOME/.local/bin:$HOME/.opencode/bin:/usr/local/bin:$PATH"
hash -r
say ""
say "=== verification ==="
say "opencode: $(command -v opencode 2>&1)"
if command -v opencode > /dev/null; then
    sha256sum "$(command -v opencode)" 2>&1
fi
say "binary:   $HOME/.opencode/bin/opencode"
sha256sum "$HOME/.opencode/bin/opencode" 2>&1
say "data:     $(readlink -f "$HOME/.local/share/opencode" 2>&1)"
if command -v sqlite3 > /dev/null && [ -f "$HOME/.local/share/opencode/opencode.db" ]; then
    say "sessions: $(sqlite3 "$HOME/.local/share/opencode/opencode.db" 'select count(*) from session;' 2>&1)"
else
    ls -l "$HOME/.local/share/opencode/opencode.db" 2>&1
fi
say "launcher: $HOME/Desktop/OpenCode.desktop"
say ""
say "READY. Launch OpenCode on the desktop, or run: opencode"
say "Use /sessions or Ctrl+X then L for Switch session."
}
main "$@"
