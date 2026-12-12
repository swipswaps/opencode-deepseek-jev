#!/usr/bin/env bash
# docker-rebuild-audit.sh — read-only: which compose images are missing locally
# because the reclaim pruned them, and where to rebuild/pull them.
#
#   maint docker-rebuild-audit [ROOT]
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
ROOT="${1:-$REPO}"
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
printf '=== docker-rebuild-audit %s root=%s ===\n' "$(ts)" "$ROOT"
[ -d "$ROOT" ] || { printf 'no such root: %s\n' "$ROOT" >&2; exit 2; }
if command -v rg >/dev/null; then
    tmp="$(mktemp)" || exit 2
    timeout 60 rg --files "$ROOT" -g 'docker-compose*.y*ml' -g 'compose*.y*ml' > "$tmp" 2>&1
    scan_rc=$?
    mapfile -t files < <(sort -u "$tmp")
    rm -f "$tmp"
    [ "$scan_rc" -eq 124 ] && printf '[%s] WARN scan timed out; partial results\n' "$(ts)"
else
    mapfile -t files < <(timeout 60 find "$ROOT" -maxdepth 6 -type f \
        \( -name 'docker-compose*.yml' -o -name 'docker-compose*.yaml' \
           -o -name 'compose*.yml' -o -name 'compose*.yaml' \) 2>&1 | sort -u)
fi
printf '[%s] compose files: %d\n' "$(ts)" "${#files[@]}"
missing=0
for f in "${files[@]}"; do
    while IFS= read -r img; do
        [ -n "$img" ] || continue
        if ! out="$(docker image inspect "$img" 2>&1)"; then
            printf 'MISSING %-60s %s\n' "$img" "$f"
            missing=$((missing + 1))
        fi
    done < <(grep -E '^[[:space:]]*image:[[:space:]]*' "$f" 2>&1 \
        | awk '{print $2}' | tr -d "\"'" | sort -u)
done
printf '[%s] missing images: %d\n' "$(ts)" "$missing"
printf 'hint: for each MISSING line, run "docker compose -f <file> pull" (or "build" if it has a build: section)\n'
[ "$missing" -eq 0 ] || exit 2
