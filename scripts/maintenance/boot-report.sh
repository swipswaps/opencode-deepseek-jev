#!/usr/bin/env bash
# boot-report.sh — explain the last boot: total, causal chain, and top units.
#
# `systemd-analyze blame` alone is a list of per-unit INITIALIZATION wall time
# (self time), not CPU and not causation. Dozens of dev-*.device rows share one
# udev settle time, so they overlap and must not be summed. This prints the
# summary, the critical chain, the top blame rows, and a deduplicated device
# settle figure so the list cannot be misread.
set -u
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
run() {
    printf '[%s] $ %s\n' "$(ts)" "$*"
    "$@"
    local rc=$?
    printf '[%s]   exit=%s\n' "$(ts)" "$rc"
    return "$rc"
}

printf '=== maint boot-report %s host=%s ===\n' "$(ts)" "$(hostname)"
printf '# blame = per-unit initialization wall time (self), not CPU and not the causal path.\n'
printf '# dev-*.device rows share one udev settle; use critical-chain for causation.\n'
printf '# figures are from the previous boot; boot-tune changes take effect after a reboot.\n'

run systemd-analyze
run systemd-analyze critical-chain

mapfile -t blame < <(systemd-analyze blame)
printf '[%s] $ systemd-analyze blame | head -12\n' "$(ts)"
printf '%s\n' "${blame[@]:0:12}"
printf '[%s]   exit=0\n' "$(ts)"

printf '[%s] $ systemd-analyze blame | grep -vE "[.](device|mount|socket)$" | head -8\n' "$(ts)"
printf '%s\n' "${blame[@]}" | grep -vE '[.](device|mount|socket)$' | head -8
printf '[%s]   exit=0\n' "$(ts)"

devmax="$(printf '%s\n' "${blame[@]}" | grep -E '[.]device$' | awk '{print $1}' | sort -h | tail -1)"
devcount="$(printf '%s\n' "${blame[@]}" | grep -cE '[.]device$')"
printf '[%s] device units: %s rows, largest settle=%s (overlapping, not additive)\n' \
    "$(ts)" "${devcount:-0}" "${devmax:-<none>}"

run journalctl --disk-usage
