#!/usr/bin/env bash
# boot-guard.sh — install a boot-time recovery unit that runs after /mnt/nvme
# is ready, resets the docker start-limit, starts Docker, then the web.
# Retry-after-mount policy. Fails closed if the mount/UUID is not verified.
#
#   maint boot-guard --plan      # show the unit (no root)
#   sudo maint boot-guard --apply
#   sudo maint boot-guard --remove
set -u
SUITE_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
UNIT=/etc/systemd/system/opencode-boot-recover.service
MODE=plan
case "${1:-}" in
    ""|--plan) MODE=plan ;;
    --apply) MODE=apply ;;
    --remove) MODE=remove ;;
    -h|--help) head -12 "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac

UNIT_BODY='[Unit]
Description=Recover opencode stack after /mnt/nvme is ready (retry-after-mount)
After=mnt-nvme.mount docker.service user@1000.service
Wants=mnt-nvme.mount

[Service]
Type=oneshot
ExecStart=/usr/local/bin/maint recover --boot
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
'

if [ "$MODE" = plan ]; then
    printf 'would install %s:\n\n%s\n' "$UNIT" "$UNIT_BODY"
    printf 'copy maint+recover to /usr/local/lib/maint-suite and symlink /usr/local/bin/maint\n'
    printf 'then: systemctl daemon-reload && systemctl enable opencode-boot-recover.service\n'
    exit 0
fi

[ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "$@"

if [ "$MODE" = remove ]; then
    systemctl disable --now opencode-boot-recover.service 2>&1 || true
    rm -f "$UNIT"
    systemctl daemon-reload
    printf 'removed %s\n' "$UNIT"
    exit 0
fi

LIB=/usr/local/lib/maint-suite
install -d "$LIB" || { printf 'mkdir %s failed\n' "$LIB" >&2; exit 1; }
install -m 0755 "$SUITE_DIR/maint" "$LIB/maint" || { printf 'install maint failed\n' >&2; exit 1; }
install -m 0755 "$SUITE_DIR/recover.sh" "$LIB/recover.sh" || { printf 'install recover failed\n' >&2; exit 1; }
ln -sf "$LIB/maint" /usr/local/bin/maint || { printf 'symlink failed\n' >&2; exit 1; }
printf '%s' "$UNIT_BODY" > "$UNIT" || { printf 'write %s failed\n' "$UNIT" >&2; exit 1; }
systemctl daemon-reload || { printf 'daemon-reload failed\n' >&2; exit 1; }
systemctl enable opencode-boot-recover.service || { printf 'enable failed\n' >&2; exit 1; }
printf 'installed + enabled %s\n' "$UNIT"
printf 'it runs: /usr/local/bin/maint recover --boot (after mnt-nvme.mount)\n'
