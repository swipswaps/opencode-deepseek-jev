#!/usr/bin/env bash
#
# selfheal-monitor.sh — one pass over the JEF/foil stack; dry-run by default.
#
# It checks the guard, the last gate, the doc budget, the source guard, the
# tailnet policy, the :5099 dashboard, the foil secure origin (via the
# agent-host-ops audit), the host's tailnet identity, and — only when a key is
# supplied through TS_KEY_FILE or TS_API_KEY — the key's tailnet and live ACL.
#
# Safe repairs (--apply): restart the :5099 dashboard, restart the same-origin
# proxy, reapply the 8443 Serve mapping, and turn Funnel off. It never restarts
# the agent/guard process, never edits the ACL, never switches Tailscale
# accounts, and never creates or revokes keys; those are reported for the
# operator.
#
# usage:
#   bash scripts/selfheal-monitor.sh                 # dry run, one pass
#   bash scripts/selfheal-monitor.sh --apply         # apply safe repairs
#   bash scripts/selfheal-monitor.sh --json          # machine output
#   bash scripts/selfheal-monitor.sh --loop 300      # full checks every 300 s
#   bash scripts/selfheal-monitor.sh --loop 300 --sample 10  # telemetry every 10 s
#   bash scripts/selfheal-monitor.sh --self-test
#
# Exit: 0 all checks pass/skip, 1 a failure remains, 2 usage/environment.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.

set -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
SKILL_DIR="${AGENT_HOST_OPS:-$HOME/.config/opencode/skills/agent-host-ops}"
FOIL_REPO="${FOIL_REPO:-/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site}"
if [ ! -d "$FOIL_REPO" ] && [ -d /audit/foil-cfd-site ]; then
    FOIL_REPO="/audit/foil-cfd-site"
fi
STATE_DIR="$REPO/data/observability"
LOG="$STATE_DIR/selfheal.log"
SELF="$HERE/selfheal-monitor.sh"
RESULTS=""
APPLY=0
JSON=0
LOOP=0
SELFTEST=0
FAILED=0
SAMPLE=10
TSN=""
TLOG="$STATE_DIR/selfheal-telemetry.log"

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

host_only() {
    have tailscale || [ -S /var/run/docker.sock ]
}

log_action() {
    mkdir -p "$STATE_DIR"
    printf '%s action=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"
}

record() {
    local check="$1" status="$2" detail="$3" action="$4" line
    line=$(python3 - "$check" "$status" "$detail" "$action" <<'PY'
import json, sys
print(json.dumps({"check": sys.argv[1], "status": sys.argv[2],
                  "detail": sys.argv[3], "action": sys.argv[4]}))
PY
)
    printf '%s\n' "$line" >> "$RESULTS"
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$line" >> "$LOG"
    if [ "$JSON" -eq 0 ]; then
        printf '%-24s %-4s %s' "$check" "$status" "$detail"
        if [ -n "$action" ]; then printf ' [%s]' "$action"; fi
        printf '\n'
    fi
    if [ "$status" = "FAIL" ]; then FAILED=$((FAILED + 1)); fi
}

emit_json() {
    python3 - "$RESULTS" <<'PY'
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8") if line.strip()]
print(json.dumps(rows, indent=2))
PY
}

http_code() {
    curl -s -k -o /dev/null -w '%{http_code}' --max-time 5 "$1" 2>&1
}

probe_url() {
    curl -sk -o /dev/null -w '%{http_code} %{time_total}' --max-time 5 "$1" 2>&1 | tail -1
}

# The host dashboard is TLS-first (Caddy on :5099); a plain HTTP probe gets a
# 400 from the TLS listener. Try HTTPS with the loopback certificate ignored,
# then fall back to plain HTTP for the sandbox listener.
dashboard_code() {
    local code
    code=$(http_code "https://127.0.0.1:5099/")
    case "$code" in
        200|302|307|401) printf '%s' "$code"; return 0 ;;
    esac
    code=$(http_code "http://127.0.0.1:5099/")
    printf '%s' "$code"
}

check_guard() {
    local out rc
    if [ ! -x "$REPO/scripts/guard-health.sh" ]; then
        record guard SKIP "guard-health.sh missing"; return
    fi
    out=$(bash "$REPO/scripts/guard-health.sh" --check 2>&1); rc=$?
    if [ "$rc" -eq 0 ]; then
        record guard PASS "loaded guard matches the file"
    elif printf '%s' "$out" | grep -q 'loaded plugin hash differs'; then
        record guard WARN "$(printf '%s' "$out" | tail -1)" "start a fresh session; the guard reloads at session start"
    else
        record guard FAIL "$(printf '%s' "$out" | tail -1)" "start a fresh session; the guard reloads at session start"
    fi
}

check_last_gate() {
    local out rc
    out=$(python3 - "$STATE_DIR/last-gate.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    print("state=%s passed=%s failed=%s" % (d.get("state"), d.get("passed"), d.get("failed")))
    ok = d.get("state") == "complete" and int(d.get("failed") or 0) == 0
    sys.exit(0 if ok else 1)
except Exception as exc:
    print("error=%s" % exc)
    sys.exit(1)
PY
); rc=$?
    if [ "$rc" -eq 0 ]; then
        record last-gate PASS "$out"
    else
        record last-gate FAIL "$out" "run ./scripts/harness.sh and fix the named gate"
    fi
}

check_doc_budget() {
    local out rc over
    out=$(bash "$REPO/scripts/doc-budget.sh" --json 2>&1); rc=$?
    over=$(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("over",""))' 2>&1)
    if [ "$rc" -eq 0 ] && [ "$over" = "0" ]; then
        record doc-budget PASS "$out"
    else
        record doc-budget FAIL "$out" "consolidate tier-1 docs; see docs/todo-archive-2026.md"
    fi
}

check_source_guard() {
    local err rc
    err=$(mktemp) || { record source-guard FAIL "mktemp"; return; }
    python3 "$REPO/scripts/source-guard.py" --self-test > "$err" 2>&1; rc=$?
    if [ "$rc" -eq 0 ]; then
        record source-guard PASS "scanner self-test"
    else
        record source-guard FAIL "$(tail -1 "$err")" "fix the source scanner"
    fi
    rm -f "$err"
}

check_tailnet_policy() {
    local out rc
    out=$(bash "$REPO/scripts/tailnet-policy.sh" --check 2>&1); rc=$?
    if [ "$rc" -eq 0 ]; then
        record tailnet-policy PASS "tag owner and grant valid"
    else
        record tailnet-policy FAIL "$(printf '%s' "$out" | tail -1)" "fix docs/foil-tailnet-acl-2026-11-27.json"
    fi
}

check_dashboard() {
    local code code2 err
    code=$(dashboard_code)
    case "$code" in
        200|302|307|401) record dashboard PASS "http=$code"; return ;;
    esac
    if [ "$APPLY" -eq 1 ]; then
        log_action "restart dashboard (http=$code)"
        bash "$REPO/scripts/web-restart.sh" >> "$LOG" 2>&1
        code2=$(dashboard_code)
        case "$code2" in
            200|302|307|401) record dashboard PASS "repaired http=$code2" "web-restart.sh" ;;
            *) record dashboard FAIL "still http=$code2 after web-restart.sh" "inspect logs/web-restart" ;;
        esac
    else
        record dashboard FAIL "http=$code" "run with --apply (web-restart.sh)"
    fi
}

check_tailnet_identity() {
    local out name
    if ! have tailscale; then
        record tailnet-identity SKIP "tailscale CLI absent"; return
    fi
    out=$(tailscale status --json 2>&1)
    name=$(printf '%s' "$out" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("CurrentTailnet") or {}).get("Name",""))' 2>&1)
    if [ "$name" = "swipswaps.github" ]; then
        record tailnet-identity PASS "tailnet=swipswaps.github"
    else
        record tailnet-identity FAIL "tailnet=$name" "re-auth the host into swipswaps.github"
    fi
}

check_acl_key() {
    local args=() out rc
    if [ -z "${TS_KEY_FILE:-}" ] && [ -z "${TS_API_KEY:-}" ]; then
        record acl-key SKIP "no key; run --devices --prompt-key manually"
        return
    fi
    if [ -n "${TS_KEY_FILE:-}" ]; then args+=(--key-file "$TS_KEY_FILE"); fi
    out=$(bash "$REPO/scripts/tailnet-acl-check.sh" --devices "${args[@]}" 2>&1); rc=$?
    if [ "$rc" -ne 0 ]; then
        record acl-key FAIL "$(printf '%s' "$out" | tail -1)" "create a key in swipswaps.github"
        return
    fi
    if printf '%s' "$out" | grep -q '100.119.125.16'; then
        record acl-key PASS "key tailnet includes ws24"
    elif printf '%s' "$out" | grep -q '100.95.53.23'; then
        record acl-key FAIL "key is the Google tailnet" "revoke at https://console.tailscale.com/admin/settings/keys; use swipswaps.github"
    else
        record acl-key FAIL "ws24 not in key device list" "wrong tailnet or key scope"
    fi
    out=$(bash "$REPO/scripts/tailnet-acl-check.sh" --check "${args[@]}" 2>&1); rc=$?
    if [ "$rc" -eq 0 ]; then
        record acl-live PASS "tag owner and grant live"
    else
        record acl-live FAIL "$(printf '%s' "$out" | tail -1)" "apply the complete policy; see tailnet-policy.sh"
    fi
}

fix_proxy() {
    local code pid
    code=$(http_code "http://127.0.0.1:4174/")
    case "$code" in 200|302|307) return 0 ;; esac
    if ! have ss; then log_action "proxy down (http=$code); ss absent, cannot restart"; return 1; fi
    pid=$(ss -ltnp 'sport = :4174' 2>&1 | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
    if [ -n "$pid" ]; then
        log_action "stop stale proxy pid=$pid"
        kill -TERM "$pid"
        sleep 1
    fi
    if [ -f "$SKILL_DIR/serve-same-origin.py" ] && [ -d "$FOIL_REPO/dist" ]; then
        log_action "start same-origin proxy for $FOIL_REPO/dist"
        nohup python3 "$SKILL_DIR/serve-same-origin.py" \
            --dist "$FOIL_REPO/dist" --listen 127.0.0.1:4174 \
            --api http://127.0.0.1:8002 > "$STATE_DIR/serve-same-origin.log" 2>&1 &
        sleep 2
        code=$(http_code "http://127.0.0.1:4174/")
        case "$code" in 200|302|307) return 0 ;; esac
    fi
    log_action "proxy restart failed (http=$code)"
    return 1
}

fix_serve() {
    if ! have tailscale; then return 1; fi
    log_action "reapply Serve 8443 -> 127.0.0.1:4174"
    tailscale serve --bg --https=8443 --set-path=/ http://127.0.0.1:4174 >> "$LOG" 2>&1
}

fix_funnel() {
    if ! have tailscale; then return 1; fi
    log_action "turn Funnel off (keep Serve)"
    if [ -x "$SKILL_DIR/disable-tailscale-funnel.sh" ]; then
        bash "$SKILL_DIR/disable-tailscale-funnel.sh" --apply >> "$LOG" 2>&1
    else
        tailscale funnel --https=8443 off >> "$LOG" 2>&1
    fi
}

check_foil() {
    local audit out out2 rc rc2 detail
    if ! host_only; then
        record foil SKIP "host-only (no tailscale/docker socket)"; return
    fi
    audit="$SKILL_DIR/audit-foil-closeout.sh"
    if [ ! -f "$audit" ]; then
        record foil SKIP "audit-foil-closeout.sh missing"; return
    fi
    out=$(bash "$audit" --check e2e 2>&1); rc=$?
    out2=$(bash "$audit" --check source-guard 2>&1); rc2=$?
    if [ "$rc" -eq 0 ] && [ "$rc2" -eq 0 ]; then
        record foil PASS "audit: e2e + source-guard"
        return
    fi
    detail=$(printf '%s\n%s\n' "$out" "$out2" | grep -E '^(FAIL|WARN):' | tail -3)
    if [ -z "$detail" ]; then detail="audit failed (rc=$rc/$rc2)"; fi
    if [ "$APPLY" -eq 1 ]; then
        log_action "foil audit failed; trying proxy + Serve + Funnel repairs"
        fix_proxy
        fix_serve
        fix_funnel
        out=$(bash "$audit" --check e2e 2>&1); rc=$?
        out2=$(bash "$audit" --check source-guard 2>&1); rc2=$?
        if [ "$rc" -eq 0 ] && [ "$rc2" -eq 0 ]; then
            record foil PASS "repaired secure origin" "proxy/Serve/Funnel"
            return
        fi
        detail=$(printf '%s\n%s\n' "$out" "$out2" | grep -E '^(FAIL|WARN):' | tail -3)
        record foil FAIL "still failing: $detail" "check audit output; CI/branch may need the operator"
    else
        record foil FAIL "$detail" "run with --apply; repairs proxy/Serve/Funnel"
    fi
}

run_checks() {
    RESULTS=$(mktemp) || return 2
    FAILED=0
    if [ "$JSON" -eq 0 ]; then
        say "=== selfheal-monitor @ $(date -u +%Y-%m-%dT%H:%M:%SZ) host=$(hostname) ==="
    fi
    check_guard
    check_last_gate
    check_doc_budget
    check_source_guard
    check_tailnet_policy
    check_dashboard
    check_tailnet_identity
    check_acl_key
    check_foil
    if [ "$JSON" -eq 1 ]; then
        emit_json
    else
        say "failures=$FAILED"
    fi
    rm -f "$RESULTS"
    if [ "$FAILED" -eq 0 ]; then return 0; fi
    return 1
}

# A foreground loop that samples real diagnostics every SAMPLE seconds between
# full checks. This is telemetry, not a countdown: dashboard/proxy/API/secure
# origin codes and latency, solver flags, Serve/Funnel state, guard hash, and
# backend container state. The systemd timer is still the preferred background
# path; this is for an interactive terminal. JSON mode prints one object per
# sample.
sample_telemetry() {
    local ts dash proxy api secure_app secure_api serve funnel guard backend
    local api_body api_flags gfile fsha lsha stale line
    ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    dash=$(probe_url "https://127.0.0.1:5099/")
    case "${dash%% *}" in
        200|302|307|401) ;;
        *) dash=$(probe_url "http://127.0.0.1:5099/") ;;
    esac
    proxy=$(probe_url "http://127.0.0.1:4174/")
    api=$(probe_url "http://127.0.0.1:8002/api/health")
    api_body=$(curl -s --max-time 5 "http://127.0.0.1:8002/api/health" 2>&1)
    api_flags=$(printf '%s' "$api_body" | python3 -c 'import sys,json
try:
    d = json.load(sys.stdin)
    print("solver=%s mesh=%s" % (d.get("solver_available"), d.get("blockMesh_available")))
except Exception:
    print("solver=- mesh=-")' 2>&1)
    if [ -z "$TSN" ] && have tailscale; then
        TSN=$(tailscale status --json 2>&1 | python3 -c 'import sys,json
try:
    d = json.load(sys.stdin)
    print((d.get("Self") or {}).get("DNSName", "").rstrip("."))
except Exception:
    print("")' 2>&1)
    fi
    if [ -n "$TSN" ]; then
        secure_app=$(probe_url "https://$TSN:8443/")
        secure_api=$(probe_url "https://$TSN:8443/api/health")
    else
        secure_app="-"; secure_api="-"
    fi
    if have tailscale; then
        serve=$(tailscale serve status 2>&1)
        case "$serve" in *8443*4174*) serve=ok ;; *) serve=missing ;; esac
        funnel=$(tailscale funnel status 2>&1)
        case "$funnel" in *"Funnel on"*|*"available on the internet"*) funnel=on ;; *) funnel=off ;; esac
    else
        serve="-"; funnel="-"
    fi
    gfile="$REPO/.opencode/plugins/blacklist-guard.js"
    [ -f "$gfile" ] || gfile="$HOME/.config/opencode/plugins/blacklist-guard.js"
    fsha=$(sha256sum "$gfile" 2>&1 | awk '{print substr($1,1,12)}')
    lsha=$(grep '"verdict":"loaded"' "$STATE_DIR/guard.log" 2>&1 | tail -1 | python3 -c 'import sys,json
try:
    print(str(json.loads(sys.stdin.readline()).get("sha", ""))[:12])
except Exception:
    print("")' 2>&1)
    stale=0
    if [ -n "$lsha" ] && [ "$lsha" != "$fsha" ]; then stale=1; fi
    guard="loaded=${lsha:-none}/file=${fsha:-none}/stale=$stale"
    if have docker; then
        backend=$(docker inspect -f '{{.State.Status}}/{{.RestartCount}}' foil-cfd-site-backend 2>&1)
    else
        backend="-"
    fi
    dash="${dash%% *}/${dash##* }"
    proxy="${proxy%% *}/${proxy##* }"
    api="${api%% *}/${api##* }"
    if [ "$secure_app" != "-" ]; then secure_app="${secure_app%% *}/${secure_app##* }"; fi
    if [ "$secure_api" != "-" ]; then secure_api="${secure_api%% *}/${secure_api##* }"; fi
    line="ts=$ts dash=$dash proxy=$proxy api=$api $api_flags secure_app=$secure_app secure_api=$secure_api serve=$serve funnel=$funnel guard=$guard backend=$backend"
    printf '%s\n' "$line" >> "$TLOG"
    if [ "$JSON" -eq 1 ]; then
        python3 - "$ts" "$dash" "$proxy" "$api" "$api_flags" "$secure_app" "$secure_api" "$serve" "$funnel" "$guard" "$backend" <<'PY'
import json, sys
keys = ["ts", "dash", "proxy", "api", "api_flags", "secure_app", "secure_api", "serve", "funnel", "guard", "backend"]
print(json.dumps(dict(zip(keys, sys.argv[1:]))))
PY
    else
        say "$line"
    fi
}

self_test() {
    local work fail=0 out code code2 old_path
    work=$(mktemp -d)
    RESULTS="$work/results.jsonl"
    LOG="$work/selfheal.log"
    JSON=1
    FAILED=0
    record alpha PASS "ok" ""
    record beta FAIL "bad" "fix"
    record gamma WARN "stale" "restart"
    [ "$FAILED" -eq 1 ] || { say "FAIL: failure counter"; fail=1; }
    out=$(emit_json)
    printf '%s' "$out" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if len(d)==3 and d[0]["check"]=="alpha" and d[1]["status"]=="FAIL" and d[2]["status"]=="WARN" else 1)' || { say "FAIL: json contract"; fail=1; }
    mkdir -p "$work/bin"
    printf '%s\n' '#!/usr/bin/env bash' 'case "$*" in *https://*) printf 200 ;; *) printf 400 ;; esac' > "$work/bin/curl"
    chmod 0755 "$work/bin/curl"
    old_path="$PATH"
    PATH="$work/bin:$PATH"
    code=$(dashboard_code)
    code2=$(probe_url "https://example.test/")
    PATH="$old_path"
    [ "$code" = "200" ] || { say "FAIL: dashboard TLS-first code=$code"; fail=1; }
    [ "$code2" = "200" ] || { say "FAIL: probe_url code=$code2"; fail=1; }
    rm -f "$work/bin/curl" "$RESULTS" "$LOG"
    rmdir "$work/bin" "$work"
    if [ "$fail" -eq 0 ]; then say "selfheal-monitor: self-test PASS"; else say "selfheal-monitor: self-test FAIL"; fi
    return "$fail"
}

main() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --apply) APPLY=1; shift ;;
            --json) JSON=1; shift ;;
            --loop)
                case "${2:-}" in
                    ''|*[!0-9]*) say "FAIL: --loop needs seconds"; return 2 ;;
                    *) LOOP="$2"; shift 2 ;;
                esac ;;
            --sample)
                case "${2:-}" in
                    ''|*[!0-9]*) say "FAIL: --sample needs seconds"; return 2 ;;
                    *) SAMPLE="$2"; shift 2 ;;
                esac ;;
            --self-test) SELFTEST=1; shift ;;
            -h|--help)
                printf 'usage: %s [--apply] [--json] [--loop SECONDS [--sample SECONDS]] [--self-test]\n' "$0"
                return 0 ;;
            *) say "unknown argument: $1"; return 2 ;;
        esac
    done
    if [ "$SAMPLE" -lt 1 ]; then SAMPLE=10; fi
    if [ "$LOOP" -gt 0 ] && [ "$SAMPLE" -gt "$LOOP" ]; then SAMPLE="$LOOP"; fi
    mkdir -p "$STATE_DIR"
    if [ "$SELFTEST" -eq 1 ]; then self_test; return $?; fi
    if [ "$LOOP" -gt 0 ]; then
        while :; do
            run_checks
            local end
            end=$(( $(date +%s) + LOOP ))
            while [ "$(date +%s)" -lt "$end" ]; do
                sample_telemetry
                sleep "$SAMPLE"
            done
        done
    fi
    run_checks
    return $?
}

main "$@"
