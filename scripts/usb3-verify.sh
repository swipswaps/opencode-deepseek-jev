#!/usr/bin/env bash
# usb3-verify.sh — verify the M.2/USB SSD link speed and what lives on it.
# Read-only. PASS = USB-3 link, /mnt/nvme on a USB disk, data present.
set -u
M=/mnt/nvme
fails=0
p() { printf 'PASS  %s\n' "$*"; }
f() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }

all="$(lsusb -t 2>&1 | grep -i 'mass storage')"
link3="$(printf '%s\n' "$all" | grep -E '5000M|10000M' | head -1)"
link="$(printf '%s\n' "$all" | head -1)"
printf 'link: %s\n' "${link:-<none>}"
if [ -n "$link3" ]; then p "USB mass storage on USB-3 (${link3##*, })"; else f "no USB-3 mass storage (link: ${link:-none})"; fi

src="$(findmnt -no SOURCE -T "$M" 2>&1)"
base="${src%%[*}"
disk="$(lsblk -no PKNAME "$base" 2>&1 | head -1)"
tran="$(lsblk -no TRAN "/dev/$disk" 2>&1 | head -1)"
if [ -n "$src" ] && [ "$tran" = usb ]; then p "/mnt/nvme is on a USB disk ($base)"; else f "/mnt/nvme not mounted on a USB disk (src=$src tran=$tran)"; fi
[ -d "$M/docker" ] && p "docker data-root present" || f "docker data missing"
[ -d "$M/firefox/profile" ] && p "firefox profile present" || f "firefox profile missing"
[ -d "$M/pgsql-data" ] && p "postgres data present" || f "postgres data missing"
[ "$(readlink "$HOME/.local/share/opencode" 2>&1)" = "$M/opencode-data" ] && p "opencode DB on SSD" || f "opencode DB not on SSD"

printf 'result: %s (%d failed)\n' "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
