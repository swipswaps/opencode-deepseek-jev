#!/usr/bin/env bash
# accton-diag.sh — bounded diagnostic capture for the Accton SMCWUSB-G (zd1211rw).
#
# Run ON the lighthouse as root, ideally via one command from the repo root:
#   ssh 10.100.0.1 'sudo -n bash -s' < scripts/maintenance/accton-diag.sh
#
# It briefly enables the profile (restoring the prior autoconnect/disconnect
# state afterwards), samples `iw dev IFACE station dump` every 200 ms, records
# kernel/wpa events during the window, survey + scan RSSI, and a working-radio
# comparison. Output goes to stdout and /tmp/accton-diag-<ts>.log.
#
# Usage:
#   sudo bash scripts/maintenance/accton-diag.sh [--iface wlp0s20u1]
#        [--profile "belkin2 1"] [--seconds 40] [--interval 0.2] [--out FILE]
#   bash scripts/maintenance/accton-diag.sh --self-test
#
# Constraints: no sed, no 2>/dev/null, no set -e, no rm -rf, printf only,
#   no top-level exit, main() wrapper. No packet capture/payloads.
set -o pipefail

IFACE="wlp0s20u1"
PROFILE="belkin2 1"
SECS=40
INTERVAL="0.2"
OUT=""
CONNECT_PID=""
PREV_AUTO=""
WAS_ACTIVE=0
CHANGED_AUTO=0
STARTED_CONN=0
LOG=""

usage() {
    printf 'usage: %s [--iface IFACE] [--profile NAME] [--seconds N] [--interval S] [--out FILE] [--self-test]\n' "$0"
}

station_fields() {
    grep -E '^[[:space:]]*(signal:|signal avg:|beacon signal avg:|tx bitrate:|tx retries:|tx failed:|beacon loss:|inactive time:)' \
        | awk '{gsub(/[[:space:]]+/," "); sub(/^ /,""); sub(/ $/,""); printf "%s; ", $0}'
}

self_test() {
    local out
    out=$(printf 'Station 24:f3:e3:52:1a:06 (on wlp0s20u1)\n\tsignal:  \t-46 dBm\n\tsignal avg:\t-43 dBm\n\ttx bitrate:\t54.0 MBit/s\n\ttx retries:\t3\n' | station_fields)
    case "$out" in
        *"signal: -46 dBm;"*"tx retries: 3;"*) printf 'PASS station field parse\n' ;;
        *) printf 'FAIL station field parse: %s\n' "$out"; return 1 ;;
    esac
    printf 'result: PASS\n'
    return 0
}

cleanup() {
    if [ -n "$CONNECT_PID" ]; then
        if [ -d "/proc/$CONNECT_PID" ]; then
            kill -TERM "$CONNECT_PID" 2>&1 || true
            wait "$CONNECT_PID" 2>&1 || true
        fi
        CONNECT_PID=""
    fi
    if [ "$CHANGED_AUTO" -eq 1 ] && [ -n "$PREV_AUTO" ]; then
        nmcli connection modify "$PROFILE" connection.autoconnect "$PREV_AUTO" 2>&1 || true
        CHANGED_AUTO=0
    fi
    if [ "$STARTED_CONN" -eq 1 ]; then
        nmcli device disconnect "$IFACE" 2>&1 || true
        STARTED_CONN=0
    fi
}

emit() {
    printf '%s\n' "$*" | tee -a "$LOG"
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --iface) IFACE="${2:-}"; shift 2 ;;
            --profile) PROFILE="${2:-}"; shift 2 ;;
            --seconds) SECS="${2:-}"; shift 2 ;;
            --interval) INTERVAL="${2:-}"; shift 2 ;;
            --out) OUT="${2:-}"; shift 2 ;;
            --self-test) self_test; return $? ;;
            -h|--help) usage; return 0 ;;
            *) printf 'FAIL: unknown argument: %s\n' "$1"; usage; return 2 ;;
        esac
    done
    case "$SECS" in ''|*[!0-9]*) printf 'FAIL: bad seconds: %s\n' "$SECS"; return 2 ;; esac
    if [ "$SECS" -lt 5 ] || [ "$SECS" -gt 600 ]; then
        printf 'FAIL: seconds must be 5..600\n'; return 2
    fi
    case "$INTERVAL" in
        ''|*[!0-9.]*|*.*.*) printf 'FAIL: bad interval: %s\n' "$INTERVAL"; return 2 ;;
    esac
    if [ "$(id -u)" -ne 0 ]; then
        printf 'FAIL: run as root on the lighthouse (sudo); e.g. ssh 10.100.0.1 "sudo -n bash -s" < %s\n' "$0"
        return 2
    fi
    if [ ! -d "/sys/class/net/$IFACE" ]; then
        printf 'FAIL: %s not found on host %s; the Accton is on the lighthouse 10.100.0.1\n' "$IFACE" "$(hostname)"
        return 2
    fi
    if [ -z "$(nmcli -g connection.id connection show "$PROFILE" 2>&1)" ]; then
        printf 'FAIL: profile not found: %s\n' "$PROFILE"
        return 2
    fi
    if ! command -v iw >/dev/null; then
        printf 'FAIL: iw not installed\n'; return 2
    fi
    LOG="${OUT:-/tmp/accton-diag-$(date +%Y%m%dT%H%M%S).log}"
    trap cleanup EXIT INT TERM
    PREV_AUTO="$(nmcli -g connection.autoconnect connection show "$PROFILE" 2>&1)"
    PREV_AUTO="${PREV_AUTO:-no}"
    local state
    state="$(nmcli -g GENERAL.STATE device show "$IFACE" 2>&1)"
    case "$state" in *"(connected)"*) WAS_ACTIVE=1 ;; *) WAS_ACTIVE=0 ;; esac

    emit "=== accton-diag $(date '+%F %T') host=$(hostname) iface=$IFACE profile=$PROFILE seconds=$SECS interval=${INTERVAL}s ==="
    emit "prev_autoconnect=$PREV_AUTO prev_state=$state"
    if [ "$PREV_AUTO" != "yes" ]; then
        nmcli connection modify "$PROFILE" connection.autoconnect yes 2>&1 | tee -a "$LOG"
        CHANGED_AUTO=1
    fi
    if [ "$WAS_ACTIVE" -eq 0 ] && [ "$STARTED_CONN" -eq 0 ]; then
        local connlog="${LOG%.log}.connect.log"
        nmcli connection up "$PROFILE" ifname "$IFACE" > "$connlog" 2>&1 &
        CONNECT_PID=$!
        STARTED_CONN=1
        emit "connect attempt pid=$CONNECT_PID log=$connlog"
    fi

    local start_iso start_epoch end_epoch now oper station fields first_full=0 samples=0
    start_iso="$(date '+%Y-%m-%d %H:%M:%S')"
    start_epoch="$(date +%s)"
    end_epoch=$((start_epoch + SECS))
    while [ "$(date +%s)" -lt "$end_epoch" ]; do
        now="$(date '+%T')"
        oper="$(cat "/sys/class/net/$IFACE/operstate" 2>&1)"
        station="$(iw dev "$IFACE" station dump 2>&1)"
        fields="$(printf '%s\n' "$station" | station_fields)"
        samples=$((samples + 1))
        if [ -z "$fields" ]; then
            emit "$now oper=$oper station=none"
        else
            emit "$now oper=$oper $fields"
            if [ "$first_full" -eq 0 ]; then
                emit "--- first full station dump ---"
                printf '%s\n' "$station" | tee -a "$LOG"
                first_full=1
            fi
        fi
        sleep "$INTERVAL"
    done

    emit "--- kernel/wpa/NetworkManager events in window ---"
    local klog wlog assoc lowack
    klog="$(journalctl -k --since "$start_iso" --no-pager 2>&1 | grep -E "$IFACE" || true)"
    wlog="$(journalctl -u wpa_supplicant -u NetworkManager --since "$start_iso" --no-pager 2>&1 | grep -E "$IFACE" || true)"
    printf '%s\n' "$klog" | tee -a "$LOG"
    printf '%s\n' "$wlog" | tee -a "$LOG"
    assoc="$(printf '%s\n' "$klog" | grep -c "$IFACE: associated" || true)"
    lowack="$(printf '%s\n' "$klog" | grep -c "$IFACE.*DISASSOC_LOW_ACK" || true)"

    emit "--- survey dump ---"
    iw dev "$IFACE" survey dump 2>&1 | tee -a "$LOG"
    emit "--- scan result for 24:f3:e3:52:1a:06 (belkin2) ---"
    local scanout
    scanout="$(iw dev "$IFACE" scan 2>&1)"
    printf '%s\n' "$scanout" >> "$LOG"
    printf '%s\n' "$scanout" | grep -A14 -B1 '24:f3:e3:52:1a:06' | head -n 40 | tee -a "$LOG"
    if [ -d /sys/class/net/wlp2s0b1 ]; then
        emit "--- comparison wlp2s0b1 station fields ---"
        local b43
        b43="$(iw dev wlp2s0b1 station dump 2>&1 | station_fields)"
        [ -n "$b43" ] && emit "$b43"
    fi
    emit "--- summary ---"
    emit "samples=$samples first_signal_sample_seen=$first_full window_assoc=$assoc window_low_ack_disassoc=$lowack"
    emit "log=$LOG"
    cleanup
    return 0
}

main "$@"
