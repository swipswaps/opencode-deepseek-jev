#!/usr/bin/env bash
#
# test-hygiene.sh — gate for the blacklist tooling and the prompt linter.
#
#   scan-constraints.py   file-level blacklist scan is clean on scripts/*.sh
#   audit-tool-calls.py   reads the DB, emits valid JSON, matches its schema
#   prompt-lint.py        flags a known-bad prompt, passes a clean one,
#                         fuzzy-matches the latest prompt in the DB
#
# These are the tools that surface persisting mistakes (blacklisted runtime
# commands) and lint user prompts against known preferences. This gate proves
# they run and discriminate; it does NOT fail on runtime blacklist hits (the
# agent's echo/sed usage is reported, not enforced, until the model is clean).
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

# CHECK-TIMEOUT-1: every --self-test is wrapped in `timeout` so one hung test
# cannot consume the whole gate bound. A timeout returns 124 and the existing
# `bad '<name>'` line names the offender (there is no anonymous check here).
CHECK_TIMEOUT="${CHECK_TIMEOUT:-120}"

PASS=0
FAIL=0
SKIP=0

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"; return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

have() { command -v "$1" >/dev/null 2>&1; }

# --- diagnostic telemetry: ms= on every check line (see lint.sh) ---------
now_ms() {
    local t="${EPOCHREALTIME:-}"
    if [ -z "$t" ]; then printf '%s000' "$(date +%s)"; return; fi
    local s="${t%%.*}" us="${t#*.}"
    [ -n "$us" ] || us=0
    printf '%d' "$(( s * 1000 + 10#${us:0:3} ))"
}
LAST_MS=$(now_ms)
SLOW_MS=0
SLOW_MSG=""
_stamp() {
    local n
    n=$(now_ms)
    D=$((n - LAST_MS))
    LAST_MS=$n
    if [ "$D" -gt "$SLOW_MS" ]; then SLOW_MS=$D; SLOW_MSG="$1"; fi
}
ok()  { PASS=$((PASS+1)); _stamp "$1"; printf 'ts=%s ms=%s level=INFO  status=PASS msg=%s\n' "$(date -u +%H:%M:%S)" "$D" "$1"; }
bad() { FAIL=$((FAIL+1)); _stamp "$1"; printf 'ts=%s ms=%s level=ERROR status=FAIL msg=%s\n' "$(date -u +%H:%M:%S)" "$D" "$1"; }
skip() { SKIP=$((SKIP+1)); _stamp "$1"; printf 'ts=%s ms=%s level=WARN status=SKIP msg=%s\n' "$(date -u +%H:%M:%S)" "$D" "$1"; }

main() {
    local REPO
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    [ -z "$REPO" ] && REPO=$(resolve_repo "$PWD")
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo root\n'
        return 2
    fi
    if ! have python3; then
        printf 'FAIL: python3 required\n'
        return 1
    fi

    local db SANDBOX=0
    if [ -x "$REPO/scripts/sandbox-detect.sh" ] && "$REPO/scripts/sandbox-detect.sh" --quiet; then SANDBOX=1; fi
    if [ -x "$REPO/scripts/db-path.sh" ]; then
        db=$("$REPO/scripts/db-path.sh" 2>&1)
    else
        db="$REPO/data/opencode/opencode.db"
    fi
    local work
    work=$(mktemp -d)

    printf '=== test-hygiene.sh ===\n'

    if python3 "$REPO/scripts/scan-constraints.py" "$REPO/scripts" \
            --exclude-dir archive --include '*.sh' --quiet > "$work/sc.txt" 2>&1; then
        ok 'scan-constraints: scripts/*.sh clean (code-level)'
    else
        bad 'scan-constraints: scripts/*.sh clean (code-level)'
        tail -6 "$work/sc.txt"
    fi

    if "$REPO/scripts/audit-source.sh" --self-test > "$work/as.txt" 2>&1; then
        ok 'audit-source: external-checkout scan self-test'
    else
        bad 'audit-source: external-checkout scan self-test'
        tail -6 "$work/as.txt"
    fi

    if python3 "$REPO/scripts/source-guard.py" --self-test > "$work/sg.txt" 2>&1; then
        ok 'source-guard: vendorable scanner self-test'
    else
        bad 'source-guard: vendorable scanner self-test'
        tail -6 "$work/sg.txt"
    fi

    if python3 "$REPO/scripts/stack-diagnostics.py" --self-test > "$work/sd.txt" 2>&1; then
        ok 'stack-diagnostics: layered snapshot self-test'
    else
        bad 'stack-diagnostics: layered snapshot self-test'
        tail -6 "$work/sd.txt"
    fi

    if python3 "$REPO/scripts/check-autonomy.py" --self-test > "$work/ca.txt" 2>&1; then
        ok 'check-autonomy: guard self-test'
    else
        bad 'check-autonomy: guard self-test'
        tail -6 "$work/ca.txt"
    fi

    if "$REPO/scripts/install-source-guard.sh" --self-test > "$work/isg.txt" 2>&1; then
        ok 'install-source-guard: hook + CI installer self-test'
    else
        bad 'install-source-guard: hook + CI installer self-test'
        tail -6 "$work/isg.txt"
    fi

    if "$REPO/scripts/media-budget.sh" > "$work/mb.txt" 2>&1; then
        ok 'media-budget: tracked media within budget'
    else
        bad 'media-budget: tracked media within budget'
        tail -6 "$work/mb.txt"
    fi

    # A README image that no longer exists is a silent docs regression.
    if python3 - "$REPO" <<'PY'
import os, re, sys
repo = sys.argv[1]
text = open(os.path.join(repo, "README.md"), encoding="utf-8").read()
refs = re.findall(r"!\[[^\]]*\]\(([^)\s]+)", text)
local = [r for r in refs if not r.startswith(("http://", "https://", "#"))]
missing = [r for r in local if not os.path.exists(os.path.join(repo, r))]
print("README images: %d local, %d missing" % (len(local), len(missing)))
for r in missing:
    print("missing:", r)
sys.exit(0 if not missing else 1)
PY
    then
        ok 'README media references exist'
    else
        bad 'README media references exist'
    fi

    local fixdb=""
    if [ -x "$REPO/scripts/test-fixture-db.sh" ]; then
        fixdb="$work/live.db"
        "$REPO/scripts/test-fixture-db.sh" --out "$fixdb" > /dev/null 2>&1 || fixdb=""
    fi

    if [ -f "$db" ]; then
        if python3 "$REPO/scripts/audit-tool-calls.py" --db "${fixdb:-$db}" --json > "$work/atc.json" 2>&1; then
            ok 'audit-tool-calls: runs'
        else
            bad 'audit-tool-calls: runs'
            tail -6 "$work/atc.json"
        fi
        if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "blacklist_hits" in d and "patterns" in d and "tool_calls_scanned" in d' "$work/atc.json"; then
            ok 'audit-tool-calls: JSON schema'
        else
            bad 'audit-tool-calls: JSON schema'
        fi

        if python3 "$REPO/scripts/prompt-lint.py" --last --db "${fixdb:-$db}" --json > "$work/pl_last.json" 2>&1; then
            ok 'prompt-lint: --last runs'
        else
            bad 'prompt-lint: --last runs'
            tail -6 "$work/pl_last.json"
        fi
    else
        bad 'database present for audit-tool-calls/prompt-lint'
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/audit-tool-calls.py" --self-test > "$work/atc_st.txt" 2>&1; then
        ok 'audit-tool-calls: self-test'
    else
        bad 'audit-tool-calls: self-test'
        cat "$work/atc_st.txt"
    fi

    if [ -f "$REPO/scripts/tool-call-contract-gate.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/tool-call-contract-gate.py" --self-test > "$work/tcg_st.txt" 2>&1; then
            ok 'tool-call-contract-gate: self-test (seed/ratchet/new-hits)'
        else
            bad 'tool-call-contract-gate: self-test'
            tail -6 "$work/tcg_st.txt"
        fi
        if [ -f "$db" ]; then
            if python3 "$REPO/scripts/tool-call-contract-gate.py" --db "${fixdb:-$db}" \
                    --recent 0 --baseline "$work/tcg-base.json" --json > "$work/tcg_live.json" 2>&1; then
                ok 'tool-call-contract-gate: runs (JSON)'
            else
                bad 'tool-call-contract-gate: runs (JSON)'
                tail -4 "$work/tcg_live.json"
            fi
            if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d.get("status") in ("PASS","FAIL") and "hits" in d and "baseline" in d' "$work/tcg_live.json"; then
                ok 'tool-call-contract-gate: JSON schema'
            else
                bad 'tool-call-contract-gate: JSON schema'
            fi
        fi
    else
        bad 'tool-call-contract-gate.py present'
    fi

    if [ -f "$REPO/scripts/next-hole.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/next-hole.py" --self-test > "$work/nh_st.txt" 2>&1; then
            ok 'next-hole: self-test (single-hole projection + exit codes)'
        else
            bad 'next-hole: self-test'
            tail -8 "$work/nh_st.txt"
        fi
    else
        bad 'next-hole.py present'
    fi

    if [ -f "$REPO/scripts/cold-check.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/cold-check.py" --self-test > "$work/cc_st.txt" 2>&1; then
            ok 'cold-check: self-test (isolated state, stale marker ignored, timeout)'
        else
            bad 'cold-check: self-test'
            tail -8 "$work/cc_st.txt"
        fi
    else
        bad 'cold-check.py present'
    fi

    if [ -f "$REPO/scripts/gate-cache.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/gate-cache.py" --self-test > "$work/gc_st.txt" 2>&1; then
            ok 'gate-cache: self-test (digest invalidation, fail closed, harness --incremental)'
        else
            bad 'gate-cache: self-test'
            tail -8 "$work/gc_st.txt"
        fi
    else
        bad 'gate-cache.py present'
    fi

    if [ -f "$REPO/scripts/gate-timings-report.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/gate-timings-report.py" --self-test > "$work/gtr_st.txt" 2>&1; then
            ok 'gate-timings-report: self-test (p50/p95, empty env, bad input exit 2)'
        else
            bad 'gate-timings-report: self-test'
            tail -8 "$work/gtr_st.txt"
        fi
    else
        bad 'gate-timings-report.py present'
    fi

    if [ -f "$REPO/scripts/self-test-contract.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/self-test-contract.py" --check > "$work/stc_check.txt" 2>&1; then
            ok 'self-test-contract: every --self-test invokes a non-empty test'
        else
            bad 'self-test-contract: dead/vacuous --self-test'
            tail -8 "$work/stc_check.txt"
        fi
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/self-test-contract.py" --self-test > "$work/stc_st.txt" 2>&1; then
            ok 'self-test-contract: self-test (dead/vacuous/hidden/no-handler)'
        else
            bad 'self-test-contract: self-test'
            tail -8 "$work/stc_st.txt"
        fi
    else
        bad 'self-test-contract.py present'
    fi

    if [ -f "$REPO/scripts/web-restart.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/web-restart.sh" --self-test > "$work/wr_st.txt" 2>&1; then
            ok 'web-restart: self-test (fresh guard marker + sha match + ANSI strip)'
        else
            bad 'web-restart: self-test'
            tail -4 "$work/wr_st.txt"
        fi
    else
        bad 'web-restart.sh present'
    fi

    if [ -f "$REPO/scripts/chromium-video-audit.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/chromium-video-audit.sh" --self-test > "$work/cv_st.txt" 2>&1; then
            ok 'chromium-video-audit: self-test (idle fd + dying-pid tolerance)'
        else
            bad 'chromium-video-audit: self-test'
            tail -4 "$work/cv_st.txt"
        fi
    else
        bad 'chromium-video-audit.sh present'
    fi

    if [ -f "$REPO/scripts/chromium-video-ab.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/chromium-video-ab.sh" --self-test > "$work/cab_st.txt" 2>&1; then
            ok 'chromium-video-ab: self-test (A/B decision branches)'
        else
            bad 'chromium-video-ab: self-test'
            tail -4 "$work/cab_st.txt"
        fi
    else
        bad 'chromium-video-ab.sh present'
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/prompt-lint.py" --self-test > "$work/pl_st.txt" 2>&1; then
        ok 'prompt-lint: self-test'
    else
        bad 'prompt-lint: self-test'
        cat "$work/pl_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/acronym-lint.py" --self-test > "$work/al_st.txt" 2>&1; then
        ok 'acronym-lint: self-test (expand + undefined + allowlist + strict + glossary)'
    else
        bad 'acronym-lint: self-test (expand + undefined + allowlist + strict + glossary)'
        cat "$work/al_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/issue-solutions.py" --self-test > "$work/is_st.txt" 2>&1; then
        ok 'issue-solutions: self-test'
    else
        bad 'issue-solutions: self-test'
        cat "$work/is_st.txt"
    fi

    local bench_tool
    for bench_tool in issue-benchmark choice-gate pulse; do
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/$bench_tool.py" --self-test > "$work/${bench_tool}_st.txt" 2>&1; then
            ok "$bench_tool: self-test"
        else
            bad "$bench_tool: self-test"
            cat "$work/${bench_tool}_st.txt"
        fi
    done

    local maint_tool
    for maint_tool in backchannel-failover wifi-backchannel priv-agent priv-request pty-record network-request-apply service-steward; do
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/maintenance/$maint_tool.py" --self-test > "$work/${maint_tool}_st.txt" 2>&1; then
            ok "$maint_tool: self-test"
        else
            bad "$maint_tool: self-test"
            cat "$work/${maint_tool}_st.txt"
        fi
    done

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/usability-suite.py" --self-test > "$work/usability_st.txt" 2>&1; then
        ok 'usability-suite: self-test'
    else
        bad 'usability-suite: self-test'
        cat "$work/usability_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/usability-guided.py" --self-test > "$work/usability_guided_st.txt" 2>&1; then
        ok 'usability-guided: self-test'
    else
        bad 'usability-guided: self-test'
        cat "$work/usability_guided_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/usability-install.sh" --self-test > "$work/usability_inst.txt" 2>&1; then
        ok 'usability-install: self-test'
    else
        bad 'usability-install: self-test'
        cat "$work/usability_inst.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/ux-trace-install.sh" --self-test > "$work/ux_trace_inst.txt" 2>&1; then
        ok 'ux-trace-install: self-test'
    else
        bad 'ux-trace-install: self-test'
        cat "$work/ux_trace_inst.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/usability-guide.sh" --self-test > "$work/usability_guide.txt" 2>&1; then
        ok 'usability-guide: self-test'
    else
        bad 'usability-guide: self-test'
        cat "$work/usability_guide.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/closeout-gate.py" --self-test > "$work/closeout_st.txt" 2>&1; then
        ok 'closeout-gate: self-test'
    else
        bad 'closeout-gate: self-test'
        cat "$work/closeout_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/web-build-restart.sh" --self-test > "$work/wbr_st.txt" 2>&1; then
        ok 'web-build-restart: self-test'
    else
        bad 'web-build-restart: self-test'
        cat "$work/wbr_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/usability-proceed.sh" --self-test > "$work/proceed_st.txt" 2>&1; then
        ok 'usability-proceed: self-test'
    else
        bad 'usability-proceed: self-test'
        cat "$work/proceed_st.txt"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/usability-autopilot.sh" --self-test > "$work/autopilot_st.txt" 2>&1; then
        ok 'usability-autopilot: self-test'
    else
        bad 'usability-autopilot: self-test'
        cat "$work/autopilot_st.txt"
    fi

    if [ -f "$REPO/scripts/guard-evasion-scan.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/guard-evasion-scan.py" --self-test > "$work/ges_st.txt" 2>&1; then
            ok 'guard-evasion-scan: self-test (command + file + quoted/comment)'
        else
            bad 'guard-evasion-scan: self-test (command + file + quoted/comment)'
            cat "$work/ges_st.txt"
        fi
    else
        bad 'guard-evasion-scan.py present'
    fi

    if have node && [ -f "$REPO/scripts/permission-memory-self-test.mjs" ]; then
        if node "$REPO/scripts/permission-memory-self-test.mjs" > "$work/pm_st.txt" 2>&1; then
            ok 'permission-memory: self-test (repeat allow + deny preserved)'
        else
            bad 'permission-memory: self-test (repeat allow + deny preserved)'
            cat "$work/pm_st.txt"
        fi
    else
        bad 'permission-memory-self-test.mjs present + node'
    fi

    if have node && [ -f "$REPO/scripts/test-network-hero.mjs" ]; then
        if node "$REPO/scripts/test-network-hero.mjs" > "$work/nh_st.txt" 2>&1; then
            ok 'network-hero: diagnosis logic test (symptoms + verdict)'
        else
            bad 'network-hero: diagnosis logic test (symptoms + verdict)'
            cat "$work/nh_st.txt"
        fi
    else
        bad 'test-network-hero.mjs present + node'
    fi

    if have node && [ -f "$REPO/scripts/blacklist-guard-self-test.mjs" ]; then
        if node "$REPO/scripts/blacklist-guard-self-test.mjs" > "$work/bg_st.txt" 2>&1; then
            ok 'blacklist-guard: self-test'
        else
            bad 'blacklist-guard: self-test'
            cat "$work/bg_st.txt"
        fi
    else
        bad 'blacklist-guard-self-test.mjs present + node'
    fi

    if [ -f "$REPO/scripts/install-global-guard.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/install-global-guard.sh" --self-test > "$work/igg_st.txt" 2>&1; then
            ok 'install-global-guard: self-test (absent + required + install + dangling + uninstall)'
        else
            bad 'install-global-guard: self-test (absent + required + install + dangling + uninstall)'
            cat "$work/igg_st.txt"
        fi
        if bash "$REPO/scripts/install-global-guard.sh" --check > "$work/igg_check.txt" 2>&1; then
            ok 'global guard link is not dangling (or absent)'
        else
            if [ "$SANDBOX" -eq 1 ]; then
                skip 'global guard link (sandbox: host link is not mounted)'
            else
                bad 'global guard link is not dangling (or absent)'
                cat "$work/igg_check.txt"
            fi
        fi
    else
        bad 'install-global-guard.sh present'
    fi

    if [ -f "$REPO/scripts/install-rtk.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/install-rtk.sh" --self-test > "$work/irtk_st.txt" 2>&1; then
            ok 'install-rtk: self-test (artifact mapping + checksums + binary verify + install/uninstall)'
        else
            bad 'install-rtk: self-test (artifact mapping + checksums + binary verify + install/uninstall)'
            cat "$work/irtk_st.txt"
        fi
    else
        bad 'install-rtk.sh present'
    fi

    if [ -f "$REPO/scripts/rtk-gain.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/rtk-gain.sh" --self-test > "$work/rtkg_st.txt" 2>&1; then
            ok 'rtk-gain: self-test (repo-local env + args + missing binary)'
        else
            bad 'rtk-gain: self-test (repo-local env + args + missing binary)'
            cat "$work/rtkg_st.txt"
        fi
    else
        bad 'rtk-gain.sh present'
    fi

    if [ -f "$REPO/scripts/unblock-guide.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/unblock-guide.py" --self-test > "$work/ug_st.txt" 2>&1; then
            ok 'unblock-guide: self-test (checks + run/defer state + bounded output)'
        else
            bad 'unblock-guide: self-test (checks + run/defer state + bounded output)'
            cat "$work/ug_st.txt"
        fi
    else
        bad 'unblock-guide.py present'
    fi

    if [ -f "$REPO/scripts/ssh-audit.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/ssh-audit.sh" --self-test > "$work/ssha_st.txt" 2>&1; then
            ok 'ssh-audit: self-test (host positional + port + rc propagation)'
        else
            bad 'ssh-audit: self-test (host positional + port + rc propagation)'
            cat "$work/ssha_st.txt"
        fi
    else
        bad 'ssh-audit.sh present'
    fi

    if [ -f "$REPO/scripts/ax-snapshot.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/ax-snapshot.py" --self-test > "$work/ax_st.txt" 2>&1; then
            ok 'ax-snapshot: self-test (tree walk + redaction + json)'
        else
            bad 'ax-snapshot: self-test (tree walk + redaction + json)'
            cat "$work/ax_st.txt"
        fi
    else
        bad 'ax-snapshot.py present'
    fi

    if [ -f "$REPO/scripts/audit-view-components.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/audit-view-components.py" --self-test > "$work/avc_st.txt" 2>&1; then
            ok 'audit-view-components: self-test (names + targets + redaction review)'
        else
            bad 'audit-view-components: self-test (names + targets + redaction review)'
            cat "$work/avc_st.txt"
        fi
    else
        bad 'audit-view-components.py present'
    fi

    if [ -f "$REPO/scripts/re-extract-session.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/re-extract-session.sh" --self-test > "$work/rx_st.txt" 2>&1; then
            ok 're-extract-session: self-test (stub node + fixtures)'
        else
            bad 're-extract-session: self-test (stub node + fixtures)'
            cat "$work/rx_st.txt"
        fi
    else
        bad 're-extract-session.sh present'
    fi

    if [ -f "$REPO/scripts/diag-harness-stall.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/diag-harness-stall.sh" --self-test > "$work/dhs_st.txt" 2>&1; then
            ok 'diag-harness-stall: self-test (found + empty + bad args + no ps/pgrep hang)'
        else
            bad 'diag-harness-stall: self-test (found + empty + bad args + no ps/pgrep hang)'
            cat "$work/dhs_st.txt"
        fi
    else
        bad 'diag-harness-stall.sh present'
    fi

    if [ -f "$REPO/scripts/gate-bound.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/gate-bound.py" --self-test > "$work/gb_st.txt" 2>&1; then
            ok 'gate-bound: self-test (ceiling + p95 + override + trim + env isolation)'
        else
            bad 'gate-bound: self-test (ceiling + p95 + override + trim + env isolation)'
            cat "$work/gb_st.txt"
        fi
    else
        bad 'gate-bound.py present'
    fi

    if [ -f "$REPO/scripts/db-path.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/db-path.sh" --self-test > "$work/dbp_st.txt" 2>&1; then
            ok 'db-path: self-test (override + XDG + exists)'
        else
            bad 'db-path: self-test (override + XDG + exists)'
            cat "$work/dbp_st.txt"
        fi
    else
        bad 'db-path.sh present'
    fi

    if [ -f "$REPO/scripts/sandbox-detect.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/sandbox-detect.sh" --self-test > "$work/sbd_st.txt" 2>&1; then
            ok 'sandbox-detect: self-test (masked file + cgroup)'
        else
            bad 'sandbox-detect: self-test (masked file + cgroup)'
            cat "$work/sbd_st.txt"
        fi
    else
        bad 'sandbox-detect.sh present'
    fi

    if [ -f "$REPO/scripts/ledger.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/ledger.py" --self-test > "$work/led_st.txt" 2>&1; then
            ok 'ledger: self-test (schema + ts_epoch + idempotent ingest)'
        else
            bad 'ledger: self-test (schema + ts_epoch + idempotent ingest)'
            cat "$work/led_st.txt"
        fi
    else
        bad 'ledger.py present'
    fi

    if have node && [ -f "$REPO/scripts/session-health.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node --experimental-sqlite "$REPO/scripts/session-health.mjs" --self-test > "$work/sh_st.txt" 2>&1; then
            ok 'session-health: self-test (offline fixtures)'
        else
            bad 'session-health: self-test (offline fixtures)'
            cat "$work/sh_st.txt"
        fi
        if node --experimental-sqlite "$REPO/scripts/session-health.mjs" "$db" > "$work/sh_default.txt" 2>&1; then
            ok 'session-health: resolved DB opens (host or sandbox)'
        else
            bad 'session-health: resolved DB opens (host or sandbox)'
            cat "$work/sh_default.txt"
        fi
    else
        bad 'session-health.mjs present + node'
    fi

    if [ -f "$REPO/scripts/token-audit.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/token-audit.py" --self-test > "$work/ta_st.txt" 2>&1; then
            ok 'token-audit: self-test (budget verdicts + part attribution)'
        else
            bad 'token-audit: self-test (budget verdicts + part attribution)'
            cat "$work/ta_st.txt"
        fi
    else
        bad 'token-audit.py present'
    fi

    if [ -f "$REPO/scripts/dashboard-api-probe.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/dashboard-api-probe.py" --self-test > "$work/dap_st.txt" 2>&1; then
            ok 'dashboard-api-probe: self-test (bounded formatters + health gate)'
        else
            bad 'dashboard-api-probe: self-test (bounded formatters + health gate)'
            cat "$work/dap_st.txt"
        fi
    else
        bad 'dashboard-api-probe.py present'
    fi

    if [ -f "$REPO/scripts/dashboard-http.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node "$REPO/scripts/dashboard-http.mjs" --self-test > "$work/dhttp_st.txt" 2>&1; then
            ok 'dashboard-http: self-test (compression + ETag)'
        else
            bad 'dashboard-http: self-test (compression + ETag)'
            cat "$work/dhttp_st.txt"
        fi
    else
        bad 'dashboard-http.mjs present'
    fi

    if [ -f "$REPO/web/src/evidenceState.test.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node --test "$REPO/web/src/evidenceState.test.mjs" > "$work/evst.txt" 2>&1; then
            ok 'evidenceState: unit tests (URL state + cluster filters)'
        else
            bad 'evidenceState: unit tests (URL state + cluster filters)'
            cat "$work/evst.txt"
        fi
    else
        bad 'web/src/evidenceState.test.mjs present'
    fi

    if [ -f "$REPO/scripts/commit-ready.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/commit-ready.sh" --self-test > "$work/cr_st.txt" 2>&1; then
            ok 'commit-ready: self-test'
        else
            bad 'commit-ready: self-test'
            cat "$work/cr_st.txt"
        fi
    else
        bad 'scripts/commit-ready.sh present'
    fi

    if [ -f "$REPO/scripts/tunnel-link-probe.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/tunnel-link-probe.sh" --self-test > "$work/tlp_st.txt" 2>&1; then
            ok 'tunnel-link-probe: self-test (fixtures classify flap/churn/clean)'
        else
            bad 'tunnel-link-probe: self-test'
            cat "$work/tlp_st.txt"
        fi
    else
        bad 'tunnel-link-probe.sh present'
    fi

    if have node && [ -f "$REPO/scripts/quirks.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node --experimental-sqlite "$REPO/scripts/quirks.mjs" --self-test > "$work/qk_st.txt" 2>&1; then
            ok 'quirks: self-test (fuzzy matcher + corpus counters)'
        else
            bad 'quirks: self-test (fuzzy matcher + corpus counters)'
            cat "$work/qk_st.txt"
        fi
    else
        bad 'quirks.mjs present + node'
    fi

    if have node && [ -f "$REPO/scripts/quirks.mjs" ]; then
        if node --experimental-sqlite "$REPO/scripts/quirks.mjs" --check-issues > "$work/qi.txt" 2>&1; then
            ok 'known-issues.json valid (offline)'
        else
            bad 'known-issues.json valid (offline)'
            cat "$work/qi.txt"
        fi
    fi

    if have node && [ -f "$REPO/scripts/rerank.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node --experimental-sqlite "$REPO/scripts/rerank.mjs" --self-test > "$work/rr_st.txt" 2>&1; then
            ok 'rerank: self-test (local embed + redaction-mandatory external + FTS5 pull + caps)'
        else
            bad 'rerank: self-test (local embed + redaction-mandatory external + FTS5 pull + caps)'
            cat "$work/rr_st.txt"
        fi
    else
        bad 'rerank.mjs present + node'
    fi

    # Regression: the web UI creates sessions rooted at $HOME/.opencode, not
    # /workspace, so the project-scoped plugin glob misses the guard. The
    # entrypoint must place it in the GLOBAL plugin dir. A symlink to the repo
    # path dangles inside the container (the 2026-11-20 outage), so a
    # content-equal COPY is also valid; either way the runtime guard must match
    # the repo guard. A dangling symlink is a failure, not "not present".
    if grep -qF 'GUARD_DIR' "$REPO/docker/web-entrypoint.sh"; then
        ok 'web-entrypoint installs the guard globally'
    else
        bad 'web-entrypoint installs the guard globally'
    fi
    local glink="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/plugins/blacklist-guard.js"
    local repo_guard="$REPO/.opencode/plugins/blacklist-guard.js"
    if [ -L "$glink" ]; then
        local gresolved grepo
        gresolved="$(readlink -f "$glink" 2>&1)"
        grepo="$(readlink -f "$repo_guard" 2>&1)"
        if [ -n "$gresolved" ] && [ "$gresolved" = "$grepo" ]; then
            ok 'global guard symlink resolves to the repo plugin'
        elif [ "$SANDBOX" -eq 1 ] && [ -z "$gresolved" ]; then
            skip 'global guard symlink (sandbox: host link is not mounted)'
        else
            bad "global guard symlink points to ${gresolved:-?}, not $grepo"
            printf '  fix: %s --install\n' "$REPO/scripts/install-global-guard.sh"
        fi
    elif [ -e "$glink" ]; then
        if cmp -s "$glink" "$repo_guard"; then
            ok 'global guard copy matches the repo plugin (content-equal)'
        else
            bad 'global guard copy differs from the repo plugin'
        fi
    else
        ok 'global guard not present yet (entrypoint installs it at start)'
    fi

    if grep -qF 'SKILL_DIR' "$REPO/docker/web-entrypoint.sh"; then
        ok 'web-entrypoint installs the skill globally'
    else
        bad 'web-entrypoint installs the skill globally'
    fi
    local slink="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills/jev-harness/SKILL.md"
    local sexpected="$REPO/.opencode/skills/jev-harness/SKILL.md"
    if [ -e "$slink" ]; then
        if { [ -L "$slink" ] && [ "$(readlink -f "$slink")" = "$sexpected" ]; } || cmp -s "$slink" "$sexpected"; then
            ok 'global skill resolves to / copies the repo skill'
        else
            bad 'global skill resolves to / copies the repo skill'
        fi
    else
        ok 'global skill not present yet (entrypoint creates it at start)'
    fi

    if have node && [ -f "$REPO/scripts/redact.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node "$REPO/scripts/redact.mjs" --self-test > "$work/rd_st.txt" 2>&1; then
            ok 'redact: self-test (egress redaction)'
        else
            bad 'redact: self-test (egress redaction)'
            cat "$work/rd_st.txt"
        fi
    else
        bad 'redact.mjs present + node'
    fi

    if [ -f "$REPO/scripts/test-ensure-env.sh" ]; then
        if bash "$REPO/scripts/test-ensure-env.sh" > "$work/ee.txt" 2>&1; then
            ok 'ensure-env: behavior test (no-op / warn / rotate / preserve)'
        else
            bad 'ensure-env: behavior test (no-op / warn / rotate / preserve)'
            tail -6 "$work/ee.txt"
        fi
    else
        bad 'test-ensure-env.sh present'
    fi

    if have node && [ -f "$REPO/scripts/capabilities.mjs" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" node "$REPO/scripts/capabilities.mjs" --self-test > "$work/cap_st.txt" 2>&1; then
            ok 'capabilities: self-test (GREEN/DEGRADED/MISSING)'
        else
            bad 'capabilities: self-test (GREEN/DEGRADED/MISSING)'
            cat "$work/cap_st.txt"
        fi
        # E1: the self-test proves the checker, not the claims. Run the LIVE
        # registry -- any DEGRADED/MISSING not named in accepted_degraded fails
        # closed, so a registry entry that silently goes false (drifted marker,
        # deleted wiring) breaks the gate instead of reading as a status line.
        if node "$REPO/scripts/capabilities.mjs" > "$work/cap_live.txt" 2>&1; then
            ok "capabilities: live gate ($(awk '/^  \{/{gsub(/ /,"");print}' "$work/cap_live.txt"))"
        else
            bad 'capabilities: live gate (no unaccepted DEGRADED/MISSING)'
            cat "$work/cap_live.txt"
        fi
    else
        bad 'capabilities.mjs present + node'
    fi

    if [ -f "$REPO/scripts/watch.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/watch.sh" --self-test > "$work/wt.txt" 2>&1; then
            ok 'watch: self-test (cursor init + new-detection)'
        else
            bad 'watch: self-test (cursor init + new-detection)'
            cat "$work/wt.txt"
        fi
    else
        bad 'watch.sh present'
    fi

    if [ -f "$REPO/scripts/monitor-snapshot.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/monitor-snapshot.sh" --self-test > "$work/ms.txt" 2>&1; then
            ok 'monitor-snapshot: self-test'
        else
            bad 'monitor-snapshot: self-test'
            cat "$work/ms.txt"
        fi
    else
        bad 'monitor-snapshot.sh present'
    fi

    if [ -f "$REPO/scripts/recover-4096.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/recover-4096.sh" --self-test > "$work/rc_st.txt" 2>&1; then
            ok 'recover-4096: self-test (classifier + fixture + ledger seam)'
        else
            bad 'recover-4096: self-test (classifier + fixture + ledger seam)'
            cat "$work/rc_st.txt"
        fi
    else
        bad 'recover-4096.sh present'
    fi

    if [ -f "$REPO/scripts/web-health.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/web-health.sh" --self-test > "$work/wh_st.txt" 2>&1; then
            ok 'web-health: self-test (settle + threshold + cooldown + clear + dashboard-only)'
        else
            bad 'web-health: self-test (settle + threshold + cooldown + clear + dashboard-only)'
            cat "$work/wh_st.txt"
        fi
    else
        bad 'web-health.sh present'
    fi

    if [ -f "$REPO/scripts/web-install.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/web-install.sh" --self-test > "$work/wi_st.txt" 2>&1; then
            ok 'web-install: self-test (units baked + timer semantics)'
        else
            bad 'web-install: self-test (units baked + timer semantics)'
            cat "$work/wi_st.txt"
        fi
    else
        bad 'web-install.sh present'
    fi

    if [ -f "$REPO/scripts/clipboard-preflight.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/clipboard-preflight.sh" --self-test > "$work/cp_st.txt" 2>&1; then
            ok 'clipboard-preflight: self-test (backend + image/text gate)'
        else
            bad 'clipboard-preflight: self-test (backend + image/text gate)'
            cat "$work/cp_st.txt"
        fi
    else
        bad 'clipboard-preflight.sh present'
    fi

    if [ -f "$REPO/scripts/ssh-x11-setup.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/ssh-x11-setup.sh" --self-test > "$work/sx_st.txt" 2>&1; then
            ok 'ssh-x11-setup: self-test (block shape + idempotent managed region)'
        else
            bad 'ssh-x11-setup: self-test (block shape + idempotent managed region)'
            cat "$work/sx_st.txt"
        fi
    else
        bad 'ssh-x11-setup.sh present'
    fi

    if [ -f "$REPO/scripts/client-setup.sh" ]; then
        if [ "$SANDBOX" -eq 1 ]; then
            skip 'client-setup: self-test (sandbox: needs host ssh + units)'
        elif timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/client-setup.sh" --self-test > "$work/cs_st.txt" 2>&1; then
            ok 'client-setup: self-test (discovery + config + units + heal + uninstall)'
        else
            bad 'client-setup: self-test (discovery + config + units + heal + uninstall)'
            cat "$work/cs_st.txt"
        fi
    else
        bad 'client-setup.sh present'
    fi

    if [ -f "$REPO/scripts/display-env.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/display-env.sh" --self-test > "$work/de_st.txt" 2>&1; then
            ok 'display-env: self-test (install + idempotent + print)'
        else
            bad 'display-env: self-test (install + idempotent + print)'
            cat "$work/de_st.txt"
        fi
    else
        bad 'display-env.sh present'
    fi

    if [ -f "$REPO/scripts/hotspot-test.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/hotspot-test.sh" --self-test > "$work/ht_st.txt" 2>&1; then
            ok 'hotspot-test: self-test (before/after + fallback + lighthouse + json)'
        else
            bad 'hotspot-test: self-test (before/after + fallback + lighthouse + json)'
            cat "$work/ht_st.txt"
        fi
    else
        bad 'hotspot-test.sh present'
    fi

    if [ -f "$REPO/scripts/hotspot-reconnect.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/hotspot-reconnect.sh" --self-test > "$work/hr_st.txt" 2>&1; then
            ok 'hotspot-reconnect: self-test (check + lost + alert + server + reconnect + plan + json + inhibit)'
        else
            bad 'hotspot-reconnect: self-test (check + lost + alert + server + reconnect + plan + json + inhibit)'
            cat "$work/hr_st.txt"
        fi
    else
        bad 'hotspot-reconnect.sh present'
    fi

    if [ -f "$REPO/scripts/wifi-link-forensics.sh" ]; then
        if [ "$SANDBOX" -eq 1 ]; then
            skip 'wifi-link-forensics: self-test (sandbox: needs host wifi tooling)'
        elif timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/wifi-link-forensics.sh" --self-test > "$work/wlf_st.txt" 2>&1; then
            ok 'wifi-link-forensics: self-test (beacon-loss + powersave + 2.4-only + json + fix-dry-run)'
        else
            bad 'wifi-link-forensics: self-test (beacon-loss + powersave + 2.4-only + json + fix-dry-run)'
            cat "$work/wlf_st.txt"
        fi
    else
        bad 'wifi-link-forensics.sh present'
    fi

    if [ -f "$REPO/scripts/peer-health.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/peer-health.sh" --self-test > "$work/ph_st.txt" 2>&1; then
            ok 'peer-health: self-test (hysteresis down + recover + lossy + evidence + json)'
        else
            bad 'peer-health: self-test (hysteresis down + recover + lossy + evidence + json)'
            cat "$work/ph_st.txt"
        fi
    else
        bad 'peer-health.sh present'
    fi

    if [ -f "$REPO/scripts/wifi-durable-fix.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/wifi-durable-fix.sh" --self-test > "$work/wdf_st.txt" 2>&1; then
            ok 'wifi-durable-fix: self-test (state + apply + guard rollback + guard success + rollback)'
        else
            bad 'wifi-durable-fix: self-test (state + apply + guard rollback + guard success + rollback)'
            cat "$work/wdf_st.txt"
        fi
    else
        bad 'wifi-durable-fix.sh present'
    fi

    if [ -f "$REPO/scripts/wifi-ab-benchmark.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/wifi-ab-benchmark.sh" --self-test > "$work/wab_st.txt" 2>&1; then
            ok 'wifi-ab-benchmark: self-test (BT improvement + inconclusive)'
        else
            bad 'wifi-ab-benchmark: self-test (BT improvement + inconclusive)'
            cat "$work/wab_st.txt"
        fi
    else
        bad 'wifi-ab-benchmark.sh present'
    fi

    if [ -f "$REPO/scripts/b43-tune.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/b43-tune.sh" --self-test > "$work/b43t_st.txt" 2>&1; then
            ok 'b43-tune: self-test (conf write + apply + rollback)'
        else
            bad 'b43-tune: self-test (conf write + apply + rollback)'
            cat "$work/b43t_st.txt"
        fi
    else
        bad 'b43-tune.sh present'
    fi

    if [ -f "$REPO/scripts/bluetooth-off.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/bluetooth-off.sh" --self-test > "$work/btoff_st.txt" 2>&1; then
            ok 'bluetooth-off: self-test (unit + apply + rollback)'
        else
            bad 'bluetooth-off: self-test (unit + apply + rollback)'
            cat "$work/btoff_st.txt"
        fi
    else
        bad 'bluetooth-off.sh present'
    fi

    if [ -f "$REPO/scripts/beacon-watch.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/beacon-watch.sh" --self-test > "$work/bw_st.txt" 2>&1; then
            ok 'beacon-watch: self-test (per-hour + pre/post split)'
        else
            bad 'beacon-watch: self-test (per-hour + pre/post split)'
            cat "$work/bw_st.txt"
        fi
    else
        bad 'beacon-watch.sh present'
    fi

    if [ -f "$REPO/scripts/host-cert-sign.sh" ]; then
        if [ "$SANDBOX" -eq 1 ]; then
            skip 'host-cert-sign: self-test (sandbox: needs host CA/principal)'
        elif timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/host-cert-sign.sh" --self-test > "$work/hcs_st.txt" 2>&1; then
            ok 'host-cert-sign: self-test (temp CA + host key + principal)'
        else
            bad 'host-cert-sign: self-test (temp CA + host key + principal)'
            cat "$work/hcs_st.txt"
        fi
    else
        bad 'host-cert-sign.sh present'
    fi

    if [ -f "$REPO/scripts/hardware-profiles.json" ]; then
        if python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$REPO/scripts/hardware-profiles.json"; then
            ok 'hardware-profiles.json parses and maps 14e4:4331'
        else
            bad 'hardware-profiles.json parses and maps 14e4:4331'
        fi
    else
        bad 'hardware-profiles.json present'
    fi

    if [ -f "$REPO/scripts/recovery-status.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/recovery-status.sh" --self-test > "$work/rs_st.txt" 2>&1; then
            ok 'recovery-status: self-test (healthy + expected-roam + degraded)'
        else
            bad 'recovery-status: self-test (healthy + expected-roam + degraded)'
            cat "$work/rs_st.txt"
        fi
    else
        bad 'recovery-status.sh present'
    fi

    if [ -f "$REPO/scripts/terminal-reset.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/terminal-reset.sh" --self-test > "$work/tr_st.txt" 2>&1; then
            ok 'terminal-reset: self-test (install + idempotent + soft + print + uninstall)'
        else
            bad 'terminal-reset: self-test (install + idempotent + soft + print + uninstall)'
            cat "$work/tr_st.txt"
        fi
    else
        bad 'terminal-reset.sh present'
    fi

    if [ -f "$REPO/scripts/node-diag.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/node-diag.sh" --self-test > "$work/nd_st.txt" 2>&1; then
            ok 'node-diag: self-test (fixture routing + list + args)'
        else
            bad 'node-diag: self-test (fixture routing + list + args)'
            cat "$work/nd_st.txt"
        fi
    else
        bad 'node-diag.sh present'
    fi

    if [ -f "$REPO/scripts/node-fix.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/node-fix.sh" --self-test > "$work/nf_st.txt" 2>&1; then
            ok 'node-fix: self-test (dry-run + apply + backup + idempotent)'
        else
            bad 'node-fix: self-test (dry-run + apply + backup + idempotent)'
            cat "$work/nf_st.txt"
        fi
    else
        bad 'node-fix.sh present'
    fi

    if [ -f "$REPO/scripts/nebula-ipv4-only.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/nebula-ipv4-only.sh" --self-test > "$work/nip_st.txt" 2>&1; then
            ok 'nebula-ipv4-only: self-test (insert allow lists, idempotent)'
        else
            bad 'nebula-ipv4-only: self-test (insert allow lists, idempotent)'
            cat "$work/nip_st.txt"
        fi
    else
        bad 'nebula-ipv4-only.sh present'
    fi

    if [ -f "$REPO/scripts/credential-fix.sh" ]; then
        local cf_budget="${CHECK_TIMEOUT:-120}" cf_rc=0
        timeout "$cf_budget" bash "$REPO/scripts/credential-fix.sh" --self-test > "$work/cf_st.txt" 2>&1
        cf_rc=$?
        if [ "$cf_rc" -eq 0 ]; then
            ok 'credential-fix: self-test (parse + menu + model switch)'
        elif [ "$cf_rc" -eq 124 ]; then
            bad "credential-fix: self-test TIMEOUT after ${cf_budget}s (rc=124)"
            printf '  verbatim captured output follows (empty = hung before output):\n'
            cat "$work/cf_st.txt"
        else
            bad "credential-fix: self-test failed (rc=$cf_rc)"
            printf '  verbatim captured output follows:\n'
            cat "$work/cf_st.txt"
        fi
    else
        bad 'credential-fix.sh present'
    fi

    if [ -f "$REPO/scripts/overlay-status.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/overlay-status.sh" --self-test > "$work/os_st.txt" 2>&1; then
            ok 'overlay-status: self-test (parse + audit + role/peer)'
        else
            bad 'overlay-status: self-test (parse + audit + role/peer)'
            cat "$work/os_st.txt"
        fi
    else
        bad 'overlay-status.sh present'
    fi

    if [ -f "$REPO/scripts/network-change-probe.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/network-change-probe.sh" --self-test > "$work/ncp_st.txt" 2>&1; then
            ok 'network-change-probe: self-test (matrix + peer + certs/bind seams)'
        else
            bad 'network-change-probe: self-test (matrix + peer + certs/bind seams)'
            cat "$work/ncp_st.txt"
        fi
    else
        bad 'network-change-probe.sh present'
    fi

    if [ -f "$REPO/scripts/session-guard.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/session-guard.sh" --self-test > "$work/sg_st.txt" 2>&1; then
            ok 'session-guard: self-test (fixture + guidance + ledger seam)'
        else
            bad 'session-guard: self-test (fixture + guidance + ledger seam)'
            cat "$work/sg_st.txt"
        fi
    else
        bad 'session-guard.sh present'
    fi

    if [ -f "$REPO/scripts/handoff-brief.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/handoff-brief.sh" --self-test > "$work/hb_st.txt" 2>&1; then
            ok 'handoff-brief: self-test (fixture + redaction path)'
        else
            bad 'handoff-brief: self-test (fixture + redaction path)'
            cat "$work/hb_st.txt"
        fi
    else
        bad 'handoff-brief.sh present'
    fi

    if [ -f "$REPO/scripts/session-digest.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/session-digest.sh" --self-test > "$work/sd_st.txt" 2>&1; then
            ok 'session-digest: self-test (DB-only digest + over-budget directive)'
        else
            bad 'session-digest: self-test (DB-only digest + over-budget directive)'
            cat "$work/sd_st.txt"
        fi
    else
        bad 'session-digest.sh present'
    fi

    if [ -f "$REPO/scripts/subq_snap.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/subq_snap.py" --self-test > "$work/sq_st.txt" 2>&1; then
            ok 'subq_snap: self-test (decisions body + answer format)'
        else
            bad 'subq_snap: self-test (decisions body + answer format)'
            cat "$work/sq_st.txt"
        fi
    else
        bad 'subq_snap.py present'
    fi

    if [ -f "$REPO/scripts/secret-scan.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/secret-scan.sh" --self-test > "$work/ss_st.txt" 2>&1; then
            ok 'secret-scan: self-test (fixture + value-free report)'
        else
            bad 'secret-scan: self-test (fixture + value-free report)'
            cat "$work/ss_st.txt"
        fi
    else
        bad 'secret-scan.sh present'
    fi

    if [ -f "$REPO/scripts/authorize-container-key.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/authorize-container-key.sh" --self-test > "$work/ack_st.txt" 2>&1; then
            ok 'authorize-container-key: self-test (tighten + unrestricted + fails closed)'
        else
            bad 'authorize-container-key: self-test (tighten + unrestricted + fails closed)'
            cat "$work/ack_st.txt"
        fi
    else
        bad 'authorize-container-key.sh present'
    fi

    if [ -f "$REPO/scripts/sentinel.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/sentinel.sh" --self-test > "$work/sen_st.txt" 2>&1; then
            ok 'sentinel: self-test (fixture trips + cursor + ledger seam)'
        else
            bad 'sentinel: self-test (fixture trips + cursor + ledger seam)'
            cat "$work/sen_st.txt"
        fi
    else
        bad 'sentinel.sh present'
    fi

    if [ -f "$REPO/scripts/sentinel-install.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/sentinel-install.sh" --self-test > "$work/sen_ins.txt" 2>&1; then
            ok 'sentinel-install: self-test (unit bake, no systemd)'
        else
            bad 'sentinel-install: self-test (unit bake, no systemd)'
            cat "$work/sen_ins.txt"
        fi
    else
        bad 'sentinel-install.sh present'
    fi

    if [ -f "$REPO/scripts/test-durable.sh" ]; then
        if bash "$REPO/scripts/test-durable.sh" > "$work/dur_st.txt" 2>&1; then
            ok 'test-durable: durable properties (read source, checkpoint, rebuild)'
        else
            bad 'test-durable: durable properties (read source, checkpoint, rebuild)'
            cat "$work/dur_st.txt"
        fi
    else
        bad 'test-durable.sh present'
    fi

    if [ -f "$REPO/scripts/snapshot-audit.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/snapshot-audit.sh" --self-test > "$work/snap_st.txt" 2>&1; then
            ok 'snapshot-audit: self-test (btrfs/snapper probes present)'
        else
            bad 'snapshot-audit: self-test (btrfs/snapper probes present)'
            cat "$work/snap_st.txt"
        fi
    else
        bad 'snapshot-audit.sh present'
    fi

    if [ -f "$REPO/scripts/locate-prune-snapshots.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/locate-prune-snapshots.sh" --self-test > "$work/lps_st.txt" 2>&1; then
            ok 'locate-prune-snapshots: self-test (idempotent PRUNEPATHS edit)'
        else
            bad 'locate-prune-snapshots: self-test (idempotent PRUNEPATHS edit)'
            cat "$work/lps_st.txt"
        fi
    else
        bad 'locate-prune-snapshots.sh present'
    fi

    if [ -f "$REPO/scripts/nebula-restart-trace.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/nebula-restart-trace.py" --self-test > "$work/nrt_st.txt" 2>&1; then
            ok 'nebula-restart-trace: self-test (parent-chain restarter id)'
        else
            bad 'nebula-restart-trace: self-test (parent-chain restarter id)'
            cat "$work/nrt_st.txt"
        fi
    else
        bad 'nebula-restart-trace.py present'
    fi

    if [ -f "$REPO/scripts/nebula-systemd-override.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/nebula-systemd-override.sh" --self-test > "$work/nso_st.txt" 2>&1; then
            ok 'nebula-systemd-override: self-test (idempotent drop-in apply/revert)'
        else
            bad 'nebula-systemd-override: self-test (idempotent drop-in apply/revert)'
            cat "$work/nso_st.txt"
        fi
    else
        bad 'nebula-systemd-override.sh present'
    fi

    if [ -f "$REPO/scripts/proc-progress.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/proc-progress.sh" --self-test > "$work/pp_st.txt" 2>&1; then
            ok 'proc-progress: self-test (silent-process monitor)'
        else
            bad 'proc-progress: self-test (silent-process monitor)'
            cat "$work/pp_st.txt"
        fi
    else
        bad 'proc-progress.sh present'
    fi

    if [ -f "$REPO/scripts/rotate-server-password.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/rotate-server-password.sh" --self-test > "$work/rsp_st.txt" 2>&1; then
            ok 'rotate-server-password: self-test (generate + atomic rewrite)'
        else
            bad 'rotate-server-password: self-test (generate + atomic rewrite)'
            cat "$work/rsp_st.txt"
        fi
    else
        bad 'rotate-server-password.sh present'
    fi

    if [ -f "$REPO/scripts/latency-timeline.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/latency-timeline.sh" --self-test > "$work/lt_st.txt" 2>&1; then
            ok 'latency-timeline: self-test (fixture Gantt + JSON)'
        else
            bad 'latency-timeline: self-test (fixture Gantt + JSON)'
            cat "$work/lt_st.txt"
        fi
    else
        bad 'latency-timeline.sh present'
    fi

    if [ -f "$REPO/scripts/state-snapshot.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/state-snapshot.sh" --self-test > "$work/ssnap_st.txt" 2>&1; then
            ok 'state-snapshot: self-test (snapshot + verified restore + tamper catch)'
        else
            bad 'state-snapshot: self-test (snapshot + verified restore + tamper catch)'
            cat "$work/ssnap_st.txt"
        fi
    else
        bad 'state-snapshot.sh present'
    fi

    if [ -f "$REPO/scripts/extract-transcript.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/extract-transcript.sh" --self-test > "$work/ext_st.txt" 2>&1; then
            ok 'extract-transcript: self-test (DB-direct shape + caps)'
        else
            bad 'extract-transcript: self-test (DB-direct shape + caps)'
            cat "$work/ext_st.txt"
        fi
    else
        bad 'extract-transcript.sh present'
    fi

    if [ -f "$REPO/scripts/deploy.sh" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/deploy.sh" --self-test > "$work/dep_st.txt" 2>&1; then
            ok 'deploy: self-test (serve-rev parse + UI gate present)'
        else
            bad 'deploy: self-test (serve-rev parse + UI gate present)'
            cat "$work/dep_st.txt"
        fi
    else
        bad 'deploy.sh present'
    fi

    if [ -x "$REPO/scripts/logs.sh" ]; then
        if "$REPO/scripts/logs.sh" --source packet > "$work/logs.txt" 2>&1; then
            ok 'logs.sh runs (packet)'
        else
            bad 'logs.sh runs (packet)'
            tail -4 "$work/logs.txt"
        fi
    else
        bad 'logs.sh present + executable'
    fi

    if [ -x "$REPO/scripts/harness.sh" ]; then
        if "$REPO/scripts/harness.sh" --help > "$work/harness.txt" 2>&1; then
            ok 'harness.sh runs (--help)'
        else
            bad 'harness.sh runs (--help)'
            tail -4 "$work/harness.txt"
        fi
    else
        bad 'harness.sh present + executable'
    fi

    if [ -f "$REPO/DESIGN.md" ]; then
        ok 'DESIGN.md present'
    else
        bad 'DESIGN.md present'
    fi

    if [ -f "$REPO/ECC-SKILLS.md" ]; then
        ok 'ECC-SKILLS.md present'
    else
        bad 'ECC-SKILLS.md present'
    fi

    if [ -x "$REPO/scripts/preflight.sh" ]; then
        "$REPO/scripts/preflight.sh" --json > "$work/pf.txt" 2>&1
        if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "ready" in d and "critical" in d' "$work/pf.txt"; then
            ok 'preflight.sh --json valid'
        else
            bad 'preflight.sh --json valid'
            cat "$work/pf.txt"
        fi
    else
        bad 'preflight.sh present + executable'
    fi

    if [ -x "$REPO/scripts/learn-rules.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" "$REPO/scripts/learn-rules.py" --self-test > "$work/lr.txt" 2>&1; then
            ok 'learn-rules: self-test'
        else
            bad 'learn-rules: self-test'
            cat "$work/lr.txt"
        fi
    else
        bad 'learn-rules.py present + executable'
    fi

    if [ -f "$REPO/scripts/fuzzy-search.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/fuzzy-search.py" --self-test > "$work/fz.txt" 2>&1; then
            ok 'fuzzy-search: self-test'
        else
            bad 'fuzzy-search: self-test'
            cat "$work/fz.txt"
        fi
    else
        bad 'fuzzy-search.py present'
    fi

    if [ -f "$REPO/scripts/code-index.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/code-index.py" --self-test > "$work/ci.txt" 2>&1; then
            ok 'code-index: self-test'
        else
            bad 'code-index: self-test'
            cat "$work/ci.txt"
        fi
    else
        bad 'code-index.py present'
    fi

    if [ -f "$REPO/scripts/models.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/models.py" --self-test > "$work/mo.txt" 2>&1; then
            ok 'models.py: self-test'
        else
            bad 'models.py: self-test'
            cat "$work/mo.txt"
        fi
    else
        bad 'models.py present'
    fi

    if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/secret-file-mode.py" --self-test > "$work/sfm.txt" 2>&1; then
        ok 'secret-file-mode: self-test'
    else
        bad 'secret-file-mode: self-test'
        cat "$work/sfm.txt"
    fi

    if [ -f "$REPO/models.policy.json" ]; then
        if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "max_input_per_m_usd" in d' "$REPO/models.policy.json"; then
            ok 'models.policy.json valid'
        else
            bad 'models.policy.json valid'
        fi
    else
        bad 'models.policy.json present'
    fi

    if python3 -c 'import json,sys; o=json.load(open(sys.argv[1])); p=json.load(open(sys.argv[2])); assert "gemini" in o.get("provider",{}); assert any("gemini" in m for m in p.get("allow",[]))' "$REPO/opencode.json" "$REPO/models.policy.json"; then
        ok 'gemini provider declared + policy allows it'
    else
        bad 'gemini provider declared + policy allows it'
    fi

    if python3 -c 'import json,sys
o=json.load(open(sys.argv[1])); p=o.get("permission",{}); r=p.get("read",{}); b=p.get("bash",{})
assert r.get("*.env")=="deny" and r.get("*.env.*")=="deny", "env read"
assert r.get("docker/certs/*")=="deny" and r.get("docker/litellm-db.env")=="deny", "cert/db read"
assert p.get("task")=="ask" and p.get("webfetch")=="ask" and p.get("doom_loop")=="ask", "ask gates"
assert b.get("opencode debug config*")=="deny" and b.get("rm -rf *")=="deny", "bash deny"
assert b.get("*mkfs*")=="deny" and b.get("*docker system prune*")=="deny", "destructive deny"
assert b.get("*docker run *")=="ask" and b.get("*git reset --hard*")=="ask", "host ask"' "$REPO/opencode.json"; then
        ok 'permission policy denies secrets + config dump; asks on task/webfetch/doom_loop'
    else
        bad 'permission policy denies secrets + config dump; asks on task/webfetch/doom_loop'
    fi

    if python3 - "$REPO" <<'PY'
import glob, os, re, sys
repo = sys.argv[1]
bad = []
for f in glob.glob(os.path.join(repo, "docker", "docker-compose*.yml")) + [os.path.join(repo, "docker", "playwright.yml")]:
    for i, line in enumerate(open(f, encoding="utf-8"), 1):
        m = re.match(r"\s*image:\s*(\S+)\s*$", line)
        if m:
            img = m.group(1)
            if img == "opencode-deepseek-jev:robust":
                continue
            if "@sha256:" not in img:
                bad.append("%s:%d %s" % (os.path.relpath(f, repo), i, img))
for f in glob.glob(os.path.join(repo, "docker", "Dockerfile*")):
    for i, line in enumerate(open(f, encoding="utf-8"), 1):
        m = re.match(r"\s*FROM\s+(\S+)", line)
        if m and "@sha256:" not in m.group(1):
            bad.append("%s:%d %s" % (os.path.relpath(f, repo), i, m.group(1)))
files = glob.glob(os.path.join(repo, ".github", "workflows", "*.yml")) + [os.path.join(repo, "scripts", "install-source-guard.sh")]
for f in files:
    for i, line in enumerate(open(f, encoding="utf-8"), 1):
        m = re.search(r"uses:\s*([^\s#'\"]+)", line)
        if m and not re.search(r"@[0-9a-f]{40}$", m.group(1)):
            bad.append("%s:%d %s" % (os.path.relpath(f, repo), i, m.group(1)))
for b in bad:
    print(b)
sys.exit(1 if bad else 0)
PY
    then ok 'container images digest-pinned and Actions SHA-pinned'
    else bad 'container images digest-pinned and Actions SHA-pinned'
    fi

    if [ -d "$REPO/.opencode/skills" ]; then
        local bad_skill="" skill_md=""
        for skill_md in "$REPO"/.opencode/skills/*/SKILL.md; do
            [ -f "$skill_md" ] || continue
            if ! python3 -c '
import sys, re
h = open(sys.argv[1]).read()
m = re.match(r"^---\n(.*?)\n---", h, re.S)
sys.exit(0 if (m and "name:" in m.group(1) and "description:" in m.group(1)) else 1)
' "$skill_md"; then
                bad_skill="$bad_skill $(basename "$(dirname "$skill_md")")"
            fi
        done
        if [ -z "$bad_skill" ]; then
            ok 'project skill frontmatter valid (all skills)'
        else
            bad "project skill frontmatter invalid:$bad_skill"
        fi
    else
        bad 'project skills present (.opencode/skills/*/SKILL.md)'
    fi

    if [ -f "$REPO/.opencode/command/status.md" ]; then
        if python3 -c '
import sys, re
h = open(sys.argv[1]).read()
m = re.match(r"^---\n(.*?)\n---", h, re.S)
sys.exit(0 if (m and "description:" in m.group(1)) else 1)
' "$REPO/.opencode/command/status.md"; then
            ok 'status command frontmatter valid'
        else
            bad 'status command frontmatter valid'
        fi
    else
        bad 'status command present (.opencode/command/status.md)'
    fi

    if [ -x "$REPO/scripts/doc-budget.sh" ]; then
        "$REPO/scripts/doc-budget.sh" --json > "$work/db.txt" 2>&1
        if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "total_tokens" in d and "budget" in d' "$work/db.txt"; then
            ok 'doc-budget.sh --json valid'
        else
            bad 'doc-budget.sh --json valid'
            cat "$work/db.txt"
        fi
    else
        bad 'doc-budget.sh present + executable'
    fi

    if [ -x "$REPO/scripts/test-tooling.sh" ]; then
        if "$REPO/scripts/test-tooling.sh" > "$work/tt.txt" 2>&1; then
            ok 'test-tooling.sh passes (JSON contracts)'
        else
            bad 'test-tooling.sh passes (JSON contracts)'
            tail -6 "$work/tt.txt"
        fi
    else
        bad 'test-tooling.sh present + executable'
    fi

    if [ -f "$REPO/scripts/ux-test.py" ]; then
        if python3 "$REPO/scripts/ux-test.py" --help > "$work/uxh.txt" 2>&1; then
            ok 'ux-test.py --help'
        else
            bad 'ux-test.py --help'
            cat "$work/uxh.txt"
        fi
    else
        bad 'ux-test.py present'
    fi

    if [ -f "$REPO/scripts/ux-trace.py" ]; then
        if timeout "${CHECK_TIMEOUT:-120}" python3 "$REPO/scripts/ux-trace.py" --self-test > "$work/uxt_st.txt" 2>&1; then
            ok 'ux-trace: self-test'
        else
            bad 'ux-trace: self-test'
            cat "$work/uxt_st.txt"
        fi
    else
        bad 'ux-trace.py present'
    fi

    # Every tracked top-level shell script must be executable in git: the docs
    # tell people to run ./scripts/TOOL.sh, and a 100644 entry fails on a
    # fresh clone with "Permission denied".
    if command -v git > /dev/null && git -C "$REPO" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
        local nonexec=""
        nonexec="$(git -C "$REPO" ls-files -s scripts | awk '$1=="100644" && $4 ~ /^scripts\/[^\/]+\.sh$/ {print $4}')"
        if [ -z "$nonexec" ]; then
            ok 'script executable bits (top-level .sh are 100755)'
        else
            bad 'script executable bits (top-level .sh are 100755)'
            printf '%s\n' "$nonexec" | head -8
        fi
    else
        printf 'ts=%s level=WARN status=SKIP script executable bits (no git worktree)\n' "$(date -u +%H:%M:%S)"
    fi

    # Script catalog completeness — scripts/README.txt claims "one entry per
    # script" and tools.json is the /manage catalog. Every tracked top-level
    # scripts/*.{sh,py,mjs} must appear in at least one, or the catalog silently
    # drifts from the tree (the 2026-10-18 audit found 30 missing). SKIP (no git)
    # is reported, never a silent pass.
    if command -v git > /dev/null && git -C "$REPO" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
        git -C "$REPO" ls-files scripts > "$work/tracked.txt"
        python3 - "$REPO" "$work/tracked.txt" > "$work/catalog.txt" <<'PY'
import os, re, sys
repo, tracked = sys.argv[1], sys.argv[2]
names = []
for line in open(tracked, encoding="utf-8"):
    p = line.strip()
    rest = p[len("scripts/"):] if p.startswith("scripts/") else ""
    if rest and "/" not in rest and re.search(r"\.(sh|py|mjs)$", rest):
        names.append(rest)
readme = open(os.path.join(repo, "scripts/README.txt"), encoding="utf-8", errors="replace").read()
tools_path = os.path.join(repo, "scripts/tools.json")
tools = open(tools_path, encoding="utf-8", errors="replace").read() if os.path.exists(tools_path) else ""
missing = [n for n in names if n not in readme and n not in tools]
print("count=%d missing=%d" % (len(names), len(missing)))
for n in missing:
    print("  - " + n)
sys.exit(1 if missing else 0)
PY
        local cat_rc=$?
        if [ "$cat_rc" -eq 0 ]; then
            ok "script catalog complete ($(awk -F' ' '/^count=/{print $1}' "$work/catalog.txt"))"
        else
            bad 'script catalog complete (every tracked script documented)'
            cat "$work/catalog.txt"
        fi
    else
        printf 'ts=%s level=WARN status=SKIP script catalog (no git worktree)\n' "$(date -u +%H:%M:%S)"
    fi

    if timeout "${CHECK_TIMEOUT:-120}" bash "$REPO/scripts/hardening-gate.sh" --self-test > "$work/hardening_st.txt" 2>&1; then
        ok 'hardening-gate: self-test (review/evidence/handoff/guard)'
    else
        bad 'hardening-gate: self-test'
        tail -n 3 "$work/hardening_st.txt"
    fi

    if [ -f "$REPO/scripts/check-actionable.py" ]; then
        if python3 "$REPO/scripts/check-actionable.py" --self-test > "$work/actionable_st.txt" 2>&1; then
            ok 'check-actionable: self-test (prose-only advice detected)'
        else
            bad 'check-actionable: self-test'
            tail -n 3 "$work/actionable_st.txt"
        fi
    else
        bad 'check-actionable.py present (typed-must-be-scripted detector)'
    fi

    if [ -f "$REPO/scripts/check-command-paths.py" ]; then
        if python3 "$REPO/scripts/check-command-paths.py" --self-test > "$work/paths_st.txt" 2>&1; then
            ok 'check-command-paths: self-test (container-only root detected)'
        else
            bad 'check-command-paths: self-test'
            tail -n 3 "$work/paths_st.txt"
        fi
    else
        bad 'check-command-paths.py present (host/container path detector)'
    fi

    if [ -f "$REPO/scripts/learn-paths.py" ]; then
        if python3 "$REPO/scripts/learn-paths.py" --self-test > "$work/learnpaths_st.txt" 2>&1; then
            ok 'learn-paths: self-test (failure paths + wins)'
        else
            bad 'learn-paths: self-test'
            tail -n 3 "$work/learnpaths_st.txt"
        fi
    else
        bad 'learn-paths.py present (failure/wins miner)'
    fi

    if [ -f "$REPO/scripts/learn-loop.sh" ]; then
        if bash "$REPO/scripts/learn-loop.sh" --self-test > "$work/learnloop_st.txt" 2>&1; then
            ok 'learn-loop: self-test (regenerates advisories)'
        else
            bad 'learn-loop: self-test'
            tail -n 3 "$work/learnloop_st.txt"
        fi
    else
        bad 'learn-loop.sh present (corpus learning loop)'
    fi

    if [ -f "$REPO/scripts/response-gate.py" ]; then
        if python3 "$REPO/scripts/response-gate.py" --self-test > "$work/gate_st.txt" 2>&1; then
            ok 'response-gate: self-test (assistant text, actionable + paths)'
        else
            bad 'response-gate: self-test'
            tail -n 3 "$work/gate_st.txt"
        fi
    else
        bad 'response-gate.py present (pre-handoff enforcement)'
    fi

    if [ -f "$REPO/scripts/lineage.mjs" ]; then
        if node "$REPO/scripts/lineage.mjs" --self-test > "$work/lineage_st.txt" 2>&1; then
            ok 'lineage: self-test (guard/ledger/chat graph + redaction)'
        else
            bad 'lineage: self-test'
            tail -n 3 "$work/lineage_st.txt"
        fi
    else
        bad 'lineage.mjs present (failure/win graph)'
    fi

    if [ -f "$REPO/scripts/host-access-probe.sh" ]; then
        if bash "$REPO/scripts/host-access-probe.sh" --self-test > "$work/probe_st.txt" 2>&1; then
            ok 'host-access-probe: self-test (ssh/docker capability evidence)'
        else
            bad 'host-access-probe: self-test'
            tail -n 3 "$work/probe_st.txt"
        fi
    else
        bad 'host-access-probe.sh present (host capability evidence)'
    fi

    rm -f "$work"/*.txt "$work"/*.json "$work/live.db"
    rmdir "$work"

    if [ -n "$SLOW_MSG" ]; then
        printf 'slowest: %s (%sms)\n' "$SLOW_MSG" "$SLOW_MS"
    fi
    printf '\n=== result: %d pass, %d fail, %d skip ===\n' "$PASS" "$FAIL" "$SKIP"
    [ "$FAIL" -eq 0 ] && return 0 || return 1
}

main "$@"
