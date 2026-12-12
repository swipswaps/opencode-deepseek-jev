#!/usr/bin/env bash
# stop-mothballed-containers.sh — canonical, reversible control of the project
# stubs that should NOT run at boot. Default is read-only --status.
#
#   ./stop-mothballed-containers.sh --status   # show state + restart policy
#   ./stop-mothballed-containers.sh --stop     # stop the mothballed stubs
#   ./stop-mothballed-containers.sh --start    # start them again
#   ./stop-mothballed-containers.sh --policy-no # restart=no (don't auto-start at boot)
set -u
NAMES="agent-topology-audit-backend agent-topology-caddy-proxy cadvisor dual_plane_gitea_db foil-cfd-site-backend grafana hardened-agent-harness lost-pla-local-editor pulumi-homelab-backend receipts-ocr-postgres tailnet-inspector-api wick-cfd-api"
MODE=status
case "${1:-}" in
    ""|--status) MODE=status ;;
    --stop) MODE=stop ;;
    --start) MODE=start ;;
    --policy-no) MODE=policy ;;
    -h|--help) printf 'usage: %s [--status|--stop|--start|--policy-no]\n' "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac
command -v docker >/dev/null || { printf 'no docker\n' >&2; exit 1; }

for n in $NAMES; do
    line="$(docker inspect -f '{{.State.Status}}|{{.HostConfig.RestartPolicy.Name}}' "$n" 2>&1)"
    status="$(printf '%s' "$line" | cut -d'|' -f1)"
    policy="$(printf '%s' "$line" | cut -d'|' -f2)"
    case "$MODE" in
        status) printf '%-34s %-12s restart=%s\n' "$n" "$status" "$policy" ;;
        stop)   if [ "$status" = "running" ]; then docker stop "$n" >/dev/null && printf 'stopped %s\n' "$n"; else printf 'already stopped %s\n' "$n"; fi ;;
        start)  if [ "$status" != "running" ]; then docker start "$n" >/dev/null && printf 'started %s\n' "$n"; else printf 'already running %s\n' "$n"; fi ;;
        policy) docker update --restart=no "$n" >/dev/null && printf 'restart=no %s\n' "$n" ;;
    esac
done
