#!/usr/bin/env bash
#
# compliance-cycle.sh — bounded, read-only compliance audit.
#
# Primary sources (verified 2026-11-30):
#   Bash Reference Manual, Quoting:
#     "Quoting is used to remove the special meaning of certain characters or
#      words to the shell."
#     https://www.gnu.org/software/bash/manual/html_node/Quoting.html
#   POSIX Shell Command Language §2.2.2, Single-Quotes:
#     "Enclosing characters in single-quotes ( '' ) shall preserve the literal
#      value of each character within the single-quotes. A single-quote cannot
#      occur within single-quotes."
#     https://pubs.opengroup.org/onlinepubs/9699919799/utilities/V3_chap02.html
#   systemd.exec(5), sandboxing:
#     "ProtectSystem=strict and ProtectHome=read-only are implied"
#     https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html
#   Beyer et al., Site Reliability Engineering, ISBN 978-1491929124.
#   B. Gregg, Systems Performance, 2nd ed., ISBN 978-0136820154.
#
# The script is read-only except for its evidence directory. It does not run
# root commands, mutate repositories, or edit the four audited repos.
#
#   ./scripts/compliance-cycle.sh --self-test
#   ./scripts/compliance-cycle.sh --dry-run
#   ./scripts/compliance-cycle.sh --fast
#   ./scripts/compliance-cycle.sh --full
#
# Exit: 0 PASS, 2 usage/environment, 3 FAIL.
# Constraints: no sed, no 2>/dev/null, no echo, no set -e, no top-level exit,
# no rm -rf, no subprocess.run, no bare kill. printf and main() wrapper only.

set -o pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_OUT="$SELF_DIR/data/observability/compliance-$(date -u +%Y%m%dT%H%M%SZ)"
OUT=""
MODE="fast"
JSON=0
DRY=0
FAILS=0
PASSES=0

say() {
    printf '%s\n' "$*"
}

pass() {
    PASSES=$((PASSES + 1))
    say "PASS  $*"
}

fail() {
    FAILS=$((FAILS + 1))
    say "FAIL  $*"
}

have() {
    command -v "$1" >/dev/null 2>&1
}

require_tools() {
    local tool
    for tool in bash python3 node curl git timeout; do
        if have "$tool"; then
            pass "tool $tool"
        else
            fail "missing tool $tool"
        fi
    done
}

http_ok() {
    [ "$1" = "200" ]
}

http_check() {
    local label="$1" url="$2" code
    code="$(curl -sS -L -m 20 -o /dev/null -w '%{http_code}' "$url")"
    if http_ok "$code"; then
        pass "http $label $code"
    else
        fail "http $label $code $url"
    fi
}

isbn_check() {
    local label="$1" isbn="$2" want="$3" file="$OUT/isbn-$isbn.json"
    if ! curl -sS -m 20 "https://openlibrary.org/api/books?bibkeys=ISBN:$isbn&format=json&jscmd=details" -o "$file"; then
        fail "isbn $label fetch failed"
        return
    fi
    if python3 - "$file" "$want" <<'PY'
import json
import sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(2)
if not data:
    raise SystemExit(2)
entry = next(iter(data.values()))
title = entry.get("details", {}).get("title", "")
raise SystemExit(0 if sys.argv[2].lower() in title.lower() else 1)
PY
    then
        pass "isbn $label"
    else
        fail "isbn $label title mismatch"
    fi
}

run_gate() {
    local name="$1"
    shift
    local log="$OUT/$name.log" rc
    if "$@" >"$log" 2>&1; then
        pass "$name"
    else
        rc=$?
        fail "$name rc=$rc"
        tail -n 12 "$log"
    fi
}

preflight_gate() {
    if run_gate preflight timeout 60 "$SELF_DIR/scripts/preflight.sh" --json; then
        :
    fi
}

evidence_gates() {
    local db
    db="$("$SELF_DIR/scripts/db-path.sh")" || {
        fail "db-path"
        return
    }
    if [ -z "$db" ] || [ ! -f "$db" ]; then
        fail "session database missing"
        return
    fi
    pass "session database"
    run_gate prompt-lint timeout 60 "$SELF_DIR/scripts/prompt-lint.py" --last --db "$db"
    run_gate learn-rules timeout 120 "$SELF_DIR/scripts/learn-rules.py" --db "$db" --since-days 30
    run_gate issue-solutions timeout 120 "$SELF_DIR/scripts/issue-solutions.py" --db "$db" --recent 20 --top 10
    run_gate recall-sessions timeout 60 env OPENCODE_DB="$db" python3 "$SELF_DIR/scripts/recall-sessions.py" guard --limit 5
}

guard_gates() {
    run_gate guard-syntax node --check "$SELF_DIR/.opencode/plugins/blacklist-guard.js"
    run_gate guard-self-test node "$SELF_DIR/scripts/blacklist-guard-self-test.mjs"
    run_gate evasion-self-test python3 "$SELF_DIR/scripts/guard-evasion-scan.py" --self-test
    run_gate placeholders-self-test python3 "$SELF_DIR/scripts/check-placeholders.py" --self-test
    run_gate diff-check git -C "$SELF_DIR" diff --check
}

citation_gates() {
    http_check "POSIX quoting" "https://pubs.opengroup.org/onlinepubs/9699919799/utilities/V3_chap02.html"
    http_check "Bash quoting" "https://www.gnu.org/software/bash/manual/html_node/Quoting.html"
    http_check "systemd.exec" "https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html"
    isbn_check "Site Reliability Engineering" "9781491929124" "Site Reliability Engineering"
    isbn_check "Systems Performance" "9780136820154" "Systems Performance"
}

full_gates() {
    run_gate lint-full timeout 600 "$SELF_DIR/scripts/lint.sh"
    run_gate hygiene-full timeout 600 "$SELF_DIR/scripts/test-hygiene.sh"
}

summary() {
    local status="PASS"
    [ "$FAILS" -eq 0 ] || status="FAIL"
    say "=== compliance summary: $status pass=$PASSES fail=$FAILS mode=$MODE ==="
    if [ "$JSON" -eq 1 ]; then
        printf '{"status":"%s","pass":%s,"fail":%s,"mode":"%s","out":"%s"}\n' \
            "$status" "$PASSES" "$FAILS" "$MODE" "$OUT"
    fi
    [ "$FAILS" -eq 0 ] || return 3
    return 0
}

self_test() {
    local bad=0
    http_ok 200 || bad=$((bad + 1))
    http_ok 404 && bad=$((bad + 1))
    if [ "$bad" -eq 0 ]; then
        say "compliance-cycle: self-test PASS"
        return 0
    fi
    say "compliance-cycle: self-test FAIL"
    return 2
}

usage() {
    cat <<'TXT'
usage: compliance-cycle.sh [--self-test] [--dry-run] [--fast|--full] [--json] [--out DIR]

Read-only compliance audit. --fast is the default and runs preflight, evidence,
citation, guard, and diff gates. --full also runs lint.sh and test-hygiene.sh.
No root, no repository mutation, no edits to the four audited repos.
TXT
}

main() {
    local arg
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --self-test) self_test; return $? ;;
            --dry-run) DRY=1 ;;
            --fast) MODE="fast" ;;
            --full) MODE="full" ;;
            --json) JSON=1 ;;
            --out) OUT="${2:-}"; shift ;;
            -h|--help) usage; return 0 ;;
            *) say "unknown argument: $1"; usage; return 2 ;;
        esac
        shift
    done

    OUT="${OUT:-$DEFAULT_OUT}"
    if [ "$DRY" -eq 1 ]; then
        say "DRY-RUN gates: preflight, evidence, citations, guard, diff, full=$MODE"
        say "DRY-RUN out: $OUT"
        return 0
    fi
    if ! mkdir -p "$OUT"; then
        say "cannot create $OUT"
        return 2
    fi
    say "=== compliance-cycle mode=$MODE out=$OUT ==="

    require_tools
    preflight_gate
    evidence_gates
    citation_gates
    guard_gates
    if [ "$MODE" = "full" ]; then
        full_gates
    fi
    summary
}

main "$@"
