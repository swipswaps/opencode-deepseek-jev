#!/usr/bin/env bash
# remote-hardening-entry.sh — install staged hardening scripts into /opt kit and apply.
set -u
IFS=$' \t\n'
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIT="${KIT_ROOT:-/opt/opencode-deepseek-jev}"

if [ -d "$KIT" ]; then
    install -d -m 0755 "$KIT/scripts/maintenance"
    for f in nebula-transport.py mesh-firewall.py docker-port-policy.sh peer-health.py ssh-harden.py apply-mesh-hardening.py nebula-lighthouse-endpoints.py; do
        if [ -f "$HERE/$f" ]; then
            install -m 0755 "$HERE/$f" "$KIT/scripts/maintenance/$f"
            printf '[remote-hardening] installed %s\n' "$KIT/scripts/maintenance/$f"
        fi
    done
fi
if systemctl is-active --quiet peer-health.timer; then
    systemctl stop peer-health.timer
fi
if [ -n "${LIGHTHOUSE_ENDPOINTS:-}" ] && [ -f "$HERE/nebula-lighthouse-endpoints.py" ]; then
    /usr/bin/python3 "$HERE/nebula-lighthouse-endpoints.py" --apply --endpoints "$LIGHTHOUSE_ENDPOINTS"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi
fi
/usr/bin/python3 "$HERE/apply-mesh-hardening.py" "$@"
rc=$?
state_file="${HARDENING_STATE:-/var/lib/syswatch/hardening.json}"
if [ -f "$state_file" ] && [ "$state_file" != "/var/lib/syswatch/hardening.json" ]; then
    install -d -m 0755 /var/lib/syswatch
    install -m 0644 "$state_file" /var/lib/syswatch/hardening.json
fi
exit "$rc"
