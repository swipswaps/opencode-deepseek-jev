#!/usr/bin/env bash
# cleanup-partial-cache.sh — remove ONLY the aborted relocation copies under
# /mnt/nvme/active. It never touches $HOME. Plan by default; --apply deletes.
#
#   bash scripts/cleanup-partial-cache.sh            # plan
#   bash scripts/cleanup-partial-cache.sh --apply    # delete
set -u
BASE=/mnt/nvme/active
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1
[ "$APPLY" = 1 ] || printf 'PLAN (pass --apply to delete)\n'
for d in "$BASE/home-cache" "$BASE/home-npm"; do
    case "$d" in
        "$BASE"/*) ;;
        *) printf 'refusing unsafe path: %s\n' "$d" >&2; exit 2 ;;
    esac
    if [ ! -e "$d" ]; then
        printf 'absent: %s\n' "$d"
        continue
    fi
    du -sh "$d" 2>&1
    if [ "$APPLY" = 1 ]; then
        find "$d" -depth -delete 2>&1 || { printf 'delete failed: %s\n' "$d" >&2; exit 2; }
        printf 'removed: %s\n' "$d"
    else
        printf 'would remove: %s\n' "$d"
    fi
done
df -hT /mnt/nvme 2>&1
ls -ld "$HOME/.cache" "$HOME/.npm" 2>&1
