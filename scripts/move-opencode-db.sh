#!/usr/bin/env bash
# move-opencode-db.sh — move the opencode session DB off the SMR disk to the SSD.
#
#   ./move-opencode-db.sh --dry-run    # plan + sizes (default)
#   ./move-opencode-db.sh --cancel     # stop a stalled .backup and clear the tmp
#   ./move-opencode-db.sh --copy       # raw sequential rsync (bulk; may be stale)
#   ./move-opencode-db.sh --verify     # integrity + counts on the destination
#   ./move-opencode-db.sh --cutover    # final consistent copy (no writers) + repoint
#   ./move-opencode-db.sh --rollback   # undo cutover
#
# A hot WAL DB cannot be copied with `sqlite3 .backup` while the agent writes:
# SQLite restarts the backup on each change. Bulk copy is raw rsync; the
# consistent snapshot is taken at --cutover, after the session is stopped.
set -u

SRC="$HOME/.local/share/opencode"
DST="/mnt/nvme/opencode-data"
DB="opencode.db"
MODE=dry
case "${1:-}" in
    ""|--dry-run) MODE=dry ;;
    --cancel) MODE=cancel ;;
    --copy|--raw-copy) MODE=copy ;;
    --verify) MODE=verify ;;
    --cutover) MODE=cutover ;;
    --cutover-when-idle) MODE=cutover_idle ;;
    --watch-cutover) MODE=watch ;;
    --status) MODE=status ;;
    --rollback) MODE=rollback ;;
    -h|--help) printf 'usage: %s [--dry-run|--cancel|--copy|--verify|--cutover|--cutover-when-idle|--watch-cutover|--status|--rollback]\n' "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac

die() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

sizes() {
    printf '%s\n' "------------------------------------------------------------"
    printf 'source: %s\n' "$SRC"; findmnt -no SOURCE,FSTYPE,TARGET -T "$SRC" 2>&1 || true
    [ -f "$SRC/$DB" ] && ls -lh "$SRC/$DB" "$SRC/$DB-wal" "$SRC/$DB-shm" 2>&1
    printf 'destination: %s  free:\n' "$DST"; df -h /mnt/nvme 2>&1 | tail -1
    printf '%s\n' "------------------------------------------------------------"
}

rsync_db() {  # full copy for cutover (writers stopped -> consistent)
    mkdir -p "$DST" || die "cannot create $DST"
    rm -f "$DST/$DB" "$DST/$DB-wal" "$DST/$DB-shm"
    ionice -c2 -n 7 nice -n 10 rsync -a --inplace --whole-file --info=progress2 "$SRC/$DB" "$DST/$DB" || die "rsync db failed"
    for ext in -wal -shm; do
        [ -f "$SRC/$DB$ext" ] && ionice -c2 -n 7 nice -n 10 rsync -a --inplace --whole-file "$SRC/$DB$ext" "$DST/$DB$ext"
    done
}

rsync_bulk() {  # monotonic append-resume (no restart); bulk only, recopied at cutover
    mkdir -p "$DST" || die "cannot create $DST"
    ionice -c2 -n 7 nice -n 10 rsync -a --append --info=progress2 "$SRC/$DB" "$DST/$DB" || true
    for ext in -wal -shm; do
        [ -f "$SRC/$DB$ext" ] && ionice -c2 -n 7 nice -n 10 rsync -a "$SRC/$DB$ext" "$DST/$DB$ext" || true
    done
}

integrity() {
    [ -f "$DST/$DB" ] || { printf 'no %s/%s yet\n' "$DST" "$DB"; return 1; }
    printf 'integrity: '; sqlite3 "$DST/$DB" "PRAGMA integrity_check;" 2>&1 | head -1
    printf 'sessions:  '; sqlite3 "$DST/$DB" "SELECT count(*) FROM session;" 2>&1 | head -1
}

verify_summary() {
    local rc=0 ic
    printf '\n== cutover verification ==\n'
    printf 'symlink:   '; readlink "$SRC" 2>&1
    printf 'mount:     '; findmnt -no SOURCE,FSTYPE,TARGET -T "$DST" 2>&1
    if [ -L "$SRC" ] && [ "$(readlink "$SRC")" = "$DST" ]; then printf 'link:      PASS\n'; else printf 'link:      FAIL (want $SRC -> $DST)\n'; rc=1; fi
    _src="$(findmnt -no SOURCE -T "$DST" 2>&1)"; _base="${_src%%[*}"; _disk="$(lsblk -no PKNAME "$_base" 2>&1 | head -1)"; _tran="$(lsblk -no TRAN "/dev/$_disk" 2>&1 | head -1)"
    if [ "$_tran" = usb ]; then printf 'storage:   PASS (USB %s)\n' "$_src"; else printf 'storage:   FAIL (not a USB disk: %s)\n' "$_src"; rc=1; fi
    ic="$(sqlite3 "$DST/$DB" "PRAGMA integrity_check;" 2>&1 | head -1)"
    printf 'integrity: %s\n' "$ic"; [ "$ic" = "ok" ] || rc=1
    printf 'sessions:  '; sqlite3 "$DST/$DB" "SELECT count(*) FROM session;" 2>&1 | head -1
    [ "$rc" = 0 ] && printf 'RESULT:    PASS\n' || printf 'RESULT:    FAIL\n'
    return "$rc"
}

watch_cutover() {
    local n=0
    printf 'watching cutover (progress from the cutover process)...\n'
    while :; do
        if { [ -L "$SRC" ] && [ "$(readlink "$SRC")" = "$DST" ]; } || [ -f /tmp/opencode-cutover.done ]; then break; fi
        if [ -f /tmp/opencode-cutover.log ]; then
            printf '%s %s\n' "$(date +%H:%M:%S)" "$(tail -1 /tmp/opencode-cutover.log 2>&1)"
        else
            printf '%s cutover not started (run --cutover-when-idle)\n' "$(date +%H:%M:%S)"
        fi
        n=$((n+1)); [ "$n" -gt 4320 ] && die "watch timed out"
        sleep 5
    done
    verify_summary
    local rc=$?
    { date -Iseconds; verify_summary; } > /tmp/opencode-watch.done 2>&1
    command -v notify-send >/dev/null && notify-send "opencode cutover verified" "$([ "$rc" = 0 ] && echo PASS || echo FAIL)" || true
    return "$rc"
}

if [ "$MODE" = dry ]; then
    printf 'PLAN: raw rsync %s/%s (+wal/shm) -> %s ; consistent final copy at --cutover.\n' "$SRC" "$DB" "$DST"
    sizes; printf 'run: %s --copy\n' "$0"; exit 0
fi

if [ "$MODE" = cancel ]; then
    printf 'stopping stalled copy processes...\n'
    pkill -f 'move-opencode-db.sh --copy' || true
    pkill -f 'sqlite3 file:.*opencode.db.*backup' || true
    pkill -f 'move-opencode-db.sh --cutover-when-idle' || true
    rm -f "$DST/$DB.tmp" "$DST/$DB.tmp-wal" "$DST/$DB.tmp-shm" "$DST/$DB.tmp-journal"
    printf 'cleared partial tmp. dest now:\n'; ls -lh "$DST" 2>&1 | head
    exit 0
fi

if [ "$MODE" = verify ]; then
    sizes; integrity
    exit 0
fi

if [ "$MODE" = copy ]; then
    command -v rsync >/dev/null || die "rsync missing"
    sizes
    printf '== raw append-resume rsync (bulk; consistent copy happens at --cutover) ==\n'
    rsync_bulk
    printf '== verifying bulk copy ==\n'
    integrity
    { printf 'copy finished %s\n' "$(date -Iseconds)"; integrity; } > /tmp/opencode-move.done 2>&1
    command -v notify-send >/dev/null && notify-send "opencode DB bulk copy done" "verify: opencode-db-move --verify (cutover when TUI closed)" || true
    printf 'done marker: /tmp/opencode-move.done\n'
    exit 0
fi

db_users() {
    local f pids=""
    for f in "$SRC/$DB" "$SRC/$DB-wal" "$SRC/$DB-shm"; do
        [ -e "$f" ] || continue
        pids="$pids $(fuser "$f" 2>&1 | tr -s ' \t' '\n' | grep -E '^[0-9]+$' | tr '\n' ' ')"
    done
    printf '%s' "$(printf '%s' "$pids" | tr ' ' '\n' | grep -E '^[0-9]+$' | sort -u | tr '\n' ' ')"
}

show_holders() {
    local p
    for p in $(db_users | tr ' ' '\n' | grep -E '^[0-9]+$' | sort -u); do
        ps -o pid=,comm=,args= -p "$p" 2>&1 | head -1
    done
}

do_cutover() {
    rsync_db
    integrity || die "destination copy failed integrity after a quiet recopy"
    ts="$(date +%Y%m%d-%H%M%S)"
    mv "$SRC" "$SRC.old.$ts" || die "cannot move old dir"
    ln -s "$DST" "$SRC" || die "cannot symlink"
    printf 'repointed %s -> %s (old: %s.old.%s)\n' "$SRC" "$DST" "$SRC" "$ts"
    printf 'rollback: %s --rollback\n' "$0"
}

if [ "$MODE" = status ]; then
    sizes
    printf 'db holders:%s\n' "$(db_users)"; show_holders
    printf 'dest:    '; ls -lh "$DST/$DB" 2>&1 | head -1
    printf 'link:    '; readlink "$SRC" 2>&1 || printf '(real dir, not moved yet)\n'
    printf 'markers: '; ls -1 /tmp/opencode-cutover.done /tmp/opencode-watch.done 2>&1
    if [ -L "$SRC" ]; then
        printf 'symlink: -> %s\n' "$(readlink "$SRC")"
        printf 'storage: '; findmnt -no SOURCE,FSTYPE -T "$DST" 2>&1
        printf 'sessions: '; sqlite3 "$DST/$DB" "SELECT count(*) FROM session;" 2>&1 | head -1
        printf '(for full integrity run: opencode-db-move --verify)\n'
    fi
    exit 0
fi

if [ "$MODE" = watch ]; then watch_cutover; exit $?; fi

if [ "$MODE" = cutover ]; then
    if [ -n "$(db_users)" ]; then
        printf 'DB still held by:\n'; show_holders
        printf 'stop them, or use: %s --cutover-when-idle\n' "$0"
        exit 3
    fi
    do_cutover
    command -v systemctl >/dev/null && { systemctl --user start opencode-web.service 2>&1 || printf 'restart web manually\n'; }
    verify_summary
    exit $?
fi

if [ "$MODE" = cutover_idle ]; then
    printf 'stopping web/dashboard/bulk-copy to free the DB...\n'
    systemctl --user stop opencode-web.service 2>&1 || printf 'warn: could not stop opencode-web.service\n'
    docker stop opencode-deepseek-web 2>&1 || true
    pkill -f 'opencode web --hostname' || true
    pkill -f 'move-opencode-db.sh --copy' || true
    pkill -f 'sqlite3 .*opencode-data' || true
    sleep 2
    printf 'waiting for the remaining DB holder (the TUI) to exit — quit it when ready...\n'
    n=0
    while :; do
        users="$(db_users)"
        case "$users" in *[0-9]*) ;; *) break ;; esac
        printf '%s waiting on:%s\n' "$(date +%H:%M:%S)" "$users"
        show_holders
        n=$((n+1)); [ "$n" -gt 4320 ] && die "waited 12h; aborting"
        sleep 5
    done
    do_cutover
    systemctl --user start opencode-web.service 2>&1 || printf 'restart web manually\n'
    verify_summary > /tmp/opencode-cutover.done; rc=$?; cat /tmp/opencode-cutover.done
    command -v notify-send >/dev/null && notify-send "opencode DB cutover done" "$([ "$rc" = 0 ] && echo PASS || echo FAIL)" || true
    exit "$rc"
fi

if [ "$MODE" = rollback ]; then
    old="$(ls -1d "$SRC.old."* 2>&1 | tail -1)"
    [ -n "$old" ] && [ -d "$old" ] || die "no rollback dir"
    [ -L "$SRC" ] && rm -f "$SRC"
    mv "$old" "$SRC" || die "rollback move failed"
    printf 'rolled back to %s\n' "$SRC"
    exit 0
fi
