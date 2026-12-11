#!/usr/bin/env bash
# diagnose-client-scroll.sh — run IN the terminal whose scrollback is stuck.
# Saves a timestamped log and, by default, emits the alternate-screen/mouse
# reset. If scrollback above the prompt becomes reachable, the cause was a
# stuck alternate screen (a TUI that exited without ?1049l).
#
#   bash diagnose-client-scroll.sh            # diagnose + fix + log
#   bash diagnose-client-scroll.sh --no-fix   # diagnose only
set -u
FIX=1
for a in "$@"; do [ "$a" = "--no-fix" ] && FIX=0; done
LOG="$HOME/scroll-diag-$(date +%Y%m%d-%H%M%S).log"
STDOUT_IS_TTY=0
[ -t 1 ] && STDOUT_IS_TTY=1
exec > >(tee -a "$LOG") 2>&1
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && [ -S "/run/user/$(id -u)/bus" ]; then
    export DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus"
fi

printf '== scroll diagnosis %s ==\n' "$(date -Is)"
printf 'log: %s\n' "$LOG"
printf 'user=%s host=%s tty=%s\n' "$(id -un)" "$(hostname)" "$(tty 2>&1)"
printf 'TERM=%s VTE_VERSION=%s COLORTERM=%s XDG_SESSION_TYPE=%s DISPLAY=%s WAYLAND_DISPLAY=%s\n' \
    "$TERM" "${VTE_VERSION:-}" "${COLORTERM:-}" "${XDG_SESSION_TYPE:-}" "${DISPLAY:-}" "${WAYLAND_DISPLAY:-}"
printf 'TMUX=%s STY=%s KITTY_WINDOW_ID=%s WEZTERM_PANE=%s ALACRITTY_SOCKET=%s\n' \
    "${TMUX:-<unset>}" "${STY:-<unset>}" "${KITTY_WINDOW_ID:-}" "${WEZTERM_PANE:-}" "${ALACRITTY_SOCKET:-}"

if [ "$STDOUT_IS_TTY" = "0" ] || [ "${TERM:-}" = "dumb" ]; then
    printf 'WARNING: stdout is not a tty (TERM=%s, tty=%s); the reset may not reach a terminal.\n' "${TERM:-}" "$(tty 2>&1)"
fi

printf '\n== terminal / tui processes ==\n'
ps -u "$(id -u)" -o pid,ppid,tty,comm,args 2>&1 \
    | grep -Ei 'xfce4-terminal|gnome-terminal|tilix|kitty|alacritty|wezterm|konsole|xterm|tmux|screen|opencode|less|htop|vim' \
    | grep -v grep

printf '\n== smcup/rmcup for %s ==\n' "$TERM"
printf 'smcup='; tput smcup 2>&1 | od -An -tx1 | head -1
printf 'rmcup='; tput rmcup 2>&1 | od -An -tx1 | head -1

printf '\n== scrollback settings ==\n'
if command -v xfconf-query >/dev/null; then
    for p in /misc-scrollback-unlimited /misc-scrollback-lines /scrolling-unlimited; do
        printf 'xfce4-terminal %-28s ' "$p"
        xfconf-query -c xfce4-terminal -p "$p" 2>&1
    done
fi
if command -v gsettings >/dev/null; then
    for k in scrollback-unlimited scrollback-lines; do
        printf 'gnome %-22s ' "$k"
        gsettings get org.gnome.Terminal.Legacy.Settings "$k" 2>&1
    done
fi
for f in "$HOME/.config/kitty/kitty.conf" "$HOME/.config/alacritty/alacritty.toml" \
         "$HOME/.config/alacritty/alacritty.yml" "$HOME/.config/wezterm/wezterm.lua" \
         "$HOME/.config/xfce4/terminal/terminalrc"; do
    [ -f "$f" ] && { printf '%s\n' "-- $f"; grep -inE 'scrollback|scroll' "$f" 2>&1 | head; }
done

printf '\n== bash terminal-mode config ==\n'
grep -nE '1049|\[3J|smcup|rmcup|tput|tui-guard|__reset_term_modes|PROMPT_COMMAND' "$HOME/.bashrc" 2>&1 | head -20

printf '\n== stty ==\n'
stty -a 2>&1 | head -2

if [ "$FIX" = "1" ]; then
    printf '\n== applying reset: exit alternate screen + mouse/focus off ==\n'
    printf '\033[?9l\033[?1000l\033[?1001l\033[?1002l\033[?1003l\033[?1005l\033[?1006l\033[?1015l\033[?1016l\033[?1004l\033[?1049l\033[?47l\033[?1047l'
    printf '\nIf scrollback above this prompt works now, the cause was a stuck alternate screen.\n'
else
    printf '\n(diagnose only; re-run without --no-fix to apply the reset)\n'
fi
printf '\nlog saved: %s\n' "$LOG"
