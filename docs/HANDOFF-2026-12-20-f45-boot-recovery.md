# HANDOFF — ws24 internal Fedora 45 boot + taskbar/web recovery (2026-12-20 16:06 EST)

Durable state record for resuming work on `ws24`. This is not a transcript.
Current measured state is **Fedora Linux 45 (Xfce)** booted from the internal
Serial ATA (SATA) solid-state drive (SSD) `/dev/sda3`; the former Universal
Serial Bus (USB) hard disk (HDD) Fedora 43 system is still untouched as rollback on `/dev/sdb3`.

## TL;DR (TL: too long; DR: did not read)

`ws24` is on the internal Fedora 45 system, Docker containers and web ports are
healthy, auto-recovery is clean (`active_issues=0`, `recurring_issues=0`), and
Fedora 45 node parity was restored from the Fedora 43 rollback disk with the
new idempotent `scripts/maintenance/f45-node-parity.py` (`--apply` result `PASS`):
`nebula` (`nebula0` `10.100.0.24/24`), `tailscaled` (`tailscale0`
`100.119.125.16/32`), `sshd`, `earlyoom`, `rustdesk` (direct listener tcp/21120),
owner Secure Shell (SSH) keys, the root kernel-capture unit, and the `mesh`,
`home`, and `tailnet` firewalld zones are active/configured. `ping 10.100.0.1`
passes (0% loss) and `python3 scripts/maintenance/fleet-baseline.py --audit`
now returns `errors=0` with `Lighthouse` and `Darkhouse` online. Two code fixes
made earlier remain in the recovery commit: the taskbar recovery launches
`xfce4-panel` in a transient systemd user unit so systemd does not kill the
restored panel when the recovery service exits, and fullscreen recovery works
without `wmctrl` through a direct X Window System (X11) client message; web
recovery also falls back to Docker Compose when the `opencode-web.service` user
unit is absent. The remaining structural work is the user-level
n8n/observability service restore, the selective Fedora 43 -> Fedora 45
root/home migration, and a deliberate Fedora 45 baseline recapture. `Darkhouse`
reports `hidden_by_fullscreen` (a Firefox video is fullscreen on that peer;
fleet scope is read-only for peers).

## Verified current state

| Area | Measured state |
| --- | --- |
| Operating system | Fedora Linux 45 (Xfce), kernel from the internal SSD boot |
| Root/home filesystem | `/dev/sda3`, Btrfs, 221 GiB size, 40 GiB used, 177 GiB free (19%) |
| Shared data mount | `/mnt/nvme` is `/dev/sda3[/@opencode]`, read/write |
| OpenCode data | `/home/owner/.local/share/opencode` resolves to `/mnt/nvme/opencode-data`; ~2.4 GiB database present |
| Repository | `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`; branch `chore/remove-opencodereview-fast-search`; commit `05dbaa0` added the recovery fixes and this handoff; this commit adds `scripts/maintenance/f45-node-parity.py` and updates this handoff |
| GitHub authentication | `gh` authenticated as `swipswaps`; branch matches its upstream (no ahead/behind drift) |
| Docker and web | `docker`, `containerd`, `firewalld` active; `opencode-caddy` and `opencode-deepseek-web` healthy; ports `443`, `4096`, `5099` listening; live TLS certificate serves Subject Alternative Name (SAN) entries `localhost`, `127.0.0.1`, `10.100.0.24`, `100.119.125.16`, `192.168.4.31` |
| User services | `ws24-autorecover.timer`, `ws24-kernel-capture.service`, and `ws24-xfce4-panel.service` active; system and user failed-unit lists empty |
| Taskbar | one `/usr/bin/xfce4-panel` process (PID `47519` at 16:06, still the same PID at 16:18), visible, not covered by a fullscreen window, two panel windows as expected |
| Auto-recovery ledger | rule version `4`; 16 solution methods, 5 auto-safe, 14 verified; active issues 0; recurring issues 0 |
| Kernel capture | root unit `/etc/systemd/system/ws24-kernel-capture.service` installed and active, writing root-owned `/mnt/nvme/ws24-logs/kernel-console.log` (~7.9 MiB at 18:52); user capture also active writing `kernel-console-user.log` (~113 KiB) |
| Network services | `nebula0` active with `10.100.0.24/24`; `tailscale0` active with `100.119.125.16/32` (`tailscale status` connected); `sshd` listening on tcp/22; `earlyoom`, `nebula`, `tailscaled`, `sshd`, `rustdesk` active/enabled; `ping -c3 10.100.0.1` 0% loss. Firewalld active zones: `docker`, `home`, `mesh`, `tailnet`, `public` |
| RustDesk | `rustdesk.service` active/enabled; `/usr/bin/rustdesk --service`, `--server`, `--tray` running; tcp/21120 listening; owner/root `RustDesk2.toml` restored from rollback and mesh direct-access options applied (`direct-server=Y`, port 21120, mesh whitelist) |
| Fleet audit | baseline still describes Fedora 43; audit at `2026-12-20T18:52:54-05:00` returned `errors=0`: `ws24` online/taskbar visible (only expected panel `panel_config_drift`/`panel_geometry_or_plugin_drift`/`panel_plugin_types_drift` and `autostart_drift` warnings plus `package_drift`/`os_drift`/`kernel_drift` info), `Lighthouse` online/taskbar visible/no findings, `Darkhouse` online with `hidden_by_fullscreen` warning (fullscreen Firefox video), no `service_down` or `new_failed_units` |
| Rollback disk | `/dev/sdb3` Fedora 43 root/home remains untouched; `f45-node-parity.py` mounts it read-only only during `--apply` and unmounts it in `finally`; it holds ~280 GiB used vs 177 GiB free on `/dev/sda3`, so a wholesale copy does not fit |

## Answers checked

- `python3 -m py_compile scripts/maintenance/issue-autorecover.py scripts/maintenance/xfce-tray-dedupe.py scripts/maintenance/f45-node-parity.py` passed.
- `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test` passed 5/5 checks; `python3 scripts/maintenance/issue-autorecover.py --self-test` passed 22/22 checks; `python3 scripts/maintenance/f45-node-parity.py --self-test` passed 19/19 checks.
- `python3 scripts/handoff-validate.py --self-test` passed schema, write/check, hash, and same-date mtime-tie checks; `--check` passes after `--write` records this handoff as newest.
- `python3 scripts/maintenance/issue-autorecover.py --status` reported `active_issues=0`, `recurring_issues=0`, 16 solution methods, 5 auto-safe.
- `ws24-autorecover.timer` last fired `2026-12-20T16:18:47-05:00`; `ws24-xfce4-panel.service` is `active` and `/usr/bin/xfce4-panel` PID `47519` persisted from 16:06 through 16:18 with no new `taskbar_panel_missing` action after 16:00:27.
- `docker ps` showed `opencode-caddy` and `opencode-deepseek-web` up/healthy; `ss -ltn` showed `443`, `4096`, and `5099` listening; `ports_state()` returned `{"4096": true, "5099": true}`.
- `sudo python3 scripts/maintenance/f45-node-parity.py --apply` returned `result: PASS`: it restored 1 earlyoom config/state file, 1 nebula config/state file, 1 tailscale config/state file, 2 rustdesk config/state files, 6 owner SSH files, installed the Nebula unit drop-in, and verified `sshd`, `earlyoom`, `nebula`, `tailscale`, `rustdesk`, `mesh_ip=True`, `nebula0=True`, `tailscale0=True`, `rustdesk_21120=True`, `owner_ssh_key=True`.
- `ip -4 -brief addr show nebula0` shows `10.100.0.24/24`; `ping -c3 10.100.0.1` returned 3/3 replies (0% packet loss, ~6 ms average).
- `sudo python3 scripts/maintenance/mesh-firewall.py --apply` returned `result: PASS` with zones `mesh`, `home`, `tailnet`, backup `/var/backups/mesh-firewall-20261220T234555Z`, and state `/mnt/nvme/syswatch/mesh-firewall.json`.
- `./docker/certs-init.sh` printed `ROTATED` with SANs `DNS:localhost,IP:100.119.125.16,IP:10.100.0.24,IP:127.0.0.1,IP:192.168.4.31`; after `docker compose -f docker/docker-compose.yml restart caddy`, live TLS on `127.0.0.1:443` presents the same SAN list.
- `python3 scripts/maintenance/fleet-baseline.py --audit` reported `errors=0` at `2026-12-20T18:52:54-05:00`: `Lighthouse` online/taskbar visible/no findings, `Darkhouse` online with `hidden_by_fullscreen` warning, `ws24` online/taskbar visible with only expected panel/autostart drift warnings and OS/package/kernel drift info.
- `systemctl is-active ws24-kernel-capture.service` reported `active`; `/mnt/nvme/ws24-logs/kernel-console.log` is now root-owned and updated (7,887,606 bytes at 18:52).
- `python3 scripts/acronym-lint.py docs/HANDOFF-2026-12-20-f45-boot-recovery.md` reported `clean`.

## What changed

Modified files:

- `scripts/maintenance/f45-node-parity.py` (new)
  - Idempotent `--plan`/`--apply`/`--self-test` tool that inventories missing
    Fedora 45 node components, mounts `/dev/sdb3` read-only during `--apply`,
    installs missing packages (`earlyoom`, `nebula`, `tailscale`, `rustdesk` via
    `rustdesk-update.py`), and restores configuration/state from the Fedora 43
    rollback root/home.
  - Restores differing package defaults (`.f45-orig-<ts>` backup kept), rather
    than skipping existing files, so the Fedora 45 Nebula sample config cannot
    mask the restored Fedora 43 `config.yml`; it also fixes the Nebula unit's
    directory `-config` argument with a drop-in pointing at
    `/etc/nebula/config.yml`, tests the config with `nebula -test`, restores
    owner SSH keys with 700/600 modes, installs the root capture unit, applies
    RustDesk mesh direct-access config, and verifies `nebula0`/`tailscale0`/
    tcp/21120/owner SSH key.
  - Added self-test coverage for component classification, port/config parsing,
    package-default overwrite/backup idempotency, and sync helpers.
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
  - Added the schema-required sections, measured network/parity findings,
    completed node-parity results, and updated the next unit to user-level
    n8n/observability parity.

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
- **Do not expect n8n/observability parity yet:** the user-level n8n binary and
  `~/.n8n` configuration are absent on Fedora 45; `n8n-metrics.service`,
  `n8n-editor-proxy.service`, and the observability user timers are not
  installed/running. Data directories `/mnt/nvme/n8n-data` and
  `/mnt/nvme/observability-data` exist, and only the base OpenCode web stack is
  running in Docker.
- **Do not assume the fleet baseline is current:** it was captured on Fedora 43.
  Audit on Fedora 45 reports expected panel/autostart drift and OS/package/kernel
  info differences; capture a new baseline only after deliberate Fedora 45
  configuration/parity changes are reviewed.
- **Do not bypass the Nebula unit drop-in:** the Fedora 45 package unit runs
  `/usr/bin/nebula -config /etc/nebula`, which scans all YAML under
  `/etc/nebula/backups/` and fails on old duplicate `static_map` keys. Keep the
  drop-in at `/etc/systemd/system/nebula.service.d/10-config-file.conf`
  pointing at `/etc/nebula/config.yml`.
- **Do not remediate `Darkhouse` automatically:** the fleet scope is read-only
  for `Lighthouse`/`Darkhouse`; its taskbar is hidden by a fullscreen Firefox
  video on that host (exit fullscreen on the peer or accept the warning).
- **Do not run `mesh-firewall.py --rollback` unless recovering a failed apply:**
  the successful 2026-12-20 apply created `mesh`, `home`, and `tailnet` zones;
  rollback backup is `/var/backups/mesh-firewall-20261220T234555Z`.

## Outstanding work

Completed in commit `05dbaa0`: reviewed, linted, self-tested, and committed the
two recovery scripts, the `handoff-validate.py` newest-selection fix, and this
handoff; the extra auto-recovery timer cycle was observed cleanly at
`2026-12-20T16:18:47-05:00`.

Completed in this commit: added `scripts/maintenance/f45-node-parity.py`, restored
and verified Fedora 45 node parity (`sshd`, `earlyoom`, `nebula`/`nebula0`,
`tailscaled`/`tailscale0`, `rustdesk`/tcp/21120, owner SSH keys, root kernel
capture, firewall zones), rotated the TLS certificate, and cleared the fleet
audit `errors=2` to `errors=0`.

1. **Restore user-level n8n/observability parity:** install or restore the
   `n8n` binary and `~/.n8n` configuration on Fedora 45, link the existing
   `/mnt/nvme/n8n-data/database.sqlite` and observability hot databases if
   needed, then use `migrate-observability-storage.py --plan/--apply`,
   `n8n-observability.py --up`, `n8n-editor-proxy.py --install-service`,
   `observability-cycle.py --install-service`,
   `observability-extras.py --install-user-timer`, and `n8n-plugins.py --status`
   as appropriate; verify the status JSON and loopback services.
2. **Prepare Option A selective migration (root required):**
   mount `/dev/sdb3` read-only, measure `/home/owner` and candidate data paths,
   back up `/mnt/f45-home` and configuration, merge only needed files/config,
   keep the USB Fedora 43 volume and boot entries intact, then validate mounts,
   symlink, containers, services, and rollback.
3. **Recapture the fleet baseline only after the intentional Fedora 45 state is
   settled**, then run `--audit` and update the repository readme (`README.md`)
   and `docs/HANDOFF-2026-12-20-ws24-root-home-migration.md` (the existing
   handoff header still describes the earlier Fedora 43 reboot state).
4. **Host-side `Darkhouse` warning:** exit fullscreen on the Firefox video on
   that peer (or accept `hidden_by_fullscreen`); do not automate remote
   remediation.

## Next unit

**Unit: Fedora 45 user-level n8n/observability parity restore.** Inventory the
missing `n8n` binary, `~/.n8n` configuration, `n8n-metrics.service`,
`n8n-editor-proxy.service`, `observability-cycle.timer`,
`observability-extras.timer`, and host/recovery user timers; restore or
reinstall them without sudo where possible; verify `python3
scripts/maintenance/n8n-observability.py --status` shows loopback n8n,
Prometheus, and Grafana listening, and `systemctl --user list-timers` shows the
expected observability/recovery timers active.

## Rollback

- **Boot/config changes:** the USB Fedora 43 root/home and UEFI boot entries
  remain untouched on `/dev/sdb3`; boot that entry to roll back. Restore the
  Fedora 45 configuration backup at
  `/mnt/nvme/ws24-logs/fstab-f45.bak-20261220T181754Z` if `fstab` changes fail.
- **Code/docs:** revert the two commits (`05dbaa0` and the follow-up commit) with
  `git revert <commit>`; no production data is in git. Stop user recovery with
  `systemctl --user disable --now ws24-autorecover.timer` if needed.
- **Node-parity changes:** differing Fedora 45 originals are preserved as
  `*.f45-orig-<timestamp>` alongside restored `/etc/nebula`, `/etc/default/earlyoom`,
  `/var/lib/tailscale`, `/root/.config/rustdesk`, `/home/owner/.config/rustdesk`,
  and `/home/owner/.ssh` files; remove the Nebula drop-in
  `/etc/systemd/system/nebula.service.d/10-config-file.conf` only if reverting to
  a config layout that does not need it. Mesh firewall rollback backup:
  `/var/backups/mesh-firewall-20261220T234555Z`.
- **Migration:** keep `/dev/sdb3` untouched and do not delete old subvolumes,
  snapshots, or Unified Extensible Firmware Interface (UEFI) entries before the
  Fedora 45 boot is validated.

## Caveats

- Migration has **not** been executed; capacity figures (~280 GiB used on
  `/dev/sdb3` vs 177 GiB free on `/dev/sda3`) come from the earlier `df`
  measurement, and `/dev/sdb3` is unmounted outside the tool's read-only mount
  window. Re-measure with root before choosing copy sizes.
- The fleet baseline was captured on Fedora 43; `ws24` panel/autostart drift and
  OS/package/kernel info differences are expected until the intentional Fedora 45
  state is recaptured. `Darkhouse` has a host-side fullscreen Firefox video
  covering its taskbar; fleet scope remains read-only for peers.
- n8n and observability user services are still absent on Fedora 45; data
  directories exist under `/mnt/nvme`, and the restoration scripts are available
  in `scripts/maintenance/`.
- The chat-database audit is read-only and bounded to recent sessions; it does
  not read credentials and does not print message bodies.
- Root parity and root kernel capture are now installed; the selective migration
  and any future root `--apply` steps remain operator-gated with `sudo`.

## Key files and commands

- Modified code/docs:
  - `scripts/maintenance/f45-node-parity.py` (new)
  - `scripts/maintenance/xfce-tray-dedupe.py`
  - `scripts/maintenance/issue-autorecover.py`
  - `scripts/handoff-validate.py`
  - `docs/HANDOFF-2026-12-20-f45-boot-recovery.md`
- Reusable tools:
  - `python3 scripts/maintenance/f45-node-parity.py --plan`
  - `sudo python3 scripts/maintenance/f45-node-parity.py --apply`
  - `python3 scripts/maintenance/f45-node-parity.py --self-test`
  - `python3 scripts/maintenance/repo-sync-activate.py --plan`
  - `python3 scripts/maintenance/repo-sync-activate.py --apply`
  - `python3 scripts/maintenance/github-auth-sync.py --status`
  - `python3 scripts/maintenance/fleet-baseline.py --audit`
  - `sudo python3 scripts/maintenance/mesh-firewall.py --plan`
  - `sudo python3 scripts/maintenance/mesh-firewall.py --apply`
  - `./docker/certs-init.sh`
  - `python3 scripts/maintenance/n8n-observability.py --status`
  - `python3 scripts/maintenance/issue-autorecover.py --status`
  - `python3 scripts/maintenance/issue-autorecover.py --self-test`
  - `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test`
  - `python3 scripts/handoff-validate.py --write`
  - `python3 scripts/handoff-validate.py --check`
- Runtime evidence:
  - `/mnt/nvme/syswatch/f45-node-parity.json`
  - `/mnt/nvme/syswatch/mesh-firewall.json`
  - `/mnt/nvme/syswatch/remediation.db`
  - `/mnt/nvme/syswatch/remediation.json`
  - `/mnt/nvme/ws24-logs/remediation-actions.jsonl`
  - `/mnt/nvme/ws24-logs/kernel-console.log` (root-owned canonical file, active)
  - `/mnt/nvme/ws24-logs/kernel-console-user.log` (active user capture)
  - `/tmp/xfce4-panel-restart.log`
  - `/mnt/nvme/syswatch/fleet-baseline-audit.json`
- System units:
  - user: `ws24-autorecover.timer`, `ws24-kernel-capture.service`,
    `ws24-xfce4-panel.service`
  - system: `docker`, `containerd`, `firewalld`, `sshd`, `earlyoom`, `nebula`,
    `tailscaled`, `rustdesk`, `ws24-kernel-capture.service`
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
