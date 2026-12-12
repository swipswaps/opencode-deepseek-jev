#!/usr/bin/env bash
# docker-rebuild-audit.sh — read-only: which compose images are missing locally
# because the reclaim pruned them, and where to rebuild/pull them.
#
#   maint docker-rebuild-audit [ROOT]
set -u
ROOT="${1:-$HOME/Documents}"
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
printf '=== docker-rebuild-audit %s root=%s ===\n' "$(ts)" "$ROOT"
[ -d "$ROOT" ] || { printf 'no such root: %s\n' "$ROOT" >&2; exit 2; }
mapfile -t files < <(timeout 60 find "$ROOT" -maxdepth 5 -type f \
    \( -name 'docker-compose.yml' -o -name 'docker-compose.yaml' \
       -o -name 'compose.yml' -o -name 'compose.yaml' \) 2>&1 | sort -u)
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
[ "$missing" -eq 0 ] || exit 1
