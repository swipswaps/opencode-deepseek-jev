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
launcher_opencode() {
    cat <<'EOF'
[Desktop Entry]
Type=Application
Name=OpenCode (jev)
Comment=Run the copied OpenCode binary with the shared database
Exec=bash -c 'cd "$HOME/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo" && exec "$HOME/.opencode/bin/opencode"'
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
place_in_home() {
    local h="$1" dest=""
    [ -d "$h" ] || return 1
    if [ -f "$h/.config/user-dirs.dirs" ]; then
        dest=$(grep '^XDG_DESKTOP_DIR=' "$h/.config/user-dirs.dirs" 2>&1 | head -1 | cut -d= -f2- | tr -d '"')
        dest=${dest/\$HOME/$h}
    fi
    [ -n "$dest" ] || dest="$h/Desktop"
    mkdir -p "$dest" || return 1
    local uid gid
    uid=$(stat -c %u "$h" 2>&1)
    gid=$(stat -c %g "$h" 2>&1)
    chown "$uid:$gid" "$dest" 2>&1 || true
    if [ -f "$dest/OPENCODE-INSTALL.txt" ]; then
        cp -a "$dest/OPENCODE-INSTALL.txt" "$dest/OPENCODE-INSTALL.txt.bak.$(date +%Y%m%d-%H%M%S)" 2>&1 || true
    fi
    cp -a "$SRC_GUIDE" "$dest/OPENCODE-INSTALL.txt" || return 1
    launcher > "$dest/Install-OpenCode.desktop" || true
    launcher_opencode > "$dest/OpenCode-jev.desktop" || true
    chown "$uid:$gid" "$dest/OPENCODE-INSTALL.txt" "$dest/Install-OpenCode.desktop" "$dest/OpenCode-jev.desktop" 2>&1 || true
    chmod 0755 "$dest/Install-OpenCode.desktop" "$dest/OpenCode-jev.desktop" 2>&1 || true
    log "placed guide + install/OpenCode launchers on $dest (owner $uid:$gid)"
    return 0
}
apply() {
    need_root "$@"
    [ -f "$SRC_GUIDE" ] || fail "guide missing: $SRC_GUIDE"
    mkdir -p "$TOP" || return 1
    if mountpoint -q "$TOP"; then umount "$TOP" || fail "cannot clear $TOP"; fi
    local dev paths p copied=0 h
    dev="/dev/disk/by-uuid/$UUID"
    [ -e "$dev" ] || fail "device not found: $dev"
    paths=$(btrfs subvolume list /mnt/nvme 2>&1 | awk '{ for (i=1;i<=NF;i++) if ($i=="path") { print $(i+1) } }')
    paths="$paths home @home root @"
    for p in $paths; do
        [ -n "$p" ] || continue
        if ! mount -o rw,subvol="$p" "$dev" "$TOP"; then
            continue
        fi
        if [ -f "$TOP/etc/os-release" ] && grep -q '^VERSION_ID=45' "$TOP/etc/os-release" 2>&1; then
            log "Found Fedora 45 root subvolume: $p"
        fi
        if [ -d "$TOP/owner" ]; then
            place_in_home "$TOP/owner" && copied=1
        fi
        if [ -d "$TOP/home" ]; then
            for h in "$TOP/home"/*; do
                case "$h" in */lost+found) continue ;; esac
                [ -d "$h" ] && place_in_home "$h" && copied=1
            done
        fi
        umount "$TOP" 2>&1 || log "WARN: could not unmount $TOP"
        [ "$copied" -gt 0 ] && break
    done
    if [ "$copied" -eq 0 ]; then
        say "subvolumes found:"
        btrfs subvolume list /mnt/nvme 2>&1 | head -30
        fail "no Fedora 45 home found; see subvolumes above"
        return 1
    fi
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
