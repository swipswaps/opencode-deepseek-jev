#!/usr/bin/env bash
# check-invariants.sh — read-only gate for the fixes applied on ws24.
# Run after every reboot or change. Exit code = number of failed checks.
# No sudo, no writes.
set -u

fails=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
note() { printf 'INFO  %s\n' "$*"; }

# 1. psi-collector must not re-arm at boot (it caused the 5s log/DB churn)
en=$(systemctl is-enabled psi-collector.timer)
ac=$(systemctl is-active psi-collector.timer)
if [ "$en" = "disabled" ] && [ "$ac" = "inactive" ]; then
    pass "psi-collector.timer disabled+inactive"
else
    fail "psi-collector.timer enabled=$en active=$ac  (fix: sudo systemctl disable --now psi-collector.timer)"
fi

# 2. journal must not be gigabytes again
jd=$(journalctl --disk-usage)
case "$jd" in
    *G*) fail "journal is GiB-sized: $jd" ;;
    *)   pass "journal bounded: $jd" ;;
esac

# 3. PostgreSQL data must live on the USB SSD, not the SMR disk
src=$(findmnt -no SOURCE /var/lib/pgsql/data 2>&1)
base="${src%%[*}"
disk=$(lsblk -no PKNAME "$base" 2>&1 | head -1)
tran=$(lsblk -no TRAN "/dev/$disk" 2>&1 | head -1)
if [ -n "$src" ] && [ "$tran" = usb ]; then pass "PGDATA on USB SSD: $src"; else fail "PGDATA not on a USB disk: ${src:-<not mounted>} (tran=$tran)"; fi

# 4. fstab: USB timeout long enough + bind mount present
if grep -q 'device-timeout=120' /etc/fstab; then pass "/mnt/nvme device-timeout=120"; else fail "/mnt/nvme device-timeout not 120"; fi
if grep -q '/mnt/nvme/pgsql-data /var/lib/pgsql/data none bind' /etc/fstab; then pass "PGDATA bind line present"; else fail "PGDATA bind line missing in /etc/fstab"; fi

# 5. terminal mouse/focus/scroll reset installed for this user
if grep -q 'tui-guard:v6' "$HOME/.bashrc" 2>&1 && grep -q '0337' "$HOME/.bashrc" 2>&1 && grep -q '0338' "$HOME/.bashrc" 2>&1; then
    pass "terminal guard v6 (DECSC/DECRC around scroll reset; alt-screen only after TUI) in ~/.bashrc"
elif grep -q 'tui-guard:v2\|tui-guard:v3\|tui-guard:v4\|tui-guard:v5' "$HOME/.bashrc" 2>&1; then
    fail "terminal guard v2/v3/v4/v5 homes the cursor or restores a stale alt cursor; run scripts/terminal-guard-install.sh"
elif grep -q 'tui-guard:v1' "$HOME/.bashrc" 2>&1; then
    fail "terminal guard v1 lacks alt-screen reset; run scripts/terminal-guard-install.sh"
else
    fail "terminal guard missing in ~/.bashrc"
fi

# 6. user services must not start before the M.2 mount
missing=""
for u in laya-serve decision-router opencode-web; do
    rm=$(systemctl --user show "$u" -p RequiresMountsFor --value)
    case "$rm" in *mnt/nvme*) ;; *) missing="$missing $u" ;; esac
done
if [ -z "$missing" ]; then pass "user units RequiresMountsFor=/mnt/nvme"; else fail "units lacking mount dep:$missing"; fi

# 6b. opencode session DB must live on the SSD (was the SMR stall)
if [ "$(readlink "$HOME/.local/share/opencode")" = "/mnt/nvme/opencode-data" ]; then
    pass "opencode DB symlinked to /mnt/nvme/opencode-data"
else
    fail "opencode DB not on SSD (run: opencode-db-move --cutover-when-idle)"
fi
if systemctl --user is-active --quiet opencode-web.service; then pass "opencode-web.service active"; else fail "opencode-web.service inactive"; fi

# 7. syswatch DB monitor is running and the wifi setting is pinned
if systemctl --user is-active --quiet syswatch.timer; then pass "syswatch.timer active (DB monitor)"; else fail "syswatch.timer inactive (run install-syswatch.sh --apply)"; fi
if [ -s /mnt/nvme/syswatch/syswatch.db ]; then pass "syswatch DB present"; else fail "syswatch DB missing"; fi
ws="$(iw dev wlp5s0 get power_save | awk '{print $3}')"
if [ "$ws" = "off" ]; then pass "wifi power_save off (runtime)"; else fail "wifi power_save=$ws"; fi
nmps="$(nmcli -t -f 802-11-wireless.powersave connection show "$(nmcli -t -f GENERAL.CONNECTION dev show wlp5s0 | cut -d: -f2-)" | cut -d: -f2-)"
if [ "$nmps" = "2" ] || [ "${nmps#*disable}" != "$nmps" ]; then pass "wifi powersave pinned in NM profile ($nmps)"; else fail "wifi powersave profile=$nmps (want 2/disable)"; fi

# 8. docker boot split (report only)
bootn=$(docker ps -q | while read -r c; do docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$c"; done | grep -c -E 'always|unless-stopped')
manualn=$(docker ps -q | while read -r c; do docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$c"; done | grep -c '^no$')
note "docker: ${bootn:-0} auto-start, ${manualn:-0} manual at boot"

# 8. live pressure (report only)
note "io pressure: $(cat /proc/pressure/io | tr '\n' ' ')"
note "load: $(cut -d' ' -f1-3 /proc/loadavg)"

printf '\n%s check(s) failed.\n' "$fails"
exit "$fails"
