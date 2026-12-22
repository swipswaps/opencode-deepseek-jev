#!/usr/bin/env bash
# docker-port-policy.sh — restrict Docker-published admin ports to private networks.
# DOCKER-USER rules are needed because Docker-published ports bypass firewalld INPUT.
# Allowed: Nebula 10.100.0.0/24, Tailscale 100.64.0.0/10, LAN 192.168.4.0/22.

set -u
IFS=$' \t\n'
ALLOW_NETS="10.100.0.0/24 100.64.0.0/10 192.168.4.0/22"
WEB_PORTS="443,4096,5099"
CHAIN="MESH-DOCKER-POLICY"
MODE="${1:---apply}"

say() { printf '[docker-port-policy] %s\n' "$*"; }

apply_family() {
    local cmd="$1" allow_nets="$2" web_ports="$3"
    "$cmd" --version
    if [ "$cmd" = "iptables" ]; then
        if "$cmd" -S DOCKER-USER | grep -q -- "^-N DOCKER-USER"; then
            :
        else
            say "$cmd DOCKER-USER missing (docker not started?)"
            return 1
        fi
    else
        if "$cmd" -S DOCKER-USER | grep -q -- "^-N DOCKER-USER"; then
            :
        else
            say "$cmd DOCKER-USER missing (docker ip6tables disabled?)"
            return 0
        fi
    fi
    if "$cmd" -S "$CHAIN" | grep -q -- "^-N $CHAIN"; then
        "$cmd" -F "$CHAIN"
    else
        "$cmd" -N "$CHAIN"
    fi
    "$cmd" -A "$CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
    if [ -n "$allow_nets" ]; then
        local net
        for net in $allow_nets; do
            "$cmd" -A "$CHAIN" -s "$net" -p tcp -m multiport --dports "$web_ports" -j RETURN
        done
    fi
    "$cmd" -A "$CHAIN" -p tcp -m multiport --dports "$web_ports" -j DROP
    "$cmd" -A "$CHAIN" -p tcp --dport 9090 -j DROP
    if "$cmd" -S DOCKER-USER | grep -q -- "-j $CHAIN"; then
        :
    else
        "$cmd" -I DOCKER-USER 1 -j "$CHAIN"
    fi
}

remove_family() {
    local cmd="$1"
    if "$cmd" -S DOCKER-USER | grep -q -- "-j $CHAIN"; then
        "$cmd" -D DOCKER-USER -j "$CHAIN"
    fi
    if "$cmd" -S "$CHAIN" | grep -q -- "^-N $CHAIN"; then
        "$cmd" -F "$CHAIN"
        "$cmd" -X "$CHAIN"
    fi
}

status_family() {
    local cmd="$1"
    "$cmd" -S DOCKER-USER | grep -- "$CHAIN"
    "$cmd" -S "$CHAIN"
}

main() {
    case "$MODE" in
        --apply)
            apply_family iptables "$ALLOW_NETS" "$WEB_PORTS"
            rc1=$?
            apply_family ip6tables "" "$WEB_PORTS"
            rc2=$?
            say "applied chain=$CHAIN allow_v4=$ALLOW_NETS web_ports=$WEB_PORTS drop_9090=yes rc4=$rc1 rc6=$rc2"
            [ "$rc1" -eq 0 ] || return 1
            ;;
        --remove)
            remove_family iptables
            remove_family ip6tables
            say "removed chain=$CHAIN"
            ;;
        --status)
            status_family iptables
            status_family ip6tables
            ;;
        --self-test)
            printf 'PASS docker-port-policy shell parses\n'
            ;;
        *)
            printf 'usage: %s [--apply|--remove|--status|--self-test]\n' "$0"
            return 2
            ;;
    esac
}

main "$@"
