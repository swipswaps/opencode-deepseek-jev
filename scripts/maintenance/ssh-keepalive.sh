#!/usr/bin/env bash
# Run on the SSH CLIENT (the machine you ssh FROM, e.g. 10.100.0.1 — NOT ws24).
# Adds a keepalive block for ws24 so a busy host doesn't trip the 90s default
# (ServerAliveInterval 30 x ServerAliveCountMax 3 = 90s -> "Timeout, server not responding").
set -u
CFG="${HOME}/.ssh/config"
KEY="# ws24 keepalive (maint)"
mkdir -p "${HOME}/.ssh"; chmod 700 "${HOME}/.ssh"
touch "$CFG"; chmod 600 "$CFG"
if grep -qF "$KEY" "$CFG"; then echo "already present: $CFG"; exit 0; fi
printf '%s\n' "$KEY" 'Host 10.100.0.24 192.168.4.20 ws24' \
    '    ServerAliveInterval 30' '    ServerAliveCountMax 10' '    TCPKeepAlive yes' >> "$CFG"
echo "added ws24 keepalive (ServerAlive 30, CountMax 10 = 300s, TCPKeepAlive) to $CFG"
