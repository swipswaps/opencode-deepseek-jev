#!/usr/bin/env bash
#
# watch-f43-preflight.sh — verbatim telemetry + ETA for a running
# f45-migration-preflight.py --apply (the preflight's own heartbeat goes to
# the terminal that launched it; this watcher surfaces the same facts from
# any shell: processes, mounts, block-device read counters, latest report).
#
# Per tick it prints, verbatim: pgrep -a lines, ps row, findmnt lines,
# df line, btrfs Metadata/Free lines, latest-report ls line — plus one
# parsed telemetry line: elapsed, read_bytes, cumulative rate, ETA.
# Stipulated ETA (current du step only): total_read_est = device Metadata
# total shared by this step's prior-report KiB weight; rate = cumulative
# read_bytes / du age (not a 5-second delta); eta = (total - done) / rate.
# Reset on every du pid change. This is a stipulated estimate — the label
# eta_basis says exactly which, and eta_scope=current-step bounds it.
# /proc/<du>/io needs root (du runs under the sudo preflight): run with
# sudo to get counters, otherwise the exact open error is printed verbatim.
#
# usage:
#   bash scripts/maintenance/watch-f43-preflight.sh [--once] [--interval N]
#   sudo bash scripts/maintenance/watch-f43-preflight.sh [--interval N]
#   bash scripts/maintenance/watch-f43-preflight.sh --self-test
#
# Exit: 0 when the preflight process ends (latest report printed),
#       2 usage/environment error.
# Constraints: no set -e, no top-level exit, printf only, main() wrapper.

set -o pipefail

INTERVAL=5
ONCE=0
SELFTEST=0
PREFLIGHT_PATTERN='f45-migration-preflight.py --apply'
REPORT_GLOB='/mnt/nvme/ws24-logs/f45-migration-preflight-deep-*.md'

say() { printf '%s\n' "$*"; }
ts() { date -u +%H:%M:%SZ; }

usage() {
    printf 'usage: %s [--once] [--interval N] [--self-test]\n' "$0"
}

# --- pure helpers (self-tested offline) ---

# parse_io: stdin is /proc/<pid>/io text; prints "<read_bytes> <rchar>".
parse_io() {
    awk '/^read_bytes:/ {rb=$2} /^rchar:/ {rc=$2} END {if (rb != "") print rb, rc+0}' -
}

# parse_metadata_bytes: stdin is btrfs filesystem usage text; prints total
# bytes of lines starting "Metadata" (Size: fields, KiB/MiB/GiB/TiB).
parse_metadata_bytes() {
    awk '
        /^Metadata/ {
            for (i = 1; i <= NF; i++) {
                if ($i ~ /^Size:/) {
                    t = $i; sub(/^Size:/, "", t); sub(/,$/, "", t)
                    v = t + 0; u = t; sub(/^[0-9.]+/, "", u)
                    if (u == "KiB") b = v * 1024
                    else if (u == "MiB") b = v * 1048576
                    else if (u == "GiB") b = v * 1073741824
                    else if (u == "TiB") b = v * 1099511627776
                    else b = v
                    total += b
                }
            }
        }
        END { print total + 0 }'
}

# etime_seconds: [[dd-]hh:]mm:ss -> seconds.
etime_seconds() {
    awk -v e="$1" 'BEGIN {
        n = split(e, p, ":")
        if (n == 2) print p[1] * 60 + p[2]
        else if (n == 3) print p[1] * 3600 + p[2] * 60 + p[3]
        else print -1 }'
}

# compute_rate: prev_bytes prev_epoch cur_bytes cur_epoch -> bytes/sec (int).
compute_rate() {
    awk -v pb="$1" -v pt="$2" -v cb="$3" -v ct="$4" 'BEGIN {
        ds = ct - pt; db = cb - pb
        if (ds <= 0 || db < 0) print -1
        else print int(db / ds) }'
}

# compute_eta: total_bytes done_bytes rate_Bps -> seconds (-1 unknown).
compute_eta() {
    awk -v tot="$1" -v done="$2" -v rate="$3" 'BEGIN {
        if (tot <= 0 || rate <= 0) print -1
        else if (done >= tot) print 0
        else print int((tot - done) / rate) }'
}

# compute_cum_rate: read_bytes elapsed_s -> cumulative bytes/sec (-1 unknown).
compute_cum_rate() {
    awk -v b="$1" -v s="$2" 'BEGIN {
        if (b < 0 || s <= 0) print -1
        else print int(b / s) }'
}

# step_share_bytes: meta_bytes step_weight_kib weights_total_kib -> bytes.
step_share_bytes() {
    awk -v m="$1" -v w="$2" -v t="$3" 'BEGIN {
        if (m <= 0 || w <= 0 || t <= 0) print -1
        else print int(m * w / t) }'
}

# parse_step_weights <report>: prints "<path> <kib>" per du section total
# (the du output line whose path equals the section path).
parse_step_weights() {
    awk '/^### du / {sec = $3; next}
         sec != "" && $1 ~ /^[0-9]+$/ && $2 == sec {print sec, $1; sec = ""}' "$1"
}

# --- process discovery ---

# cmdline_of <pid>: /proc cmdline flattened, empty on failure.
cmdline_of() {
    local pid="$1"
    if [ -r "/proc/$pid/cmdline" ]; then
        tr '\0' ' ' < "/proc/$pid/cmdline"
    fi
}

# find_pids: prints two lines: preflight python pid, du pid (0 when absent).
# Skips wrappers and this watcher's own process tree.
find_pids() {
    local pids py_pid=0 duNow=0 pid cmd
    pids=$(pgrep -f "$PREFLIGHT_PATTERN")
    for pid in $pids; do
        cmd=$(cmdline_of "$pid")
        case "$cmd" in
            *watch-f43-preflight*) continue ;;
            sudo\ *) continue ;;
            python3\ *) py_pid=$pid ;;
        esac
    done
    for pid in $(pgrep -f '^du -x -k'); do
        cmd=$(cmdline_of "$pid")
        case "$cmd" in
            *watch-f43-preflight*) continue ;;
            du\ *) duNow=$pid ;;
        esac
    done
    printf '%s %s\n' "$py_pid" "$duNow"
}

# --- one telemetry tick (verbatim blocks + one parsed line) ---

tick() {
    local py_pid="$1" du_pid="$2" now_epoch="$3"
    local io_line meta_bytes="" rate=-1 eta=-1 rb="" etime_s=-1
    say "ts=$(ts) level=INFO status=RUN watch=f43-preflight interval_s=$INTERVAL"
    pgrep -a -f "$PREFLIGHT_PATTERN"
    if [ "$du_pid" != "0" ]; then
        ps -o pid,etime,%cpu,%mem,stat,cmd -p "$du_pid"
        local et
        et=$(ps -o etime= -p "$du_pid" | awk '{print $1}')
        etime_s=$(etime_seconds "$et")
    fi
    findmnt -n -o TARGET,SOURCE,FSTYPE,OPTIONS /mnt/f43-home
    findmnt -n -o TARGET,SOURCE,FSTYPE,OPTIONS /mnt/f43-ro
    df -h /mnt/f43-home | tail -n 1
    if [ "$du_pid" != "0" ]; then
        if [ "$du_pid" != "$STEP_PID" ]; then
            STEP_PID=$du_pid
            PREV_RB=-1
            PREV_TS=-1
        fi
        local io_raw
        io_raw=$(cat "/proc/$du_pid/io" 2>&1)
        io_line=$(printf '%s\n' "$io_raw" | parse_io)
        rb=$(printf '%s' "$io_line" | awk '{print $1}')
        if [ -z "$rb" ] && [ "$IO_ERROR_SHOWN" = "0" ]; then
            cat "/proc/$du_pid/io"
            say "hint=run-with-sudo-for-io-counters-and-eta"
            IO_ERROR_SHOWN=1
        fi
        if [ -n "$rb" ]; then
            rate=$(compute_cum_rate "$rb" "$etime_s")
            PREV_RB=$rb; PREV_TS=$now_epoch
        fi
    fi
    local usage_out
    usage_out=$(btrfs filesystem usage /mnt/f43-home)
    printf '%s\n' "$usage_out" | grep -E '^(Metadata|Free)'
    meta_bytes=$(printf '%s\n' "$usage_out" | parse_metadata_bytes)
    local step_weight=0 step_total=-1 du_path=""
    if [ "$du_pid" != "0" ]; then
        du_path=$(cmdline_of "$du_pid" | awk '{print $NF}')
        step_weight=$(printf '%s\n' "$STEP_WEIGHTS" | awk -v p="$du_path" '$1 == p {print $2}')
        if [ -z "$step_weight" ]; then step_weight=0; fi
    fi
    if [ -n "$rb" ] && [ "$meta_bytes" != "0" ] && [ "$WTOT" != "0" ]; then
        step_total=$(step_share_bytes "$meta_bytes" "$step_weight" "$WTOT")
        eta=$(compute_eta "$step_total" "$rb" "$rate")
    fi
    say "ts=$(ts) level=INFO status=RUN elapsed_s=$etime_s read_bytes=${rb:-unknown} rate_Bps=$rate eta_s=$eta eta_scope=current-step eta_basis=step-share-prior-kib-meta step=$du_path step_weight_kib=$step_weight step_total_read_est=$step_total meta_bytes=${meta_bytes:-unknown}"
    local latest
    latest=$(ls -lt $REPORT_GLOB | head -n 1)
    say "latest_report: $latest"
}

PREV_RB=-1
PREV_TS=-1
IO_ERROR_SHOWN=0
STEP_PID=0
STEP_WEIGHTS=""
WTOT=0

# load_weights: prior-report du KiB per step + total, for the ETA share.
load_weights() {
    local rep
    rep=$(ls -t $REPORT_GLOB | head -n 1)
    if [ -z "$rep" ]; then return 0; fi
    STEP_WEIGHTS=$(parse_step_weights "$rep")
    WTOT=$(printf '%s\n' "$STEP_WEIGHTS" | awk '{t += $2} END {print t + 0}')
}

watch_loop() {
    local found py_pid du_pid
    while true; do
        found=$(find_pids)
        py_pid=$(printf '%s' "$found" | awk '{print $1}')
        du_pid=$(printf '%s' "$found" | awk '{print $2}')
        if [ "$py_pid" = "0" ]; then
            say "ts=$(ts) level=INFO status=DONE watch=f43-preflight"
            ls -lt $REPORT_GLOB | head -n 1
            local rep
            rep=$(ls -t $REPORT_GLOB | head -n 1)
            if [ -n "$rep" ]; then
                grep -nE 'result:|budget_status=' "$rep"
            fi
            return 0
        fi
        tick "$py_pid" "$du_pid" "$(date +%s)"
        if [ "$ONCE" = "1" ]; then return 0; fi
        sleep "$INTERVAL"
    done
}

self_test() {
    local fail=0 work io_fixture meta_fixture got
    work=$(mktemp -d)
    printf 'rchar: 2716\nwchar: 280\nsyscr: 6\nsyscw: 8\nread_bytes: 1009348608\nwrite_bytes: 0\ncancelled_write_bytes: 0\n' > "$work/io.txt"
    got=$(parse_io < "$work/io.txt")
    if [ "$got" = "1009348608 2716" ]; then
        say "self-test PASS parse_io"
    else
        say "self-test FAIL parse_io got=$got want=1009348608 2716"; fail=1
    fi
    printf 'Metadata,DUP: Size:3.00GiB, Used:870.62MiB (28.34%%)\nMetadata,SINGLE: Size:512.00MiB, Used:100.00MiB (19.53%%)\nSystem,DUP: Size:32.00MiB, Used:16.00KiB (0.05%%)\n' > "$work/meta.txt"
    got=$(parse_metadata_bytes < "$work/meta.txt")
    if [ "$got" = "3758096384" ]; then
        say "self-test PASS parse_metadata_bytes"
    else
        say "self-test FAIL parse_metadata_bytes got=$got want=3758096384"; fail=1
    fi
    got=$(etime_seconds "08:34")
    if [ "$got" = "514" ]; then
        say "self-test PASS etime_seconds mmss"
    else
        say "self-test FAIL etime_seconds mmss got=$got want=514"; fail=1
    fi
    got=$(etime_seconds "1:02:03")
    if [ "$got" = "3723" ]; then
        say "self-test PASS etime_seconds hhmmss"
    else
        say "self-test FAIL etime_seconds hhmmss got=$got want=3723"; fail=1
    fi
    got=$(compute_rate 1000 100 2000 110)
    if [ "$got" = "100" ]; then
        say "self-test PASS compute_rate"
    else
        say "self-test FAIL compute_rate got=$got want=100"; fail=1
    fi
    got=$(compute_eta 5000 2000 100)
    if [ "$got" = "30" ]; then
        say "self-test PASS compute_eta"
    else
        say "self-test FAIL compute_eta got=$got want=30"; fail=1
    fi
    got=$(compute_eta 5000 2000 0)
    if [ "$got" = "-1" ]; then
        say "self-test PASS compute_eta unknown-on-zero-rate"
    else
        say "self-test FAIL compute_eta unknown got=$got want=-1"; fail=1
    fi
    got=$(compute_cum_rate 2000 20)
    if [ "$got" = "100" ]; then
        say "self-test PASS compute_cum_rate"
    else
        say "self-test FAIL compute_cum_rate got=$got want=100"; fail=1
    fi
    got=$(step_share_bytes 10000 1 4)
    if [ "$got" = "2500" ]; then
        say "self-test PASS step_share_bytes"
    else
        say "self-test FAIL step_share_bytes got=$got want=2500"; fail=1
    fi
    printf '### du /mnt/f43-home/owner\n\n```\n$ du -x -k --max-depth=1 /mnt/f43-home/owner\nexit=0\n100\t/mnt/f43-home/owner/X\n400\t/mnt/f43-home/owner\n```\n\n### du /mnt/f43-ro/var\n\n```\n50\t/mnt/f43-ro/var\n```\n' > "$work/report.txt"
    got=$(parse_step_weights "$work/report.txt")
    if [ "$got" = "/mnt/f43-home/owner 400
/mnt/f43-ro/var 50" ]; then
        say "self-test PASS parse_step_weights"
    else
        say "self-test FAIL parse_step_weights got=$got"; fail=1
    fi
    rm -f "$work/io.txt" "$work/meta.txt" "$work/report.txt"
    rmdir "$work"
    if [ "$fail" -eq 0 ]; then
        say "watch-f43-preflight: self-test PASS"
    else
        say "watch-f43-preflight: self-test FAIL"
    fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --self-test) SELFTEST=1; shift ;;
            --once) ONCE=1; shift ;;
            --interval) shift; INTERVAL="${1:-5}"; shift ;;
            -h|--help) usage; return 0 ;;
            -*) say "unknown option: $1"; usage; return 2 ;;
        esac
    done
    if [ "$SELFTEST" -eq 1 ]; then self_test; return "$?"; fi
    case "$INTERVAL" in
        ''|*[!0-9]*) say "bad --interval: $INTERVAL"; usage; return 2 ;;
    esac
    load_weights
    watch_loop
}

main "$@"
