#!/usr/bin/env bash
# boot-tune.sh — reduce measured boot cost. Plan by default; --apply changes state.
#
#   maint boot-tune                          # read-only plan
#   maint boot-tune --review                 # read-only: enabled/active/blame + keep/remove/delay advice
#   sudo maint boot-tune --apply             # disable dnf-makecache timer; prune docker build cache + unused networks
#   sudo maint boot-tune --apply --akmods    # mask akmods.service (it is disabled but still runs at boot)
#   sudo maint boot-tune --apply --unmask    # reverse --akmods
#   sudo maint boot-tune --apply --journal=cap        # keep recent logs, cap at 64M (cuts the 45 s flush)
#   sudo maint boot-tune --apply --journal=volatile   # stop the flush entirely (LOSS: no logs across reboot)
#
# Causes this addresses (see `maint boot-report`):
#   dnf-makecache  ~1m30  -> disabled timer
#   akmods         1m22   -> masked (akmods-keygen still pulls it even when disabled)
#   dockerd 3m11          -> fewer build-cache entries/networks (already pruned once)
#   journal-flush 22.9 s  -> optional cap/volatile journal
set -u
MODE=plan
JOURNAL=keep
AKMODS=0
TUNED=0
UNMASK=0
REVIEW=0
for a in "$@"; do
    case "$a" in
        --apply) MODE=apply ;;
        --journal=volatile) JOURNAL=volatile ;;
        --journal=cap) JOURNAL=cap ;;
        --akmods) AKMODS=1 ;;
        --tuned) TUNED=1 ;;
        --unmask) UNMASK=1 ;;
        --review) REVIEW=1 ;;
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

printf '=== maint boot-tune %s mode=%s journal=%s akmods=%s unmask=%s host=%s ===\n' \
    "$(ts)" "$MODE" "$JOURNAL" "$AKMODS" "$UNMASK" "$(hostname)"

printf '# current state\n'
run systemctl is-enabled dnf-makecache.timer
run journalctl --disk-usage
run docker system df
run docker network ls

if [ "$REVIEW" = "1" ]; then
    printf '\n# review: candidate services (measured blame from previous boot)\n'
    blame="$(systemd-analyze blame)"
    review_candidates=(
        avahi-daemon.service gssproxy.service smartd.service thermald.service
        nfs-client.target systemd-rfkill.service udisks2.service upower.service
        tailscaled.service akmods.service tuned.service docker.service opencode-boot-recover.service
    )
    for u in "${review_candidates[@]}"; do
        en="$(systemctl is-enabled "$u" 2>&1)"
        ac="$(systemctl is-active "$u" 2>&1)"
        t="$(printf '%s\n' "$blame" | grep -E "[[:space:]]${u}$" | head -1)"
        case "$u" in
            avahi-daemon.service) rec="review: disable if no mDNS (.local)" ;;
            gssproxy.service) rec="review: disable if no Kerberos/NFS" ;;
            smartd.service) rec="review: disable if no SMART monitoring" ;;
            thermald.service) rec="disable if unused (Intel thermal; this host is AMD)" ;;
            nfs-client.target) rec="review: disable if no NFS mounts" ;;
            systemd-rfkill.service) rec="review: mask only if radio state need not persist" ;;
            udisks2.service|upower.service|tailscaled.service) rec="keep" ;;
            akmods.service) rec="mask (disabled but still runs); prebuild instead" ;;
            tuned.service) rec="mask (disabled but failed; 51.6s at boot)" ;;
            docker.service|opencode-boot-recover.service) rec="delay off multi-user (design change)" ;;
            *) rec="review" ;;
        esac
        printf '  %-30s enabled=%-10s active=%-10s %s | %s\n' \
            "$u" "$en" "$ac" "${t:-<none>}" "$rec"
    done
    printf 'result: REVIEW (no changes)\n'
    exit 0
fi

if [ "$MODE" = plan ]; then
    printf '\n# proposed (re-run with --apply):\n'
    printf '  - systemctl disable --now dnf-makecache.timer        (~1m30 saved; already done if disabled)\n'
    printf '  - --akmods                                           (~1m22 saved; masks akmods.service; prebuild first)\n'
    printf '  - --tuned                                            (~52s saved; masks the disabled-but-failing tuned.service)\n'
    printf '  - docker builder prune -f                            (reclaimable build cache)\n'
    printf '  - docker network prune -f                            (stale project networks/endpoints)\n'
    printf '  - --journal=cap                                       (SystemMaxUse=64M; keeps recent logs)\n'
    printf '  - --journal=volatile                                  (removes the flush; no logs across reboot)\n'
    printf 'result: PLAN (no changes)\n'
    exit 0
fi

systemctl is-enabled dnf-makecache.timer && run systemctl disable --now dnf-makecache.timer
if [ "$AKMODS" = "1" ]; then
    run systemctl mask --now akmods.service
    printf 'note: masked. Run `maint pre-update-guard --apply` before each kernel update so modules are prebuilt.\n'
fi
if [ "$TUNED" = "1" ]; then
    run systemctl mask --now tuned.service
fi
if [ "$UNMASK" = "1" ]; then
    run systemctl unmask akmods.service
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
