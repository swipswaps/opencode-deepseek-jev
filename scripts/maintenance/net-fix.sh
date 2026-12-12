#!/usr/bin/env bash
# net-fix.sh — apply the confirmed network fixes, with backups and rollback.
#
#   maint net-fix                 # plan (read-only)
#   sudo maint net-fix --apply    # client: monitor hysteresis + IPv6 off + shred timer off
#                                 # server: dispatcher ignores tunnel/empty interfaces
#   sudo maint net-fix --rollback /var/tmp/net-fix-<ts>
#
# Client role (wifi-monitor.service / wifi_monitor_daemon.sh):
#   - heal only on consecutive real failures; never `nmcli device connect` a
#     connected link; auth events are telemetry, not a failure trigger
#   - ipv6.method=disabled (matches the Applet), ignore auto DNS
#   - disable mesh-onboard-shred.timer (onboarding receipts are empty)
# Server role (/etc/NetworkManager/dispatcher.d/50-mesh-recover):
#   - ignore ""|tun*|tailscale0|nebula0|ygg0|wg*; keep the 60s timer as backstop
set -u
REPO=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
# Elevate BEFORE parsing: the re-exec must keep its arguments.
case "${1:-}" in
    --apply|--rollback)
        if [ "$(id -u)" -ne 0 ]; then
            exec sudo bash "$(readlink -f "$0")" "$@"
        fi
        ;;
esac
MODE=plan
ROLLBACK=""
while [ $# -gt 0 ]; do
    case "$1" in
        --plan) MODE=plan; shift ;;
        --apply) MODE=apply; shift ;;
        --rollback) ROLLBACK="${2:-}"; MODE=rollback; shift 2 ;;
        --self-test) MODE=selftest; shift ;;
        *) shift ;;
    esac
done
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
say() { printf '[%s] %s\n' "$(ts)" "$*"; }
die() { printf '[%s] FATAL: %s\n' "$(ts)" "$*" >&2; exit 2; }

if [ "$MODE" = selftest ]; then
    bash -n "$0" || exit 2
    say "net-fix: self-test PASS"
    exit 0
fi

OHOME="$(getent passwd owner 2>&1 | cut -d: -f6)"
[ -n "$OHOME" ] || OHOME=/home/owner
MON=""
for f in "$OHOME"/Documents/*/repo/wifi_monitor_daemon.sh; do
    [ -f "$f" ] && { MON="$f"; break; }
done
DISP=/etc/NetworkManager/dispatcher.d/50-mesh-recover
BK="/var/tmp/net-fix-$(date +%Y%m%d-%H%M%S)"
is_client=0; [ -n "$MON" ] && is_client=1
is_server=0; [ -f "$DISP" ] && is_server=1

if [ "$MODE" = rollback ]; then
    [ -n "$ROLLBACK" ] && [ -d "$ROLLBACK" ] || die "rollback: pass a /var/tmp/net-fix-<ts> dir"
    [ -x "$ROLLBACK/rollback.sh" ] || die "no $ROLLBACK/rollback.sh"
    exec bash "$ROLLBACK/rollback.sh"
fi

printf '=== net-fix %s mode=%s host=%s client=%s server=%s ===\n' \
    "$(ts)" "$MODE" "$(hostname)" "$is_client" "$is_server"
printf 'monitor: %s\ndispatcher: %s\nbackup: %s\n' "${MON:-<none>}" "$DISP" "$BK"

IF=""; CONN=""
if command -v nmcli >/dev/null; then
    IF="$(nmcli -t -f DEVICE,TYPE,STATE device 2>&1 | awk -F: '$2=="wifi" && $3=="connected"{print $1; exit}')"
    [ -n "$IF" ] && CONN="$(nmcli -t -f DEVICE,CONNECTION device 2>&1 | awk -F: -v d="$IF" '$1==d{print $2; exit}')"
fi
SECOND="$(nmcli -t -f DEVICE,TYPE device 2>&1 | awk -F: -v p="$IF" '$2=="wifi" && $1!=p{print $1; exit}')"
UNIT="$(systemctl show -p FragmentPath --value wifi-monitor.service 2>&1)"
[ -n "$UNIT" ] || UNIT=/etc/systemd/system/wifi-monitor.service
printf 'wifi: if=%s conn=%s ipv6=%s\n' "${IF:-<none>}" "${CONN:-<none>}" \
    "$([ -n "$CONN" ] && nmcli -g ipv6.method connection show "$CONN" 2>&1 || echo '?')"
printf 'secondary: %s\n' "${SECOND:-<none>}"
printf 'monitor unit: %s\n' "$UNIT"
if [ -f "$UNIT" ]; then grep -E '^ExecStart=' "$UNIT" | head -1; fi
printf 'shred timer: %s\n' "$(systemctl is-enabled mesh-onboard-shred.timer 2>&1)"

if [ "$MODE" = plan ]; then
    printf '\n# proposed\n'
    if [ "$is_client" = "1" ]; then
        printf '  client: patch %s (auth-hit false trigger, no reconnect when connected, threshold 3)\n' "$MON"
        printf '  client: unit %s -> --primary-if %s --secondary-if %s\n' "$UNIT" "${IF:-<if>}" "${SECOND:-<none>}"
        printf '  client: nmcli connection modify %s ipv6.method disabled ipv6.ignore-auto-dns yes; reapply %s\n' "${CONN:-<conn>}" "${IF:-<if>}"
        printf '  client: systemctl disable --now mesh-onboard-shred.timer ; restart wifi-monitor\n'
    fi
    if [ "$is_server" = "1" ]; then
        printf '  server: add tunnel/empty filter to %s (backup first)\n' "$DISP"
    fi
    printf 'result: PLAN (no changes)\n'
    exit 0
fi

mkdir -p "$BK" || die "cannot create $BK"
say "backup dir $BK"

patch_monitor() {
    [ -n "$MON" ] || { say "no monitor script"; return 0; }
    cp -a "$MON" "$BK/$(basename "$MON")" || die "backup monitor failed"
    python3 - "$MON" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
s = s.replace('FAIL_THRESHOLD="${WIFI_MON_FAIL_THRESHOLD:-2}"',
              'FAIL_THRESHOLD="${WIFI_MON_FAIL_THRESHOLD:-3}"')
s = s.replace('''        if check_primary_health && [ "$_auth_hits" -eq 0 ]; then''',
              '''        if check_primary_health; then''')
s = s.replace('''    if command -v nmcli > /dev/null && nmcli -t -f DEVICE device status | grep -q "^${PRIMARY_IF}:"; then
        _cmd="ip link set dev '$PRIMARY_IF' up && nmcli device connect '$PRIMARY_IF'"
    fi''',
'''    if command -v nmcli > /dev/null && nmcli -t -f DEVICE device status | grep -q "^${PRIMARY_IF}:"; then
        _dev_state="$(nmcli -t -f DEVICE,STATE device status | awk -F: -v d="$PRIMARY_IF" '$1==d{print $2}')"
        if [ "$_dev_state" != "connected" ]; then
            _cmd="ip link set dev '$PRIMARY_IF' up && nmcli device connect '$PRIMARY_IF'"
        fi
    fi''')
s = s.replace('healthy auth_hits=0" 1', 'healthy auth_hits=$_auth_hits" 1')
open(p, 'w').write(s)
PY
    bash -n "$MON" || die "monitor syntax check failed; restore $BK/$(basename "$MON")"
    say "patched $MON"
}

patch_unit() {
    [ -n "$IF" ] || { say "no primary iface; skip unit"; return 0; }
    [ -f "$UNIT" ] || { say "no unit $UNIT"; return 0; }
    cp -a "$UNIT" "$BK/wifi-monitor.service" || die "backup unit failed"
    python3 - "$UNIT" "$IF" "$SECOND" <<'PY'
import sys, re
p, iface, sec = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
s = re.sub(r'--primary-if\s+\S+', '--primary-if ' + iface, s)
if sec:
    s = re.sub(r'--secondary-if\s+\S+', '--secondary-if ' + sec, s)
else:
    s = re.sub(r'\s+--secondary-if\s+\S+', '', s)
open(p, 'w').write(s)
PY
    systemctl daemon-reload 2>&1 || say "warn: daemon-reload failed"
    say "patched unit primary=$IF secondary=${SECOND:-<none>}"
}

patch_dispatcher() {
    [ -f "$DISP" ] || return 0
    cp -a "$DISP" "$BK/50-mesh-recover" || die "backup dispatcher failed"
    python3 - "$DISP" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
if 'tailscale0|nebula0|ygg0' not in s:
    s = s.replace('main() {\n',
                  'main() {\n    case "$1" in\n        ""|tailscale0|nebula0|ygg0|tun*|wg*) return 0 ;;\n    esac\n', 1)
    open(p, 'w').write(s)
PY
    bash -n "$DISP" || die "dispatcher syntax check failed; restore $BK/50-mesh-recover"
    say "patched $DISP"
}

old_method=""
shred_was=""
if [ "$is_client" = "1" ]; then
    patch_monitor
    patch_unit
    if [ -n "$CONN" ]; then
        old_method="$(nmcli -g ipv6.method connection show "$CONN" 2>&1)"
        printf '%s\n' "$old_method" > "$BK/ipv6.method.before"
        nmcli connection modify "$CONN" ipv6.method disabled ipv6.ignore-auto-dns yes 2>&1 || die "ipv6 modify failed"
        if [ -n "$IF" ]; then nmcli device reapply "$IF" 2>&1 || say "warn: reapply failed"; fi
        say "ipv6 disabled on $CONN (was $old_method)"
    fi
    if systemctl list-unit-files 2>&1 | grep -q '^mesh-onboard-shred.timer'; then
        shred_was="$(systemctl is-enabled mesh-onboard-shred.timer 2>&1)"
        printf '%s\n' "$shred_was" > "$BK/shred.before"
        systemctl disable --now mesh-onboard-shred.timer 2>&1 || say "warn: shred timer disable failed"
        say "mesh-onboard-shred.timer disabled (was $shred_was)"
    fi
    systemctl restart wifi-monitor.service 2>&1 || say "warn: monitor restart failed"
    say "wifi-monitor: $(systemctl is-active wifi-monitor.service 2>&1)"
fi
if [ "$is_server" = "1" ]; then
    patch_dispatcher
fi

cat > "$BK/rollback.sh" <<EOF
#!/usr/bin/env bash
set -u
[ -f "$BK/$(basename "$MON")" ] && cp -a "$BK/$(basename "$MON")" "$MON"
[ -f "$BK/50-mesh-recover" ] && cp -a "$BK/50-mesh-recover" "$DISP"
[ -f "$BK/wifi-monitor.service" ] && cp -a "$BK/wifi-monitor.service" "$UNIT"
systemctl daemon-reload 2>&1 || true
if [ -n "$CONN" ] && [ -f "$BK/ipv6.method.before" ]; then
    nmcli connection modify "$CONN" ipv6.method "\$(cat "$BK/ipv6.method.before")"
    [ -n "$IF" ] && nmcli device reapply "$IF"
fi
if [ -f "$BK/shred.before" ] && [ "\$(cat "$BK/shred.before")" = "enabled" ]; then
    systemctl enable --now mesh-onboard-shred.timer
fi
systemctl restart wifi-monitor.service 2>&1 || true
echo "rolled back from $BK"
EOF
chmod +x "$BK/rollback.sh"
say "rollback: sudo bash $BK/rollback.sh"
printf 'result: APPLIED\nbackup: %s\n' "$BK"
