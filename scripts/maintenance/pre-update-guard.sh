#!/usr/bin/env bash
# pre-update-guard.sh — before a kernel/GRUB update, prove the ESP and /boot are
# mounted and prebuild the out-of-tree akmods so the next boot does not build.
#
#   maint pre-update-guard            # read-only plan (no sudo)
#   sudo maint pre-update-guard --apply   # prebuild akmods (self-elevates)
#
# The 2026-12-09 handoff's residual risk: a kernel/GRUB update while the SMR disk
# is still enumerating can miss the ESP. Every probe prints verbatim telemetry.
set -u
MODE=plan
[ "${1:-}" = "--apply" ] && MODE=apply
if [ "$MODE" = apply ] && [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$(readlink -f "$0")" --apply
fi
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
fails=0
p() { printf '[%s] PASS  %s\n' "$(ts)" "$*"; }
f() { printf '[%s] FAIL  %s\n' "$(ts)" "$*"; fails=$((fails + 1)); }
run() {
    printf '[%s] $ %s\n' "$(ts)" "$*"
    "$@"
    local rc=$?
    printf '[%s]   exit=%s\n' "$(ts)" "$rc"
    return "$rc"
}

printf '=== pre-update-guard %s mode=%s host=%s ===\n' "$(ts)" "$MODE" "$(hostname)"

run uname -r

if run mountpoint -q /boot/efi; then
    p "/boot/efi mounted"
else
    f "/boot/efi not mounted — mount it before a kernel/GRUB update"
fi
if run mountpoint -q /boot; then
    p "/boot mounted"
else
    f "/boot not mounted"
fi
run findmnt -no SOURCE,UUID,FSTYPE /boot
run findmnt -no SOURCE,UUID,FSTYPE /boot/efi
run lsblk -no NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/sda
run systemctl show boot-efi.mount boot.mount -p Id -p ActiveState -p SubState -p Result
run grep -nE '[[:space:]]/boot' /etc/fstab

extra="/lib/modules/$(uname -r)/extra"
mods="$(find "$extra" -mindepth 1 -maxdepth 1 -print 2>&1)"; mrc=$?
printf '[%s] $ find %s -mindepth 1 -maxdepth 1 -print\n' "$(ts)" "$extra"
printf '%s\n' "$mods"
printf '[%s]   exit=%s\n' "$(ts)" "$mrc"
if [ "$mrc" -eq 0 ] && [ -n "$mods" ]; then
    p "akmods built for $(uname -r)"
else
    f "no akmods in $extra — run: maint pre-update-guard --apply"
fi

if run command -v akmods; then
    p "akmods present"
else
    f "akmods is not installed"
fi

if [ "$MODE" = apply ]; then
    if command -v akmods; then
        run akmods --force || f "akmods --force failed"
        run ls "$extra"
    fi
fi

printf '[%s] result: %s (%d failed)\n' \
    "$(ts)" "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
