#!/usr/bin/env bash
# Read-only inspection of the USB-3 SSD (sdc3, btrfs "fedora") for the pivot.
# Makes NO changes: mounts the btrfs top-level read-only, prints layout/space, unmounts.
set -o pipefail

SSD_UUID=b481d3f6-a121-491b-a19e-fb6d31b78c9b
TMP=

cleanup() {
    if [ -n "$TMP" ] && mountpoint -q "$TMP"; then umount "$TMP"; fi
    if [ -n "$TMP" ]; then rmdir "$TMP" || true; fi
}

inspect() {
    echo "=== lsblk -f /dev/sdc ==="
    lsblk -f /dev/sdc || return 1
    echo "=== blkid ==="
    blkid /dev/sdc1 /dev/sdc2 /dev/sdc3 || true
    echo "=== file -s sdc3 ==="
    file -s /dev/sdc3 || true
    echo "=== selinux ==="
    getenforce || true
    echo "=== current /mnt/nvme (source) ==="
    findmnt /mnt/nvme -o TARGET,SOURCE,FSTYPE,OPTIONS || return 1
    echo "=== source usage (JMicron) ==="
    df -h /mnt/nvme || return 1
    echo "=== source subdirs ==="
    du -sh /mnt/nvme/firefox /mnt/nvme/opencode-data 2>&1 || true
    echo "=== usb tree ==="
    lsusb -t || true
    echo "=== fstab /mnt/nvme + bind ==="
    grep -nE '/mnt/nvme|pgsql' /etc/fstab || true

    TMP=$(mktemp -d /mnt/ssd-inspect.XXXXXX) || { echo "mktemp failed"; return 1; }
    trap cleanup EXIT
    if ! mount -o ro,subvolid=5 "/dev/disk/by-uuid/$SSD_UUID" "$TMP"; then
        echo "mount sdc3 top-level failed"; return 1
    fi
    echo "=== btrfs subvolumes on sdc3 ==="
    btrfs subvolume list "$TMP" 2>&1 || true
    echo "=== top-level entries ==="
    ls -la "$TMP" 2>&1 || true
    echo "=== sdc3 space (btrfs) ==="
    df -h "$TMP" || true
    btrfs filesystem usage "$TMP" 2>&1 || true
    echo "=== fedora25 subvolume sizes (if present) ==="
    for s in root home @root @home; do
        if [ -e "$TMP/$s" ]; then du -sh "$TMP/$s" 2>&1 || true; fi
    done
    echo "=== done (read-only; nothing changed) ==="
}

if [ "$(id -u)" != 0 ]; then
    exec sudo bash "$(readlink -f "$0")" "$@"
fi
inspect
