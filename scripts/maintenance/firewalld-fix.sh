#!/usr/bin/env bash
# firewalld-fix.sh — durable fix for the boot-time firewalld timeout caused by
# Docker iptables/ip6tables chain cleanup (-w10 xtables-lock waits) exceeding
# TimeoutStartUSec=45s. Options: disable firewalld (Docker owns iptables) or
# order firewalld after docker.service. Reversible.
#
#   maint firewalld --plan          # diagnostics + options (read-only)
#   sudo maint firewalld --disable  # durable: systemctl disable --now firewalld
#   sudo maint firewalld --after-docker  # durable: firewalld starts after docker
#   sudo maint firewalld --revert   # remove the drop-in and re-enable firewalld
set -u
MODE=plan
case "${1:-}" in
    ""|--plan) MODE=plan ;;
    --disable) MODE=disable ;;
    --after-docker) MODE=after ;;
    --revert) MODE=revert ;;
    --status) MODE=status ;;
    --deep) MODE=deep ;;
    -h|--help) head -12 "$0"; exit 0 ;;
    *) printf 'unknown: %s\n' "$1" >&2; exit 2 ;;
esac
case "$MODE" in
    plan|status) ;;
    *) [ "$(id -u)" -eq 0 ] || exec sudo bash "$(readlink -f "$0")" "$@" ;;
esac
DROPIN=/etc/systemd/system/firewalld.service.d/after-docker.conf

diag() {
    printf '$ iptables --version\n'; iptables --version 2>&1
    printf '$ ip6tables --version\n'; ip6tables --version 2>&1
    printf '$ update-alternatives --display iptables\n'; update-alternatives --display iptables 2>&1 | head -6
    printf '$ systemctl cat firewalld\n'; systemctl cat firewalld 2>&1
    printf '$ systemctl show firewalld -p After -p Requires -p Wants\n'; systemctl show firewalld -p After -p Requires -p Wants 2>&1
    printf '$ systemctl show firewalld -p ActiveState -p Result -p ExecMainStatus -p TimeoutStartUSec\n'; systemctl show firewalld -p ActiveState -p Result -p ExecMainStatus -p TimeoutStartUSec 2>&1
    printf '$ journalctl -u firewalld -n 12 -o short-iso\n'; journalctl -u firewalld -n 12 --no-pager -o short-iso 2>&1
    printf '$ docker info | grep -i iptables\n'; timeout 15 docker info 2>&1 | grep -i iptables | head -3
}

if [ "$MODE" = plan ] || [ "$MODE" = status ]; then
    diag
    printf '\nOPTIONS (root):\n'
    printf '  --disable      durable: systemctl disable --now firewalld (Docker owns iptables; loses host firewall)\n'
    printf '  --after-docker durable: firewalld starts after docker.service so the chains exist and the lock is free\n'
    printf '  --revert       remove the drop-in and re-enable firewalld\n'
    [ "$MODE" = status ] && { systemctl is-enabled firewalld 2>&1; systemctl is-active firewalld 2>&1; ls -l "$DROPIN" 2>&1; }
    exit 0
fi

if [ "$MODE" = deep ]; then
    printf '$ systemctl cat firewalld\n'; systemctl cat firewalld 2>&1
    printf '$ systemctl show firewalld -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts -p TimeoutStartUSec -p ExecMainStartTimestamp -p ActiveEnterTimestamp -p ExecMainExitTimestamp\n'; systemctl show firewalld -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts -p TimeoutStartUSec -p ExecMainStartTimestamp -p ActiveEnterTimestamp -p ExecMainExitTimestamp 2>&1
    printf '$ systemctl show firewalld -p After -p Requires -p Wants\n'; systemctl show firewalld -p After -p Requires -p Wants 2>&1
    printf '$ systemctl show docker -p ActiveState -p ExecMainStartTimestamp\n'; systemctl show docker -p ActiveState -p ExecMainStartTimestamp 2>&1
    printf '$ firewall-cmd --state\n'; firewall-cmd --state 2>&1
    printf '$ firewall-cmd --get-default-zone\n'; firewall-cmd --get-default-zone 2>&1
    printf '$ firewall-cmd --get-active-zones\n'; firewall-cmd --get-active-zones 2>&1
    printf '$ firewall-cmd --list-all\n'; firewall-cmd --list-all 2>&1
    printf '$ cat /etc/docker/daemon.json\n'; cat /etc/docker/daemon.json 2>&1
    printf '$ nft list ruleset | head -80\n'; nft list ruleset 2>&1 | head -80
    printf '$ iptables -S DOCKER-USER\n'; iptables -S DOCKER-USER 2>&1
    printf '$ journalctl -b -u firewalld -n 30 -o short-iso\n'; journalctl -b -u firewalld -n 30 --no-pager -o short-iso 2>&1
    printf '$ systemd-analyze blame | grep -i firewalld\n'; systemd-analyze blame 2>&1 | grep -i firewalld
    printf '$ systemd-analyze\n'; systemd-analyze 2>&1
    exit 0
fi

[ "$(id -u)" -eq 0 ] || { printf 'FATAL: run with sudo\n' >&2; exit 1; }

if [ "$MODE" = disable ]; then
    rm -f "$DROPIN"
    systemctl daemon-reload
    systemctl disable --now firewalld 2>&1
    printf 'firewalld: is-enabled=%s is-active=%s\n' "$(systemctl is-enabled firewalld 2>&1)" "$(systemctl is-active firewalld 2>&1)"
    exit 0
fi

if [ "$MODE" = after ]; then
    mkdir -p "$(dirname "$DROPIN")" || exit 1
    printf '[Unit]\nAfter=docker.service\nWants=docker.service\n' > "$DROPIN"
    systemctl daemon-reload
    systemctl restart firewalld 2>&1
    i=0
    while [ "$i" -lt 60 ]; do
        st=$(systemctl show firewalld -p ActiveState --value 2>&1)
        res=$(systemctl show firewalld -p Result --value 2>&1)
        last=$(journalctl -u firewalld -n 1 --no-pager -o cat 2>&1 | tail -1)
        printf '[%s] wait firewalld %ss state=%s result=%s last=%s\n' "$(date +%H:%M:%S)" "$i" "${st:-?}" "${res:-?}" "${last:-<none>}"
        [ "$st" = active ] && break
        [ "$st" = failed ] && break
        sleep 5; i=$((i + 5))
    done
    systemctl show firewalld -p ActiveState -p Result -p ExecMainStatus -p TimeoutStartUSec 2>&1
    exit 0
fi

if [ "$MODE" = revert ]; then
    rm -f "$DROPIN"
    systemctl daemon-reload
    systemctl enable --now firewalld 2>&1 || printf 'warn: firewalld did not start (boot timeout); disable or investigate\n'
    systemctl is-enabled firewalld 2>&1; systemctl is-active firewalld 2>&1
    exit 0
fi
