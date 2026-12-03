#!/usr/bin/env bash
#
# host-linger-laya.sh — enable systemd user lingering and stop Laya only when
# the Jev-vs-Laya A/B batch is idle.
#
# Why: the user units (laya-serve, decision-router, status-pulse) stop when the
# last login session ends unless lingering is enabled. Laya is CPU-heavy; keep
# it running for an A/B batch (test-jev-laya-ab.sh) and stop it otherwise.
#
# HOST ONLY (needs loginctl/systemctl --user). The agent container has neither,
# so this script is dry-run by default and prints every command before it runs.
#
#   ./scripts/host-linger-laya.sh                 # plan only (default)
#   ./scripts/host-linger-laya.sh --apply         # enable linger + stop Laya
#   ./scripts/host-linger-laya.sh --apply --no-stop-laya
#   ./scripts/host-linger-laya.sh --self-test     # offline decision fixtures
#
# Batch detection is a running test-jev-laya-ab.sh process. Override for tests:
# HLL_LINGER=yes|no, HLL_BATCH="<pids/cmdline>", HLL_LAYA=active|inactive.
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

USER_NAME="${USER:-$(id -un)}"
MODE="plan"
STOP_LAYA=1

usage() {
    printf 'usage: %s [--apply] [--no-stop-laya] [--user NAME] [--self-test]\n' "$(basename "$0")"
    printf '  (default)        print the plan; change nothing\n'
    printf '  --apply          enable lingering and stop laya-serve when the batch is idle\n'
    printf '  --no-stop-laya   enable lingering only\n'
}

have() { command -v "$1" > /dev/null 2>&1; }

linger_state() {
    if [ -n "${HLL_LINGER:-}" ]; then printf '%s' "$HLL_LINGER"; return 0; fi
    if ! have loginctl; then printf 'no-loginctl'; return 0; fi
    loginctl show-user "$USER_NAME" -p Linger --value 2>&1 || printf 'unknown'
}

batch_pids() {
    if [ -n "${HLL_BATCH+x}" ]; then printf '%s' "$HLL_BATCH"; return 0; fi
    if ! have pgrep; then return 0; fi
    pgrep -af 'test-jev-laya-ab\.sh' 2>&1 | awk '!/host-linger-laya/'
}

laya_state() {
    if [ -n "${HLL_LAYA:-}" ]; then printf '%s' "$HLL_LAYA"; return 0; fi
    if ! have systemctl; then printf 'no-systemctl'; return 0; fi
    systemctl --user is-active laya-serve.service 2>&1
}

decide() {
    local linger batch laya first
    linger=$(linger_state)
    batch=$(batch_pids)
    laya=$(laya_state)
    if [ "$linger" = "yes" ]; then
        printf 'linger: already enabled for %s\n' "$USER_NAME"
    elif [ "$linger" = "no-loginctl" ]; then
        printf 'linger: cannot probe (loginctl absent; run on the host)\n'
    else
        printf 'linger: DISABLED for %s -> loginctl enable-linger %s\n' "$USER_NAME" "$USER_NAME"
    fi
    if [ -n "$(printf '%s' "$batch" | tr -d '[:space:]')" ]; then
        first=$(printf '%s\n' "$batch" | awk 'NF{print $1; exit}')
        printf 'batch: ACTIVE (pid %s) -> keep laya-serve running\n' "$first"
    elif [ "$laya" = "no-systemctl" ]; then
        printf 'batch: idle\n'
        printf 'laya: cannot probe (systemctl absent; run on the host)\n'
    elif [ "$laya" != "active" ]; then
        printf 'batch: idle\n'
        printf 'laya: not active (nothing to stop)\n'
    elif [ "$STOP_LAYA" -eq 0 ]; then
        printf 'batch: idle\n'
        printf 'laya: ACTIVE -> keeping (--no-stop-laya)\n'
    else
        printf 'batch: idle\n'
        printf 'laya: ACTIVE -> systemctl --user stop laya-serve.service\n'
    fi
}

self_test() {
    local out fails=0
    out=$(HLL_LINGER=no HLL_BATCH= HLL_LAYA=active decide)
    printf '%s\n' "$out" | grep -q 'loginctl enable-linger' || { printf 'FAIL linger plan\n'; fails=$((fails + 1)); }
    printf '%s\n' "$out" | grep -q 'systemctl --user stop laya-serve' || { printf 'FAIL stop plan\n'; fails=$((fails + 1)); }
    out=$(HLL_LINGER=yes HLL_BATCH='4242 test-jev-laya-ab.sh' HLL_LAYA=active decide)
    printf '%s\n' "$out" | grep -q 'keep laya-serve running' || { printf 'FAIL batch-keeps-laya\n'; fails=$((fails + 1)); }
    printf '%s\n' "$out" | grep -q 'enable-linger' && { printf 'FAIL lingering wrongly planned\n'; fails=$((fails + 1)); }
    out=$(HLL_LINGER=yes HLL_BATCH= HLL_LAYA=inactive decide)
    printf '%s\n' "$out" | grep -q 'nothing to stop' || { printf 'FAIL inactive\n'; fails=$((fails + 1)); }
    printf 'host-linger-laya: self-test %s\n' "$([ "$fails" -eq 0 ] && printf PASS || printf FAIL)"
    [ "$fails" -eq 0 ]
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --apply) MODE="apply"; shift ;;
            --no-stop-laya) STOP_LAYA=0; shift ;;
            --user) USER_NAME="${2:-$USER_NAME}"; shift 2 ;;
            --self-test) self_test; return $? ;;
            -h | --help) usage; return 0 ;;
            *) usage; return 2 ;;
        esac
    done

    if [ "$MODE" = "plan" ]; then
        printf '=== plan (no changes; rerun with --apply) ===\n'
        decide
        return 0
    fi

    local linger batch laya
    linger=$(linger_state)
    batch=$(batch_pids)
    laya=$(laya_state)

    printf '=== apply ===\n'
    printf 'host user: %s\n' "$USER_NAME"

    if [ "$linger" != "yes" ]; then
        if ! have loginctl; then
            printf 'FAIL: loginctl missing; run this on the host\n'
            return 2
        fi
        if loginctl enable-linger "$USER_NAME"; then
            printf 'enabled lingering for %s\n' "$USER_NAME"
        else
            printf 'FAIL: loginctl enable-linger %s; retry with: sudo loginctl enable-linger %s\n' "$USER_NAME" "$USER_NAME"
            return 2
        fi
    else
        printf 'linger: already enabled\n'
    fi

    if [ -n "$(printf '%s' "$batch" | tr -d '[:space:]')" ]; then
        printf 'batch: ACTIVE -> leaving laya-serve running (stop it when the batch ends)\n'
    elif [ "$STOP_LAYA" -eq 0 ]; then
        printf 'laya: kept (--no-stop-laya)\n'
    elif [ "$laya" != "active" ]; then
        printf 'laya: not active (nothing to stop)\n'
    else
        if ! have systemctl; then
            printf 'FAIL: systemctl missing; run this on the host\n'
            return 2
        fi
        if systemctl --user stop laya-serve.service; then
            printf 'stopped laya-serve (restart: systemctl --user start laya-serve.service)\n'
        else
            printf 'FAIL: could not stop laya-serve; check: systemctl --user status laya-serve --no-pager\n'
            return 2
        fi
    fi

    printf '=== verify ===\n'
    printf 'linger: %s\n' "$(linger_state)"
    printf 'laya:   %s\n' "$(laya_state)"
    return 0
}

main "$@"
