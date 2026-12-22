#!/usr/bin/env bash
# firefox-cache-off.sh — disable Firefox's disk cache (its profile is on the
# USB-2 SSD shared with Docker; disk cache writes there hurt page loads).
# Idempotent, backs up user.js. Takes effect on the next Firefox restart.
#
#   ./firefox-cache-off.sh --dry-run   # default
#   ./firefox-cache-off.sh --apply
#   ./firefox-cache-off.sh --revert
set -u
MODE=dry
case "${1:-}" in
    ""|--dry-run) MODE=dry ;;
    --apply) MODE=apply ;;
    --revert) MODE=revert ;;
    -h|--help) printf 'usage: %s [--dry-run|--apply|--revert]\n' "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac

PROFILES_INI="$HOME/.mozilla/firefox/profiles.ini"
PROFILE=""
if [ -f "$PROFILES_INI" ]; then
    PROFILE="$(grep -E '^Default=' "$PROFILES_INI" | tail -1 | cut -d= -f2-)"
fi
if [ -z "$PROFILE" ]; then
    # fallback: largest places.sqlite under the SSD profile dir
    PROFILE="$(dirname "$(ls -1S /mnt/nvme/firefox/profile/*/places.sqlite 2>&1 | head -1)")"
fi
[ -n "$PROFILE" ] && [ -d "$PROFILE" ] || { printf 'no Firefox profile found\n' >&2; exit 1; }
USERJS="$PROFILE/user.js"

case "$MODE" in
    dry)
        printf 'profile: %s\n' "$PROFILE"
        printf 'would ensure %s contains:\n  user_pref("browser.cache.disk.enable", false);\n  user_pref("browser.cache.disk.capacity", 0);\n' "$USERJS"
        printf 're-run with --apply.\n'
        ;;
    apply)
        bt="$USERJS.bak.$(date +%Y%m%d-%H%M%S)"
        if [ -f "$USERJS" ]; then cp -a "$USERJS" "$bt" || { printf 'backup failed\n' >&2; exit 1; }; fi
        if [ ! -f "$USERJS" ] || ! grep -q 'browser.cache.disk.enable' "$USERJS"; then printf 'user_pref("browser.cache.disk.enable", false);\n' >> "$USERJS"; fi
        if [ ! -f "$USERJS" ] || ! grep -q 'browser.cache.disk.capacity' "$USERJS"; then printf 'user_pref("browser.cache.disk.capacity", 0);\n' >> "$USERJS"; fi
        printf 'updated %s (backup %s). Restart Firefox to apply.\n' "$USERJS" "$bt"
        ;;
    revert)
        bt="$(ls -1t "$USERJS".bak.* 2>&1 | head -1)"
        if [ -n "$bt" ] && [ -f "$bt" ]; then cp -a "$bt" "$USERJS" && printf 'restored %s\n' "$bt"; else printf 'no backup to restore\n' >&2; exit 1; fi
        ;;
esac
