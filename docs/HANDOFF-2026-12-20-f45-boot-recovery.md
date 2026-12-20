# HANDOFF — ws24 internal Fedora 45 boot + taskbar/web recovery (2026-12-20 16:06 EST)

Durable state record for resuming work on `ws24`. This is not a transcript.
Current measured state is **Fedora Linux 45 (Xfce)** booted from the internal
Serial ATA (SATA) solid-state drive (SSD) `/dev/sda3`; the former Universal
Serial Bus (USB) hard disk (HDD) Fedora 43 system is still untouched as rollback on `/dev/sdb3`.

## TL;DR (TL: too long; DR: did not read)

`ws24` is on the internal Fedora 45 system, Docker containers and web ports are
healthy, and auto-recovery is clean (`active_issues=0`, `recurring_issues=0`).
Two code fixes were made in this session and are included in the commit that
lands this handoff: the taskbar recovery now launches `xfce4-panel` in a
transient systemd user unit so systemd does not kill the restored panel when the
recovery service exits, and fullscreen recovery now works without `wmctrl`
through a direct X Window System (X11) client message; web recovery also falls
back to Docker Compose when the `opencode-web.service` user unit is absent. Live
verification passed for both the taskbar restart and fullscreen-release paths.
The remaining structural work is the selective Fedora 43 → Fedora 45 root/home
migration, restoring Fedora 45 mesh/SSH/memory-safeguard parity, and diagnosing
why the fleet audit currently cannot reach `Lighthouse` and `Darkhouse` from
this Fedora 45 boot. The mesh diagnosis is now measured: `nebula` and
`tailscaled` are not installed on this boot, `sshd` is disabled, and `earlyoom`
is absent, which also explains the four `service_down` audit findings.

## Verified current state

| Area | Measured state |
| --- | --- |
| Operating system | Fedora Linux 45 (Xfce), kernel from the internal SSD boot |
| Root/home filesystem | `/dev/sda3`, Btrfs, 221 GiB size, 40 GiB used, 177 GiB free (19%) |
| Shared data mount | `/mnt/nvme` is `/dev/sda3[/@opencode]`, read/write |
| OpenCode data | `/home/owner/.local/share/opencode` resolves to `/mnt/nvme/opencode-data`; ~2.4 GiB database present |
| Repository | `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`; branch `chore/remove-opencodereview-fast-search`; base commit `a45b93f`; this commit adds the two recovery scripts, the `handoff-validate.py` newest-selection fix, and this handoff |
| GitHub authentication | `gh` authenticated as `swipswaps`; branch had no ahead/behind drift at last check |
| Docker and web | `docker`, `containerd`, `firewalld` active; `opencode-caddy` and `opencode-deepseek-web` healthy; ports `443`, `4096`, `5099` listening |
| User services | `ws24-autorecover.timer`, `ws24-kernel-capture.service`, and `ws24-xfce4-panel.service` active; system and user failed-unit lists empty |
| Taskbar | one `/usr/bin/xfce4-panel` process (PID `47519` at 16:06, still the same PID at 16:18), visible, not covered by a fullscreen window, two panel windows as expected |
| Auto-recovery ledger | rule version `4`; 16 solution methods, 5 auto-safe, 14 verified; active issues 0; recurring issues 0 |
| Kernel capture | unprivileged user service active and writing `/mnt/nvme/ws24-logs/kernel-console-user.log`; root-owned canonical `kernel-console.log` is not written on this boot because the root capture unit is not installed and the agent has no `sudo` |
| Network services | only `wlp5s0` (`192.168.4.31/22`) is up; no `10.100.0.24`, `nebula0`, or `tailscale0` exists. `nebula` and `tailscaled` are `not-found` (not installed), `sshd` is `disabled`, and `earlyoom` is `not-found`; `/etc/nebula` and `/var/lib/tailscale` are absent. This is the measured cause of the `Lighthouse`/`Darkhouse` unreachable findings and the four `service_down` warnings |
| Fleet baseline | stored baseline still describes Fedora 43; running `--audit` on Fedora 45 produced operating-system/package/panel/autostart drift plus four `service_down` warnings for `ws24` and two unreachable-node errors for `Lighthouse`/`Darkhouse` |
| Rollback disk | `/dev/sdb3` Fedora 43 root/home remains untouched and is not mounted in this boot; it holds ~280 GiB used vs 177 GiB free on `/dev/sda3`, so a wholesale copy does not fit |

## Answers checked

- `python3 -m py_compile scripts/maintenance/issue-autorecover.py scripts/maintenance/xfce-tray-dedupe.py` passed.
- `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test` passed 5/5 checks; `python3 scripts/maintenance/issue-autorecover.py --self-test` passed 22/22 checks.
- `python3 scripts/handoff-validate.py --self-test` passed schema, write/check, hash, and same-date mtime-tie checks; `--check` passes after `--write` records this handoff as newest.
- `python3 scripts/maintenance/issue-autorecover.py --status` reported `active_issues=0`, `recurring_issues=0`, 16 solution methods, 5 auto-safe.
- `ws24-autorecover.timer` last fired `2026-12-20T16:18:47-05:00`; `ws24-xfce4-panel.service` is `active` and `/usr/bin/xfce4-panel` PID `47519` persisted from 16:06 through 16:18 with no new `taskbar_panel_missing` action after 16:00:27.
- `docker ps` showed `opencode-caddy` and `opencode-deepseek-web` up/healthy; `ss -ltn` showed `443`, `4096`, and `5099` listening; `ports_state()` returned `{"4096": true, "5099": true}`.
- `systemctl --failed` and `systemctl --user --failed` were empty; `NetworkManager` is active, while `nebula`, `tailscaled`, `sshd`, and `earlyoom` are not active (see the network row above).
- `python3 scripts/maintenance/fleet-baseline.py --audit` reported `errors=2` (`Lighthouse`, `Darkhouse` unreachable) and the `ws24` findings listed above; `/mnt/nvme/syswatch/fleet-baseline-audit.json` was refreshed at `2026-12-20T16:17:11-05:00`.
- `python3 scripts/acronym-lint.py docs/HANDOFF-2026-12-20-f45-boot-recovery.md` reported `clean`.

## What changed

Modified files:

- `scripts/maintenance/xfce-tray-dedupe.py`
  - Panel restart now launches `/usr/bin/xfce4-panel` through
    `systemd-run --user --collect --unit=ws24-xfce4-panel.service` and passes
    the live `DISPLAY`, `XAUTHORITY`, `DBUS_SESSION_BUS_ADDRESS`,
    `XDG_RUNTIME_DIR`, `SESSION_MANAGER`, desktop variables, HOME (home-directory environment variable), and PATH (executable-search environment variable).
  - This fixes the root cause of the hourly taskbar outage: previously the panel
    was started as a child of the oneshot `ws24-autorecover.service`; when that
    service exited, systemd’s default `KillMode=control-group` killed the panel
    too. Recovery then reported success while the panel vanished seconds later.
  - If the first transient unit name is busy or fails, the script tries a unique
    unit name; it refuses to report success if `systemd-run` fails.
  - Added self-test coverage for the launch command.
- `scripts/maintenance/issue-autorecover.py`
  - Rule version bumped from `3` to `4`, which reset the stale active/recurring
    taskbar and RustDesk flags after the root-cause fix; historical actions stay
    in `remediation_actions`.
  - Added a `ctypes`/`libX11` fallback for `_NET_WM_STATE` fullscreen removal
    when `wmctrl` is absent (this Fedora 45 install has no `wmctrl`).
  - Added `web_unit_loaded()`, `wait_ports()`, and `restart_web_backend()`:
    recovery uses the user systemd unit when installed, otherwise
    `docker compose -f docker/docker-compose.yml up -d opencode-web`, then
    waits for both ports `4096` and `5099`.
  - Added self-test selection checks for the X11 backend and Compose fallback
    (the live tests below exercise the actual X11 dispatch and Compose path).
- `scripts/handoff-validate.py`
  - `newest()` now tie-breaks same-date `docs/HANDOFF-*.md` files by modification
    time and filename instead of filename alone, so
    `HANDOFF-2026-12-20-f45-boot-recovery.md` is selected as newest over the
    same-date `HANDOFF-2026-12-20-ws24-root-home-migration.md`.
  - Added a self-test for the same-date mtime tie.
- `docs/HANDOFF-2026-12-20-f45-boot-recovery.md`
  - Added the schema-required sections and the measured network/parity findings.

### Evidence that the fixes work

- `python3 -m py_compile scripts/maintenance/issue-autorecover.py scripts/maintenance/xfce-tray-dedupe.py` passed.
- `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test` passed all checks.
- `python3 scripts/maintenance/issue-autorecover.py --self-test` passed all checks.
- Live panel persistence test: restarting the panel from transient unit
  `ws24-panel-parent-test.service` left `ws24-xfce4-panel.service` active with
  PID `47519` after the parent became inactive; the taskbar stayed visible and
  no further taskbar recovery actions occurred through 16:05 EST.
- Live fullscreen fallback test: launching `xfce4-terminal --disable-server
  --fullscreen --title ws24-fullscreen-probe` produced a window in
  `_NET_WM_STATE_FULLSCREEN`; `perform_action("unfullscreen", ...)` returned
  `ok`, changed the window state to `_NET_WM_STATE_FOCUSED`, and restored
  `taskbar.visible=True` with `covered_by_fullscreen=False`.
- Live web fallback test: because `opencode-web.service` is not loaded as a
  user unit on Fedora 45, `perform_action("restart_web", ...)` selected Docker
  Compose, returned `ok` with `Container opencode-deepseek-web Running`, and
  reported `ports={"4096": true, "5099": true}`. Containers remained healthy.
- Runtime ledger after the fixes: `/mnt/nvme/syswatch/remediation.db` has
  `auto_version=4`, active issues none, recurring issues none; the latest action
  is a successful `taskbar_panel_missing` restart via transient panel unit at
  `2026-12-20T16:00:27-05:00`.
- Post-audit re-verification at `2026-12-20T16:18`: both self-tests still pass,
  the timer fired at `16:18:47`, panel PID `47519` persisted, ports `4096`/`5099`
  stayed up, and `handoff-validate.py` selects this file as newest after the
  same-date mtime tie-break fix.

## What will fail if continued incorrectly

- **Do not commit only one of the recovery scripts** while treating the other as
  finished; both are part of the same recovery fix and ship with this handoff
  and the `handoff-validate.py` newest-selection fix.
- **Do not raw-copy `/dev/sdb3` to `/dev/sda3`:** the source uses ~280 GiB and
  the target has only 177 GiB free. Use a read-only mount, measured selective
  copy, and an explicit rollback plan.
- **Do not delete or alter the USB Fedora 43 subvolumes or Unified Extensible
  Firmware Interface (UEFI) boot entries** before validating the migrated Fedora 45 system and retaining rollback.
- **Do not expect full recovery on nodes without `systemd-run`:** the panel
  launch fix intentionally relies on a transient systemd unit; direct child
  spawning from a oneshot service will again be killed by systemd.
- **Do not assume the Fedora 45 host has n8n/observability parity yet:** the
  user-level n8n/observability services and Docker Compose stack from Fedora 43
  are not active on this boot; only the base OpenCode web stack is running.
- **Do not assume the fleet baseline is current:** it was captured on Fedora 43.
  Audit on Fedora 45 reports drift and unreachable peer nodes; capture a new
  baseline only after deliberate Fedora 45 configuration/network/parity changes
  are reviewed.
- **Root kernel capture still needs operator `sudo`:** the user capture writes
  `kernel-console-user.log`; installing `/etc/systemd/system/ws24-kernel-capture.service`
  and enabling the root log path was not done because the agent lacks root.
- **Do not expect mesh or remote-access parity yet:** `nebula` and `tailscaled`
  are not installed on this Fedora 45 boot, `sshd` is disabled, and `earlyoom` is
  absent; `10.100.0.24`, `nebula0`, and `tailscale0` do not exist. The fleet
  audit therefore cannot reach `Lighthouse` (`10.100.0.1`) or `Darkhouse`
  (`10.100.0.25`), and the Fedora 43 baseline expects all four services active.

## Outstanding work

Completed in this commit: reviewed, linted, self-tested, and committed the two
recovery scripts, the `handoff-validate.py` newest-selection fix, and this
handoff; the extra auto-recovery timer cycle was observed cleanly at
`2026-12-20T16:18:47-05:00`.

1. **Restore Fedora 45 network/mesh, SSH, and memory-safeguard parity** before
   migration: install/enable `nebula`, `tailscaled`, `sshd`, and `earlyoom`
   (requires operator `sudo`); compare the Fedora 43 Nebula and
   `NetworkManager` configuration, then verify `10.100.0.24`/`nebula0`,
   `systemctl is-active nebula tailscaled sshd earlyoom`, and a clean
   `fleet-baseline.py --audit`.
2. **Prepare Option A selective migration (root required):**
   mount `/dev/sdb3` read-only, measure `/home/owner` and candidate data paths,
   back up `/mnt/f45-home` and configuration, merge only needed files/config,
   keep the USB Fedora 43 volume and boot entries intact, then validate mounts,
   symlink, containers, services, and rollback.
3. **Restore n8n/observability and root capture parity on Fedora 45:** migrate or
   reinstall the user services/configuration; data directories already exist on
   `/mnt/nvme`; install the root capture unit with `sudo` if desired.
4. **Recapture the fleet baseline only after the intentional Fedora 45 state is
   settled**, then run `--audit` and update the repository readme (`README.md`) and
   `docs/HANDOFF-2026-12-20-ws24-root-home-migration.md` (the existing handoff
   header still describes the earlier Fedora 43 reboot state).

## Next unit

**Unit: Fedora 45 node parity preflight and scripted restore (root checkpoint).**
Write an idempotent `scripts/maintenance/f45-node-parity.py` with `--plan` and
`--apply` that installs/enables `nebula`, `tailscaled`, `sshd`, and `earlyoom`,
restores the Fedora 43 Nebula/network configuration from the rollback disk, and
verifies: `ip -4 -br addr` shows `10.100.0.24`/`nebula0`;
`systemctl is-active nebula tailscaled sshd earlyoom` all report `active`; and
`python3 scripts/maintenance/fleet-baseline.py --audit` returns `errors=0` with
`Lighthouse` and `Darkhouse` online.

## Rollback

- **Boot/config changes:** the USB Fedora 43 root/home and UEFI boot entries
  remain untouched on `/dev/sdb3`; boot that entry to roll back. Restore the
  Fedora 45 configuration backup at
  `/mnt/nvme/ws24-logs/fstab-f45.bak-20261220T181754Z` if `fstab` changes fail.
- **Code/docs:** revert this commit with `git revert <commit>`; no production
  data is in git. Stop user recovery with
  `systemctl --user disable --now ws24-autorecover.timer` if needed.
- **Migration:** keep `/dev/sdb3` untouched and do not delete old subvolumes,
  snapshots, or UEFI entries before the Fedora 45 boot is validated.

## Caveats

- Migration has **not** been executed; capacity figures (~280 GiB used on
  `/dev/sdb3` vs 177 GiB free on `/dev/sda3`) come from the earlier `df`
  measurement, and `/dev/sdb3` is unmounted in this boot. Re-measure with root
  before choosing copy sizes.
- The fleet baseline was captured on Fedora 43; the Fedora 45 audit drift and
  unreachable peers are expected until parity work lands.
- The chat-database audit is read-only and bounded to recent sessions; it does
  not read credentials and does not print message bodies.
- Root kernel capture and the `sudo` parity/migration steps remain operator-gated
  because the agent has no `sudo` on this boot.

## Key files and commands

- Modified code/docs:
  - `scripts/maintenance/xfce-tray-dedupe.py`
  - `scripts/maintenance/issue-autorecover.py`
  - `scripts/handoff-validate.py`
  - `docs/HANDOFF-2026-12-20-f45-boot-recovery.md`
- Reusable tools:
  - `python3 scripts/maintenance/repo-sync-activate.py --plan`
  - `python3 scripts/maintenance/repo-sync-activate.py --apply`
  - `python3 scripts/maintenance/github-auth-sync.py --status`
  - `python3 scripts/maintenance/fleet-baseline.py --audit`
  - `python3 scripts/maintenance/issue-autorecover.py --status`
  - `python3 scripts/maintenance/issue-autorecover.py --self-test`
  - `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test`
  - `python3 scripts/handoff-validate.py --write`
  - `python3 scripts/handoff-validate.py --check`
- Runtime evidence:
  - `/mnt/nvme/syswatch/remediation.db`
  - `/mnt/nvme/syswatch/remediation.json`
  - `/mnt/nvme/ws24-logs/remediation-actions.jsonl`
  - `/mnt/nvme/ws24-logs/kernel-console.log` (root-owned canonical file)
  - `/mnt/nvme/ws24-logs/kernel-console-user.log` (active user capture)
  - `/tmp/xfce4-panel-restart.log`
  - `/mnt/nvme/syswatch/fleet-baseline-audit.json`
- System units:
  - user: `ws24-autorecover.timer`, `ws24-kernel-capture.service`,
    `ws24-xfce4-panel.service`
  - system: `docker`, `containerd`, `firewalld`; root `ws24-kernel-capture.service` not installed
- Storage:
  - internal target: `/dev/sda3` (`/`, `/home`, `/mnt/nvme`)
  - USB source/rollback: `/dev/sdb3` (currently unmounted in this boot)
  - Fedora 45 configuration backup already present:
    `/mnt/nvme/ws24-logs/fstab-f45.bak-20261220T181754Z`

## Glossary

- **Btrfs:** the copy-on-write filesystem used by Fedora 45 on `/dev/sda3`.
- ESP - Extensible Firmware Interface (EFI) System Partition; formatted with
  the File Allocation Table (FAT) filesystem.
- **SSD:** solid-state drive; the fast internal `/dev/sda3` disk.
- **HDD:** hard disk drive; the older external USB `/dev/sdb3` disk.
- **UEFI:** Unified Extensible Firmware Interface; firmware boot selection.
- **X11:** the X Window System display server; `ctypes` here calls `libX11` directly.
- **systemd transient unit:** a unit created at runtime by `systemd-run`, with
  its own process group so it is not killed when the caller service exits.
- **Docker Compose:** the container orchestration tool defined by
  `docker/docker-compose.yml`.
