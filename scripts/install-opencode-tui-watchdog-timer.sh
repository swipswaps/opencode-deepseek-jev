#!/usr/bin/env bash
# install-opencode-tui-watchdog-timer.sh — install/verify auto-recovery watchdog.
set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE="$UNIT_DIR/opencode-tui-watchdog.service"
TIMER="$UNIT_DIR/opencode-tui-watchdog.timer"
say() { printf '[tui-watchdog-timer] %s\n' "$*"; }
render_service() {
    cat <<UNIT
[Unit]
Description=Auto-recover persistently frozen opencode TUI
After=default.target

[Service]
Type=oneshot
Nice=10
ExecStart=/usr/bin/env python3 $REPO/scripts/maintenance/opencode-tui-watchdog.py --once
UNIT
}
render_timer() {
    cat <<'UNIT'
[Unit]
Description=Check opencode TUI every 60s

[Timer]
OnBootSec=15s
OnUnitActiveSec=15s
AccuracySec=5s
RandomizedDelaySec=4s
Persistent=true
Unit=opencode-tui-watchdog.service

[Install]
WantedBy=timers.target
UNIT
}
main() {
    local mode="${1:---apply}"
    case "$mode" in
        --plan)
            printf 'would install %s and %s; every 60s\n' "$SERVICE" "$TIMER"
            return 0
            ;;
        --apply)
            mkdir -p "$UNIT_DIR"
            if [ -f "$SERVICE" ]; then cp -p "$SERVICE" "$SERVICE.bak-$(date -u +%Y%m%dT%H%M%SZ)"; fi
            if [ -f "$TIMER" ]; then cp -p "$TIMER" "$TIMER.bak-$(date -u +%Y%m%dT%H%M%SZ)"; fi
            render_service > "$SERVICE"
            render_timer > "$TIMER"
            systemctl --user daemon-reload || return 1
            systemctl --user enable --now opencode-tui-watchdog.timer || return 1
            say "timer active=$(systemctl --user is-active opencode-tui-watchdog.timer 2>&1) enabled=$(systemctl --user is-enabled opencode-tui-watchdog.timer 2>&1)"
            systemctl --user list-timers opencode-tui-watchdog.timer --no-pager
            return 0
            ;;
        --uninstall)
            systemctl --user disable --now opencode-tui-watchdog.timer || true
            python3 - "$TIMER" "$SERVICE" <<'PY'
import sys
from pathlib import Path
for name in sys.argv[1:]:
    p = Path(name)
    if p.exists():
        p.unlink()
PY
            systemctl --user daemon-reload || true
            say "removed opencode-tui-watchdog timer/service"
            return 0
            ;;
        --self-test)
            render_service | grep -q 'opencode-tui-watchdog.py --once' || { printf 'FAIL service render\n'; return 1; }
            render_timer | grep -q 'OnUnitActiveSec=15s' || { printf 'FAIL timer render\n'; return 1; }
            render_timer | grep -q 'RandomizedDelaySec=4s' || { printf 'FAIL timer jitter\n'; return 1; }
            printf 'PASS opencode-tui-watchdog timer render\nresult: PASS\n'
            return 0
            ;;
        *) printf 'usage: %s [--plan|--apply|--uninstall|--self-test]\n' "$0"; return 2 ;;
    esac
}
main "$@"
