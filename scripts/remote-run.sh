#!/usr/bin/env bash
# remote-run.sh — deploy a script to a reachable host, run it, save a log.
# Implements RULES #105 "reachability implies execution": the agent runs the
# action instead of handing it to the operator, unless a blocker is real.
#
#   scripts/remote-run.sh --host H --script PATH [--dest D] [--timeout S] \
#                         [--log-dir D] [--dry-run] [-- args...]
#   scripts/remote-run.sh --self-test
#
# Exit: 0 success, 2 usage/missing file, 3 unreachable (prints the one command
# the operator may run plus BLOCKER=unreachable), otherwise the remote rc.
set -u
set -o pipefail
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
HOST=""
SCRIPT=""
DEST=""
LOGDIR="$REPO/data/observability/remote"
TIMEOUT=60
DRY=0
SELFTEST=0
PASSTHRU=()
while [ $# -gt 0 ]; do
    case "$1" in
        --host) HOST="${2:-}"; shift 2 ;;
        --script) SCRIPT="${2:-}"; shift 2 ;;
        --dest) DEST="${2:-}"; shift 2 ;;
        --timeout) TIMEOUT="${2:-60}"; shift 2 ;;
        --log-dir) LOGDIR="${2:-}"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        --self-test) SELFTEST=1; shift ;;
        --) shift; PASSTHRU=("$@"); break ;;
        -*) printf 'unknown option: %s\n' "$1" >&2; exit 2 ;;
        *) PASSTHRU+=("$1"); shift ;;
    esac
done
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
say() { printf '[%s] %s\n' "$(ts)" "$*"; }

if [ "$SELFTEST" = "1" ]; then
    tmp="$(mktemp)" || exit 2
    printf '#!/usr/bin/env bash\nprintf "remote-ok\\n"\n' > "$tmp"
    out="$(bash "$0" --host example.invalid --script "$tmp" --timeout 7 --dry-run 2>&1)"
    rc=$?
    rm -f "$tmp"
    if [ "$rc" -eq 0 ] && printf '%s\n' "$out" | grep -q 'DRY-RUN' && printf '%s\n' "$out" | grep -q 'timeout 7'; then
        printf 'remote-run: self-test PASS\n'
        exit 0
    fi
    printf 'remote-run: self-test FAIL (rc=%s)\n%s\n' "$rc" "$out"
    exit 2
fi

[ -n "$HOST" ] && [ -n "$SCRIPT" ] || {
    printf 'usage: %s --host H --script PATH [--dest D] [--log-dir D] [--dry-run] [-- args...]\n' "$0" >&2
    exit 2
}
[ -f "$SCRIPT" ] || { printf 'no such script: %s\n' "$SCRIPT" >&2; exit 2; }
[ -n "$DEST" ] || DEST="/tmp/$(basename "$SCRIPT")"
remote_cmd="$DEST"
for a in "${PASSTHRU[@]}"; do remote_cmd="$remote_cmd $(printf '%q' "$a")"; done
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "$HOST")

if [ "$DRY" = "1" ]; then
    say "DRY-RUN host=$HOST script=$SCRIPT dest=$DEST"
    printf '  reach: %s true\n' "${SSH[*]}"
    printf '  stage: %s "cat > %s" < %s\n' "${SSH[*]}" "$DEST" "$SCRIPT"
    printf '  run:   timeout %s %s "%s"\n' "$TIMEOUT" "${SSH[*]}" "$remote_cmd"
    printf '  log:   %s/%s-<ts>.log\n' "$LOGDIR" "$HOST"
    exit 0
fi

mkdir -p "$LOGDIR" || exit 2
LOG="$LOGDIR/$(printf '%s' "$HOST" | tr -c 'A-Za-z0-9._-' '_')-$(date +%Y%m%d-%H%M%S).log"
say "host=$HOST script=$SCRIPT dest=$DEST log=$LOG"
{
    printf '== remote-run %s host=%s script=%s dest=%s ==\n' "$(ts)" "$HOST" "$SCRIPT" "$DEST"
    say "\$ ${SSH[*]} true"
    if "${SSH[@]}" true; then
        say "reachable"
    else
        rc=$?
        printf '[%s]   exit=%s (unreachable)\n' "$(ts)" "$rc"
        printf 'BLOCKER=unreachable\n'
        printf 'user command: ssh %s "%s"\n' "$HOST" "$remote_cmd"
        exit 3
    fi
    say "\$ ${SSH[*]} \"cat > $DEST\" < $SCRIPT"
    if "${SSH[@]}" "cat > '$DEST'" < "$SCRIPT"; then say "staged"; else rc=$?; printf 'stage failed exit=%s\n' "$rc"; exit "$rc"; fi
    say "\$ ${SSH[*]} \"chmod +x $DEST\""
    "${SSH[@]}" "chmod +x '$DEST'" || { rc=$?; printf 'chmod failed exit=%s\n' "$rc"; exit "$rc"; }
    say "\$ timeout $TIMEOUT ${SSH[*]} \"$remote_cmd\""
    out="$(timeout "$TIMEOUT" "${SSH[@]}" "$remote_cmd" 2>&1)"; rc=$?
    printf '%s\n' "$out"
    printf '[%s]   exit=%s\n' "$(ts)" "$rc"
    exit "$rc"
} | tee -a "$LOG"
