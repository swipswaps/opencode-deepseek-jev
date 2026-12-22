#!/usr/bin/env bash
# net-fix-fleet.sh — one command for both hosts.
#   sudo maint net-fix-fleet --apply    # server (local) + client via remote-run
#   maint net-fix-fleet --plan          # read-only on both
#   sudo maint net-fix-fleet --rollback-local DIR --rollback-client DIR
#
# It runs scripts/maintenance/net-fix.sh locally (server role) and stages/runs
# the same script on the client (10.100.0.1) over SSH, then verifies both.
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
# Elevate BEFORE parsing so the re-exec keeps --apply/--rollback-*.
case "${1:-}" in
    --apply|--rollback-local|--rollback-client)
        if [ "$(id -u)" -ne 0 ]; then
            exec sudo bash "$(readlink -f "$0")" "$@"
        fi
        ;;
esac
CLIENT=10.100.0.1
MODE=plan
RB_LOCAL=""
RB_CLIENT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --plan) MODE=plan; shift ;;
        --apply) MODE=apply; shift ;;
        --self-test) MODE=selftest; shift ;;
        --client) CLIENT="${2:-10.100.0.1}"; shift 2 ;;
        --rollback-local) RB_LOCAL="${2:-}"; MODE=rollback; shift 2 ;;
        --rollback-client) RB_CLIENT="${2:-}"; MODE=rollback; shift 2 ;;
        *) shift ;;
    esac
done
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
say() { printf '[%s] %s\n' "$(ts)" "$*"; }
die() { printf '[%s] FATAL: %s\n' "$(ts)" "$*" >&2; exit 2; }
as_owner() { if [ "$(id -u)" -eq 0 ]; then runuser -u owner -- "$@"; else "$@"; fi; }
NF="$REPO/scripts/maintenance/net-fix.sh"
[ -f "$NF" ] || die "missing $NF"
BK="$REPO/data/observability/net-fix-fleet/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BK" || die "cannot create $BK"
exec > >(tee -a "$BK/fleet.log") 2>&1

printf '=== net-fix-fleet %s mode=%s client=%s ===\n' "$(ts)" "$MODE" "$CLIENT"

case "$MODE" in
    selftest)
        bash -n "$NF" || die "net-fix syntax"
        as_owner bash -n "$REPO/scripts/remote-run.sh" || die "remote-run syntax"
        say "net-fix-fleet: self-test PASS"
        exit 0
        ;;
    rollback)
        [ -n "$RB_LOCAL" ] && { say "local rollback $RB_LOCAL"; bash "$NF" --rollback "$RB_LOCAL" || die "local rollback failed"; }
        [ -n "$RB_CLIENT" ] && { say "client rollback $RB_CLIENT"; as_owner ssh -o BatchMode=yes "owner@$CLIENT" "sudo -n bash /tmp/net-fix.sh --rollback '$RB_CLIENT'" || die "client rollback failed"; }
        say "rollback complete"
        exit 0
        ;;
esac

if [ "$MODE" = plan ]; then
    say "== local (server) plan =="
    bash "$NF" --plan || die "local plan failed"
    say "== client plan =="
    as_owner bash "$REPO/scripts/remote-run.sh" --host "$CLIENT" \
        --script "$NF" --dest /tmp/net-fix.sh -- --plan || die "client plan failed"
    say "result: PLAN (no changes)"
    exit 0
fi

say "== local (server) apply =="
bash "$NF" --apply || die "local apply failed"
say "== client apply (remote-run) =="
as_owner bash "$REPO/scripts/remote-run.sh" --host "$CLIENT" \
    --script "$NF" --dest /tmp/net-fix.sh -- --apply || die "client apply failed"

say "== verify: server =="
if grep -q 'tailscale0|nebula0|ygg0' /etc/NetworkManager/dispatcher.d/50-mesh-recover 2>&1; then
    say "PASS dispatcher tunnel/empty filter"
else
    say "FAIL dispatcher filter missing"
fi
trig="$(journalctl -t mesh-dispatcher --since '-5 min' --no-pager 2>&1 | grep -c 'trigger from')"
say "dispatcher triggers last 5m: $trig"

say "== verify: client =="
as_owner ssh -o BatchMode=yes "owner@$CLIENT" 'bash -s' <<'EOF' 2>&1
IF="$(nmcli -t -f DEVICE,TYPE,STATE device 2>&1 | awk -F: '$2=="wifi" && $3=="connected"{print $1; exit}')"
CONN="$(nmcli -t -f DEVICE,CONNECTION device 2>&1 | awk -F: -v d="$IF" '$1==d{print $2; exit}')"
v6="$(nmcli -g ipv6.method connection show "$CONN" 2>&1)"
g6="$(ip -6 addr show "$IF" 2>&1 | grep -cE 'inet6 (fde5|2606)')"
shred="$(systemctl is-enabled mesh-onboard-shred.timer 2>&1)"
mon="$(systemctl is-active wifi-monitor.service 2>&1)"
disc="$(journalctl -u NetworkManager --since '-5 min' --no-pager 2>&1 | grep -c 'completed -> disconnected')"
printf 'if=%s conn=%s ipv6=%s global6=%s shred=%s monitor=%s disconnects5m=%s\n' "$IF" "$CONN" "$v6" "$g6" "$shred" "$mon" "$disc"
EOF

say "result: APPLIED (backup/log: $BK)"
