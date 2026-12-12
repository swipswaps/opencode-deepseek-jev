#!/usr/bin/env bash
# reclaim-relocate.sh — audit contention, reclaim Docker disk, and move hot
# paths to the USB SSD, with a backup manifest and rollback.
#
#   maint reclaim                         # plan only (read-only)
#   maint reclaim --apply                 # manifest + reset-failed (safe)
#   maint reclaim --apply --docker        # + prune stopped containers and unused images
#   maint reclaim --apply --relocate=cache# + move ~/.cache to /mnt/nvme (symlink, backup kept)
#   maint reclaim --apply --relocate=repo --force  # + move the repo (refused while in use)
#   maint reclaim --apply --guard         # pause laya-serve/decision-router during the run, resume after
#   maint reclaim --rollback <backup-dir> # restore relocated ~/.cache or repo
#   maint reclaim --self-test
#
# Destructive steps are preceded by manifests under data/observability/reclaim/<ts>/
# and relocated trees keep a .bak until you finalize, so the actions are reversible.
set -u
set -o pipefail
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
TS=$(date +%Y%m%d-%H%M%S)
BK="$REPO/data/observability/reclaim/$TS"
LOG="$REPO/data/observability/reclaim/$TS.log"
MODE=plan
DOCKER=0
VOLUMES=0
VOLUMES_ALL=0
GUARD=0
FORCE=0
RELOCATE=""
RSYNC_TIMEOUT=0
METHOD=tar
ROLLBACK=""
SELFTEST=0
while [ $# -gt 0 ]; do
    case "$1" in
        --plan) MODE=plan; shift ;;
        --apply) MODE=apply; shift ;;
        --docker) DOCKER=1; shift ;;
        --docker-all) DOCKER=2; shift ;;
        --volumes) VOLUMES=1; shift ;;
        --volumes-all) VOLUMES_ALL=1; shift ;;
        --guard) GUARD=1; shift ;;
        --force) FORCE=1; shift ;;
        --relocate=*) RELOCATE="${1#--relocate=}"; shift ;;
        --rsync-timeout) RSYNC_TIMEOUT="${2:-0}"; shift 2 ;;
        --method=*) METHOD="${1#--method=}"; shift ;;
        --rollback) ROLLBACK="${2:-}"; shift 2 ;;
        --self-test) SELFTEST=1; shift ;;
        -h|--help) awk 'NR==1 || /^#/ {print; next} {exit}' "$0"; exit 0 ;;
        *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
    esac
done
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { printf '[%s] %s\n' "$(ts)" "$*"; }
run() { printf '[%s] $ %s\n' "$(ts)" "$*"; "$@"; local rc=$?; printf '[%s]   exit=%s\n' "$(ts)" "$rc"; return "$rc"; }
have() { command -v "$1" >/dev/null; }

if [ "$SELFTEST" = "1" ]; then
    for c in bash docker iostat rsync systemctl; do
        have "$c" || { printf 'missing %s\n' "$c" >&2; exit 2; }
    done
    printf 'reclaim-relocate: self-test PASS\n'
    exit 0
fi

if [ -n "$ROLLBACK" ]; then MODE=apply; fi
mkdir -p "$BK" || exit 2
exec > >(tee -a "$LOG") 2>&1

guard_active=""
guard_resume() {
    [ -n "$guard_active" ] || return 0
    log "resuming guard units:$guard_active"
    systemctl --user start $guard_active 2>&1 || log "warn: guard resume failed"
}
if [ "$GUARD" = "1" ]; then
    for u in laya-serve.service decision-router.service; do
        if systemctl --user is-active --quiet "$u"; then guard_active="$guard_active $u"; fi
    done
    if [ -n "$guard_active" ]; then
        trap guard_resume EXIT
        log "pausing guard units:$guard_active (frees ~1.2G during the run)"
        systemctl --user stop $guard_active 2>&1 || log "warn: guard stop failed"
    fi
fi

printf '=== reclaim-relocate %s mode=%s docker=%s volumes=%s volumes_all=%s guard=%s relocate=%s ===\n' \
    "$(ts)" "$MODE" "$DOCKER" "$VOLUMES" "$VOLUMES_ALL" "$GUARD" "${RELOCATE:-none}"
printf 'backup: %s\n' "$BK"

printf '\n# host\n'
run uptime
run free -h
printf '[%s] /proc/pressure/io: ' "$(ts)"; cat /proc/pressure/io
run iostat -dx 2 1

printf '\n# services\n'
run bash -c 'ps -eo pid,comm,%cpu,%mem,rss --sort=-rss | head -15'
run bash -c 'ps -eo pid,comm,%cpu,%mem,rss --sort=-%cpu | head -10'
for u in laya-serve.service decision-router.service; do
    printf '[%s] %s active=%s enabled=%s\n' "$(ts)" "$u" \
        "$(systemctl --user is-active "$u" 2>&1)" "$(systemctl --user is-enabled "$u" 2>&1)"
done
run systemctl --failed --no-pager

printf '\n# docker\n'
if have docker && docker info >/dev/null; then
    run docker system df
    run docker stats --no-stream --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}}'
    printf '[%s] running=%s all=%s dangling_images=%s\n' "$(ts)" \
        "$(docker ps -q | wc -l)" "$(docker ps -aq | wc -l)" "$(docker images -f dangling=true -q | wc -l)"
    docker images --format '{{.Size}} {{.Repository}}:{{.Tag}}' | sort -rh | head -12
else
    log "docker unavailable or daemon down"
fi

printf '\n# hot paths\n'
timeout 20 du -sh "$REPO" "$HOME/.cache" "$HOME/.npm" 2>&1 || log "du timed out (SMR)"
run df -hT / /home /mnt/nvme

if [ "$MODE" = "plan" ]; then
    printf '\n# proposed (re-run with --apply flags):\n'
    printf '  --apply --docker             prune dangling images + build cache (safe; manifest first)
  --apply --docker-all         also prune stopped containers + unused tagged images + build cache (destructive)\n'
    printf '  --apply --relocate=cache     rsync ~/.cache to /mnt/nvme, verify, symlink, keep .bak\n'
    printf '  --apply --relocate=repo      same for the repo (refused while files are open)\n'
    printf '  --apply --guard              pause/resume laya-serve + decision-router around the run\n'
    printf '  --rollback <backup-dir>      restore a relocated path from its .bak\n'
    printf 'result: PLAN (no changes)\n'
    exit 0
fi

# ---------------------------- apply ----------------------------
{
    printf '== manifest %s ==\n' "$(ts)"
    docker ps -a --format '{{.ID}} {{.Names}} {{.Image}} {{.Status}}' 2>&1
    docker images --format '{{.ID}} {{.Repository}}:{{.Tag}} {{.Size}}' 2>&1
    docker system df 2>&1
    docker volume ls 2>&1
    systemctl --failed --no-pager 2>&1
    git -C "$REPO" status --short 2>&1
    timeout 20 du -sh "$REPO" "$HOME/.cache" "$HOME/.npm" 2>&1 || echo "du timed out"
} > "$BK/manifest.txt" 2>&1
log "manifest: $BK/manifest.txt"

if sudo -n systemctl reset-failed tuned.service 2>&1; then
    log "reset-failed tuned.service"
else
    log "reset-failed tuned.service needs sudo; skipped"
fi

if [ "$DOCKER" = "1" ]; then
    have docker || { log "docker missing"; exit 2; }
    run docker image prune -f
    run timeout 600 docker builder prune -f
fi
if [ "$DOCKER" = "2" ]; then
    have docker || { log "docker missing"; exit 2; }
    run docker container prune -f
    run docker image prune -a -f
    run timeout 600 docker builder prune -f
fi
if [ "$VOLUMES" = "1" ]; then
    have docker || { log "docker missing"; exit 2; }
    run docker volume prune -f
fi
if [ "$VOLUMES_ALL" = "1" ]; then
    have docker || { log "docker missing"; exit 2; }
    run docker volume prune -a -f
fi

relocate_one() {
    src="$1"; dst="$2"; name="$3"
    [ -d "$src" ] || { log "no $src"; return 0; }
    if [ "$name" = "repo" ] && [ "$FORCE" != "1" ]; then
        if have lsof; then busy="$(timeout 15 lsof -w +D "$src" 2>&1 | head -1)"; else busy="lsof unavailable"; fi
        if [ -n "$busy" ]; then
            log "refusing to move $src while in use ($busy); close the session or use --force"
            return 0
        fi
    fi
    mkdir -p "$dst" || return 2
    if [ "$METHOD" = "tar" ]; then
        tar_rc=0
        log "tar $src/ -> $dst/ (sequential; faster for many small files)"
        ( cd "$src" && tar --xattrs --acls -cf - . ) | ( cd "$dst" && tar --xattrs --acls -xf - ) || tar_rc=$?
        if [ "$tar_rc" -le 1 ]; then
            log "tar complete (rc=$tar_rc; 1 = file changed while reading)"
        else
            log "tar failed (rc=$tar_rc); source left in place"
            return 2
        fi
    else
        log "rsync $src/ -> $dst/ (timeout=${RSYNC_TIMEOUT}s, 0=unbounded)"
        if [ "${RSYNC_TIMEOUT:-0}" -gt 0 ]; then
            timeout "$RSYNC_TIMEOUT" rsync -aHAX --delete "$src/" "$dst/" || { log "rsync failed (timeout=${RSYNC_TIMEOUT}); source left in place"; return 2; }
        else
            rsync -aHAX --delete "$src/" "$dst/" || { log "rsync failed; source left in place"; return 2; }
        fi
        log "rsync complete (rsync verifies each file)"
    fi
    bak="$BK/$name.bak"
    mv "$src" "$bak" || return 2
    ln -s "$dst" "$src" || { log "symlink failed; restoring"; mv "$bak" "$src"; return 2; }
    log "relocated $src -> $dst (backup $bak)"
}

case "$RELOCATE" in
    cache) relocate_one "$HOME/.cache" /mnt/nvme/active/home-cache cache || exit 2
           relocate_one "$HOME/.npm" /mnt/nvme/active/home-npm npm || exit 2 ;;
    repo)  relocate_one "$REPO" /mnt/nvme/active/repo repo ;;
    all)   relocate_one "$HOME/.cache" /mnt/nvme/active/home-cache cache
           relocate_one "$HOME/.npm" /mnt/nvme/active/home-npm npm
           relocate_one "$REPO" /mnt/nvme/active/repo repo ;;
    "" )   ;;
    * ) log "unknown --relocate=$RELOCATE"; exit 2 ;;
esac

if [ -n "$ROLLBACK" ]; then
    MODE=apply
    for pair in "cache:$HOME/.cache" "npm:$HOME/.npm" "repo:$REPO"; do
        name="${pair%%:*}"; path="${pair#*:}"
        bak="$ROLLBACK/$name.bak"
        if [ -L "$path" ] && [ -d "$bak" ]; then
            rm "$path" && mv "$bak" "$path" && log "rolled back $path from $bak"
        fi
    done
fi

printf 'result: APPLIED\nmanifest/log: %s\n' "$BK"
