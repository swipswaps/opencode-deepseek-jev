#!/usr/bin/env bash
# install-node-parity.sh — install root watchdog + persistent test tooling.
# Reads system-autoheal.py, install-playwright-node.sh, test-network-rustdesk.py
# from the repo beside this script, or from ~/.local/bin staged copies.
# Root needed for /opt kit and root system-autoheal timer.

set -u
IFS=$' \t\n'
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
KIT_ROOT="${KIT_ROOT:-/opt/opencode-deepseek-jev}"
STAGE="${HOME}/.local/bin"

say() { printf '[node-parity] %s\n' "$*"; }

find_src() {
    local rel="$1" alt="$2" p
    for p in "$REPO/$rel" "$SCRIPT_DIR/../$rel" "$STAGE/$alt"; do
        if [ -f "$p" ]; then
            printf '%s\n' "$p"
            return 0
        fi
    done
    return 1
}

SUDO=""
if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
elif sudo -n true; then
    SUDO="sudo -n"
else
    say "BLOCKER=sudo_password_required"
    say "run this in your terminal on this node: sudo bash $0"
    exit 2
fi

main() {
    local autoheal test_script playwright_install dest rc
    autoheal="$(find_src scripts/maintenance/system-autoheal.py system-autoheal.py)" || {
        say "FAIL missing system-autoheal.py in repo or $STAGE"
        return 1
    }
    test_script="$(find_src scripts/test-network-rustdesk.py test-network-rustdesk.py)" || {
        say "FAIL missing test-network-rustdesk.py in repo or $STAGE"
        return 1
    }
    playwright_install="$(find_src scripts/maintenance/install-playwright-node.sh install-playwright-node.sh)" || {
        say "FAIL missing install-playwright-node.sh in repo or $STAGE"
        return 1
    }
    say "sources autoheal=$autoheal test=$test_script playwright=$playwright_install"
    for spec in \
        "$autoheal:$KIT_ROOT/scripts/maintenance/system-autoheal.py:0755" \
        "$playwright_install:$KIT_ROOT/scripts/maintenance/install-playwright-node.sh:0755" \
        "$test_script:$KIT_ROOT/scripts/test-network-rustdesk.py:0644"; do
        src="${spec%%:*}"; rest="${spec#*:}"; dest="${rest%%:*}"; mode="${rest##*:}"
        $SUDO install -d -m 0755 "$(dirname "$dest")"
        $SUDO install -m "$mode" "$src" "$dest"
        say "installed $dest"
    done
    $SUDO python3 "$KIT_ROOT/scripts/maintenance/system-autoheal.py" --install-service --yes
    rc=$?
    if [ "$rc" -ne 0 ]; then
        say "FAIL system-autoheal install rc=$rc"
        return 1
    fi
    printf 'system-autoheal.timer active=%s\n' "$(systemctl is-active system-autoheal.timer 2>&1)"
    printf 'test_script=%s\n' "$(test -f "$KIT_ROOT/scripts/test-network-rustdesk.py" && echo present || echo missing)"
    say "PASS"
    return 0
}

main "$@"
