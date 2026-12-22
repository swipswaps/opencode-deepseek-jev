#!/usr/bin/env bash
# install-maint-suite.sh — sync the repo maintenance suite into the installed
# location that root's PATH uses (/usr/local/lib/maint-suite + /usr/local/bin).
#
# Without this, `sudo maint X` runs the installed copy, which can lag the repo
# (the 2026-12-11 "unknown command: pre-update-guard" trap). `maint X` without
# sudo uses the repo copy and self-elevates, so it is always current.
#
#   maint install-suite            # self-elevates and syncs
#   bash scripts/maintenance/install-maint-suite.sh --plan   # dry run
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
SRC="$REPO/scripts/maintenance"
DST=/usr/local/lib/maint-suite
BIN=/usr/local/bin
PLAN=0
[ "${1:-}" = "--plan" ] && PLAN=1
if [ "$PLAN" = 0 ] && [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$(readlink -f "$0")" "$@"
fi
FILES="maint recover.sh pre-update-guard.sh boot-guard.sh wizard-v8.sh firewalld-fix.sh migrate-storage.sh pivot-usb3ssd.sh check-invariants.sh install-maint-suite.sh boot-report.sh boot-tune.sh reclaim-relocate.sh verify-reclaim.sh docker-rebuild-audit.sh reboot-verify.sh net-fix.sh net-fix-fleet.sh wifi-prefer.sh"
fails=0
[ "$PLAN" = 1 ] || mkdir -p "$DST" || { printf 'cannot mkdir %s\n' "$DST" >&2; exit 2; }
for f in $FILES; do
    src="$SRC/$f"
    dst="$DST/$f"
    if [ ! -f "$src" ]; then printf 'missing source: %s\n' "$src" >&2; fails=$((fails + 1)); continue; fi
    if [ "$PLAN" = 1 ]; then printf 'would install %s\n' "$dst"; continue; fi
    install -m 0755 "$src" "$dst" || fails=$((fails + 1))
    printf 'installed %s\n' "$dst"
done
if [ -f "$REPO/scripts/usb3-verify.sh" ]; then
    if [ "$PLAN" = 1 ]; then
        printf 'would install %s\n' "$DST/usb3-verify.sh"
    else
        install -m 0755 "$REPO/scripts/usb3-verify.sh" "$DST/usb3-verify.sh" || fails=$((fails + 1))
        printf 'installed %s\n' "$DST/usb3-verify.sh"
    fi
fi
if [ "$PLAN" = 1 ]; then
    printf 'would link %s -> %s\n' "$BIN/maint" "$DST/maint"
else
    ln -sf "$DST/maint" "$BIN/maint" || fails=$((fails + 1))
    printf 'linked %s -> %s\n' "$BIN/maint" "$DST/maint"
fi
printf 'install-maint-suite: %d failure(s), plan=%d\n' "$fails" "$PLAN"
[ "$fails" -eq 0 ] || exit 2
