#!/usr/bin/env bash
#
# rtk-gain.sh - repository-local RTK savings telemetry.
#
# Runs `rtk gain` with RTK_DB_PATH / RTK_RECALL_DB pinned inside this repository
# (data/observability/rtk/, already gitignored) so RTK never reads or writes the
# operator's global ~/.local/share/rtk database. Telemetry and hook audit are
# disabled. The output is an estimated token reduction from bash output bytes/4
# -- it is NOT provider-billed tokens or USD; scripts/cost.sh remains
# authoritative for DeepSeek spend.
#
#   ./scripts/rtk-gain.sh                 # summary
#   ./scripts/rtk-gain.sh --daily --format json
#   RTK_BIN=/path/to/rtk ./scripts/rtk-gain.sh
#   ./scripts/rtk-gain.sh --self-test     # offline fake-binary fixture
#
# Exit: 0 success; 2 missing repo/binary or rtk failure; 3 usage.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, printf only, main() wrapper.
#
set -o pipefail

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ] && [ -n "$c" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"
            return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

have() { command -v "$1" > /dev/null; }

resolve_bin() {
    if [ -n "${RTK_BIN:-}" ]; then
        printf '%s' "$RTK_BIN"
        return 0
    fi
    if [ -x "$HOME/.local/bin/rtk" ]; then
        printf '%s' "$HOME/.local/bin/rtk"
        return 0
    fi
    if [ -x "/usr/local/bin/rtk" ]; then
        printf '%s' "/usr/local/bin/rtk"
        return 0
    fi
    if have rtk; then
        command -v rtk
        return 0
    fi
    return 1
}

usage() {
    printf 'usage: %s [--self-test | rtk gain arguments...]\n' "$0"
    printf '  repository-local DBs: data/observability/rtk/{history,recall}.db\n'
    printf '  NOTE: estimated tokens = output bytes / 4, not billed USD\n'
}

rtk_gain() {
    local repo bin dir rc
    repo="${RTK_REPO:-}"
    if [ -z "$repo" ]; then
        repo=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)") || {
            printf 'FAIL: cannot resolve repository root\n'
            return 2
        }
    fi
    if [ ! -f "$repo/opencode.json" ] || [ ! -f "$repo/docker/Dockerfile" ]; then
        printf 'FAIL: not a marked repository root: %s\n' "$repo"
        return 2
    fi
    repo=$(cd "$repo" && pwd) || return 2
    if ! bin=$(resolve_bin); then
        printf 'FAIL: rtk binary not found (set RTK_BIN or run scripts/install-rtk.sh)\n'
        return 2
    fi
    if [ ! -f "$bin" ] || [ ! -x "$bin" ]; then
        printf 'FAIL: rtk binary is not executable: %s\n' "$bin"
        return 2
    fi
    dir="$repo/data/observability/rtk"
    mkdir -p "$dir" || {
        printf 'FAIL: cannot create repository-local RTK directory: %s\n' "$dir"
        return 2
    }
    export RTK_DB_PATH="$dir/history.db"
    export RTK_RECALL_DB="$dir/recall.db"
    export RTK_TEE_DIR="$dir/tee"
    export RTK_TELEMETRY_DISABLED="1"
    export RTK_HOOK_AUDIT="0"
    export RTK_NO_TOML="1"
    export RTK_PRO_HINT="0"

    printf '=== rtk-gain.sh ===\n'
    printf 'Repo: %s\n' "$repo"
    printf 'History DB: %s\n' "$RTK_DB_PATH"
    printf 'Recall DB:  %s\n' "$RTK_RECALL_DB"
    printf 'NOTE: rtk gain estimates tokens as output bytes/4; this is NOT provider-billed tokens or USD.\n'
    "$bin" gain "$@"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        printf 'FAIL: rtk gain exited %s\n' "$rc"
    fi
    return "$rc"
}

self_test() {
    local tmp fail=0 repo fake missing out rc ok
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/rtk-gain-test.XXXXXX") || return 2
    repo="$tmp/repo"
    mkdir -p "$repo/docker" "$repo/scripts" || { find "$tmp" -depth -delete; return 2; }
    printf '{"ok":true}\n' > "$repo/opencode.json"
    printf 'FROM scratch\n' > "$repo/docker/Dockerfile"
    fake="$tmp/fake-rtk"
    cat > "$fake" <<'FAKE'
#!/usr/bin/env bash
printf 'call_args=%s\n' "$*"
printf 'RTK_DB_PATH=%s\n' "${RTK_DB_PATH:-}"
printf 'RTK_RECALL_DB=%s\n' "${RTK_RECALL_DB:-}"
printf 'RTK_TELEMETRY_DISABLED=%s\n' "${RTK_TELEMETRY_DISABLED:-}"
printf 'RTK_NO_TOML=%s\n' "${RTK_NO_TOML:-}"
printf 'RTK_HOOK_AUDIT=%s\n' "${RTK_HOOK_AUDIT:-}"
FAKE
    chmod 0755 "$fake"
    ok=0
    if RTK_REPO="$repo" RTK_BIN="$fake" bash "$0" --daily --format json > "$tmp/out.log" 2>&1; then
        out=$(cat "$tmp/out.log")
        ok=1
        case "$out" in
            *"call_args=gain --daily --format json"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"RTK_DB_PATH=$repo/data/observability/rtk/history.db"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"RTK_RECALL_DB=$repo/data/observability/rtk/recall.db"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"RTK_TELEMETRY_DISABLED=1"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"RTK_NO_TOML=1"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"RTK_HOOK_AUDIT=0"*) ;;
            *) ok=0 ;;
        esac
        case "$out" in
            *"NOT provider-billed tokens or USD"*) ;;
            *) ok=0 ;;
        esac
    fi
    if [ "$ok" -eq 1 ]; then
        printf 'PASS repo-local env + args + billing caveat\n'
    else
        fail=$((fail + 1))
        printf 'FAIL repo-local env/args/billing caveat\n'
        printf '%s\n' "$out" | head -n 20
    fi
    missing="$tmp/no-such-rtk"
    if RTK_REPO="$repo" RTK_BIN="$missing" bash "$0" > "$tmp/missing.log" 2>&1; then
        fail=$((fail + 1)); printf 'FAIL missing binary must fail\n'
    else
        rc=$?
        if [ "$rc" -eq 2 ]; then
            printf 'PASS missing binary fails with exit 2\n'
        else
            fail=$((fail + 1)); printf 'FAIL missing binary exited %s (expected 2)\n' "$rc"
        fi
    fi
    find "$tmp" -depth -delete
    if [ "$fail" -eq 0 ]; then
        printf 'result: PASS\n'
        return 0
    fi
    printf 'result: FAIL (%d checks)\n' "$fail"
    return 2
}

main() {
    if [ "${1:-}" = "--self-test" ]; then
        self_test
        return "$?"
    fi
    if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
        usage
        return 0
    fi
    rtk_gain "$@"
}

main "$@"
