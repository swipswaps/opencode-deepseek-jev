#!/usr/bin/env bash
# migrate-storage.sh — move the *device* behind /mnt/nvme to a new SSD (e.g. the
# USB-3 external) while keeping the mountpoint /mnt/nvme, so Docker, Postgres,
# Firefox and the opencode DB keep their existing paths.
#
#   sudo maint migrate --new-device /dev/sdX --plan          # show steps
#   sudo maint migrate --new-device /dev/sdX --format --yes --apply
#   sudo maint migrate --rollback                            # restore last fstab
#
# The old SSD is left intact (unmounted) as rollback/backup. Do NOT format the
# old device. Quit the opencode TUI and close Firefox before --apply.
set -u
ORIG_ARGS=("$@")
SELF="$(readlink -f "$0")"; SUITE_DIR="$(cd "$(dirname "$SELF")" && pwd)"

M=/mnt/nvme
NEW=/mnt/new
OWNER=owner
UID_O=$(id -u "$OWNER")
DEV=""
SUBVOL=""
DO_FORMAT=0
DO_YES=0
DO_APPLY=0
DO_REUSE=0
MODE=plan
case "${1:-}" in
    --rollback) MODE=rollback ;;
esac

log() { printf '%s\n' "$*"; }
die() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --new-device) DEV="${2:-}"; shift 2 ;;
        --new-device=*) DEV="${1#*=}"; shift ;;
        --new-mount) NEW="${2:-}"; shift 2 ;;
        --new-mount=*) NEW="${1#*=}"; shift ;;
        --subvol) SUBVOL="${2:-}"; shift 2 ;;
        --subvol=*) SUBVOL="${1#*=}"; shift ;;
        --format) DO_FORMAT=1; shift ;;
        --yes) DO_YES=1; shift ;;
        --apply) DO_APPLY=1; shift ;;
        --reuse) DO_REUSE=1; shift ;;
        --rollback) MODE=rollback; shift ;;
        --plan) MODE=plan; shift ;;
        -h|--help) head -20 "$0"; exit 0 ;;
        *) die "unknown: $1" ;;
    esac
done

if [ "$MODE" = rollback ]; then
    [ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "${ORIG_ARGS[@]}"
    bak="$(ls -1t /etc/fstab.bak.* 2>&1 | head -1)"
    [ -n "$bak" ] && [ -f "$bak" ] || die "no /etc/fstab.bak.* found"
    log "restoring $bak -> /etc/fstab"
    cp -a "$bak" /etc/fstab || die "restore failed"
    mountpoint -q "$M" && umount "$M" 2>&1
    systemctl daemon-reload
    mount "$M" 2>&1 || die "mount $M failed after rollback"
    log "rollback mounted: $(findmnt -no SOURCE,TARGET -T "$M")"
    exit 0
fi

[ -n "$DEV" ] || die "need --new-device /dev/sdX"
[ -b "$DEV" ] || die "not a block device: $DEV"
if [ -n "$SUBVOL" ] && [ "$DO_FORMAT" = 1 ]; then die "--subvol and --format are mutually exclusive"; fi

if [ "$DO_APPLY" = 0 ]; then
    log "PLAN:"
    if [ -n "$SUBVOL" ]; then log "  target: btrfs subvol $SUBVOL on $DEV (Fedora subvols kept intact)"; fi
    if [ -n "$SUBVOL" ]; then log "  1 mount $DEV at $NEW (btrfs subvol $SUBVOL; no format)"; else log "  1 mount $DEV at $NEW (format ext4 first if --format --yes)"; fi
    log "  2 stop web/dashboard, docker, postgresql; require Firefox/TUI closed"
    log "  3 rsync $M/ -> $NEW/  (verify sqlite quick_check, pg_controldata)"
    log "  4 umount $NEW and $M; back up /etc/fstab"
    if [ -n "$SUBVOL" ]; then log "  5 set /mnt/nvme to btrfs subvol=$SUBVOL on $DEV"; else log "  5 set the /mnt/nvme fstab UUID to $(blkid -s UUID -o value "$DEV" 2>&1)"; fi
    log "  6 mount $M (new device), start services, verify (usb3-verify)"
    log "  old SSD left unmounted for rollback; rollback: sudo maint migrate --rollback"
    if [ -n "$SUBVOL" ]; then log "run with: --apply"; else log "run with: --apply (and --format --yes to mkfs $DEV)"; fi
    exit 0
fi

[ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "${ORIG_ARGS[@]}"
OLD_UUID="$(findmnt -no UUID -T "$M" 2>&1)"

user_systemctl() {
    runuser -u "$OWNER" -- env XDG_RUNTIME_DIR="/run/user/$UID_O" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_O/bus" \
        systemctl --user "$@"
}
holders_pids() { fuser -vm "$M" 2>&1 | awk '$2 ~ /^[0-9]+$/ {print $2}' | sort -u | tr '\n' ' '; }
stop_users() {
    user_systemctl stop opencode-web.service syswatch.timer 2>&1 || log "warn: user unit stop"
    systemctl stop docker.socket docker 2>&1 || log "warn: docker stop"
    systemctl stop containerd 2>&1 || log "warn: containerd stop"
    systemctl stop postgresql 2>&1 || log "warn: postgres stop"
    local i pids
    for i in $(seq 1 30); do
        pids="$(holders_pids)"
        [ -z "$pids" ] && return 0
        log "waiting: /mnt/nvme held by $pids (close Firefox, quit the opencode TUI)"
        sleep 2
    done
    fuser -vm "$M" 2>&1
    die "still busy — quit the opencode TUI/Firefox (holders above); re-run maint pivot"
}
start_services() {
    systemctl start postgresql 2>&1 || log "warn: postgres start"
    systemctl start docker 2>&1 || log "warn: docker start"
    user_systemctl start opencode-web.service syswatch.timer 2>&1 || log "warn: user unit start"
}

if [ "$DO_FORMAT" = 1 ] && [ -z "$SUBVOL" ]; then
    [ "$DO_YES" = 1 ] || die "--format is destructive; add --yes"
    log "mkfs.ext4 -F -L nvme3 $DEV"
    mkfs.ext4 -F -L nvme3 "$DEV" || die "mkfs failed"
fi

if [ -n "$SUBVOL" ]; then
    TOP="$NEW.top"
    mkdir -p "$TOP" || die "mkdir $TOP failed"
    mountpoint -q "$TOP" && umount "$TOP" 2>&1
    mount -o subvolid=5 "$DEV" "$TOP" || die "mount top $DEV $TOP failed"
    if btrfs subvolume show "$TOP/$SUBVOL" >/dev/null; then
        if [ "$DO_REUSE" = 1 ]; then
            log "reusing existing subvolume $SUBVOL (resume)"
        else
            umount "$TOP" 2>&1; die "subvolume $SUBVOL already exists on $DEV (add --reuse to resume)"
        fi
    else
        btrfs subvolume create "$TOP/$SUBVOL" || { umount "$TOP" 2>&1; die "btrfs subvolume create failed"; }
    fi
    umount "$TOP" 2>&1 || die "umount $TOP failed"
    mkdir -p "$NEW" || die "mkdir $NEW failed"
    mountpoint -q "$NEW" && umount "$NEW" 2>&1
    mount -o subvol="$SUBVOL" "$DEV" "$NEW" || die "mount subvol $SUBVOL $NEW failed"
else
    mkdir -p "$NEW" || die "mkdir $NEW failed"
    if ! mountpoint -q "$NEW"; then
        mount "$DEV" "$NEW" || die "mount $DEV $NEW failed"
    fi
fi
NEWUUID="$(blkid -s UUID -o value "$DEV" 2>&1)"
[ -n "$NEWUUID" ] || die "cannot read UUID on $DEV"

src_kb=$(df -Pk "$M" | awk 'NR==2{print $3}')
avail_kb=$(df -Pk "$NEW" | awk 'NR==2{print $4}')
log "source used ${src_kb}KiB, target free ${avail_kb}KiB"
awk -v a="$avail_kb" -v s="$src_kb" 'BEGIN{exit !(a > s*1.1)}' || die "not enough free space on $NEW (need >10% margin)"

log "== stopping users =="
stop_users

log "== copying $M/ -> $NEW/ (USB-3 target; progress) =="
rsync -aHAX --partial --delete --exclude=/lost+found --info=progress2 "$M/" "$NEW/"; _rc=$?
if [ "$_rc" -ne 0 ] && [ "$_rc" -ne 23 ]; then die "rsync failed (code $_rc)"; fi
if [ "$_rc" -eq 23 ]; then log "warn: rsync code 23 (some attrs skipped; verifying data)"; fi

log "== verifying the copy =="
if [ -f "$NEW/opencode-data/opencode.db" ]; then
    printf 'opencode integrity: '; sqlite3 "$NEW/opencode-data/opencode.db" "PRAGMA quick_check;" 2>&1 | head -1
fi
if [ -f "$NEW/syswatch/syswatch.db" ]; then
    printf 'syswatch integrity: '; sqlite3 "$NEW/syswatch/syswatch.db" "PRAGMA quick_check;" 2>&1 | head -1
fi
if [ -d "$NEW/pgsql-data" ]; then
    runuser -u postgres -- pg_controldata "$NEW/pgsql-data" 2>&1 | grep -E 'Database cluster state|Database system identifier' || log "warn: pg_controldata"
fi

log "== switching /mnt/nvme to the new device =="
umount "$NEW" 2>&1 || die "umount $NEW failed"
if mountpoint -q /var/lib/pgsql/data; then umount /var/lib/pgsql/data 2>&1 || die "umount pgdata bind failed"; fi
if mountpoint -q "$M"; then findmnt -R -o TARGET,SOURCE,FSTYPE "$M" 2>&1 || true; umount -R "$M" 2>&1 || { fuser -vm "$M" 2>&1; die "umount -R $M failed — containers/containerd or a submount holds it (see findmnt -R above); stop them and re-run maint pivot"; }; fi
ts="$(date +%Y%m%d-%H%M%S)"
cp -a /etc/fstab "/etc/fstab.bak.$ts" || die "fstab backup failed"
python3 - "$NEWUUID" "$SUBVOL" <<'PY'
import sys
new = sys.argv[1]
subvol = sys.argv[2] if len(sys.argv) > 2 else ""
p = "/etc/fstab"
lines = open(p).read().splitlines()
hit = False
for i, l in enumerate(lines):
    parts = l.split()
    if len(parts) >= 2 and parts[1] == "/mnt/nvme" and parts[0].startswith("UUID="):
        if subvol:
            lines[i] = "UUID=%s /mnt/nvme btrfs subvol=%s,defaults,noatime,seclabel,nofail,x-systemd.device-timeout=120 0 0" % (new, subvol)
        else:
            parts[0] = "UUID=" + new
            lines[i] = " ".join(parts)
        hit = True
open(p, "w").write("\n".join(lines) + "\n")
print("fstab updated" if hit else "WARN: no /mnt/nvme UUID line found")
PY
if [ -n "$OLD_UUID" ] && ! grep -q ' /mnt/jmicron ' /etc/fstab; then
    printf 'UUID=%s /mnt/jmicron ext4 noauto,nofail,noatime,x-systemd.device-timeout=120 0 2\n' "$OLD_UUID" >> /etc/fstab
fi
systemctl daemon-reload
if ! mount "$M"; then
    log "mount new failed; restoring fstab"
    cp -a "/etc/fstab.bak.$ts" /etc/fstab
    systemctl daemon-reload
    mount "$M" 2>&1 || log "warn: could not remount old device"
    die "migration aborted; fstab restored"
fi
log "mounted: $(findmnt -no SOURCE,FSTYPE,TARGET -T "$M")"
if ! mountpoint -q /var/lib/pgsql/data; then mount /var/lib/pgsql/data 2>&1 || die "remount pgdata bind failed"; fi
bash "$SUITE_DIR/../usb3-verify.sh" || true
lsusb -t | grep -E "Mass Storage|5000M" || true
start_services
log "MIGRATION COMPLETE. Old SSD left unmounted for rollback."
log "rollback: sudo maint migrate --rollback   (restores /etc/fstab.bak.$ts)"
