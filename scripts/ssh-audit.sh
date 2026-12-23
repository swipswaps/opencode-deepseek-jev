#!/usr/bin/env bash
#
# ssh-audit.sh — SSH banner/algorithm audit for one host (jtesta/ssh-audit).
#
# Answers the negotiation branch of a reset: does the server offer weak
# legacy algorithms, is there a client/server mismatch, is the banner
# something unexpected (middlebox)? Banner grab + algorithm lists only;
# no credentials, no auth attempts, no writes.
#
# If ssh-audit is absent, prints SKIP with the exact install line instead
# of installing software unasked.
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   printf only, main() wrapper. Target validated (no option injection).
#
set -o pipefail

usage() { printf 'usage: %s HOST [PORT]\n' "$0"; }

valid_host() {
    case "$1" in
        *[!A-Za-z0-9.:-]*) return 1 ;;
    esac
    [ -n "$1" ] && [ "${#1}" -le 253 ]
}

valid_port() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

self_test() {
    local tmp fail=0 rc old_path
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/ssh-audit-test.XXXXXX") || return 2
    cat > "$tmp/ssh-audit" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$*" > "$FAKE_ARGS"
printf 'fake ssh-audit\n'
exit "${FAKE_RC:-0}"
FAKE
    chmod 0755 "$tmp/ssh-audit"
    old_path="$PATH"
    PATH="$tmp:$PATH"
    export FAKE_ARGS="$tmp/args"
    FAKE_RC=0 main 127.0.0.1 2222 > "$tmp/out0" 2>&1
    rc=$?
    if [ "$rc" -ne 0 ] || ! grep -q -- "-p 2222" "$tmp/args" \
        || ! grep -q -- "127.0.0.1" "$tmp/args" || grep -q -- "-T" "$tmp/args"; then
        printf 'FAIL: healthy fake invocation (rc=%s args=%s)\n' "$rc" "$(cat "$tmp/args")"
        fail=$((fail + 1))
    fi
    FAKE_RC=3 main 127.0.0.1 2222 > "$tmp/out3" 2>&1
    rc=$?
    if [ "$rc" -ne 3 ]; then
        printf 'FAIL: exit propagation got %s (want 3)\n' "$rc"
        fail=$((fail + 1))
    fi
    PATH="$old_path"
    unset FAKE_ARGS FAKE_RC
    find "$tmp" -depth -delete
    if [ "$fail" -eq 0 ]; then
        printf 'ssh-audit: self-test PASS (host positional, port, rc propagation)\n'
        return 0
    fi
    printf 'ssh-audit: self-test FAIL (%s)\n' "$fail"
    return 1
}

main() {
    if [ "${1:-}" = "--self-test" ]; then
        self_test
        return "$?"
    fi
    if [ $# -lt 1 ] || [ $# -gt 2 ]; then
        usage >&2
        return 2
    fi
    local host="$1" port="${2:-22}" out rc timeout="${SSH_AUDIT_TIMEOUT:-5}"
    valid_host "$host" || { printf 'FAIL: bad host %s\n' "$host"; return 2; }
    valid_port "$port" || { printf 'FAIL: bad port %s\n' "$port"; return 2; }
    if command -v ssh-audit >/dev/null; then
        out=$(ssh-audit -n -p "$port" -t "$timeout" "$host" 2>&1)
        rc=$?
        printf '%s\n' "$out" | head -n 60
        return "$rc"
    fi
    local probe
    probe=$(python3 -c "import ssh_audit; print('present')" 2>&1) || probe=""
    if [ "$probe" = "present" ]; then
        out=$(python3 -m ssh_audit -n -p "$port" -t "$timeout" "$host" 2>&1)
        rc=$?
        printf '%s\n' "$out" | head -n 60
        return "$rc"
    fi
    printf 'SKIP: ssh-audit not installed; rerun after: pip install ssh-audit\n'
    return 0
}

main "$@"
