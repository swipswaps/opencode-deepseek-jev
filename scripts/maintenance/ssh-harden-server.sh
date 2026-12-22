#!/usr/bin/env bash
# Run on ws24 (self-elevates): server-side keepalive + install mosh-server.
# Complements the client ServerAlive* (the server detects a dead client too).
set -u
[ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "$@"
DROPIN=/etc/ssh/sshd_config.d/99-clientalive.conf
printf '%s\n' 'ClientAliveInterval 30' 'ClientAliveCountMax 6' > "$DROPIN"
if sshd -t; then
    systemctl reload sshd
else
    echo "sshd -t failed; drop-in left at $DROPIN for inspection"; exit 1
fi
if ! command -v mosh-server >/dev/null; then
    dnf install -y mosh || { echo "mosh install failed"; exit 1; }
fi
printf 'server: ClientAlive 30/6; mosh-server=%s; firewalld=%s\n' \
    "$(command -v mosh-server)" "$(systemctl is-active firewalld)"
