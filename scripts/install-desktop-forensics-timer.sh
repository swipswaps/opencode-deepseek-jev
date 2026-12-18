#!/usr/bin/env bash
# install-desktop-forensics-timer.sh — hourly/minute timeline of desktop + windows + processes.
set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE="$UNIT_DIR/desktop-forensics.service"
TIMER="$UNIT_DIR/desktop-forensics.timer"

say() { printf '[forensics-timer] %s\n' "$*"; }

render_service() {
    cat <<UNIT
[Unit]
Description=Record desktop/window/process forensic snapshot
After=default.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/bin/env python3 $REPO/scripts/maintenance/desktop-forensics.py --snapshot
UNIT
}

render_timer() {
    cat <<'UNIT'
[Unit]
Description=Run desktop-forensics snapshot every 60s

[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
RandomizedDelaySec=17s
Persistent=true
Unit=desktop-forensics.service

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
            systemctl --user enable --now desktop-forensics.timer || return 1
            systemctl --user start desktop-forensics.service || true
            say "timer active=$(systemctl --user is-active desktop-forensics.timer 2>&1) enabled=$(systemctl --user is-enabled desktop-forensics.timer 2>&1)"
            systemctl --user list-timers desktop-forensics.timer --no-pager
            return 0
            ;;
        --uninstall)
            systemctl --user disable --now desktop-forensics.timer || true
            python3 - "$TIMER" "$SERVICE" <<'PY'
import sys
from pathlib import Path
for name in sys.argv[1:]:
    p = Path(name)
    if p.exists():
        p.unlink()
PY
            systemctl --user daemon-reload || true
            say "removed desktop-forensics timer/service"
            return 0
            ;;
        --self-test)
            render_service | grep -q 'desktop-forensics.py --snapshot' || { printf 'FAIL service render\n'; return 1; }
            render_timer | grep -q 'OnUnitActiveSec=60s' || { printf 'FAIL timer render\n'; return 1; }
            render_timer | grep -q 'RandomizedDelaySec=17s' || { printf 'FAIL timer jitter\n'; return 1; }
            printf 'PASS desktop-forensics timer render\nresult: PASS\n'
            return 0
            ;;
        *) printf 'usage: %s [--plan|--apply|--uninstall|--self-test]\n' "$0"; return 2 ;;
    esac
}
main "$@"
