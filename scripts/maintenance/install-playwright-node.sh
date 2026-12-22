#!/usr/bin/env bash
# install-playwright-node.sh — install user-local Playwright + Chromium.
# No root required; idempotent. Used for dashboard tests from every node.

set -u
IFS=$' \t\n'
PYTHON_BIN="${PYTHON:-python3}"
VENV_DIR="${PLAYWRIGHT_VENV:-$HOME/.venvs/browser}"

say() { printf '[playwright-node] %s\n' "$*"; }

main() {
    local rc
    if ! command -v "$PYTHON_BIN"; then
        say "FAIL: $PYTHON_BIN not found"
        return 1
    fi
    say "python=$("$PYTHON_BIN" --version 2>&1) venv=$VENV_DIR"
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        "$PYTHON_BIN" -m venv "$VENV_DIR"
        rc=$?
        if [ "$rc" -ne 0 ]; then
            say "FAIL: venv creation rc=$rc"
            return 1
        fi
        say "created venv"
    else
        say "venv already present"
    fi
    "$VENV_DIR/bin/python" -m pip --version
    if "$VENV_DIR/bin/python" -c 'import playwright' >/dev/null 2>&1; then
        say "playwright python package already present"
    else
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --upgrade pip
        rc=$?
        if [ "$rc" -ne 0 ]; then
            say "FAIL: pip upgrade rc=$rc"
            return 1
        fi
        "$VENV_DIR/bin/python" -m pip install --disable-pip-version-check playwright
        rc=$?
        if [ "$rc" -ne 0 ]; then
            say "FAIL: playwright install rc=$rc"
            return 1
        fi
    fi
    "$VENV_DIR/bin/python" -m playwright install chromium
    rc=$?
    if [ "$rc" -ne 0 ]; then
        say "FAIL: chromium install rc=$rc"
        return 1
    fi
    "$VENV_DIR/bin/python" - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    b.close()
print("playwright browser launch OK")
PY
    rc=$?
    if [ "$rc" -ne 0 ]; then
        say "FAIL: browser launch rc=$rc"
        return 1
    fi
    say "PASS: $VENV_DIR/bin/python ready"
    return 0
}

main "$@"
