#!/usr/bin/env bash
# put-guide-on-fedora45-desktop.sh — place GUIDE.txt and a one-click installer
# launcher on the Fedora 45 desktop, run from the current Fedora 43 system.
#
#   bash scripts/maintenance/put-guide-on-fedora45-desktop.sh --plan
#   sudo bash scripts/maintenance/put-guide-on-fedora45-desktop.sh --apply
#
# It mounts the Crucial btrfs top-level read-write, finds the Fedora 45 home
# (owner), copies OPENCODE-INSTALL.txt and Install-OpenCode.desktop, then
# unmounts. It does not touch Fedora 43's Desktop.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
UUID="${WIFI_CRUCIAL_UUID:-b481d3f6-a121-491b-a19e-fb6d31b78c9b}"
TOP="${F45_TOP:-/mnt/fedora45-top}"
SRC_GUIDE="${F45_GUIDE:-/mnt/nvme/opencode-install/GUIDE.txt}"
MODE=plan
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
fail() { log "FAIL: $*"; return 1; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "${ORIG_ARGS[@]}"; }

launcher() {
    cat <<'EOF'
[Desktop Entry]
Type=Application
Name=Install OpenCode (Fedora 45)
Comment=Install OpenCode + opencode-deepseek-jev from the Crucial payload
Exec=bash -c 'sudo mkdir -p /mnt/nvme; sudo mount -o subvol=@opencode /dev/disk/by-uuid/b481d3f6-a121-491b-a19e-fb6d31b78c9b /mnt/nvme; bash /mnt/nvme/opencode-install/install-opencode-jev.sh --apply; echo; read -r -p "Press Enter to close"'
Terminal=true
Icon=utilities-terminal
EOF
}
plan() {
    say "=== put-guide Fedora 45 desktop plan $(ts) ==="
    say "source guide: $SRC_GUIDE ($([ -f "$SRC_GUIDE" ] && echo present || echo MISSING))"
    say "crucial UUID: $UUID"
    say "mount point: $TOP"
    say "apply: sudo bash $SELF --apply"
    say "This writes only to the Fedora 45 home on the Crucial disk."
}
find_f45_homes() {
    local base h
    while IFS= read -r base; do
        for h in "$base"/*; do
            case "$h" in */lost+found) continue ;; esac
            [ -d "$h" ] && printf '%s\n' "$h"
        done
    done < <(find "$TOP" -maxdepth 3 -type d -name home 2>&1)
}
apply() {
    need_root "$@"
    [ -f "$SRC_GUIDE" ] || fail "guide missing: $SRC_GUIDE"
    mkdir -p "$TOP" || return 1
    if ! mountpoint -q "$TOP"; then
        mount -o rw,subvolid=5 "/dev/disk/by-uuid/$UUID" "$TOP" || fail "cannot mount $UUID at $TOP"
    fi
    local os root= unsure=1 homes h dest
    while IFS= read -r os; do
        if grep -q '^VERSION_ID=45' "$os" 2>&1; then
            root=$(dirname "$(dirname "$os")")
            unsure=0
            log "Found Fedora 45 root: $root ($os)"
            break
        fi
    done < <(find "$TOP" -maxdepth 3 -path '*/etc/os-release' -type f 2>&1)
    if [ "$unsure" -ne 0 ]; then
        log "WARN: could not find VERSION_ID=45 under $TOP; placing in homes anyway"
    fi
    homes=$(find_f45_homes)
    if [ -z "$homes" ]; then
        fail "no /home/* found under the Fedora 45 filesystem"
        umount "$TOP" 2>&1 || true
        return 1
    fi
    while IFS= read -r h; do
        [ -n "$h" ] || continue
        dest=""
        if [ -f "$h/.config/user-dirs.dirs" ]; then
            dest=$(grep '^XDG_DESKTOP_DIR=' "$h/.config/user-dirs.dirs" 2>&1 | head -1 | cut -d= -f2- | tr -d '"')
            dest=${dest/\$HOME/$h}
        fi
        [ -n "$dest" ] || dest="$h/Desktop"
        mkdir -p "$dest" || continue
        if [ -f "$dest/OPENCODE-INSTALL.txt" ]; then
            cp -a "$dest/OPENCODE-INSTALL.txt" "$dest/OPENCODE-INSTALL.txt.bak.$(date +%Y%m%d-%H%M%S)" 2>&1 || true
        fi
        cp -a "$SRC_GUIDE" "$dest/OPENCODE-INSTALL.txt" || { log "WARN: copy failed to $dest"; continue; }
        launcher > "$dest/Install-OpenCode.desktop" || true
        chmod 0755 "$dest/Install-OpenCode.desktop" 2>&1 || true
        log "placed guide + launcher on $dest"
    done <<< "$homes"
    umount "$TOP" 2>&1 || log "WARN: could not unmount $TOP"
    say "Done. Boot Fedora 45; the guide and 'Install OpenCode (Fedora 45)' are on its desktop."
    return 0
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply ;;
            -h|--help) say "usage: $SELF [--plan|--apply]"; return 0 ;;
            *) say "put-guide: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply ;;
    esac
}
main "$@"
