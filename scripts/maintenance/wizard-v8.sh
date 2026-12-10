#!/usr/bin/env bash
# wizard.sh — one guided command for the opencode/USB recovery. Walks the
# operator step by step, performs the scripted actions, stops only for
# human-only checkpoints (close apps, swap cable, reboot), and verifies each.
#
#   sudo maint wizard          # interactive walkthrough (self-elevates)
#   maint wizard --check       # read-only: current state + the step list
#
# Resumable: run the same command again after a reboot or a cable swap.
set -u
SELF=$(readlink -f "$0")
SUITE=$(cd "$(dirname "$SELF")" && pwd)
REPO=$(cd "$SUITE/../.." && pwd)
MAINT="$SUITE/maint"
M=/mnt/nvme
OWNER=owner
UID_O=$(id -u "$OWNER")
TS=$(date +%Y%m%d-%H%M%S)
LOG="/var/log/maint-wizard-$TS.log"
MODE=run
YES=0
for a in "$@"; do
    case "$a" in
        --check) MODE=check ;;
        --yes) YES=1 ;;
        -h|--help) head -12 "$0"; exit 0 ;;
    esac
done

log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"; }
run_verbatim() {
    local out rc
    printf '[%s] $ %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$LOG"
    out=$("$@" 2>&1); rc=$?
    printf '%s\n' "$out" | tee -a "$LOG"
    printf '[%s] exit=%s\n' "$(date +%H:%M:%S)" "$rc" | tee -a "$LOG"
    return "$rc"
}
show_verbatim() {
    local out rc
    printf '[%s] $ %s\n' "$(date +%H:%M:%S)" "$*"
    out=$("$@" 2>&1); rc=$?
    printf '%s\n' "$out"
    printf '[%s] exit=%s\n' "$(date +%H:%M:%S)" "$rc"
    return "$rc"
}
step() { printf '\n=== %s ===\n' "$*" | tee -a "$LOG"; }
ask() {  # prompt default(y|n)
    local p="$1" d="${2:-y}" r
    [ "$YES" = 1 ] && return 0
    if [ "$d" = y ]; then read -r -p "$p [Y/n] " r; case "$r" in ""|[yY]*) return 0;; *) return 1;; esac
    else read -r -p "$p [y/N] " r; case "$r" in [yY]*) return 0;; *) return 1;; esac; fi
}
pause() { read -r -p "$1 (press Enter) " _; }
ask_critical() { local p="$1" r; read -r -p "$p [y/N] " r; case "$r" in [yY]*) return 0;; *) return 1;; esac; }
mount_ok() { mountpoint -q "$M" || return 1; local s u f; s=$(findmnt -no SOURCE -T "$M"); u=$(findmnt -no UUID -T "$M" 2>&1); f=$(awk '$2=="/mnt/nvme" && $1 ~ /^UUID=/{sub("UUID=","",$1);print $1;exit}' /etc/fstab); [ "$u" = "$f" ]; }
docker_ok() { systemctl is-active --quiet docker && docker ps --filter name=opencode-deepseek-web --format '{{.Status}}' 2>&1 | grep -q healthy; }
firewalld_failed() { systemctl is-failed --quiet firewalld; }
quirk_in_cmdline() { grep -q 'usb-storage.quirks=152d:0583:u' /proc/cmdline; }
usb_5000() { lsusb -t 2>&1 | grep -i 'mass storage' | grep -qE '5000M|10000M'; }
bootguard_installed() { systemctl is-enabled --quiet opencode-boot-recover.service; }
usys() { runuser -u "$OWNER" -- env XDG_RUNTIME_DIR="/run/user/$UID_O" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_O/bus" systemctl --user "$@"; }

state_summary() {
    printf 'mount/UUID : %s\n' "$(mount_ok && echo OK || echo FAIL)"
    printf 'docker/web : %s\n' "$(docker_ok && echo OK || echo FAIL)"
    printf 'firewalld  : %s\n' "$(firewalld_failed && echo FAILED || echo ok)"
    printf 'quirk      : %s\n' "$(quirk_in_cmdline && echo in-cmdline || echo MISSING)"
    printf 'usb link   : %s\n' "$(usb_5000 && echo 5000M+ || echo 480M)"
    printf 'boot guard : %s\n' "$(bootguard_installed && echo installed || echo missing)"
}

if [ "$MODE" = check ]; then
    printf '=== current state (verbatim) ===\n'
    show_verbatim findmnt -no SOURCE,FSTYPE,TARGET,UUID -T "$M"
    show_verbatim mountpoint "$M"
    show_verbatim lsblk -o NAME,SIZE,FSTYPE,UUID,MOUNTPOINTS
    show_verbatim readlink /home/owner/.local/share/opencode
    show_verbatim sqlite3 /mnt/nvme/opencode-data/opencode.db "SELECT count(*) FROM session;"
    show_verbatim systemctl show docker docker.socket containerd -p Id -p ActiveState -p Result -p NRestarts
    show_verbatim systemctl --user show opencode-web.service -p ActiveState -p SubState -p Result -p NRestarts
    show_verbatim docker ps --filter name=opencode-deepseek-web --format '{{.Names}} {{.Status}}'
    show_verbatim grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline
    show_verbatim bash -c "lsusb -t | grep -i 'mass storage'"
    show_verbatim systemctl is-enabled opencode-boot-recover.service
    show_verbatim systemctl show firewalld -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts -p TimeoutStartUSec
    printf '\n=== walkthrough (sudo maint wizard) ===\n'
    printf '1 mount/UUID gate (checkpoint: cable/port; no mkdir)\n'
    printf '2 docker + web recover (scripted, 5s telemetry)\n'
    printf '3 firewalld failed at boot (repair first: reset-failed + start with telemetry; disable only as fallback)\n'
    printf '4 JMS583 quirk permanent (grubby + modprobe.d; reboot)\n'
    printf '5 USB2 480M (checkpoint: swap cable to USB3; reconnect)\n'
    printf '6 boot guard install (retry-after-mount)\n'
    printf '7 invariants gate\n'
    exit 0
fi

if [ ! -t 0 ] && [ "$YES" = 0 ]; then
    printf 'FATAL: no TTY (SSH dropped?). Run inside tmux: maint tmux   (or pass --yes for scripted actions)\n' >&2
    exit 3
fi
[ "$(id -u)" -eq 0 ] || exec sudo bash "$SELF" "$@"
log "wizard start; log $LOG"
log "== state (verbatim commands + output) =="
run_verbatim systemctl show docker docker.socket -p Id -p ActiveState -p Result -p NRestarts
run_verbatim usys show opencode-web.service -p ActiveState -p SubState -p Result -p NRestarts
run_verbatim docker ps --filter name=opencode-deepseek-web --format '{{.Names}} {{.Status}}'
run_verbatim findmnt -no SOURCE,FSTYPE,TARGET,UUID -T "$M"
run_verbatim readlink /home/owner/.local/share/opencode
run_verbatim sqlite3 /mnt/nvme/opencode-data/opencode.db "SELECT count(*) FROM session;"
run_verbatim grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline
run_verbatim bash -c "lsusb -t | grep -i 'mass storage'"
run_verbatim systemctl is-enabled opencode-boot-recover.service

step "1/7 mount + UUID gate"
if mount_ok; then log "step 1 ok (verbatim above)"; else
    log "FAIL: $M not a verified mount. Check the JMS583 cable/port (do NOT mkdir the target, PR #58227)."
    n=0
    while ! mount_ok; do
        pause "Fix the USB cable/port, then"
        mount "$M" 2>&1 | tee -a "$LOG" || true
        n=$((n+1)); [ "$n" -gt 5 ] && { log "still failing; stopping"; exit 1; }
    done
    log "step 1 ok (verbatim above)"
fi

step "2/7 docker + web"
if docker_ok; then log "step 2 ok (verbatim above)"; else
    log "recovering (reset start-limit, start docker, start web) — telemetry below"
    bash "$MAINT" recover 2>&1 | tee -a "$LOG" || true
    docker_ok && log "step 2 ok (verbatim above)" || { log "FAIL docker/web; see verbatim above; re-run: maint wizard"; exit 1; }
fi

step "3/7 firewalld (failed at boot)"
if firewalld_failed; then
    log "firewalld timed out at boot (45s; verbatim in journal). Repair first: reset-failed + start with telemetry."
    if ask "Attempt to fix firewalld now?" y; then
        systemctl reset-failed firewalld 2>&1 | tee -a "$LOG" || true
        systemctl start --no-block firewalld 2>&1 | tee -a "$LOG" || true
        i=0
        while [ "$i" -lt 60 ]; do
            st=$(systemctl show firewalld -p ActiveState --value 2>&1)
            res=$(systemctl show firewalld -p Result --value 2>&1)
            last=$(journalctl -u firewalld -n 1 --no-pager -o cat 2>&1 | tail -1)
            log "wait firewalld ${i}s state=${st:-?} result=${res:-?} last='${last:-<none>}'"
            [ "$st" = active ] && break
            [ "$st" = failed ] && break
            sleep 5; i=$((i + 5))
        done
        if systemctl is-active --quiet firewalld; then
            run_verbatim systemctl show firewalld -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts -p TimeoutStartUSec
            run_verbatim timeout 5 firewall-cmd --state
            run_verbatim timeout 5 firewall-cmd --get-default-zone
            run_verbatim timeout 5 firewall-cmd --get-active-zones
            run_verbatim timeout 5 firewall-cmd --list-all
            run_verbatim journalctl -u firewalld -n 20 --no-pager -o short-iso
            run_verbatim cat /etc/firewalld/firewalld.conf
            run_verbatim bash -c "nft list ruleset | head -60"
            log "NOTE: runtime start only; the journal shows the boot start timed out (Result=timeout, TimeoutStartUSec=45s). If it recurs, choose disable or fix the backend."
            if ask_critical "Order firewalld after docker.service for durability? (keeps firewall)"; then
                bash "$SUITE_DIR/firewalld-fix.sh" --after-docker 2>&1 | tee -a "$LOG"
            fi
            log "step 3 ok (verbatim above)"
        else
            log "repair failed; verbatim journal:"
            journalctl -u firewalld -n 50 --no-pager 2>&1 | tee -a "$LOG" || true
            systemctl status firewalld --no-pager -n 20 2>&1 | tee -a "$LOG" || true
            log "options: fix the nftables backend/ruleset, set FirewallBackend in /etc/firewalld/firewalld.conf, or disable."
            if ask_critical "Order firewalld after docker.service instead? (keeps firewall)"; then
                bash "$SUITE_DIR/firewalld-fix.sh" --after-docker 2>&1 | tee -a "$LOG"
            fi
            if ask_critical "Disable firewalld instead? (security trade-off)"; then
                systemctl disable --now firewalld 2>&1 | tee -a "$LOG" || true
                firewalld_failed && log "still failed" || log "firewalld disabled"
            else log "SKIP firewalld (left failed; fix backend/ruleset)"; fi
        fi
    else
        if ask_critical "Order firewalld after docker.service? (keeps firewall)"; then
            bash "$SUITE_DIR/firewalld-fix.sh" --after-docker 2>&1 | tee -a "$LOG"
        fi
        if ask_critical "Disable firewalld instead? (security trade-off)"; then
            systemctl disable --now firewalld 2>&1 | tee -a "$LOG" || true
            firewalld_failed && log "still failed" || log "firewalld disabled"
        else log "SKIP firewalld"; fi
    fi
else run_verbatim systemctl show firewalld -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts -p TimeoutStartUSec; log "step 3 ok (verbatim above)"; fi

step "4/7 JMS583 UAS quirk (permanent)"
if quirk_in_cmdline; then run_verbatim grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline; log "step 4 ok (verbatim above)"; else
    log "running cmdline lacks usb-storage.quirks=152d:0583:u (driver usb-storage now, but not guaranteed at boot)."
    log "Permanent = grubby cmdline + modprobe.d; runtime-only needs a replug/rebind (forensic_v15)."
    if ask "Apply the permanent quirk now?" y; then
        grubby --update-kernel=ALL --args="usb-storage.quirks=152d:0583:u" 2>&1 | tee -a "$LOG" || true
        printf 'options usb-storage quirks=152d:0583:u\n' > /etc/modprobe.d/99-jms583.conf
        log "applied to grubby + /etc/modprobe.d/99-jms583.conf"
        if ask_critical "Reboot now to put it in the running cmdline?"; then
            log "rebooting; after reboot re-run: maint wizard"; systemctl reboot; exit 0
        fi
    else log "SKIP quirk"; fi
fi

step "5/7 USB link (480M -> USB3)"
if usb_5000; then run_verbatim bash -c "lsusb -t | grep -i 'mass storage'"; log "step 5 ok (verbatim above)"; else
    log "USB link is 480M (USB2). A USB3 port + USB3 cable gives ~10x; the JMS583 supports it."
    if ask "Walk through the cable swap now?" n; then
        pause "Close Firefox and quit the opencode TUI, then"
        n=0
        while [ -n "$(fuser -m "$M" 2>&1 | tr -s ' \t' '\n' | grep -E '^[0-9]+$')" ]; do
            log "still held by: $(fuser -m "$M" 2>&1)"; n=$((n+1)); [ "$n" -gt 30 ] && { log "still busy; stopping"; exit 1; }; sleep 2
        done
        bash "$MAINT" disconnect 2>&1 | tee -a "$LOG" || true
        pause "Move the enclosure to a USB3 port with a USB3 cable, then"
        bash "$MAINT" reconnect 2>&1 | tee -a "$LOG" || true
        usb_5000 && run_verbatim bash -c "lsusb -t | grep -i 'mass storage'"; log "step 5 ok (verbatim above)" || log "still 480M: the port or cable is USB2 (or use: sudo maint migrate --new-device /dev/sdX1 --plan)"
    else log "SKIP cable swap (or use: sudo maint migrate --new-device /dev/sdX1 --plan)"; fi
fi

step "6/7 boot guard (retry-after-mount)"
if bootguard_installed; then run_verbatim systemctl is-enabled opencode-boot-recover.service; log "step 6 ok (verbatim above)"; else
    if ask "Install the boot-time recover unit?" y; then
        bash "$MAINT" boot-guard --apply 2>&1 | tee -a "$LOG" || true
        bootguard_installed && run_verbatim systemctl is-enabled opencode-boot-recover.service; log "step 6 ok (verbatim above)" || log "FAIL boot guard"
    else log "SKIP boot guard"; fi
fi

step "7/7 invariants"
bash "$SUITE/check-invariants.sh" 2>&1 | tee -a "$LOG" || true
printf '\n=== verify ===\n'; bash "$REPO/scripts/host-preflight.sh" 2>&1 | tail -20 | tee -a "$LOG"
log "done. Re-run 'sudo maint wizard' anytime; it resumes from the first failing step."
