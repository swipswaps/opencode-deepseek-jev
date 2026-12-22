#!/usr/bin/env bash
# terminal-guard-install.sh — install/upgrade the ~/.bashrc TUI guard.
#
# v6 fixes cursor homing: DECSTBM (ESC[r) and origin-off (ESC[?6l) move the
# cursor to home, and ESC[?1049l restores a stale saved cursor when no alt
# screen is active. v6 saves/restores the cursor around r/?6l and only exits the
# alternate screen after a TUI, so a prompt advances below existing text.
#
#   bash scripts/terminal-guard-install.sh            # install/upgrade
#   bash scripts/terminal-guard-install.sh --check    # exit 0 if v6 present
#   bash scripts/terminal-guard-install.sh --uninstall
#   BASHRC=/path/.bashrc bash scripts/terminal-guard-install.sh
set -u
MODE=install
for a in "$@"; do
    case "$a" in
        --check) MODE=check ;;
        --uninstall) MODE=uninstall ;;
    esac
done
BRC="${BASHRC:-$HOME/.bashrc}"
MARK='tui-guard:v6'
GUARD_START_RE='^# (--- clear stuck terminal mouse|tui-guard:v[0-9])'

if [ "$MODE" = check ]; then
    if grep -q "$MARK" "$BRC" 2>&1 && grep -q '0337' "$BRC" 2>&1 && grep -q '0338' "$BRC" 2>&1; then
        printf 'tui-guard v6 present in %s\n' "$BRC"
        exit 0
    fi
    printf 'tui-guard v6 missing (or lacks DECSC/DECRC) in %s; run this installer\n' "$BRC" >&2
    exit 2
fi

[ -f "$BRC" ] || { printf 'no %s\n' "$BRC" >&2; exit 2; }

# Remove the old guard section (unmanaged block + every managed v1..vN block).
# The guard is the tail of .bashrc; keep a timestamped backup first.
strip_guard() {
    local start
    start=$(grep -nE "$GUARD_START_RE" "$BRC" 2>&1 | head -1 | cut -d: -f1)
    [ -n "$start" ] || return 0
    head -n $((start - 1)) "$BRC" > "$BRC.tmp.$$" || return 1
    mv "$BRC.tmp.$$" "$BRC"
}

if [ "$MODE" = uninstall ]; then
    cp -a "$BRC" "$BRC.bak.$(date +%Y%m%d-%H%M%S)" || exit 2
    strip_guard || exit 2
    bash -n "$BRC" || { printf 'ERROR: %s failed bash -n after uninstall\n' "$BRC" >&2; exit 2; }
    printf 'removed %s from %s\n' "$MARK" "$BRC"
    exit 0
fi

if grep -q "$MARK" "$BRC" && grep -q '0337' "$BRC" && grep -q '0338' "$BRC"; then
    printf 'already installed in %s\n' "$BRC"
    exit 0
fi

cp -a "$BRC" "$BRC.bak.$(date +%Y%m%d-%H%M%S)" || exit 2
strip_guard || exit 2

cat >> "$BRC" <<'BLOCK'

# tui-guard:v6 — managed by terminal-guard-install.sh; delete this block to remove
# DECSTBM (ESC[r) and DECOM-off (ESC[?6l) home the cursor; ESC[?1049l can also
# restore a stale saved cursor when no alt screen is active. v6 saves/restores
# the cursor (DECSC/DECRC) around r/?6l and only exits the alt screen after a TUI.
__reset_term_modes() {
    printf '\0337'
    printf '\033[?9l\033[?1000l\033[?1001l\033[?1002l\033[?1003l\033[?1005l\033[?1006l\033[?1015l\033[?1016l\033[?1004l'
    printf '\033[4l\033[?7h\033[?25h\033>\033[?1l\033[?2004l'
    printf '\033[r\033[?6l'
    printf '\0338'
    stty sane
}
__exit_alt_screen() { printf '\033[?1049l\033[?47l\033[?1047l'; }
case ";${PROMPT_COMMAND:-};" in
    *";__reset_term_modes;"*) ;;
    *) PROMPT_COMMAND="__reset_term_modes${PROMPT_COMMAND:+; ${PROMPT_COMMAND}}" ;;
esac
case $- in *i*) __reset_term_modes ;; esac
__clear_screen() { printf '\033[2J\033[H'; }
__tui_guard() {
    local __c="$1"; shift
    command "$__c" "$@"
    local __rc=$?
    __exit_alt_screen
    __reset_term_modes
    __clear_screen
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
