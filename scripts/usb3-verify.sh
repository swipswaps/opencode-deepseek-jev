#!/usr/bin/env bash
# usb3-verify.sh — verify the USB SSD link speed and what lives on it.
# Read-only. Prints VERBATIM telemetry (each command, its raw output, exit code,
# and timestamp) before the PASS/FAIL summary, so the result is auditable.
# PASS = USB-3 link, /mnt/nvme on a USB disk, data present.
set -u
M=/mnt/nvme
fails=0
RAW=""
now() { date '+%Y-%m-%dT%H:%M:%S%z'; }
p() { printf '[%s] PASS  %s\n' "$(now)" "$*"; }
f() { printf '[%s] FAIL  %s\n' "$(now)" "$*"; fails=$((fails + 1)); }
# raw CMD...: print "$ CMD", the exact output, and its exit code; sets RAW to it.
raw() {
    local rc
    printf '[%s] $ %s\n' "$(now)" "$*"
    RAW="$("$@" 2>&1)"; rc=$?
    printf '%s\n' "$RAW"
    printf '[%s]   exit=%s\n' "$(now)" "$rc"
    return "$rc"
}

printf '=== usb3-verify start %s host=%s user=%s ===\n' "$(now)" "$(hostname)" "$(id -un)"

raw lsusb -t
all="$(printf '%s\n' "$RAW" | grep -i 'mass storage')"
link3="$(printf '%s\n' "$all" | grep -E '5000M|10000M' | head -1)"
link="$(printf '%s\n' "$all" | head -1)"
printf 'link: %s\n' "${link:-<none>}"
if [ -n "$link3" ]; then p "USB mass storage on USB-3 (${link3##*, })"; else f "no USB-3 mass storage (link: ${link:-none})"; fi

raw findmnt -no SOURCE,UUID,FSTYPE -T "$M"
src="$(printf '%s\n' "$RAW" | awk 'NR==1{print $1}')"
base="${src%%[*}"
raw lsblk -no PKNAME "$base"
disk="$(printf '%s\n' "$RAW" | head -1)"
raw lsblk -no TRAN "/dev/$disk"
tran="$(printf '%s\n' "$RAW" | head -1)"
if [ -n "$src" ] && [ "$tran" = usb ]; then p "/mnt/nvme is on a USB disk ($base)"; else f "/mnt/nvme not mounted on a USB disk (src=$src tran=$tran)"; fi

raw ls -ld "$M/docker"
[ -d "$M/docker" ] && p "docker data-root present" || f "docker data missing"
raw ls -ld "$M/firefox/profile"
[ -d "$M/firefox/profile" ] && p "firefox profile present" || f "firefox profile missing"
raw ls -ld "$M/pgsql-data"
[ -d "$M/pgsql-data" ] && p "postgres data present" || f "postgres data missing"

OHOME="$(getent passwd owner | cut -d: -f6)"; [ -n "$OHOME" ] || OHOME=/home/owner
DBLINK="$OHOME/.local/share/opencode"
raw readlink "$DBLINK"
DBTARGET="$RAW"
[ "$DBTARGET" = "$M/opencode-data" ] && p "opencode DB on SSD" || f "opencode DB not on SSD ($DBLINK -> ${DBTARGET:-<missing>})"

printf '[%s] result: %s (%d failed)\n' "$(now)" "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
