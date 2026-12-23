#!/usr/bin/env bash
#
# install-rtk.sh - install the Apache-2.0 rtk-oss CLI for this repository.
#
#   ./scripts/install-rtk.sh --check       # report installed rtk capability
#   ./scripts/install-rtk.sh --verify      # require managed/RTK_BIN/PATH rtk to work
#   ./scripts/install-rtk.sh --apply       # checksum-verified official oss artifact
#   ./scripts/install-rtk.sh --apply --from-source
#                                          # baseline x86-64 source build (Docker/cargo)
#   ./scripts/install-rtk.sh --apply --binary FILE
#                                          # install an already-built pinned binary
#   ./scripts/install-rtk.sh --uninstall   # remove only the managed binary/license
#   ./scripts/install-rtk.sh --self-test   # offline fixture test
#
# The official v1.4.0 musl binary requires AVX2. On non-AVX2 CPUs (for example
# the AMD A6-5200 APU) it dies with SIGILL (exit 132). Use --from-source to
# compile the pinned commit with RUSTFLAGS="-C target-cpu=x86-64" and
# --no-default-features (Apache-2.0 rtk-oss only; no BUSL-1.1 engine crate).
# Do not run `rtk init -g`; the repository's guard is the integration point.
#
# Exit: 0 PASS/ok; 2 FAIL; 3 usage.
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, printf only, main() wrapper.
#
set -o pipefail

RTK_VERSION="1.4.0"
RTK_COMMIT="53db0fe8254ac6589b4c7f8ff8e4d00b880a3a56"
RTK_SOURCE_SHA="a3b9ad5c3f04d60600f9927e38bf1043f57789daea18584c4b17693b91668fab"
RTK_SOURCE_URL="https://github.com/rtk-ai/rtk/archive/${RTK_COMMIT}.tar.gz"
RTK_RELEASE_BASE="https://github.com/rtk-ai/rtk/releases/download/v${RTK_VERSION}"
RUST_IMAGE="rust:1.91-bookworm@sha256:c1e5f19e773b7878c3f7a805dd00a495e747acbdc76fb2337a4ebf0418896b33"

INSTALL_DIR="${RTK_INSTALL_DIR:-$HOME/.local/bin}"
RTK_TARGET="$INSTALL_DIR/rtk"
RTK_LICENSE="$INSTALL_DIR/rtk-LICENSE"
VERIFY_REASON=""
VERIFY_OUT=""

have() { command -v "$1" > /dev/null; }

usage() {
    printf 'usage: %s [--check|--verify|--apply [--from-source|--binary FILE]|--uninstall|--self-test]\n' "$0"
    printf 'default: --check\n'
}

artifact_name_for() {
    case "$1" in
        x86_64|amd64) printf 'rtk-oss-x86_64-unknown-linux-musl.tar.gz' ;;
        aarch64|arm64) printf 'rtk-oss-aarch64-unknown-linux-musl.tar.gz' ;;
        *) return 1 ;;
    esac
}

artifact_sha_for() {
    case "$1" in
        x86_64|amd64) printf '73a40ba6c7a1c4d2dc92f59976dfb043203e52d714d20efc906297a254a7a838' ;;
        aarch64|arm64) printf '0e36be83aaffe3e7d035547b5c7bd496c27c9b1d0956353ed47fcae39f9f3f08' ;;
        *) return 1 ;;
    esac
}

cleanup_work() {
    local d="${1:-}"
    if [ -n "$d" ] && [ -d "$d" ]; then
        find "$d" -depth -delete
    fi
    return 0
}

verify_sha256() {
    local file="$1" expected="$2"
    if [ ! -f "$file" ]; then
        return 2
    fi
    printf '%s  %s\n' "$expected" "$file" | sha256sum -c -
}

verify_binary() {
    local bin="$1" out rc
    VERIFY_REASON=""
    VERIFY_OUT=""
    if [ ! -f "$bin" ] || [ ! -x "$bin" ]; then
        VERIFY_REASON="missing or not executable"
        return 2
    fi
    out=$("$bin" --version 2>&1)
    rc=$?
    VERIFY_OUT="$out"
    if [ "$rc" -ne 0 ]; then
        if [ "$rc" -eq 132 ]; then
            VERIFY_REASON="illegal-instruction (SIGILL, exit 132; official musl build requires AVX2)"
        else
            VERIFY_REASON="--version exited $rc"
        fi
        return 2
    fi
    case "$out" in
        *"$RTK_VERSION"*) ;;
        *) VERIFY_REASON="version does not report $RTK_VERSION"; return 2 ;;
    esac
    out=$("$bin" hook opencode --help 2>&1)
    rc=$?
    VERIFY_OUT="$out"
    if [ "$rc" -ne 0 ]; then
        if [ "$rc" -eq 132 ]; then
            VERIFY_REASON="illegal-instruction in 'hook opencode --help' (SIGILL, exit 132)"
        else
            VERIFY_REASON="'hook opencode --help' exited $rc"
        fi
        return 2
    fi
    return 0
}

install_binary_file() {
    local src="$1" license="${2:-}" tmp
    if ! verify_binary "$src"; then
        printf 'FAIL: candidate binary is unusable: %s\n' "$VERIFY_REASON"
        printf '%s\n' "$VERIFY_OUT" | head -n 3
        return 2
    fi
    if ! mkdir -p "$INSTALL_DIR"; then
        printf 'FAIL: cannot create install directory: %s\n' "$INSTALL_DIR"
        return 2
    fi
    tmp="$INSTALL_DIR/.rtk.install.$$"
    if ! cp "$src" "$tmp"; then
        printf 'FAIL: cannot copy binary to %s\n' "$INSTALL_DIR"
        return 2
    fi
    chmod 0755 "$tmp" || return 2
    if ! mv -f "$tmp" "$RTK_TARGET"; then
        rm -f "$tmp"
        printf 'FAIL: cannot move binary into place: %s\n' "$RTK_TARGET"
        return 2
    fi
    if [ -n "$license" ] && [ -f "$license" ]; then
        cp "$license" "$RTK_LICENSE" || return 2
        chmod 0644 "$RTK_LICENSE" || return 2
    fi
    if ! verify_binary "$RTK_TARGET"; then
        printf 'FAIL: installed binary failed verification: %s\n' "$VERIFY_REASON"
        return 2
    fi
    printf 'installed: %s\n' "$RTK_TARGET"
    [ -f "$RTK_LICENSE" ] && printf 'license:   %s\n' "$RTK_LICENSE"
    return 0
}

apply_release() {
    local work arch name sha archive pack candidate license
    arch=$(uname -m)
    if ! name=$(artifact_name_for "$arch"); then
        printf 'FAIL: unsupported release architecture: %s (use --from-source or --binary FILE)\n' "$arch"
        return 2
    fi
    sha=$(artifact_sha_for "$arch")
    if ! have curl || ! have tar || ! have sha256sum; then
        printf 'FAIL: curl, tar, and sha256sum are required for release install\n'
        return 2
    fi
    work=$(mktemp -d "${TMPDIR:-/tmp}/install-rtk.XXXXXX") || return 2
    archive="$work/$name"
    if ! curl -fsSL "$RTK_RELEASE_BASE/$name" -o "$archive"; then
        printf 'FAIL: download failed: %s/%s\n' "$RTK_RELEASE_BASE" "$name"
        cleanup_work "$work"
        return 2
    fi
    if ! verify_sha256 "$archive" "$sha"; then
        printf 'FAIL: checksum mismatch for %s\n' "$name"
        cleanup_work "$work"
        return 2
    fi
    pack="$work/unpack"
    mkdir -p "$pack" || { cleanup_work "$work"; return 2; }
    if ! tar -xzf "$archive" -C "$pack"; then
        printf 'FAIL: could not extract %s\n' "$name"
        cleanup_work "$work"
        return 2
    fi
    candidate=$(find "$pack" -type f -name rtk | head -n 1)
    license=$(find "$pack" -type f -name LICENSE | head -n 1)
    if [ -z "$candidate" ] || [ ! -f "$candidate" ]; then
        printf 'FAIL: archive did not contain an rtk binary\n'
        cleanup_work "$work"
        return 2
    fi
    if ! verify_binary "$candidate"; then
        printf 'FAIL: downloaded binary cannot run: %s\n' "$VERIFY_REASON"
        printf '%s\n' "$VERIFY_OUT" | head -n 3
        if [ "$VERIFY_REASON" = "illegal-instruction (SIGILL, exit 132; official musl build requires AVX2)" ]; then
            printf 'This CPU does not support AVX2. Re-run with --from-source (Docker rust:1.91-bookworm, baseline x86-64 build).\n'
        fi
        cleanup_work "$work"
        return 2
    fi
    install_binary_file "$candidate" "$license"
    local rc=$?
    cleanup_work "$work"
    return "$rc"
}

apply_source() {
    local work src out candidate license rc
    if ! have curl || ! have tar || ! have sha256sum; then
        printf 'FAIL: curl, tar, and sha256sum are required for source install\n'
        return 2
    fi
    if ! have docker && ! have cargo; then
        printf 'FAIL: --from-source requires docker (rust:1.91-bookworm) or cargo\n'
        return 2
    fi
    work=$(mktemp -d "${TMPDIR:-/tmp}/install-rtk-src.XXXXXX") || return 2
    if ! curl -fsSL "$RTK_SOURCE_URL" -o "$work/source.tar.gz"; then
        printf 'FAIL: source download failed: %s\n' "$RTK_SOURCE_URL"
        cleanup_work "$work"
        return 2
    fi
    if ! verify_sha256 "$work/source.tar.gz" "$RTK_SOURCE_SHA"; then
        printf 'FAIL: source checksum mismatch (expected pinned commit %s)\n' "$RTK_COMMIT"
        cleanup_work "$work"
        return 2
    fi
    src="$work/src"
    out="$work/out"
    mkdir -p "$src" "$out/target" "$work/cargo" "$work/home" || { cleanup_work "$work"; return 2; }
    if ! tar -xzf "$work/source.tar.gz" --strip-components=1 -C "$src"; then
        printf 'FAIL: could not extract source archive\n'
        cleanup_work "$work"
        return 2
    fi
    if have docker; then
        printf 'building rtk-oss %s from pinned source with %s (baseline x86-64)...\n' "$RTK_VERSION" "$RUST_IMAGE"
        if ! docker run --rm \
            --user "$(id -u):$(id -g)" \
            -v "$work:/build:rw,z" \
            -w /build/src \
            -e HOME=/build/home \
            -e CARGO_HOME=/build/cargo \
            -e CARGO_TARGET_DIR=/build/out/target \
            -e "RUSTFLAGS=-C target-cpu=x86-64" \
            "$RUST_IMAGE" \
            cargo build --release --locked --no-default-features; then
            printf 'FAIL: Docker source build failed\n'
            cleanup_work "$work"
            return 2
        fi
    else
        printf 'building rtk-oss %s from pinned source with local cargo (baseline x86-64)...\n' "$RTK_VERSION"
        if ! ( cd "$src" && env CARGO_HOME="$work/cargo" CARGO_TARGET_DIR="$out/target" RUSTFLAGS="-C target-cpu=x86-64" cargo build --release --locked --no-default-features ); then
            printf 'FAIL: local cargo source build failed\n'
            cleanup_work "$work"
            return 2
        fi
    fi
    candidate="$out/target/release/rtk"
    license="$src/LICENSE"
    if [ ! -f "$candidate" ]; then
        printf 'FAIL: source build produced no %s\n' "$candidate"
        cleanup_work "$work"
        return 2
    fi
    install_binary_file "$candidate" "$license"
    rc=$?
    cleanup_work "$work"
    return "$rc"
}

check_installed() {
    local candidate="${RTK_BIN:-}"
    if [ -z "$candidate" ]; then
        if [ -x "$RTK_TARGET" ]; then
            candidate="$RTK_TARGET"
        elif have rtk; then
            candidate=$(command -v rtk)
        fi
    fi
    if [ -z "$candidate" ]; then
        printf 'WARN: rtk is not installed (checked %s and PATH)\n' "$RTK_TARGET"
        printf 'next: %s --apply [--from-source]\n' "$0"
        return 2
    fi
    if ! verify_binary "$candidate"; then
        printf 'FAIL: rtk at %s is unusable: %s\n' "$candidate" "$VERIFY_REASON"
        return 2
    fi
    printf 'PASS: rtk %s at %s has `hook opencode`\n' "$RTK_VERSION" "$candidate"
    return 0
}

verify_managed() {
    local candidate="${RTK_BIN:-}"
    if [ -z "$candidate" ]; then
        if [ -e "$RTK_TARGET" ]; then
            candidate="$RTK_TARGET"
        elif have rtk; then
            candidate=$(command -v rtk)
        fi
    fi
    if [ -z "$candidate" ]; then
        printf 'FAIL: rtk not found (checked %s, RTK_BIN, and PATH)\n' "$RTK_TARGET"
        return 2
    fi
    if ! verify_binary "$candidate"; then
        printf 'FAIL: installed rtk unusable: %s (%s)\n' "$candidate" "$VERIFY_REASON"
        return 2
    fi
    printf 'PASS: rtk %s at %s has `hook opencode`\n' "$RTK_VERSION" "$candidate"
    return 0
}

uninstall_managed() {
    local removed=0
    if [ -e "$RTK_TARGET" ]; then
        rm -f "$RTK_TARGET" || return 2
        removed=1
        printf 'removed: %s\n' "$RTK_TARGET"
    fi
    if [ -e "$RTK_LICENSE" ]; then
        rm -f "$RTK_LICENSE" || return 2
        removed=1
        printf 'removed: %s\n' "$RTK_LICENSE"
    fi
    if [ "$removed" -eq 0 ]; then
        printf 'already absent: %s\n' "$RTK_TARGET"
    fi
    return 0
}

self_test() {
    local tmp fail=0 sha1 sha_ok rc out
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/install-rtk-test.XXXXXX") || return 2
    if [ "$(artifact_name_for x86_64)" = "rtk-oss-x86_64-unknown-linux-musl.tar.gz" ] &&
       [ "$(artifact_name_for arm64)" = "rtk-oss-aarch64-unknown-linux-musl.tar.gz" ] &&
       [ "$(artifact_sha_for x86_64)" = "73a40ba6c7a1c4d2dc92f59976dfb043203e52d714d20efc906297a254a7a838" ] &&
       artifact_name_for sparc64 > "$tmp/unsupported_name.txt" 2>&1; then
        fail=$((fail + 1))
        printf 'FAIL artifact mapping (x86_64/arm64 supported, sparc64 rejected)\n'
    else
        printf 'PASS artifact mapping (x86_64/arm64 supported, sparc64 rejected)\n'
    fi
    printf 'payload\n' > "$tmp/payload"
    sha1=$(sha256sum "$tmp/payload" | awk '{print $1}')
    local before=$fail
    if verify_sha256 "$tmp/payload" "$sha1" > "$tmp/sha_ok.log" 2>&1; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL checksum accepts matching digest\n'
    fi
    if verify_sha256 "$tmp/payload" "0000000000000000000000000000000000000000000000000000000000000000" > "$tmp/sha_bad.log" 2>&1; then
        fail=$((fail + 1)); printf 'FAIL checksum rejects wrong digest\n'
    fi
    if [ "$fail" -eq "$before" ]; then
        printf 'PASS checksum verification (match accepted, mismatch rejected)\n'
    fi
    cat > "$tmp/rtk" <<'FAKE'
#!/usr/bin/env bash
if [ "$1" = "--version" ]; then
    printf 'rtk 1.4.0\n'
elif [ "$1" = "hook" ]; then
    printf 'usage: rtk hook opencode\n'
else
    false
fi
FAKE
    chmod 0755 "$tmp/rtk"
    cat > "$tmp/rtk-bad-version" <<'FAKE'
#!/usr/bin/env bash
printf 'rtk 0.0.0\n'
FAKE
    chmod 0755 "$tmp/rtk-bad-version"
    cat > "$tmp/rtk-bad-hook" <<'FAKE'
#!/usr/bin/env bash
if [ "$1" = "--version" ]; then
    printf 'rtk 1.4.0\n'
else
    false
fi
FAKE
    chmod 0755 "$tmp/rtk-bad-hook"
    before=$fail
    if verify_binary "$tmp/rtk" > "$tmp/vgood.log" 2>&1; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL fake binary passes verification\n'
    fi
    if verify_binary "$tmp/rtk-bad-version" > "$tmp/vbad1.log" 2>&1; then
        fail=$((fail + 1)); printf 'FAIL wrong version rejected\n'
    fi
    if verify_binary "$tmp/rtk-bad-hook" > "$tmp/vbad2.log" 2>&1; then
        fail=$((fail + 1)); printf 'FAIL missing hook subcommand rejected\n'
    fi
    if [ "$fail" -eq "$before" ]; then
        printf 'PASS binary verification (version + hook probe, failures rejected)\n'
    fi
    before=$fail
    if RTK_INSTALL_DIR="$tmp/bin" bash "$0" --apply --binary "$tmp/rtk" > "$tmp/install.log" 2>&1 &&
       [ -x "$tmp/bin/rtk" ] &&
       RTK_INSTALL_DIR="$tmp/bin" bash "$0" --verify > "$tmp/verify.log" 2>&1; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL install/verify fixture\n'
    fi
    if RTK_INSTALL_DIR="$tmp/bin" bash "$0" --uninstall > "$tmp/uninstall.log" 2>&1 &&
       [ ! -e "$tmp/bin/rtk" ]; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL uninstall removes managed binary\n'
    fi
    if RTK_INSTALL_DIR="$tmp/bin-bad" bash "$0" --apply --binary "$tmp/rtk-bad-hook" > "$tmp/install_bad.log" 2>&1; then
        fail=$((fail + 1)); printf 'FAIL invalid binary must not install\n'
    fi
    if RTK_INSTALL_DIR="$tmp/bin-missing" RTK_BIN="$tmp/rtk" bash "$0" --verify > "$tmp/verify_sys.log" 2>&1; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL verify accepts RTK_BIN when managed path is absent\n'
    fi
    if RTK_INSTALL_DIR="$tmp/bin-missing" RTK_BIN='' PATH="$tmp:$PATH" bash "$0" --verify > "$tmp/verify_path.log" 2>&1; then
        :
    else
        fail=$((fail + 1)); printf 'FAIL verify accepts rtk on PATH when managed path is absent\n'
    fi
    if [ "$fail" -eq "$before" ]; then
        printf 'PASS install/verify/uninstall + bad binary refusal\n'
    fi
    cleanup_work "$tmp"
    if [ "$fail" -eq 0 ]; then
        printf 'result: PASS\n'
        return 0
    fi
    printf 'result: FAIL (%d checks)\n' "$fail"
    return 2
}

main() {
    local action="check" from_source=0 binary_path=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --check) action="check"; shift ;;
            --verify) action="verify"; shift ;;
            --apply) action="apply"; shift ;;
            --from-source) from_source=1; shift ;;
            --binary)
                shift
                if [ $# -lt 1 ]; then printf 'missing value for --binary\n'; usage >&2; return 3; fi
                binary_path="$1"; shift ;;
            --uninstall) action="uninstall"; shift ;;
            --self-test) action="self-test"; shift ;;
            -h|--help) usage; return 0 ;;
            *) printf 'unknown arg: %s\n' "$1"; usage >&2; return 3 ;;
        esac
    done
    case "$action" in
        check) check_installed; return "$?" ;;
        verify) verify_managed; return "$?" ;;
        uninstall) uninstall_managed; return "$?" ;;
        self-test) self_test; return "$?" ;;
        apply)
            if [ "$from_source" -eq 1 ] && [ -n "$binary_path" ]; then
                printf 'use either --from-source or --binary, not both\n'
                return 3
            fi
            if [ -n "$binary_path" ]; then
                install_binary_file "$binary_path"
                return "$?"
            fi
            if [ "$from_source" -eq 1 ]; then
                apply_source
                return "$?"
            fi
            apply_release
            return "$?"
            ;;
    esac
    usage >&2
    return 3
}

main "$@"
