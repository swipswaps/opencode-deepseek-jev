#!/usr/bin/env bash
#
# tailnet-ssh-check.sh — print telemetry for the tailnet SSH path.
#
# Run this on the CLIENT (the machine connecting), not on the server itself.
# It prints the target, key fingerprint, TCP reachability, SSH exit code,
# elapsed time, and the full stderr, so a host-certificate warning cannot be
# mistaken for a failed login.
#
# usage:
#   bash tailnet-ssh-check.sh
#   TS_SSH_HOST=10.100.0.24 bash tailnet-ssh-check.sh
#
# Exit status: 0 when TCP and SSH both pass, 1 otherwise, 2 usage/environment.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

HOST="${TS_SSH_HOST:-ws24.taile17668.ts.net}"
REMOTE_USER="${TS_SSH_USER:-owner}"
KEY="${TS_SSH_KEY:-$HOME/.ssh/id_ed25519}"
PORT="${TS_SSH_PORT:-22}"
CONNECT_TIMEOUT="${TS_SSH_TIMEOUT:-10}"

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

main() {
    local tcp_ok=0 ssh_ok=0 rc=0 err start end
    say "target=$REMOTE_USER@$HOST port=$PORT"
    say "key=$KEY"
    if [ -f "$KEY.pub" ] && have ssh-keygen; then
        ssh-keygen -lf "$KEY.pub"
    fi
    if timeout 5 bash -c "cat < /dev/null > /dev/tcp/$HOST/$PORT"; then
        tcp_ok=1
        say "tcp$PORT=PASS"
    else
        say "tcp$PORT=FAIL"
    fi
    err=$(mktemp) || { say "FAIL: mktemp"; return 2; }
    start=$(date +%s)
    ssh -o BatchMode=yes -o IdentitiesOnly=yes -i "$KEY" \
        -o ConnectTimeout="$CONNECT_TIMEOUT" "$REMOTE_USER@$HOST" true 2>"$err"
    rc=$?
    end=$(date +%s)
    say "ssh_exit=$rc elapsed=$((end - start))s"
    if [ -s "$err" ]; then
        say "stderr:"
        cat "$err"
    fi
    if [ "$rc" -eq 0 ]; then
        ssh_ok=1
        say "ssh=PASS"
        if grep -q 'Certificate invalid' "$err"; then
            say "note: the certificate-principal warning is non-fatal; the authenticated exit is 0"
        fi
    else
        say "ssh=FAIL"
    fi
    rm -f "$err"
    if [ "$tcp_ok" -eq 1 ] && [ "$ssh_ok" -eq 1 ]; then
        say "result=PASS"
        return 0
    fi
    say "result=FAIL"
    return 1
}

main "$@"
