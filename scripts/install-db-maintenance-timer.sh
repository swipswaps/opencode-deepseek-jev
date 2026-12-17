#!/usr/bin/env bash
# install-db-maintenance-timer.sh — install/verify the user weekly DB backup timer.
set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE="$UNIT_DIR/db-maintenance.service"
TIMER="$UNIT_DIR/db-maintenance.timer"

say() { printf '[db-timer] %s\n' "$*"; }

render_service() {
    cat <<UNIT
[Unit]
Description=Weekly verified SQLite/PostgreSQL database maintenance
After=default.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=1800
ExecStart=/usr/bin/bash $REPO/scripts/db-maintenance.sh --retain 3
UNIT
}

render_timer() {
    cat <<'UNIT'
[Unit]
Description=Run db-maintenance weekly

[Timer]
OnCalendar=Sun *-*-* 03:30:00
Persistent=true
RandomizedDelaySec=10m
Unit=db-maintenance.service

[Install]
WantedBy=timers.target
UNIT
}

main() {
    local mode="${1:---apply}"
    case "$mode" in
        --plan)
            printf 'would install %s and %s; keep=3; OnCalendar=Sun 03:30\n' "$SERVICE" "$TIMER"
            return 0
            ;;
        --apply)
            mkdir -p "$UNIT_DIR"
            if [ -f "$SERVICE" ]; then cp -p "$SERVICE" "$SERVICE.bak-$(date -u +%Y%m%dT%H%M%SZ)"; fi
            if [ -f "$TIMER" ]; then cp -p "$TIMER" "$TIMER.bak-$(date -u +%Y%m%dT%H%M%SZ)"; fi
            render_service > "$SERVICE"
            render_timer > "$TIMER"
            systemctl --user daemon-reload || return 1
            systemctl --user enable --now db-maintenance.timer || return 1
            say "installed $SERVICE"
            say "installed $TIMER"
            say "timer active=$(systemctl --user is-active db-maintenance.timer 2>&1) enabled=$(systemctl --user is-enabled db-maintenance.timer 2>&1)"
            systemctl --user list-timers db-maintenance.timer --no-pager
            return 0
            ;;
        --uninstall)
            systemctl --user disable --now db-maintenance.timer || true
            python3 - "$TIMER" "$SERVICE" <<'PY'
import sys
from pathlib import Path
for name in sys.argv[1:]:
    p = Path(name)
    if p.exists():
        p.unlink()
PY
            systemctl --user daemon-reload || true
            say "removed db-maintenance timer/service"
            return 0
            ;;
        --self-test)
            render_service | grep -q 'db-maintenance.sh --retain 3' || { printf 'FAIL service render\n'; return 1; }
            render_timer | grep -q 'OnCalendar=Sun' || { printf 'FAIL timer render\n'; return 1; }
            printf 'PASS db-maintenance timer render\nresult: PASS\n'
            return 0
            ;;
        *)
            printf 'usage: %s [--plan|--apply|--uninstall|--self-test]\n' "$0"
            return 2
            ;;
    esac
}

main "$@"
