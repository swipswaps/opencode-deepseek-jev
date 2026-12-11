#!/usr/bin/env bash
# boot-tune.sh — reduce measured boot cost. Plan by default; --apply changes state.
#
#   maint boot-tune                          # read-only plan
#   sudo maint boot-tune --apply             # disable dnf-makecache timer; prune docker build cache + unused networks
#   sudo maint boot-tune --apply --akmods             # drop the 1m22 akmods.service from boot (prebuild instead)
#   sudo maint boot-tune --apply --journal=cap        # keep recent logs, cap at 64M (cuts the 45 s flush)
#   sudo maint boot-tune --apply --journal=volatile   # stop the flush entirely (LOSS: no logs across reboot)
#
# Causes this addresses (see `maint boot-report`):
#   dnf-makecache  ~1m30  -> disabled timer
#   dockerd 4m49          -> prune 986 build-cache entries / unused networks (fewer endpoint retries)
#   journal-flush 45 s    -> optional volatile journal (default: left unchanged)
set -u
MODE=plan
JOURNAL=keep
AKMODS=0
for a in "$@"; do
    case "$a" in
        --apply) MODE=apply ;;
        --journal=volatile) JOURNAL=volatile ;;
        --journal=cap) JOURNAL=cap ;;
        --akmods) AKMODS=1 ;;
    esac
done
if [ "$MODE" = apply ] && [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$(readlink -f "$0")" "$@"
fi
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
run() {
    printf '[%s] $ %s\n' "$(ts)" "$*"
    "$@"
    local rc=$?
    printf '[%s]   exit=%s\n' "$(ts)" "$rc"
    return "$rc"
}

printf '=== maint boot-tune %s mode=%s journal=%s akmods=%s host=%s ===\n' \
    "$(ts)" "$MODE" "$JOURNAL" "$AKMODS" "$(hostname)"

printf '# current state\n'
run systemctl is-enabled dnf-makecache.timer
run journalctl --disk-usage
run docker system df
run docker network ls

if [ "$MODE" = plan ]; then
    printf '\n# proposed (re-run with --apply):\n'
    printf '  - systemctl disable --now dnf-makecache.timer        (~1m30 saved)\n'
    printf '  - --akmods                                           (~1m22 saved; prebuild before kernel updates)\n'
    printf '  - docker builder prune -f                            (reclaimable build cache)\n'
    printf '  - docker network prune -f                            (stale project networks/endpoints)\n'
    printf '  - --journal=cap                                       (SystemMaxUse=64M; keeps recent logs, cuts flush)\n'
    printf '  - --journal=volatile                                  (removes the flush; no logs across reboot)\n'
    printf 'result: PLAN (no changes)\n'
    exit 0
fi

systemctl is-enabled dnf-makecache.timer && run systemctl disable --now dnf-makecache.timer
if [ "$AKMODS" = "1" ]; then
    run systemctl disable akmods.service
    printf 'note: run `maint pre-update-guard --apply` before each kernel update so modules are prebuilt.\n'
fi

if [ "$JOURNAL" = volatile ] || [ "$JOURNAL" = cap ]; then
    confdir=/etc/systemd/journald.conf.d
    conf="$confdir/10-boot-tune.conf"
    mkdir -p "$confdir"
    [ -f "$conf" ] && cp -a "$conf" "$conf.bak.$(date +%Y%m%d-%H%M%S)"
    if [ "$JOURNAL" = volatile ]; then
        printf '[Journal]\nStorage=volatile\n' > "$conf"
    else
        printf '[Journal]\nSystemMaxUse=64M\n' > "$conf"
    fi
    run systemctl restart systemd-journald
    [ "$JOURNAL" = cap ] && run journalctl --vacuum-size=64M
fi

run docker builder prune -f
run docker network prune -f
run journalctl --disk-usage
run docker system df
printf 'result: APPLIED\n'
