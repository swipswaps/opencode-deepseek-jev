#!/usr/bin/env bash
# reboot-verify.sh — script "reboot, then prove the boot improved".
#
#   maint reboot-verify --install   # install+enable the user unit that writes a boot report after login
#   maint reboot-verify --reboot    # self-elevates and reboots
#   maint reboot-verify --report    # print the newest post-boot report log
#   maint reboot-verify --plan      # show the unit/log state (default)
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/opencode-boot-report.service"
LOG="$HOME/.local/state/maint-boot-report.log"
MODE=plan
for a in "$@"; do
    case "$a" in
        --install) MODE=install ;;
        --reboot) MODE=reboot ;;
        --report) MODE=report ;;
        --plan) MODE=plan ;;
    esac
done
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
install_unit() {
    mkdir -p "$UNIT_DIR" "$(dirname "$LOG")" || exit 2
    cat > "$UNIT" <<EOF
[Unit]
Description=maint boot-report after login
After=default.target

[Service]
Type=oneshot
ExecStart=$REPO/scripts/maintenance/boot-report.sh
StandardOutput=append:$LOG
StandardError=append:$LOG
Nice=19
IOSchedulingClass=idle

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload 2>&1 || exit 2
    systemctl --user enable opencode-boot-report.service 2>&1 || exit 2
    printf '[%s] installed %s\n' "$(ts)" "$UNIT"
    printf 'log: %s\n' "$LOG"
}
report_log() {
    printf 'log: %s\n' "$LOG"
    if [ -f "$LOG" ]; then
        awk 'BEGIN{n=0} {a[n++]=$0} END{for(i=(n>60?n-60:0);i<n;i++)print a[i]}' "$LOG"
    else
        printf 'no report yet (reboot after --install)\n'
    fi
}
case "$MODE" in
    install) install_unit ;;
    reboot)
        printf '[%s] rebooting to apply boot changes\n' "$(ts)"
        exec sudo systemctl reboot
        ;;
    report) report_log ;;
    plan)
        printf '=== reboot-verify %s ===\n' "$(ts)"
        printf 'unit: %s\n' "$UNIT"
        printf 'enabled: %s\n' "$(systemctl --user is-enabled opencode-boot-report.service 2>&1)"
        printf 'log: %s (%s)\n' "$LOG" "$([ -f "$LOG" ] && wc -l < "$LOG" || echo absent)"
        printf 'actions: --install, --reboot, --report\n'
        ;;
esac
