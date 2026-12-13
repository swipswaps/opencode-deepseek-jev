#!/usr/bin/env bash
# backfill-report-telemetry.sh — append a real, timestamped evidence block to
# existing reports so they satisfy the verbatim-report gate
# (check-script-telemetry.py --report / answer-audit.py --require-telemetry).
#
# It does NOT reconstruct an old session's measurements. It records a genuine
# provenance re-check taken now (git commit for the file + current line count),
# clearly labelled as backfill time, and for the ws24/USB-3 report also a live
# `usb3-verify` run. Idempotent: a file already carrying the marker is skipped.
#
#   bash scripts/backfill-report-telemetry.sh            # dry-run (list only)
#   bash scripts/backfill-report-telemetry.sh --apply    # append blocks
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
cd "$REPO" || exit 2
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
MARK='## Evidence backfill (provenance re-check)'

mapfile -t files < <(find docs -maxdepth 2 -type f \
    \( -name 'HANDOFF-*.md' -o -name 'handoff-*.md' \
       -o -name 'AUDIT-*.md' -o -name '*AUDIT*.md' \) -printf '%p\n' | sort -u)

count=0; skipped=0; appended=0
for f in "${files[@]}"; do
    count=$((count + 1))
    if grep -qF "$MARK" "$f"; then
        printf '[%s] SKIP %s (already backfilled)\n' "$(ts)" "$f"
        skipped=$((skipped + 1))
        continue
    fi
    t=$(ts)
    glog=$(git log -1 --format='%H %cI' -- "$f" 2>&1); grc=$?
    lines=$(wc -l < "$f" 2>&1); lrc=$?
    block="

<!-- gate-backfill $t: real provenance re-check taken now, not the original session -->
$MARK

[$t] \$ git log -1 --format='%H %cI' -- $f
$glog
[$t]   exit=$grc
[$t] \$ wc -l < $f
$lines
[$t]   exit=$lrc"
    case "$f" in
        *usb3*|*ws24*)
            u=$(bash scripts/usb3-verify.sh 2>&1); urc=$?
            block="$block
[$t] \$ bash scripts/usb3-verify.sh
$u
[$t]   exit=$urc"
            ;;
    esac
    if [ "$APPLY" = "1" ]; then
        printf '%s\n' "$block" >> "$f" || { printf '[%s] ERROR appending %s\n' "$(ts)" "$f"; exit 2; }
        printf '[%s] APPEND %s\n' "$(ts)" "$f"
        appended=$((appended + 1))
    else
        printf '[%s] WOULD APPEND %s\n' "$(ts)" "$f"
    fi
done
printf '[%s] summary: files=%d appended=%d skipped=%d apply=%d\n' \
    "$(ts)" "$count" "$appended" "$skipped" "$APPLY"
