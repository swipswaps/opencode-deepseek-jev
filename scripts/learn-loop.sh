#!/usr/bin/env bash
#
# learn-loop.sh — regenerate the learned advisories from the session DB.
#
# The failure this closes: a path rule was added, then the very next command
# reused a container-only temp path. A rule that lives only in prose is not a
# loop. This runs the miners so the next checker/guard starts from the errors
# and wins that actually happened.
#
#   ./scripts/learn-loop.sh                 # report only
#   ./scripts/learn-loop.sh --write         # update data/observability/*.json
#   ./scripts/learn-loop.sh --since-days 7  # bound the window
#   ./scripts/learn-loop.sh --self-test
#
# Writes (with --write):
#   data/observability/learned-paths.json   container-only roots + wins
#   data/observability/learned-rules.json   avoid-shape advisories for the guard
#
# Never advances a gate cursor. Read-only without --write.
# Constraints: no set -e, no top-level exit, no stderr suppression, printf,
# main() wrapper.

set -o pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
SINCE="30"
WRITE=0

say()  { printf '%s\n' "$*"; }
fail() { say "FAIL: $*"; return 1; }

run_miner() {
    local name="$1" script="$2" db="$3"
    if [ ! -f "$script" ]; then
        fail "$name missing: $script"
        return 1
    fi
    say ""
    say "== $name =="
    if [ "$WRITE" = "1" ]; then
        python3 "$script" --db "$db" --since-days "$SINCE" --write
    else
        python3 "$script" --db "$db" --since-days "$SINCE"
    fi
    return $?
}

self_test() {
    local ok=0
    if python3 "$HERE/learn-paths.py" --self-test; then
        say "  PASS learn-paths.py self-test"
    else
        say "  FAIL learn-paths.py self-test"; ok=1
    fi
    if python3 "$HERE/learn-rules.py" --self-test; then
        say "  PASS learn-rules.py self-test"
    else
        say "  FAIL learn-rules.py self-test"; ok=1
    fi
    if [ "$ok" -eq 0 ]; then say "self-test: PASS"; else say "self-test: FAIL"; fi
    return "$ok"
}

main() {
    local db
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --write) WRITE=1; shift ;;
            --since-days) SINCE="${2:-30}"; shift 2 ;;
            --since-days=*) SINCE="${1#--since-days=}"; shift ;;
            --self-test) self_test; return $? ;;
            -h|--help)
                printf 'usage: %s [--write] [--since-days N] [--self-test]\n' "$0"
                return 0 ;;
            *) printf 'unknown argument: %s\n' "$1"; return 2 ;;
        esac
    done
    if ! command -v python3 >/dev/null; then
        fail "python3 not found"
        return 1
    fi
    if [ ! -x "$REPO/scripts/db-path.sh" ]; then
        fail "db-path.sh missing"; return 1
    fi
    db="$("$REPO/scripts/db-path.sh")"
    if [ -z "$db" ] || [ ! -f "$db" ]; then
        fail "database not found (resolved: ${db:-<none>})"
        return 1
    fi
    say "learn-loop: db=$db since_days=$SINCE write=$WRITE"
    run_miner "paths" "$HERE/learn-paths.py" "$db" || return 1
    run_miner "rules" "$HERE/learn-rules.py" "$db" || return 1
    say ""
    say "learned files:"
    for f in "$REPO/data/observability/learned-paths.json" "$REPO/data/observability/learned-rules.json"; do
        if [ -f "$f" ]; then
            say "  $f"
        else
            say "  (not written) $f"
        fi
    done
    return 0
}

main "$@"
