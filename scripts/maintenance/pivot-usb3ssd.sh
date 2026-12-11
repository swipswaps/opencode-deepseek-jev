#!/usr/bin/env bash
# pivot-usb3ssd.sh — guided pivot of /mnt/nvme to the USB-3 SATA SSD (sdc3 btrfs @opencode).
#   maint pivot              preflight -> migrate -> prompt to power off for the cable swap
#   maint pivot --verify     after boot: sdc on USB-3, /mnt/nvme, data, services
#   maint pivot --status     pending / mount / USB / recent log
#   maint pivot --rollback   plug JMicron back, restore fstab
set -u
SELF="$(readlink -f "$0")"; SUITE="$(cd "$(dirname "$SELF")" && pwd)"
SSD_UUID=b481d3f6-a121-491b-a19e-fb6d31b78c9b
JMICRON_UUID=812537d8-61a8-424f-a5fb-d37ba443718f
M=/mnt/nvme
LIB=/usr/local/lib/maint-suite
PENDING=/var/lib/maint/pivot.pending
LOG=/var/log/maint-pivot.log
UNIT=/etc/systemd/system/opencode-pivot-verify.service
VERIFY_HELPER="$SUITE/usb3-verify.sh"; [ -f "$VERIFY_HELPER" ] || VERIFY_HELPER="$SUITE/../usb3-verify.sh"
MIGRATE="$SUITE/migrate-storage.sh"; [ -f "$MIGRATE" ] || MIGRATE="$SUITE/../maintenance/migrate-storage.sh"

log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"; }
die() { log "FATAL: $*"; exit 1; }
need_root() { [ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "$@"; }
help() {
    printf '%s\n' 'maint pivot — guided pivot to the USB-3 SATA SSD' '' \
        '  maint pivot              preflight + migrate + prompt to power off for the cable swap' \
        '  maint pivot --verify     after boot: sdc on USB-3, /mnt/nvme, data, services' \
        '  maint pivot --status     pending / mount / USB / recent log' \
        '  maint pivot --rollback   plug JMicron back, restore fstab'
}

preflight() {
    [ -b "/dev/disk/by-uuid/$SSD_UUID" ] || die "sdc (UUID $SSD_UUID) not present"
    [ -b "/dev/disk/by-uuid/$JMICRON_UUID" ] || die "JMicron (UUID $JMICRON_UUID) not present (source)"
    findmnt -no SOURCE,FSTYPE,OPTIONS -T "$M" || die "$M not mounted"
    df -h "$M" | tail -1
    log "holders of $M (quit the opencode TUI and Firefox; the copy waits up to 60s):"
    fuser -vm "$M" 2>&1 | head -6
    log "USB now:"; lsusb -t 2>&1 | grep -iE 'mass storage|5000M' || true
    log "PLAN: migrate to sdc btrfs subvol @opencode (Fedora root00/home00 kept),"
    log "      then power off; remove the JMicron from the BLUE port; plug the sdc into it; power on."
    printf 'Type yes to start (services stop; ~40-60 min copy): '
    read -r ans
    [ "$ans" = yes ] || die "aborted"
}

phase1() {
    preflight
    log "=== migration starting (progress below) ==="
    bash "$MIGRATE" --new-device "/dev/disk/by-uuid/$SSD_UUID" --subvol @opencode --apply --reuse \
        || die "migration failed; re-run: maint pivot   (it resumes with --reuse)"
    mkdir -p /var/lib/maint
    : > "$PENDING"
    install -d "$LIB"
    [ "$SELF" = "$LIB/pivot-usb3ssd.sh" ] || install -m 0755 "$SELF" "$LIB/pivot-usb3ssd.sh"
    install -m 0755 "$MIGRATE" "$LIB/migrate-storage.sh"
    install -m 0755 "$VERIFY_HELPER" "$LIB/usb3-verify.sh"
    printf '%s\n' \
        '[Unit]' \
        'Description=Verify opencode USB-3 pivot after reboot' \
        'After=mnt-nvme.mount docker.service' \
        'Wants=mnt-nvme.mount' \
        '' \
        '[Service]' \
        'Type=oneshot' \
        'ExecStart=/usr/local/lib/maint-suite/pivot-usb3ssd.sh --verify' \
        'TimeoutStartSec=300' \
        '' \
        '[Install]' \
        'WantedBy=multi-user.target' > "$UNIT"
    systemctl daemon-reload
    systemctl enable "$UNIT" 2>&1
    log "=== MIGRATION DONE — now the physical swap ==="
    log "1) power off  2) remove the JMicron from the BLUE port  3) plug the sdc (JMS578) into the BLUE port  4) power on"
    log "After boot the verify unit runs automatically; check: maint pivot --status"
    printf 'Press Enter to power off now (Ctrl-C to do it manually): '
    read -r _
    shutdown -h now
}

verify() {
    local src uuid rc
    src="$(findmnt -no SOURCE -T "$M" 2>&1)"; uuid="$(findmnt -no UUID -T "$M" 2>&1)"
    log "verify: $M src=$src uuid=$uuid"
    if [ "$uuid" != "$SSD_UUID" ]; then
        log "FAIL: $M is not the sdc (uuid $uuid, want $SSD_UUID). Swap the cable, or rollback: maint pivot --rollback"
        return 1
    fi
    bash "$VERIFY_HELPER"; rc=$?
    log "usb3-verify rc=$rc; services: $(systemctl is-active docker postgresql 2>&1 | tr '\n' ' ')"
    if [ "$rc" -eq 0 ]; then
        log "PIVOT COMPLETE: USB SSD ($SSD_UUID) on USB-3, data verified."
        rm -f "$PENDING"; systemctl disable "$(basename "$UNIT")" 2>&1
    else
        log "PENDING: USB SSD ($SSD_UUID) not on USB-3 yet ($src). Plug it into the blue USB-3 port, reboot, then: maint pivot --verify"
    fi
    return "$rc"
}

status() {
    log "pending: $([ -f "$PENDING" ] && echo yes || echo no)"
    log "$M: $(findmnt -no SOURCE,FSTYPE,OPTIONS -T "$M" 2>&1)"
    log "uuid: $(findmnt -no UUID -T "$M" 2>&1) (want $SSD_UUID)"
    lsusb -t 2>&1 | grep -iE 'mass storage' || true
    tail -n 12 "$LOG" 2>&1 || true
}

rollback() {
    log "rollback: restoring fstab and remounting the JMicron at $M"
    bash "$MIGRATE" --rollback || die "rollback failed"
    rm -f "$PENDING"
    systemctl disable "$UNIT" 2>&1
    systemctl daemon-reload
    log "rollback done"
}

case "${1:-}" in
    --help|-h) help ;;
    --verify) need_root "$@"; verify ;;
    --status) need_root "$@"; status ;;
    --rollback) need_root "$@"; rollback ;;
    *) need_root "$@"; phase1 ;;
esac
