#!/usr/bin/env bash
# host-preflight.sh — measure the actual host state BEFORE asserting health.
# Read-only. Complements preflight.sh (which is spend/readiness).
set -u
M=/mnt/nvme
fails=0
p() { printf 'PASS  %s\n' "$*"; }
f() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
w() { printf 'WARN  %s\n' "$*"; }

echo "=== host-preflight $(date -Iseconds) ==="

fu=$(systemctl --failed --no-pager --plain 2>&1 | awk '$1 ~ /\.(service|socket|mount|timer|target|path)$/ {print $1}' | head -20)
if [ -z "$fu" ]; then
    p "no failed system units"
else
    f "failed system units: $(printf '%s' "$fu" | tr '\n' ' ')"
    for u in $fu; do
        printf '  journal %s: %s\n' "$u" "$(journalctl -u "$u" -n 2 --no-pager -o cat 2>&1 | tr '\n' ' ')"
    done
fi

for u in docker docker.socket containerd; do
    st=$(systemctl is-active "$u" 2>&1)
    if [ "$st" = "active" ]; then p "$u active"; else f "$u $st"; fi
done

if mountpoint -q "$M"; then p "$M mounted"; else f "$M not mounted"; fi
src=$(findmnt -no SOURCE -T "$M" 2>&1)
uuid=$(findmnt -no UUID -T "$M" 2>&1)
fs=$(awk '$2=="/mnt/nvme" && $1 ~ /^UUID=/{sub("UUID=","",$1);print $1;exit}' /etc/fstab 2>&1)
if [ "$uuid" = "$fs" ]; then p "mount UUID matches fstab ($uuid)"; else f "UUID mismatch mount=$uuid fstab=$fs"; fi

tgt=$(readlink /home/owner/.local/share/opencode 2>&1)
if [ -n "$tgt" ] && [ -d "$tgt" ]; then p "opencode symlink resolves -> $tgt"; else f "opencode symlink missing/dangling ($tgt)"; fi

db="$M/opencode-data/opencode.db"
if [ -f "$db" ]; then
    n=$(sqlite3 "$db" "SELECT count(*) FROM session;" 2>&1)
    case "$n" in ''|*[!0-9]*) f "opencode DB query failed: $n" ;; *) p "opencode DB sessions=$n" ;; esac
else
    f "opencode DB missing at $db"
fi

wst=$(systemctl --user show opencode-web.service -p ActiveState -p NRestarts --value 2>&1 | tr '\n' ' ')
case "$wst" in active*) p "web active ($wst)" ;; *) f "web $wst" ;; esac
cst=$(docker ps --filter name=opencode-deepseek-web --format '{{.Status}}' 2>&1)
case "$cst" in *healthy*) p "container healthy" ;; *) f "container: ${cst:-none}" ;; esac

ms=$(lsusb -t 2>&1 | grep -i 'mass storage' | head -1)
case "$ms" in
    *usb-storage*) p "USB driver usb-storage (UAS ignored)" ;;
    *uas*) w "USB driver uas (JMS583 quirk not applied)" ;;
    *) f "no USB mass storage device" ;;
esac
case "$ms" in *5000M*|*10000M*) p "USB link 5000M+" ;; *480M*) w "USB link 480M (USB2)" ;; esac
q=$(cat /proc/cmdline 2>&1 | grep -o 'usb-storage.quirks=[^ ]*')
if [ -n "$q" ]; then p "cmdline $q"; else w "cmdline lacks usb-storage.quirks (reboot to apply the grubby quirk)"; fi

printf 'RESULT: %s (%d failed)\n' "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
