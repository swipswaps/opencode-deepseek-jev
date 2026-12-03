#!/usr/bin/env bash
#
# cleanup-baks.sh — list or remove the *.bak.* snapshot files that
# accumulate during script iteration, plus bounded retention for two
# directory families:
#   logs/ab/<ts>/            A/B run dirs (test-jev-laya-ab.sh) — keep newest
#   data/opencode.bak-<ts>/  atomic chat-DB snapshots — keep newest
#
# File categories (both matched by *.bak.*):
#   env-backups   .env.local.bak.*  stale API keys — should be removed
#   code-backups  *.bak.*           script snapshots — safe to remove
#
# Modes:
#   (default)      list only — count, size, paths, and the retention plan
#   --apply        add *.bak.* to .gitignore, remove every *.bak.*, then prune
#                  logs/ab to --keep-ab and opencode.bak-* to --keep-opencode
#   -h|--help      usage
#
# Retention keeps the newest N by name (timestamps sort lexically), so the
# newest chat-DB snapshot that gate-all.sh's freshness check reads is never
# removed. Removal uses `rm -f` on named files and `find -depth -delete` on
# directories (never `rm -rf`).
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

KEEP_AB=10
KEEP_OPENCODE=2

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"; return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

section() { printf '\n=== %s ===\n' "$1"; }

usage() {
    printf 'usage: %s [--list|--apply] [--keep-ab N] [--keep-opencode N]\n' "$(basename "$0")"
    printf '  (default)        list *.bak.* files and the retention plan\n'
    printf '  --apply          remove *.bak.* and prune the directories below\n'
    printf '  --keep-ab N      keep newest N logs/ab/<ts>/ run dirs (default %s)\n' "$KEEP_AB"
    printf '  --keep-opencode N  keep newest N data/opencode.bak-*/ dirs (default %s)\n' "$KEEP_OPENCODE"
}

# A retention plan: keep the newest $2 entries of the newline list on stdin,
# print the ones that would be removed (oldest first).
excess() {
    local list="$1" keep="$2" total drop
    total=$(wc -l < "$list" | tr -d ' ')
    drop=$((total - keep))
    [ "$drop" -gt 0 ] || return 0
    head -n "$drop" "$list"
}

scan_retention() {
    local abdir="$REPO/logs/ab" bakdir="$REPO/data" tmp
    tmp=$(mktemp "${TMPDIR:-/tmp}/cleanup-baks.XXXXXX") || {
        printf 'FAIL: mktemp\n'; return 1; }
    if [ -d "$abdir" ]; then
        find "$abdir" -mindepth 1 -maxdepth 1 -type d -name '20*' -printf '%f\n' | sort > "$tmp"
        printf 'logs/ab: %s run dir(s), keep newest %s\n' \
            "$(wc -l < "$tmp" | tr -d ' ')" "$KEEP_AB"
        while IFS= read -r f; do
            printf '  prune logs/ab/%s\n' "$f"
        done < <(excess "$tmp" "$KEEP_AB")
    else
        printf 'logs/ab: absent\n'
    fi
    if [ -d "$bakdir" ]; then
        find "$bakdir" -mindepth 1 -maxdepth 1 -type d -name 'opencode.bak-*' -printf '%f\n' | sort > "$tmp"
        printf 'data/opencode.bak-*: %s dir(s), keep newest %s\n' \
            "$(wc -l < "$tmp" | tr -d ' ')" "$KEEP_OPENCODE"
        while IFS= read -r f; do
            printf '  prune data/%s\n' "$f"
        done < <(excess "$tmp" "$KEEP_OPENCODE")
    else
        printf 'data/: absent\n'
    fi
    rm -f "$tmp"
}

prune_retention() {
    local abdir="$REPO/logs/ab" bakdir="$REPO/data" tmp removed=0 f
    tmp=$(mktemp "${TMPDIR:-/tmp}/cleanup-baks.XXXXXX") || {
        printf 'FAIL mktemp\n'; return 1; }
    if [ -d "$abdir" ]; then
        find "$abdir" -mindepth 1 -maxdepth 1 -type d -name '20*' -printf '%f\n' | sort > "$tmp"
        while IFS= read -r f; do
            find "$abdir/$f" -depth -delete
            removed=$((removed + 1))
        done < <(excess "$tmp" "$KEEP_AB")
    fi
    if [ -d "$bakdir" ]; then
        find "$bakdir" -mindepth 1 -maxdepth 1 -type d -name 'opencode.bak-*' -printf '%f\n' | sort > "$tmp"
        while IFS= read -r f; do
            find "$bakdir/$f" -depth -delete
            removed=$((removed + 1))
        done < <(excess "$tmp" "$KEEP_OPENCODE")
    fi
    rm -f "$tmp"
    printf 'pruned %s directory/directories\n' "$removed"
}

scan() {
    local count env_count code_count total
    count=$(find "$REPO" -type f -name '*.bak.*' | wc -l | tr -d ' ')
    env_count=$(find "$REPO" -type f -name '.env.local.bak.*' | wc -l | tr -d ' ')
    code_count=$((count - env_count))
    total=$(find "$REPO" -type f -name '*.bak.*' -printf '%s\n' | awk '{s+=$1} END{print s+0}')

    printf 'total:  %s files (%s bytes)\n' "$count" "$total"
    printf '  env-backups  (.env.local.bak.*): %s\n' "$env_count"
    printf '  code-backups (*.bak.*):          %s\n' "$code_count"
    [ "$count" -gt 0 ]
}

list_paths() {
    local f
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        printf '  %s\n' "${f#$REPO/}"
    done < <(find "$REPO" -type f -name '*.bak.*' | sort)
}

main() {
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    [ -z "$REPO" ] && REPO=$(resolve_repo "$PWD")
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo root\n'
        return 2
    fi

    local mode="list"
    while [ $# -gt 0 ]; do
        case "$1" in
            --apply) mode="apply"; shift ;;
            --list) mode="list"; shift ;;
            --keep-ab) KEEP_AB="${2:-$KEEP_AB}"; shift 2 ;;
            --keep-ab=*) KEEP_AB="${1#--keep-ab=}"; shift ;;
            --keep-opencode) KEEP_OPENCODE="${2:-$KEEP_OPENCODE}"; shift 2 ;;
            --keep-opencode=*) KEEP_OPENCODE="${1#--keep-opencode=}"; shift ;;
            -h|--help) usage; return 0 ;;
            *) usage; return 2 ;;
        esac
    done
    case "$KEEP_AB$KEEP_OPENCODE" in
        ''|*[!0-9]*) printf 'FAIL: --keep-ab/--keep-opencode must be non-negative integers\n'; return 2 ;;
    esac
    if [ "$KEEP_OPENCODE" -lt 1 ]; then
        printf 'FAIL: --keep-opencode must be >= 1 (gate-all reads the newest snapshot)\n'
        return 2
    fi

    printf '=== cleanup-baks.sh ===\n'
    printf 'Repo: %s\n' "$REPO"
    section "scan"

    local has_files=0
    scan && has_files=1
    [ "$has_files" -eq 1 ] || printf 'no *.bak.* files\n'

    if [ "$mode" = "list" ]; then
        if [ "$has_files" -eq 1 ]; then
            section "files (run --apply to remove)"
            list_paths
        fi
        section "retention (run --apply to prune)"
        scan_retention
        return 0
    fi

    section "apply"

    if [ -f "$REPO/.gitignore" ] && ! grep -q '^\*\.bak\.\*$' "$REPO/.gitignore"; then
        printf '*.bak.*\n' >> "$REPO/.gitignore"
        printf 'added *.bak.* to .gitignore\n'
    else
        printf '.gitignore already ignores *.bak.*\n'
    fi

    local removed=0 f
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        rm -f "$f"
        removed=$((removed + 1))
    done < <(find "$REPO" -type f -name '*.bak.*')

    printf 'removed %s files\n' "$removed"
    section "retention"
    prune_retention
    return 0
}

main "$@"
