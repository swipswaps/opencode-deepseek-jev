#!/usr/bin/env bash
# verify-reclaim.sh — read-only proof that the reclaim/cleanup landed.
#
#   maint verify-reclaim
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
fails=0
ok() { printf '[%s] PASS  %s\n' "$(ts)" "$*"; }
bad() { printf '[%s] FAIL  %s\n' "$(ts)" "$*"; fails=$((fails + 1)); }
run() { printf '[%s] $ %s\n' "$(ts)" "$*"; "$@"; local rc=$?; printf '[%s]   exit=%s\n' "$(ts)" "$rc"; return "$rc"; }

printf '=== verify-reclaim %s host=%s ===\n' "$(ts)" "$(hostname)"

for d in /mnt/nvme/active/home-cache /mnt/nvme/active/home-npm; do
    if [ -e "$d" ]; then bad "partial still present: $d"; else ok "partial absent: $d"; fi
done
for d in "$HOME/.cache" "$HOME/.npm"; do
    if [ -d "$d" ]; then ok "source present: $d"; else bad "source missing: $d"; fi
done

failed="$(systemctl --failed --no-legend --no-pager 2>&1 | wc -l)"
if [ "$failed" -eq 0 ]; then ok "systemctl --failed: 0"; else bad "systemctl --failed: $failed"; fi

run df -hT /mnt/nvme
used="$(df --output=used -BG /mnt/nvme 2>&1 | tail -1 | tr -dc '0-9')"
if [ -n "$used" ] && [ "$used" -lt 50 ]; then ok "/mnt/nvme used ${used}G (<50G)"; else bad "/mnt/nvme used ${used:-?}G"; fi

if command -v docker >/dev/null && docker info >/dev/null; then
    run docker system df
else
    bad "docker unavailable or daemon down"
fi

cd "$REPO" || exit 2
if [ -z "$(git status --porcelain 2>&1)" ]; then ok "git worktree clean"; else bad "git worktree dirty"; fi
run git status -sb

printf '[%s] result: %s (%d failed)\n' "$(ts)" "$([ "$fails" -eq 0 ] && echo PASS || echo FAIL)" "$fails"
exit "$fails"
