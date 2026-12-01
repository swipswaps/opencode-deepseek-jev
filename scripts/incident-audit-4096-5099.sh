#!/usr/bin/env bash
#
# incident-audit-4096-5099.sh — read-only audit of the :4096/:5099 outage class.
#
# Answers, from evidence only:
#   1. When did the access plane return 5xx (Caddy access log)?
#   2. Was the classic cause a container (re)create or a dashboard restart race?
#   3. Does the blacklist guard's semantic layer point at a script that exists?
#   4. Which process currently owns :4096/:5099, and since when?
#
# This script NEVER writes, restarts, kills, or mutates anything. There is no
# apply mode: --apply is refused on purpose.
#
#   ./scripts/incident-audit-4096-5099.sh            # dry run (default)
#   ./scripts/incident-audit-4096-5099.sh --dry-run  # same, explicit
#   ./scripts/incident-audit-4096-5099.sh --json     # machine-readable summary
#   ./scripts/incident-audit-4096-5099.sh --self-test
#
# Exit: 0 no FAIL findings, 2 usage error, 3 FAIL findings.
# Constraints: no sed, no rm -rf, no set -e, no exit 1/2 literals,
#   no subprocess.run, no bare kill, printf only, main() wrapper.
#
# References (HTTP):
#   RFC 9110 §15.6.3 (502 Bad Gateway) https://www.rfc-editor.org/rfc/rfc9110#section-15.6.3
#   Docker Compose startup order https://docs.docker.com/compose/how-tos/startup-order/
#   Compose healthcheck  https://docs.docker.com/reference/compose-file/services/#healthcheck
#   Node server.listen EADDRINUSE https://nodejs.org/api/net.html#serverlisten
#   Node "Don't block the event loop" https://nodejs.org/en/learn/asynchronous-work/dont-block-the-event-loop
#   Caddy reverse_proxy (502 when upstream is down) https://caddyserver.com/docs/caddyfile/directives/reverse_proxy
#   opencode web/server https://opencode.ai/docs/web/  https://opencode.ai/docs/server/
#   freedesktop Desktop Entry spec https://specifications.freedesktop.org/desktop-entry-spec/latest/
#   systemd.timer(5) OnUnitInactiveSec https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html
# Books (ISBN):
#   B. Gregg, Systems Performance, 2nd ed., ISBN 978-0136820154
#   Beyer et al., Site Reliability Engineering, ISBN 978-1491929124
#
set -o pipefail

REPO=""
JSON=0
DEEP=0
FAIL=0
WARN=0

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"
            return 0
        fi
        c="$(dirname "$c")"
    done
    return 1
}

say() {
    if [ "$JSON" -eq 0 ]; then
        printf '%s\n' "$*"
    fi
}

record() {
    # record LABEL STATUS DETAIL
    local label="$1" status="$2" detail="$3"
    case "$status" in
        FAIL) FAIL=$((FAIL + 1)) ;;
        WARN) WARN=$((WARN + 1)) ;;
    esac
    if [ "$JSON" -eq 0 ]; then
        printf '%-22s %-4s %s\n' "$label" "$status" "$detail"
    fi
}

semantic_path_defect() {
    # semantic_path_defect PLUGIN_DIR REPO_DIR -> 0 when guard-classify.py is
    # reachable via the resolver candidates the plugin now uses (env, /workspace,
    # cwd/repo, then the ../../ anchor).
    local plugin_dir="$1" repo_dir="$2" anchor root
    anchor="$(cd "$plugin_dir/../.." && pwd)"
    for root in "${OPENCODE_GUARD_REPO:-}" /workspace "$repo_dir" "$anchor"; do
        [ -n "$root" ] || continue
        [ -f "$root/scripts/guard-classify.py" ] && return 0
    done
    return 1
}

collect_container() {
    local line
    if ! command -v docker >/dev/null 2>&1; then
        record container WARN "docker CLI absent; container evidence skipped"
        return 0
    fi
    line="$(docker inspect opencode-deepseek-web \
        --format 'started={{.State.StartedAt}} restarts={{.RestartCount}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>&1)" \
        || { record container WARN "container not inspectable: $line"; return 0; }
    record container INFO "$line"
}

collect_502() {
    local log count first last window
    if ! command -v docker >/dev/null 2>&1; then
        record caddy-502 WARN "docker CLI absent; access-log evidence skipped"
        return 0
    fi
    if [ "$DEEP" -eq 1 ]; then
        window="last 48h"
        log="$(docker logs opencode-caddy --since 48h 2>&1)" \
            || { record caddy-502 WARN "caddy logs unreadable"; return 0; }
    else
        window="tail 4000 lines (use --deep for 48h)"
        log="$(docker logs opencode-caddy --tail 4000 2>&1)" \
            || { record caddy-502 WARN "caddy logs unreadable"; return 0; }
    fi
    count="$(printf '%s\n' "$log" | grep -c '"status":502')"
    first="$(printf '%s\n' "$log" | grep '"status":502' | head -n 1 | cut -c1-120)"
    last="$(printf '%s\n' "$log" | grep '"status":502' | tail -n 1 | cut -c1-120)"
    if [ "$count" -gt 0 ]; then
        record caddy-502 WARN "$count HTTP 502 line(s), $window"
        say "  first: $first"
        say "  last:  $last"
    else
        record caddy-502 PASS "no HTTP 502 lines, $window"
    fi
}

collect_dashboard() {
    local procs logerr
    procs="$(ps -eo pid,lstart,args | grep '[d]ashboard.mjs' | cut -c1-160)"
    if [ -n "$procs" ]; then
        record dashboard INFO "dashboard.mjs process(es) present"
        printf '%s\n' "$procs" | while IFS= read -r p; do say "  $p"; done
    else
        record dashboard WARN "no dashboard.mjs process (host view)"
    fi
    if command -v docker >/dev/null 2>&1; then
        logerr="$(docker exec opencode-deepseek-web sh -c 'tail -c 240 /tmp/dashboard.log' 2>&1)" \
            || logerr=""
        case "$logerr" in
            *EADDRINUSE*)
                record dashboard-bind WARN "dashboard last exit was EADDRINUSE: $logerr" ;;
            "")
                record dashboard-bind PASS "no dashboard bind error recorded" ;;
            *)
                record dashboard-bind INFO "dashboard log tail: $logerr" ;;
        esac
    fi
}

collect_ports() {
    local out
    if ! command -v ss >/dev/null 2>&1; then
        record ports WARN "ss absent"
        return 0
    fi
    out="$(ss -ltn 2>&1 | grep -E ':(4096|5099)[[:space:]]' | tr -s ' ' | cut -c1-90)"
    if [ -n "$out" ]; then
        record ports PASS "listeners present on :4096/:5099 (not an end-to-end proof)"
        printf '%s\n' "$out" | while IFS= read -r l; do say "  $l"; done
    else
        record ports FAIL "nothing listening on :4096/:5099"
    fi
}

collect_e2e() {
    local c4 c5
    if ! command -v curl >/dev/null 2>&1; then
        record e2e WARN "curl absent; cannot prove the proxy path"
        return 0
    fi
    c4="$(curl -sk -m 6 -o /dev/null -w '%{http_code}' https://127.0.0.1:4096/api/health 2>&1)"
    c5="$(curl -sk -m 6 -o /dev/null -w '%{http_code}' https://127.0.0.1:5099/api/health 2>&1)"
    case "$c4" in 200|401) record e2e-4096 PASS "https loopback => $c4" ;; *) record e2e-4096 FAIL "https loopback => $c4 (000 means reset/unreachable)" ;; esac
    case "$c5" in 200|401) record e2e-5099 PASS "https loopback => $c5" ;; *) record e2e-5099 FAIL "https loopback => $c5 (000 means reset/unreachable)" ;; esac
    if command -v docker >/dev/null 2>&1; then
        c5="$(docker exec opencode-caddy wget -qO- --no-check-certificate --timeout=4 https://127.0.0.1:5099/api/health 2>&1)"
        case "$c5" in
            *"502"*) record e2e-upstream FAIL "caddy -> opencode-web:5099 is 502 (usually a bridge/route failure)" ;;
            "") record e2e-upstream WARN "caddy self-probe returned no body" ;;
            *) record e2e-upstream PASS "caddy self-probe returned a body" ;;
        esac
    fi
}

collect_docker_net() {
    local id bridge state down total routes
    if ! command -v docker >/dev/null 2>&1; then
        record docker-net WARN "docker CLI absent"
        return 0
    fi
    id="$(docker network inspect docker_default --format '{{.Id}}' 2>&1)" || {
        record docker-net WARN "docker_default not inspectable: $id"; return 0; }
    bridge="br-$(printf '%s' "$id" | cut -c1-12)"
    state="$(ip -o link show "$bridge" 2>&1 | grep -o 'state [A-Z]*')"
    record docker-net INFO "docker_default bridge=$bridge $state"
    routes="$(ip route show table all 2>&1 | grep -c '172.28.')"
    if [ "$routes" -eq 0 ]; then
        record docker-route FAIL "no host route to 172.28.0.0/16"
    else
        record docker-route PASS "$routes host route(s) to 172.28.0.0/16"
    fi
    total="$(ip -o link show type bridge 2>&1 | wc -l)"
    down="$(ip -o link show type bridge 2>&1 | grep -c 'state DOWN')"
    if [ "$total" -gt 0 ] && [ "$down" -eq "$total" ]; then
        record docker-bridges FAIL "all $total bridge links are administratively DOWN"
    else
        record docker-bridges INFO "$down/$total bridge links DOWN"
    fi
}

collect_guard() {
    local plugin_dir repo_guard anchor
    repo_guard="$REPO/scripts/guard-classify.py"
    if [ -f "$repo_guard" ]; then
        record guard-repo PASS "checkout has scripts/guard-classify.py"
    else
        record guard-repo FAIL "checkout is missing scripts/guard-classify.py"
    fi
    plugin_dir="$HOME/.config/opencode/plugins"
    if [ ! -f "$plugin_dir/blacklist-guard.js" ]; then
        record guard-plugin WARN "blacklist-guard.js not installed at $plugin_dir"
        return 0
    fi
    anchor="$(cd "$plugin_dir/../.." && pwd)"
    if grep -q 'resolveGuardRepo' "$plugin_dir/blacklist-guard.js" \
        && semantic_path_defect "$plugin_dir" "$REPO"; then
        record guard-path PASS "semantic script resolves under the checkout"
    else
        record guard-path FAIL "semantic layer resolves $anchor/scripts/guard-classify.py, not $repo_guard"
        say "  symptom: python3: can't open file '$anchor/scripts/guard-classify.py'"
        say "  cause:   REPO = new URL('../../', import.meta.url) from the installed plugin"
        say "  effect:  fail-open; opencode proceeds after the transient error"
    fi
}

collect_sessions() {
    local db count
    db="$HOME/.local/share/opencode/opencode.db"
    if [ ! -f "$db" ]; then
        record chat-db WARN "opencode.db absent"
        return 0
    fi
    if ! command -v sqlite3 >/dev/null 2>&1; then
        record chat-db WARN "sqlite3 absent; chat-log evidence skipped"
        return 0
    fi
    count="$(sqlite3 -readonly "$db" \
        "select count(*) from session where time_updated > (strftime('%s','now','-2 days')*1000);" 2>&1)" \
        || { record chat-db WARN "opencode.db unreadable"; return 0; }
    record chat-db INFO "$count session(s) touched in the last 48h"
}

usage() {
    printf 'usage: %s [--dry-run] [--json] [--self-test]\n' "${0##*/}"
    printf '  read-only; --apply is refused\n'
}

self_test() {
    local fail=0 work
    work="$(mktemp -d "${TMPDIR:-/tmp}/incident-audit.XXXXXX")" || return 1
    mkdir -p "$work/plugins" "$work/missing" "$work/fixed/scripts" "$work/fixed/a/b"
    : > "$work/fixed/scripts/guard-classify.py"
    semantic_path_defect "$work/plugins" "$work/missing" && fail=1
    semantic_path_defect "$work/fixed/a/b" "$work/fixed" || fail=1
    [ "$FAIL" -eq 0 ] || fail=1
    if [ "$fail" -eq 0 ]; then
        printf 'incident-audit: self-test PASS\n'
        return 0
    fi
    printf 'incident-audit: self-test FAIL\n'
    return 2
}

main() {
    local arg
    for arg in "$@"; do
        case "$arg" in
            --dry-run) ;;
            --json) JSON=1 ;;
            --deep) DEEP=1 ;;
            --self-test) self_test; return $? ;;
            --apply|--fix|--restart|--recover)
                printf 'refused: %s is read-only; use scripts/web-restart.sh or scripts/dashboard-restart.sh on the host\n' "$arg"
                return 2 ;;
            -h|--help) usage; return 0 ;;
            *) printf 'unknown argument: %s\n' "$arg"; usage; return 2 ;;
        esac
    done

    REPO="$(resolve_repo "$(pwd)")" || {
        printf 'error: run this from inside the checkout (opencode.json + docker/Dockerfile)\n'
        return 2
    }

    if [ "$JSON" -eq 0 ]; then
        printf '=== incident-audit-4096-5099 (read-only) ===\n'
        printf 'repo: %s\n' "$REPO"
        printf 'now:  %s (%s)\n\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(date '+%Y-%m-%d %H:%M:%S %Z')"
    fi

    collect_container
    collect_ports
    collect_e2e
    collect_docker_net
    collect_dashboard
    collect_502
    collect_guard
    collect_sessions

    if [ "$JSON" -eq 1 ]; then
        printf '{"repo":"%s","fail":%s,"warn":%s,"utc":"%s"}\n' \
            "$REPO" "$FAIL" "$WARN" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    else
        printf '\nsummary: FAIL=%s WARN=%s (no changes made)\n' "$FAIL" "$WARN"
    fi
    [ "$FAIL" -eq 0 ] || return 3
    return 0
}

main "$@"
