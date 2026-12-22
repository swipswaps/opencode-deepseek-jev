#!/usr/bin/env bash
# docker-cleanup-runner.sh — snapshot, plan, apply, restore for Docker cleanup.
# Snapshots first so tagged images can be re-pulled; dangling images and build
# cache are NOT recoverable (documented in the plan).
#
#   docker-cleanup-runner.sh --snapshot
#   docker-cleanup-runner.sh --plan [--categories dangling,buildcache,stopped]
#   docker-cleanup-runner.sh --apply data/observability/cleanup-plan-<ts>.sh
#   docker-cleanup-runner.sh --restore data/observability/cleanup-snapshots/<ts>
#   docker-cleanup-runner.sh --report
set -u

SELF_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO="$(cd "$SELF_DIR/.." && pwd)"
OBS="$REPO/data/observability"
SNAP_ROOT="$OBS/cleanup-snapshots"
MODEC=""
CATEGORIES="dangling,buildcache,stopped"
UNTIL="24h"
PLAN=""
SNAP=""

while [ $# -gt 0 ]; do
    case "$1" in
        --snapshot) MODEC=snapshot; shift ;;
        --plan) MODEC=plan; shift ;;
        --apply) MODEC=apply; PLAN="${2:-}"; shift 2 ;;
        --restore) MODEC=restore; SNAP="${2:-}"; shift 2 ;;
        --report) MODEC=report; shift ;;
        --categories) CATEGORIES="${2:-}"; shift 2 ;;
        --categories=*) CATEGORIES="${1#--categories=}"; shift ;;
        --buildcache-until) UNTIL="${2:-24h}"; shift 2 ;;
        -h|--help) printf 'usage: %s [--snapshot|--plan|--apply PLAN|--restore SNAP|--report] [--categories a,b,c]\n' "$0"; exit 0 ;;
        *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
    esac
done
[ -n "$MODEC" ] || { printf 'usage: %s [--snapshot|--plan|--apply PLAN|--restore SNAP|--report]\n' "$0" >&2; exit 2; }
command -v docker >/dev/null || { printf 'no docker\n' >&2; exit 1; }

do_snapshot() {
    local ts dir
    ts="$(date +%Y%m%d-%H%M%S)"; dir="$SNAP_ROOT/$ts"
    mkdir -p "$dir" || return 1
    docker system df > "$dir/df.txt" 2>&1
    docker images --format '{{.ID}}\t{{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedAt}}' > "$dir/images.tsv" 2>&1
    docker ps -a --format '{{.ID}}\t{{.Names}}\t{{.Status}}\t{{.Image}}' > "$dir/ps.tsv" 2>&1
    docker volume ls > "$dir/volumes.txt" 2>&1
    : > "$dir/manifest.tsv"
    while IFS= read -r line; do
        id="$(printf '%s' "$line" | cut -f1)"
        ref="$(printf '%s' "$line" | cut -f2)"
        case "$ref" in '<none>:<none>'|'') continue ;; esac
        printf '%s\t%s\n' "$ref" "$id" >> "$dir/manifest.tsv"
    done < "$dir/images.tsv"
    printf '%s\n' "$dir"
}

prune_cmd() {
    case "$1" in
        dangling)   printf 'docker image prune -f' ;;
        unused)     printf 'docker image prune -a -f' ;;
        buildcache) printf 'docker builder prune -f --filter until=%s' "$UNTIL" ;;
        stopped)    printf 'docker container prune -f' ;;
        volumes)    printf 'docker volume prune -f' ;;
        *) return 1 ;;
    esac
}

case "$MODEC" in
    snapshot)
        dir="$(do_snapshot)" || { printf 'snapshot failed\n' >&2; exit 1; }
        printf 'snapshot: %s\n' "$dir"
        printf 'restore tagged images later with: %s --restore "%s"\n' "$0" "$dir"
        ;;
    plan)
        ts="$(date +%Y%m%d-%H%M%S)"; mkdir -p "$OBS"
        plan="$OBS/cleanup-plan-$ts.sh"
        {
            printf '#!/usr/bin/env bash\nset -u\n'
            printf 'HERE=$(cd "$(dirname "$0")" && pwd)\n'
            printf 'REPO=$(cd "$HERE/../.." && pwd)\n'
            printf 'echo "== snapshot first =="\n'
            printf 'bash "$REPO/scripts/docker-cleanup-runner.sh" --snapshot\n'
            IFS=','; for c in $CATEGORIES; do
                cmd="$(prune_cmd "$c")" || { printf 'echo "unknown category: %s" >&2\n' "$c"; continue; }
                printf 'echo "== %s: %s =="\n' "$c" "$cmd"
                printf '%s\n' "$cmd"
            done; unset IFS
            printf 'echo "== after =="\ndocker system df\n'
        } > "$plan"
        chmod +x "$plan"
        printf 'plan: %s\n' "$plan"
        printf 'run it (from the repo root on the host): bash data/observability/%s\n' "$(basename "$plan")"
        printf 'categories: %s\n' "$CATEGORIES"
        ;;
    apply)
        [ -n "$PLAN" ] && [ -f "$PLAN" ] || { printf 'plan not found: %s\n' "${PLAN:-<empty>}" >&2; exit 1; }
        printf 'applying %s\n' "$PLAN"
        bash "$PLAN"
        ;;
    restore)
        [ -n "$SNAP" ] && [ -d "$SNAP" ] || { printf 'snapshot not found: %s\n' "${SNAP:-<empty>}" >&2; exit 1; }
        [ -f "$SNAP/manifest.tsv" ] || { printf 'no manifest in %s\n' "$SNAP" >&2; exit 1; }
        printf 're-pulling tagged images from %s\n' "$SNAP"
        while IFS="$(printf '\t')" read -r ref id; do
            [ -n "$ref" ] || continue
            printf '  pull %s\n' "$ref"
            docker pull "$ref" || printf '  WARN: could not pull %s (dangling images/cache are not restorable)\n' "$ref"
        done < "$SNAP/manifest.tsv"
        ;;
    report)
        printf 'snapshots:\n'; ls -1 "$SNAP_ROOT" 2>&1 | tail -10
        printf 'plans:\n'; ls -1 "$OBS"/cleanup-plan-*.sh 2>&1 | tail -10
        ;;
esac
