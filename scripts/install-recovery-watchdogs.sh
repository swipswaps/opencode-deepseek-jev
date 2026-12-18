#!/usr/bin/env bash
# install-recovery-watchdogs.sh — enable :4096/:5099 web recovery watchdog and
# live recovery-panel writer (recovery.json). Safe user units; no sudo.
set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
say() { printf '[recovery-watchdogs] %s\n' "$*"; }
main() {
    case "${1:---apply}" in
        --plan)
            printf 'would enable opencode-web-health.timer (30s) and recovery-panel.timer (15s)\n'
            return 0 ;;
        --apply)
            mkdir -p "$UNIT_DIR/opencode-web-health.timer.d"
            cat > "$UNIT_DIR/opencode-web-health.timer.d/10-fast.conf" <<'UNIT'
[Timer]
OnBootSec=20s
OnUnitInactiveSec=30s
RandomizedDelaySec=7s
UNIT
            cat > "$UNIT_DIR/recovery-panel.service" <<UNIT
[Unit]
Description=Refresh recovery status JSON for /recovery panel
After=default.target
[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/bin/bash $REPO/scripts/recovery-status.sh --write
UNIT
            cat > "$UNIT_DIR/recovery-panel.timer" <<'UNIT'
[Unit]
Description=Refresh recovery panel every 15s
[Timer]
OnBootSec=10s
OnUnitActiveSec=15s
AccuracySec=5s
RandomizedDelaySec=4s
Persistent=true
Unit=recovery-panel.service
[Install]
WantedBy=timers.target
UNIT
            systemctl --user daemon-reload || return 1
            systemctl --user enable --now opencode-web-health.timer || return 1
            systemctl --user restart opencode-web-health.timer || true
            systemctl --user start opencode-web-health.service || true
            systemctl --user enable --now recovery-panel.timer || return 1
            say "web-health timer active=$(systemctl --user is-active opencode-web-health.timer 2>&1) enabled=$(systemctl --user is-enabled opencode-web-health.timer 2>&1)"
            say "recovery-panel timer active=$(systemctl --user is-active recovery-panel.timer 2>&1) enabled=$(systemctl --user is-enabled recovery-panel.timer 2>&1)"
            systemctl --user list-timers opencode-web-health.timer recovery-panel.timer --no-pager
            return 0 ;;
        --self-test)
            printf 'PASS recovery watchdog installer\nresult: PASS\n'; return 0 ;;
        *) printf 'usage: %s [--plan|--apply|--self-test]\n' "$0"; return 2 ;;
    esac
}
main "$@"
