#!/usr/bin/env bash
# install-opencode-jev.sh — one-shot OpenCode + opencode-deepseek-jev install
# from the payload on the Crucial Fedora 45 disk (/mnt/nvme/opencode-install).
#
#   bash /mnt/nvme/opencode-install/install-opencode-jev.sh --plan
#   bash /mnt/nvme/opencode-install/install-opencode-jev.sh --apply
#
# The payload contains the same opencode binary, global config/plugin
# node_modules, a git bundle of this repo, and the referenced RAG tree.
# The OpenCode data is the existing /mnt/nvme/opencode-data (same SQLite DB).
# Do not run Fedora 43 and Fedora 45 against that DB at the same time.
set -u
set -o pipefail

SELF=$(readlink -f "$0")
PAYLOAD=$(cd "$(dirname "$SELF")" && pwd)
BRANCH="${JEV_BRANCH:-chore/remove-opencodereview-fast-search}"
REPO_DIR="${JEV_REPO_DIR:-$HOME/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo}"
RAG_DIR="${JEV_RAG_DIR:-$HOME/Documents/2282af3557819803/repo/production-local-rag}"
DATA_DIR="${JEV_DATA_DIR:-/mnt/nvme/opencode-data}"
DATA_UUID="${JEV_DATA_UUID:-b481d3f6-a121-491b-a19e-fb6d31b78c9b}"
CONFIG_DIR="$HOME/.config/opencode"
BIN_DIR="$HOME/.opencode/bin"
MODE=plan
DEPS=1
ORIG_ARGS=("$@")

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }
fail() { log "FAIL: $*"; return 1; }

backup() {
    local p="$1" b
    { [ -e "$p" ] || [ -L "$p" ]; } || return 0
    b="$p.bak.$(date +%Y%m%d-%H%M%S)"
    mv "$p" "$b" || return 1
    log "backup: $p -> $b"
}
verify_payload() {
    local p
    for p in opencode opencode-jev.bundle repo.tar.gz config/opencode.jsonc config/package.json config/node_modules cache/opencode rag/production-local-rag firmware/rtl8188efw.bin.xz GUIDE.txt; do
        [ -e "$PAYLOAD/$p" ] || fail "payload missing $p"
    done
}
ensure_wifi() {
    local fw="$PAYLOAD/firmware/rtl8188efw.bin.xz"
    log "wifi: correct driver is rtl8188ee (Realtek RTL8188EE); wl/Broadcom is not used"
    if ! modinfo rtl8188ee 2>&1 | grep -q '^filename:'; then
        log "WARN: rtl8188ee module missing; install kernel-modules/linux-firmware from Fedora 45 media"
    fi
    if [ -f "$fw" ] && [ ! -e /lib/firmware/rtlwifi/rtl8188efw.bin.xz ] && [ ! -e /lib/firmware/rtlwifi/rtl8188efw.bin ]; then
        log "installing rtl8188efw firmware"
        sudo install -D -m 0644 "$fw" /lib/firmware/rtlwifi/rtl8188efw.bin.xz || log "WARN: firmware copy failed"
    fi
    if lsmod 2>&1 | grep -q '^wl '; then
        log "unloading unused wl/Broadcom module"
        sudo modprobe -r wl || log "WARN: could not unload wl"
    fi
    printf 'blacklist wl\n' | sudo tee /etc/modprobe.d/blacklist-wl.conf
    sudo modprobe rtl8188ee || log "WARN: modprobe rtl8188ee failed"
    nmcli radio wifi on || true
    if ! ip route show default 2>&1 | grep -q 'default'; then
        local wifi_conn
        wifi_conn=$(nmcli -t -f NAME,TYPE connection show 2>&1 | awk -F: '$2=="802-11-wireless" { print $1; exit }')
        if [ -n "$wifi_conn" ]; then
            log "no default route; enabling $wifi_conn"
            sudo nmcli connection modify "$wifi_conn" ipv4.never-default no connection.autoconnect yes || log "WARN: could not enable $wifi_conn"
            sudo nmcli connection up "$wifi_conn" || log "WARN: could not activate $wifi_conn"
        fi
    fi
    nmcli -f DEVICE,TYPE,STATE dev status 2>&1 | grep -iE 'wifi|wlan|wlp' || true
}
xdg_desktop() {
    local d=""
    if command -v xdg-user-dir > /dev/null; then
        d=$(xdg-user-dir DESKTOP 2>&1)
    fi
    [ -n "$d" ] || d="$HOME/Desktop"
    printf '%s' "$d"
}
make_user_writable() {
    local p="$1"
    [ -e "$p" ] || return 0
    [ -w "$p" ] && return 0
    sudo chown "$(id -u):$(id -g)" "$p" || true
}
copy_guide() {
    local desk
    desk=$(xdg_desktop)
    mkdir -p "$desk" || return 1
    make_user_writable "$desk"
    make_user_writable "$desk/OPENCODE-INSTALL.txt"
    cp "$PAYLOAD/GUIDE.txt" "$desk/OPENCODE-INSTALL.txt" || return 1
    log "guide: $desk/OPENCODE-INSTALL.txt"
}
install_launchers() {
    local desk wrapper
    mkdir -p "$HOME/.local/bin" || return 1
    for wrapper in opencode opencode-jev; do
        make_user_writable "$HOME/.local/bin/$wrapper"
        cat > "$HOME/.local/bin/$wrapper" <<EOF
#!/usr/bin/env bash
cd "$REPO_DIR" || cd "$HOME"
exec "$BIN_DIR/opencode" "\$@"
EOF
        chmod 0755 "$HOME/.local/bin/$wrapper" || return 1
    done
    if [ -e /usr/local/bin/opencode ] && [ ! -L /usr/local/bin/opencode ]; then
        sudo mv /usr/local/bin/opencode "/usr/local/bin/opencode.bak.$(date +%Y%m%d-%H%M%S)" || true
    fi
    sudo ln -sf "$BIN_DIR/opencode" /usr/local/bin/opencode || log "WARN: could not link /usr/local/bin/opencode"
    desk=$(xdg_desktop)
    mkdir -p "$desk" || return 1
    make_user_writable "$desk"
    make_user_writable "$desk/OpenCode.desktop"
    make_user_writable "$desk/OpenCode-jev.desktop"
    make_user_writable "$desk/Install-OpenCode.desktop"
    cat > "$desk/Install-OpenCode.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Install OpenCode (Fedora 45)
Comment=Install, verify, and prepare the OpenCode launchers
Exec=bash -c 'sudo mkdir -p /mnt/nvme; sudo mount -o subvol=@opencode /dev/disk/by-uuid/b481d3f6-a121-491b-a19e-fb6d31b78c9b /mnt/nvme; bash /mnt/nvme/opencode-install/bootstrap-opencode-f45.sh; echo; read -r -p "Press Enter to close"'
Terminal=true
Icon=utilities-terminal
EOF
    cat > "$desk/OpenCode.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=OpenCode
Comment=OpenCode with the shared Fedora 43 database
Exec=$HOME/.local/bin/opencode
Terminal=true
Icon=utilities-terminal
EOF
    cat > "$desk/OpenCode-jev.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=OpenCode (jev)
Comment=Alias of the copied OpenCode binary
Exec=$HOME/.local/bin/opencode-jev
Terminal=true
Icon=utilities-terminal
EOF
    chmod 0755 "$desk/Install-OpenCode.desktop" "$desk/OpenCode.desktop" "$desk/OpenCode-jev.desktop" || true
    log "launchers: $desk/Install-OpenCode.desktop, $desk/OpenCode.desktop (opencode -> $BIN_DIR/opencode)"
}
plan() {
    say "=== install-opencode-jev plan $(ts) ==="
    say "payload=$PAYLOAD"
    say "repo=$REPO_DIR branch=$BRANCH"
    say "rag=$RAG_DIR"
    say "data=$DATA_DIR (current db: $([ -f "$DATA_DIR/opencode.db" ] && echo yes || echo no))"
    say "binary: $(ls -lh "$PAYLOAD/opencode" 2>&1 | awk '{print $5}')"
    say "payload files:"; ls -1 "$PAYLOAD" 2>&1
    if [ -r /etc/os-release ]; then . /etc/os-release; say "current OS: ${PRETTY_NAME:-unknown}"; fi
    say "data owner UID: $(stat -c %u "$DATA_DIR/opencode.db" 2>&1) (current UID $(id -u))"
    say "guide: bash $SELF --guide   # copy to ~/Desktop/OPENCODE-INSTALL.txt"
    say "apply: bash $SELF --apply   # Fedora 45 only"
}
apply() {
    verify_payload || return 1
    if [ -r /etc/os-release ]; then
        . /etc/os-release
        if [ "${VERSION_ID:-}" = "43" ] && [ "${JEV_ALLOW_F43:-0}" != "1" ]; then
            fail "this payload is for Fedora 45; current OS is ${PRETTY_NAME:-Fedora 43}"
            say "use --plan on Fedora 43; run --apply after booting Fedora 45"
            return 1
        fi
    fi
    ensure_wifi || true
    if [ "$DEPS" -eq 1 ]; then
        if ! command -v node >/dev/null 2>&1; then
            log "installing nodejs (repo-tools MCP)"
            sudo dnf install -y nodejs || log "WARN: nodejs install failed; OpenCode still runs without MCP"
        fi
    else
        command -v node >/dev/null 2>&1 || log "WARN: node is missing; repo-tools MCP needs it"
    fi
    if ! command -v git >/dev/null 2>&1 && ! command -v tar >/dev/null 2>&1; then
        fail "git or tar is required"; return 1
    fi
    if [ ! -f "$DATA_DIR/opencode.db" ] && [ -e "/dev/disk/by-uuid/$DATA_UUID" ]; then
        log "mounting $DATA_DIR"
        sudo mkdir -p /mnt/nvme || true
        sudo mount -o subvol=@opencode "/dev/disk/by-uuid/$DATA_UUID" /mnt/nvme || log "WARN: mount failed"
    fi
    if [ ! -f "$DATA_DIR/opencode.db" ]; then
        fail "$DATA_DIR/opencode.db not found. Is $DATA_DIR mounted?"
        say "mount: sudo mkdir -p /mnt/nvme && sudo mount -o subvol=@opencode /dev/disk/by-uuid/$DATA_UUID /mnt/nvme"
        return 1
    fi
    if [ "$(stat -c %u "$DATA_DIR/opencode.db" 2>&1)" != "$(id -u)" ]; then
        fail "$DATA_DIR is owned by UID $(stat -c %u "$DATA_DIR/opencode.db" 2>&1), current UID is $(id -u)"
        say "if intended: sudo chown -R $(id -u):$(id -g) $DATA_DIR"
        return 1
    fi
    [ -w "$DATA_DIR/opencode.db" ] || { fail "$DATA_DIR/opencode.db is not writable"; return 1; }

    log "install binary -> $BIN_DIR/opencode"
    mkdir -p "$BIN_DIR" || return 1
    backup "$BIN_DIR/opencode" || return 1
    install -m 0755 "$PAYLOAD/opencode" "$BIN_DIR/opencode" || return 1

    log "install global config/plugin -> $CONFIG_DIR"
    mkdir -p "$(dirname "$CONFIG_DIR")" || return 1
    backup "$CONFIG_DIR" || return 1
    mkdir -p "$CONFIG_DIR" || return 1
    cp -a "$PAYLOAD/config/opencode.jsonc" "$CONFIG_DIR/" || return 1
    cp -a "$PAYLOAD/config/package.json" "$CONFIG_DIR/" || return 1
    [ -f "$PAYLOAD/config/bun.lock" ] && cp -a "$PAYLOAD/config/bun.lock" "$CONFIG_DIR/"
    cp -a "$PAYLOAD/config/node_modules" "$CONFIG_DIR/" || return 1
    [ -d "$PAYLOAD/config/skills" ] && cp -a "$PAYLOAD/config/skills" "$CONFIG_DIR/"

    log "install plugin cache -> $HOME/.cache/opencode"
    mkdir -p "$HOME/.cache" || return 1
    backup "$HOME/.cache/opencode" || return 1
    cp -a "$PAYLOAD/cache/opencode" "$HOME/.cache/" || return 1

    log "install repo -> $REPO_DIR"
    mkdir -p "$(dirname "$REPO_DIR")" || return 1
    backup "$REPO_DIR" || return 1
    if command -v git >/dev/null 2>&1; then
        git clone -b "$BRANCH" "$PAYLOAD/opencode-jev.bundle" "$REPO_DIR" || return 1
    else
        mkdir -p "$REPO_DIR" || return 1
        tar -xzf "$PAYLOAD/repo.tar.gz" -C "$REPO_DIR" || return 1
        log "git absent; extracted repo.tar.gz snapshot (no git history)"
    fi

    log "install RAG reference -> $RAG_DIR"
    mkdir -p "$(dirname "$RAG_DIR")" || return 1
    backup "$RAG_DIR" || return 1
    cp -a "$PAYLOAD/rag/production-local-rag" "$RAG_DIR" || return 1

    log "link OpenCode data -> $DATA_DIR"
    mkdir -p "$HOME/.local/share" || return 1
    backup "$HOME/.local/share/opencode" || return 1
    ln -sfn "$DATA_DIR" "$HOME/.local/share/opencode" || return 1

    if [ ! -f "$HOME/.bashrc" ] || ! grep -q '\.local/bin' "$HOME/.bashrc"; then
        printf 'export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"\n' >> "$HOME/.bashrc"
        log "added ~/.local/bin and $BIN_DIR to ~/.bashrc"
    fi

    log "verify"
    [ -x "$BIN_DIR/opencode" ] || fail "binary not executable"
    [ -f "$REPO_DIR/opencode.json" ] || fail "repo opencode.json missing"
    [ -f "$DATA_DIR/opencode.db" ] || fail "database missing"
    copy_guide || log "WARN: could not copy the desktop guide"
    install_launchers || log "WARN: could not install the OpenCode launchers"
    timeout 15 "$BIN_DIR/opencode" --version 2>&1 || say "version check timed out (binary is installed)"
    say "READY: cd $REPO_DIR && $BIN_DIR/opencode"
    say "LAUNCHER: OpenCode (jev) on the desktop, or ~/.local/bin/opencode-jev"
    say "GUIDE: the installer copied OPENCODE-INSTALL.txt to your desktop"
    say "WARNING: do not run Fedora 43 and Fedora 45 against this database simultaneously."
    return 0
}
guide_only() {
    verify_payload || return 1
    if [ -r /etc/os-release ]; then
        . /etc/os-release
        if [ "${VERSION_ID:-}" = "43" ] && [ "${JEV_ALLOW_F43:-0}" != "1" ]; then
            fail "--guide is for Fedora 45; current OS is ${PRETTY_NAME:-Fedora 43}"
            say "from Fedora 43 use: sudo bash scripts/maintenance/put-guide-on-fedora45-desktop.sh --apply"
            return 1
        fi
    fi
    copy_guide || return 1
    say "next: bash $SELF --plan; bash $SELF --apply"
}
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --plan|--status) MODE=plan ;;
            --apply) MODE=apply ;;
            --guide) MODE=guide ;;
            --no-deps) DEPS=0 ;;
            -h|--help) say "usage: $SELF [--plan|--apply [--no-deps]|--guide]"; return 0 ;;
            *) say "install-opencode-jev: unknown option $1"; return 2 ;;
        esac
        shift
    done
    case "$MODE" in
        plan) plan ;;
        apply) apply ;;
        guide) guide_only ;;
    esac
}
main "$@"
