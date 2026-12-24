#!/usr/bin/env bash
# xdg-portal-xfce-fix.sh - keep xdg-desktop-portal activatable under XFCE.
#
# XFCE 4.20 does not start graphical-session.target, and the distro
# xdg-desktop-portal.service has Requisite=graphical-session.target, so every
# Chromium/Electron portal request fails with "Dependency failed for
# xdg-desktop-portal.service". This installs a user-level override unit with
# the Requisite removed (the session is graphical; DISPLAY/XAUTHORITY are
# imported by /etc/X11/xinit/xinitrc.d/50-systemd-user.sh).
#
# It also scopes QT_NO_XDG_DESKTOP_PORTAL=1 to dnfdragora-updater's user
# autostart entry: with a live portal, Qt tries to register the tray app in
# org.freedesktop.host.portal.Registry, which fails because the non-sandboxed
# Python app has no application id and logs an error.
#
# Usage:
#   bash scripts/maintenance/xdg-portal-xfce-fix.sh --status
#   bash scripts/maintenance/xdg-portal-xfce-fix.sh --install
#   bash scripts/maintenance/xdg-portal-xfce-fix.sh --uninstall
#   bash scripts/maintenance/xdg-portal-xfce-fix.sh --self-test
#
# Exit: 0 ok, 2 failure.
#
# Constraints: no sed, no 2>/dev/null, no set -e, printf only, main() wrapper.

set -o pipefail
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
UNIT_DIR="$CONFIG_DIR/systemd/user"
UNIT="$UNIT_DIR/xdg-desktop-portal.service"
MARKER="# ws24-xfce-portal"
QT_SRC="/etc/xdg/autostart/org.mageia.dnfdragora-updater.desktop"
QT_DST="$CONFIG_DIR/autostart/org.mageia.dnfdragora-updater.desktop"
QT_MARKER="# ws24: disable Qt host-portal registry"
QT_EXEC="Exec=env QT_NO_XDG_DESKTOP_PORTAL=1 /usr/bin/dnfdragora-updater"

render_unit() {
    printf '%s\n' \
        '[Unit]' \
        "$MARKER" \
        'Description=Portal service (XFCE; no graphical-session.target gating)' \
        'PartOf=graphical-session.target' \
        'After=graphical-session.target' \
        '' \
        '[Service]' \
        'Type=dbus' \
        'BusName=org.freedesktop.portal.Desktop' \
        'ExecStart=/usr/libexec/xdg-desktop-portal' \
        'Slice=session.slice'
}

status() {
    printf 'unit=%s exists=%s\n' "$UNIT" "$([ -f "$UNIT" ] && printf yes || printf no)"
    if [ -f "$UNIT" ] && grep -q "$MARKER" "$UNIT"; then
        printf 'marker=present\n'
    else
        printf 'marker=absent\n'
    fi
    printf 'fragment=%s\n' "$(systemctl --user show xdg-desktop-portal.service -p FragmentPath --value)"
    printf 'requisite=%s\n' "$(systemctl --user show xdg-desktop-portal.service -p Requisite --value)"
    printf 'active=%s\n' "$(systemctl --user is-active xdg-desktop-portal.service)"
    printf 'graphical_session=%s\n' "$(systemctl --user is-active graphical-session.target)"
    printf 'qt_autostart_override=%s exists=%s\n' "$QT_DST" "$([ -f "$QT_DST" ] && printf yes || printf no)"
}

install_unit() {
    if [ "$(id -u)" -eq 0 ]; then
        printf 'FAIL: install as the owner user, not root\n'
        return 2
    fi
    mkdir -p "$UNIT_DIR" || return 2
    if [ -f "$UNIT" ] && ! grep -q "$MARKER" "$UNIT"; then
        local backup="$UNIT.bak.$(date +%Y%m%dT%H%M%S)"
        cp -p "$UNIT" "$backup" || return 2
        printf 'backup=%s\n' "$backup"
    fi
    local tmp="$UNIT.tmp.$$"
    render_unit > "$tmp" || return 2
    mv -f "$tmp" "$UNIT" || return 2
    systemctl --user daemon-reload || return 2
    systemctl --user start xdg-desktop-portal.service || return 2
    if [ "$(systemctl --user show xdg-desktop-portal.service -p Requisite --value)" != "" ]; then
        printf 'FAIL: Requisite= still set on xdg-desktop-portal.service\n'
        return 2
    fi
    if [ "$(systemctl --user is-active xdg-desktop-portal.service)" != "active" ]; then
        printf 'FAIL: xdg-desktop-portal.service is not active\n'
        return 2
    fi
    install_qt_autostart || return 2
    printf 'result=PASS unit=%s active=active qt_autostart=%s\n' "$UNIT" "$QT_DST"
    return 0
}

install_qt_autostart() {
    if [ ! -f "$QT_SRC" ]; then
        printf 'skip=qt_autostart_source_missing path=%s\n' "$QT_SRC"
        return 0
    fi
    mkdir -p "$(dirname "$QT_DST")" || return 2
    python3 - "$QT_SRC" "$QT_DST" "$QT_MARKER" "$QT_EXEC" <<'PY'
import sys
from pathlib import Path
src, dst, marker, new_exec = sys.argv[1:5]
text = Path(src).read_text(encoding="utf-8")
if "Exec=" not in text:
    raise SystemExit("FAIL: source autostart file has no Exec= line")
lines = []
for line in text.splitlines():
    if line.startswith("Exec="):
        lines.append(new_exec)
    else:
        lines.append(line)
body = "\n".join(lines) + "\n"
if not body.startswith(marker):
    body = marker + "\n" + body
Path(dst).write_text(body, encoding="utf-8")
print("qt_autostart_written=%s" % dst)
PY
    return $?
}

uninstall_unit() {
    systemctl --user stop xdg-desktop-portal.service
    if [ -f "$UNIT" ]; then
        rm -f "$UNIT" || return 2
    fi
    if [ -f "$QT_DST" ] && grep -q "$QT_MARKER" "$QT_DST"; then
        rm -f "$QT_DST" || return 2
    fi
    systemctl --user daemon-reload || return 2
    printf 'result=PASS removed=%s qt_autostart_removed=%s\n' "$UNIT" "$QT_DST"
    return 0
}

self_test() {
    local fails=0 body
    body="$(render_unit)"
    if printf '%s\n' "$body" | grep -q 'BusName=org.freedesktop.portal.Desktop'; then
        printf 'PASS unit declares portal BusName\n'
    else
        printf 'FAIL unit missing BusName\n'; fails=$((fails + 1))
    fi
    if printf '%s\n' "$body" | grep -q 'ExecStart=/usr/libexec/xdg-desktop-portal'; then
        printf 'PASS unit declares portal ExecStart\n'
    else
        printf 'FAIL unit missing ExecStart\n'; fails=$((fails + 1))
    fi
    if printf '%s\n' "$body" | grep -q '^Requisite='; then
        printf 'FAIL unit must not set Requisite\n'; fails=$((fails + 1))
    else
        printf 'PASS unit has no Requisite gate\n'
    fi
    if printf '%s\n' "$body" | grep -q "$MARKER"; then
        printf 'PASS unit carries marker\n'
    else
        printf 'FAIL unit missing marker\n'; fails=$((fails + 1))
    fi
    if printf '%s\n' "$QT_EXEC" | grep -q 'QT_NO_XDG_DESKTOP_PORTAL=1'; then
        printf 'PASS qt autostart override scopes env\n'
    else
        printf 'FAIL qt autostart override missing env\n'; fails=$((fails + 1))
    fi
    if [ "$fails" -eq 0 ]; then
        printf 'result: PASS\n'
        return 0
    fi
    printf 'result: FAIL (%s)\n' "$fails"
    return 2
}

main() {
    case "${1:-}" in
        --status)
            status
            return 0
            ;;
        --install)
            status
            install_unit || return 2
            status
            return 0
            ;;
        --uninstall)
            status
            uninstall_unit || return 2
            status
            return 0
            ;;
        --self-test)
            self_test
            return $?
            ;;
        *)
            printf 'usage: %s --status|--install|--uninstall|--self-test\n' "$0"
            return 2
            ;;
    esac
}

main "$@"
exit $?
