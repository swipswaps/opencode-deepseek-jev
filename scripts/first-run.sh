#!/usr/bin/env bash
# first-run.sh — read-only readiness checklist before the first tool call.
#
# Checks, without printing secret values:
#   - DeepSeek key presence (env or .env.local) and .env.local mode 0600;
#   - opencode.json parses and names a model;
#   - proxy variables that can silently route traffic (names only);
#   - backend reachability (HTTP status of the health URL).
#
#   bash scripts/first-run.sh                  # human checklist
#   bash scripts/first-run.sh --json           # machine output
#   FIRST_RUN_URL=http://127.0.0.1:5099/api/health bash scripts/first-run.sh
#   bash scripts/first-run.sh --self-test
#
# Exit: 0 key + config ready; 1 a required check failed; 2 usage.
set -o pipefail

REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
URL="${FIRST_RUN_URL:-https://127.0.0.1:5099/api/health}"
JSON=0
SELFTEST=0

have() { command -v "$1" >/dev/null 2>&1; }
say() { printf '%s\n' "$*"; }

key_state() {
    local repo="$1"
    if [ -n "${DEEPSEEK_API_KEY:-}" ]; then printf 'env'; return 0; fi
    if [ -f "$repo/.env.local" ] && grep -q '^DEEPSEEK_API_KEY=..*' "$repo/.env.local"; then
        printf 'file'; return 0
    fi
    printf 'missing'; return 1
}

key_mode() {
    local repo="$1"
    [ -f "$repo/.env.local" ] || { printf 'absent'; return 0; }
    stat -c %a "$repo/.env.local" 2>&1
}

config_state() {
    local repo="$1"
    [ -f "$repo/opencode.json" ] || { printf 'missing'; return 1; }
    if ! have python3; then printf 'unchecked'; return 0; fi
    python3 - "$repo/opencode.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception as e:
    print("invalid: " + str(e).splitlines()[0][:80])
    sys.exit(1)
if not d.get("model"):
    print("no-model")
    sys.exit(1)
print("ok")
PY
}

proxy_state() {
    local name
    for name in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
        local v="${!name:-}"
        [ -n "$v" ] && printf '%s ' "$name"
    done
    printf '\n'
}

reach_state() {
    if ! have curl; then printf 'curl-missing'; return 0; fi
    local code
    code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 "$URL" 2>&1) || { printf 'error'; return 0; }
    case "$code" in
        2*|3*|401|403) printf '%s' "$code" ;;
        *) printf 'http-%s' "$code" ;;
    esac
}

self_test() {
    local fail=0 work
    work=$(mktemp -d)
    mkdir -p "$work"
    if [ "$(key_state "$work")" = missing ]; then printf '  PASS missing key detected\n'; else printf '  FAIL missing key\n'; fail=1; fi
    printf 'DEEPSEEK_API_KEY=abc\n' > "$work/.env.local"
    if [ "$(key_state "$work")" = file ]; then printf '  PASS file key detected\n'; else printf '  FAIL file key\n'; fail=1; fi
    printf 'DEEPSEEK_API_KEY=\n' > "$work/.env.local"
    if [ "$(key_state "$work")" = missing ]; then printf '  PASS empty key rejected\n'; else printf '  FAIL empty key\n'; fail=1; fi
    if [ "$(key_mode "$work")" = absent ]; then printf '  FAIL mode on present file\n'; fail=1; else printf '  PASS mode reported\n'; fi
    printf '{"model":"x"}\n' > "$work/opencode.json"
    if [ "$(config_state "$work")" = ok ]; then printf '  PASS config ok\n'; else printf '  FAIL config ok\n'; fail=1; fi
    printf '{"provider":{}}\n' > "$work/opencode.json"
    if [ "$(config_state "$work")" = no-model ]; then printf '  PASS no-model detected\n'; else printf '  FAIL no-model\n'; fail=1; fi
    printf '{bad\n' > "$work/opencode.json"
    case "$(config_state "$work")" in invalid*) printf '  PASS invalid JSON detected\n' ;; *) printf '  FAIL invalid JSON\n'; fail=1 ;; esac
    rm -f "$work/.env.local" "$work/opencode.json"
    rmdir "$work"
    if [ "$fail" -eq 0 ]; then printf 'first-run: self-test PASS\n'; else printf 'first-run: self-test FAIL\n'; fi
    return "$fail"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --json) JSON=1 ;;
            --self-test) SELFTEST=1 ;;
            -h|--help) say "usage: bash scripts/first-run.sh [--json] [--self-test]"; say "  FIRST_RUN_URL=URL overrides $URL"; return 0 ;;
            *) say "first-run: unknown option $1"; return 2 ;;
        esac
        shift
    done
    if [ "$SELFTEST" -eq 1 ]; then self_test; return $?; fi

    local key cfg mode proxy reach ok=0
    key=$(key_state "$REPO")
    cfg=$(config_state "$REPO")
    mode=$(key_mode "$REPO")
    proxy=$(proxy_state)
    reach=$(reach_state)
    if [ "$key" != missing ] && [ "$cfg" = ok ]; then ok=1; fi

    if [ "$JSON" -eq 1 ]; then
        local pj="[]"
        if [ -n "${proxy// /}" ]; then
            pj=$(printf '%s' "$proxy" | awk '{for(i=1;i<=NF;i++) printf "%s\"%s\"", (i>1?",":""), $i}')
            pj="[$pj]"
        fi
        printf '{"key":"%s","key_mode":"%s","config":"%s","proxy":%s,"reach":"%s","ready":%s}\n' \
            "$key" "$mode" "$cfg" "$pj" "$reach" "$([ "$ok" -eq 1 ] && printf true || printf false)"
        [ "$ok" -eq 1 ] && return 0 || return 1
    fi

    say "=== first-run ==="
    case "$key" in
        env) say "PASS key present in the environment" ;;
        file) say "PASS key present in .env.local" ;;
        *) say "FAIL key missing: add DEEPSEEK_API_KEY to .env.local (chmod 600) or export it" ;;
    esac
    if [ "$mode" != absent ] && [ "$mode" != 600 ]; then
        say "WARN .env.local mode is $mode; run: chmod 600 .env.local"
    fi
    case "$cfg" in
        ok) say "PASS opencode.json parses and names a model" ;;
        missing) say "FAIL opencode.json missing" ;;
        *) say "FAIL opencode.json $cfg" ;;
    esac
    if [ -n "${proxy// /}" ]; then say "INFO proxy variables set: $proxy"; else say "INFO no proxy variables set"; fi
    case "$reach" in
        2*|3*) say "PASS backend reachable: $URL -> $reach" ;;
        401|403) say "PASS backend reachable (auth required): $URL -> $reach" ;;
        *) say "WARN backend not reachable: $URL -> $reach (start the stack, then retry)" ;;
    esac
    if [ "$ok" -eq 1 ]; then
        say "READY: opencode run \"say ok\"    # first tool call"
        return 0
    fi
    say "NOT READY: fix the FAIL lines above, then re-run this script"
    return 1
}

main "$@"
