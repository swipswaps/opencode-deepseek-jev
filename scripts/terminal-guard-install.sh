#!/usr/bin/env bash
# terminal-guard-install.sh — install/upgrade the ~/.bashrc TUI guard.
#
# v2 adds alternate-screen exit (?1049l/?47l/?1047l) to the mouse/focus reset.
# That is what restores main-screen scrollback after a TUI (opencode, less,
# htop, vim) leaves the terminal on the alternate screen, which v1 missed.
#
#   bash scripts/terminal-guard-install.sh            # install/upgrade
#   bash scripts/terminal-guard-install.sh --check    # exit 0 if v2 present
#   BASHRC=/path/.bashrc bash scripts/terminal-guard-install.sh
set -u
MODE=install
for a in "$@"; do [ "$a" = "--check" ] && MODE=check; done
BRC="${BASHRC:-$HOME/.bashrc}"
MARK='tui-guard:v2'

if [ "$MODE" = check ]; then
    if grep -q "$MARK" "$BRC" 2>&1 && grep -q '1049l' "$BRC" 2>&1; then
        printf 'tui-guard v2 present in %s\n' "$BRC"
        exit 0
    fi
    printf 'tui-guard v2 missing (or no 1049l) in %s; run this installer\n' "$BRC" >&2
    exit 2
fi

[ -f "$BRC" ] || { printf 'no %s\n' "$BRC" >&2; exit 2; }
if grep -q "$MARK" "$BRC" && grep -q '1049l' "$BRC"; then
    printf 'already installed in %s\n' "$BRC"
    exit 0
fi

cp -a "$BRC" "$BRC.bak.$(date +%Y%m%d-%H%M%S)" || exit 2
cat >> "$BRC" <<'BLOCK'

# tui-guard:v2 — managed by terminal-guard-install.sh; delete this block to remove
# v2 adds alternate-screen exit so a TUI that leaves ?1049h/?47h on cannot hide
# the main-screen scrollback. This later definition overrides the v1 block.
__reset_term_modes() {
    printf '\033[?9l\033[?1000l\033[?1001l\033[?1002l\033[?1003l\033[?1005l\033[?1006l\033[?1015l\033[?1016l\033[?1004l\033[?1049l\033[?47l\033[?1047l'
}
case $- in *i*) __reset_term_modes ;; esac
__tui_guard() {
    local __c="$1"; shift
    command "$__c" "$@"
    local __rc=$?
    __reset_term_modes
    return "$__rc"
}
if command -v opencode >/dev/null; then opencode() { __tui_guard opencode "$@"; }; fi
if command -v htop >/dev/null; then htop() { __tui_guard htop "$@"; }; fi
if command -v vim >/dev/null; then vim() { __tui_guard vim "$@"; }; fi
if command -v less >/dev/null; then less() { __tui_guard less "$@"; }; fi
if command -v top >/dev/null; then top() { __tui_guard top "$@"; }; fi
if command -v watch >/dev/null; then watch() { __tui_guard watch "$@"; }; fi
BLOCK

if bash -n "$BRC"; then
    printf 'installed %s into %s (backup alongside)\n' "$MARK" "$BRC"
else
    printf 'ERROR: %s failed bash -n after edit; restore the .bak file\n' "$BRC" >&2
    exit 2
fi
