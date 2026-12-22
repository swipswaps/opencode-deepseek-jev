#!/usr/bin/env bash
# copy-fedora45-file.sh — copy a file from the Fedora 45 home subvolume to the
# shared @opencode payload, run from Fedora 43 with sudo.
#
#   bash scripts/maintenance/copy-fedora45-file.sh --plan
#   sudo bash scripts/maintenance/copy-fedora45-file.sh
#
# Default source: /home/owner/Documents/9e3e.../notes/9e3e..._0120.txt
# Default dest:   /mnt/nvme/opencode-install/from-f45-notes.txt
set -u
set -o pipefail

SELF=$(readlink -f "$0")
UUID="${WIFI_CRUCIAL_UUID:-b481d3f6-a121-491b-a19e-fb6d31b78c9b}"
TOP="${F45_TOP:-/mnt/f45-read}"
SRC="${F45_SRC:-/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/notes/9e3e0363-0237-4c38-93dc-ce25e2f1ec37_0120.txt}"
DEST="${F45_DEST:-/mnt/nvme/opencode-install/from-f45-notes.txt}"
MODE=apply
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
fail() { log "FAIL: $*"; return 1; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }

plan() {
    say "=== copy-fedora45-file plan $(ts) ==="
    say "source: $SRC"
    say "dest:   $DEST"
    say "crucial UUID: $UUID"
    say "apply: sudo bash $SELF"
}
apply() {
    need_root "$@"
    [ -e "/dev/disk/by-uuid/$UUID" ] || fail "device not found: /dev/disk/by-uuid/$UUID"
    [ -d "$(dirname "$DEST")" ] || fail "dest directory missing: $(dirname "$DEST")"
    mkdir -p "$TOP" || return 1
    if mountpoint -q "$TOP"; then umount "$TOP" || fail "cannot clear $TOP"; fi
    local paths p rel cand
    paths=$(btrfs subvolume list /mnt/nvme 2>&1 | awk '{ for (i=1;i<=NF;i++) if ($i=="path") { print $(i+1) } }')
    paths="$paths home @home root @"
    rel="${SRC#/home/}"
    for p in $paths; do
        [ -n "$p" ] || continue
        mount -o ro,subvol="$p" "/dev/disk/by-uuid/$UUID" "$TOP" || continue
        for cand in "$TOP$SRC" "$TOP/$rel" "$TOP/home/$rel"; do
            if [ -f "$cand" ]; then
                cp "$cand" "$DEST" || { umount "$TOP"; fail "copy failed: $cand"; return 1; }
                chmod 0644 "$DEST" 2>&1 || true
                log "copied $cand -> $DEST"
                umount "$TOP" 2>&1 || true
                return 0
            fi
        done
        umount "$TOP" 2>&1 || true
    done
    fail "source not found on the Fedora 45 subvolumes: $SRC"
    say "subvolumes:"; btrfs subvolume list /mnt/nvme 2>&1 | head -20
    return 1
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --src) shift; SRC="${1:-$SRC}" ;;
            --dest) shift; DEST="${1:-$DEST}" ;;
            -h|--help) say "usage: $SELF [--plan|--src PATH|--dest PATH]"; return 0 ;;
            *) say "copy-fedora45-file: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply "$@" ;;
    esac
}
main "$@"
