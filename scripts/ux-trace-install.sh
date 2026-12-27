#!/usr/bin/env bash
#
# ux-trace-install.sh - install the user-level scheduled interaction trace.
#
# Copies systemd/opencode-ux-trace.{service,timer} into
# ~/.config/systemd/user/ with the repo path baked into ExecStart, then enables
# the timer. The trace runs hourly, writes ux_run/ux_event/ux_hotspot/ux_finding
# rows to data/observability/ux.db, updates logs/ux/report.md, and records a
# TRACE row in data/observability/observability.db. No sudo needed.
#
#   ./scripts/ux-trace-install.sh              # install + enable hourly timer
#   ./scripts/ux-trace-install.sh --write-only # bake units, no systemctl
#   ./scripts/ux-trace-install.sh --run-now    # run one trace immediately
#   ./scripts/ux-trace-install.sh --uninstall  # disable/remove units
#   ./scripts/ux-trace-install.sh --self-test  # offline unit render check
#
# Plain ASCII. No sed. No rm -rf. No set -e. No exit 1. No 2>/dev/null.
set -o pipefail

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"
            return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

have() { command -v "$1" >/dev/null 2>&1; }

write_units() {
    local repo="$1" dest="$2" src="$1/systemd"
    mkdir -p "$dest"
    python3 - "$src/opencode-ux-trace.service" "$dest/opencode-ux-trace.service" "$repo" << 'PYEOF'
import sys
src, dst, repo = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(src).read().replace("__REPO__", repo)
open(dst, "w").write(text)
PYEOF
    cp "$src/opencode-ux-trace.timer" "$dest/opencode-ux-trace.timer"
}

self_test() {
    local fail=0 work=""
    work=$(mktemp -d)
    DEST_OVERRIDE="$work/unit" bash "${BASH_SOURCE[0]}" --write-only > "$work/out.txt" 2>&1
    grep -q "browser-python.sh .*ux-trace.py https://localhost:5099 --insecure --ledger" "$work/unit/opencode-ux-trace.service" \
        || { printf 'FAIL service ExecStart\n'; fail=1; }
    grep -q "ux.db" "$work/unit/opencode-ux-trace.service" \
        || { printf 'FAIL service ux.db path\n'; fail=1; }
    grep -q "OnCalendar=hourly" "$work/unit/opencode-ux-trace.timer" \
        || { printf 'FAIL timer schedule\n'; fail=1; }
    grep -q "Persistent=true" "$work/unit/opencode-ux-trace.timer" \
        || { printf 'FAIL timer persistent\n'; fail=1; }
    rm -f "$work/unit/opencode-ux-trace.service" "$work/unit/opencode-ux-trace.timer"
    rm -f "$work/out.txt"
    rmdir "$work/unit" "$work"
    if [ "$fail" -eq 0 ]; then printf 'ux-trace-install: self-test PASS\n'; else printf 'ux-trace-install: self-test FAIL\n'; fi
    return "$fail"
}

main() {
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    if [ -n "${REPO_OVERRIDE:-}" ]; then REPO="$REPO_OVERRIDE"; fi
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo root\n'
        return 2
    fi
    local DEST="${DEST_OVERRIDE:-$HOME/.config/systemd/user}"
    local mode="install" run_now=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --write-only) mode="write" ;;
            --uninstall) mode="uninstall" ;;
            --run-now) run_now=1 ;;
            --self-test) self_test; return "$?" ;;
            -h | --help) printf 'usage: %s [--write-only] [--run-now] [--uninstall] [--self-test]\n' "$0"; return 0 ;;
            *) printf 'unknown arg: %s\n' "$1"; return 2 ;;
        esac
        shift
    done
    if [ "$mode" = "uninstall" ]; then
        if have systemctl; then
            systemctl --user disable --now opencode-ux-trace.timer 2>&1 || true
        fi
        rm -f "$DEST/opencode-ux-trace.service" "$DEST/opencode-ux-trace.timer"
        if have systemctl; then systemctl --user daemon-reload >/dev/null 2>&1 || true; fi
        printf 'ux-trace timer uninstalled (history in ux.db kept)\n'
        return 0
    fi
    write_units "$REPO" "$DEST"
    if [ "$mode" = "write" ]; then
        printf 'units written to %s\n' "$DEST"
        return 0
    fi
    if ! have systemctl; then
        printf 'units written to %s; no systemctl here - enable manually where systemd runs\n' "$DEST"
        return 0
    fi
    systemctl --user daemon-reload 2>&1 || printf 'WARN: daemon-reload failed (headless session? run: systemctl --user daemon-reload)\n'
    systemctl --user enable --now opencode-ux-trace.timer 2>&1 || { printf 'FAIL: enable failed\n'; return 1; }
    systemctl --user list-timers opencode-ux-trace.timer --no-pager 2>&1 | head -n 6
    if [ "$run_now" -eq 1 ]; then
        systemctl --user start opencode-ux-trace.service 2>&1 || { printf 'FAIL: one-shot trace failed\n'; return 1; }
        printf 'one-shot trace completed\n'
    fi
    printf 'read history: python3 scripts/ledger.py show --type TRACE --tail 10\n'
    printf 'trace rows:   sqlite3 data/observability/ux.db "select ts,page,result,clicks,hotspots from ux_run order by id desc limit 10"\n'
    return 0
}

main "$@"
