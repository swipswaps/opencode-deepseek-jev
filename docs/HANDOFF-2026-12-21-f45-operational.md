# HANDOFF — ws24 Fedora 45 operational state and steady-state recovery (2026-12-21)

## TL;DR (TL: too long; DR: did not read)

Plain terms: ws24 now runs from its internal Fedora 45 solid-state drive (SSD)
with the Fedora 43 Universal Serial Bus (USB) disk disconnected. The dashboard, n8n, observability,
self-heal timers, mesh, remote access, certificate trust, and the small set of
needed project data are working; the fleet audit reports all nodes
`findings=none`, `errors=0`. Everything not copied stays on the disconnected
Fedora 43 disk for recovery on demand.

Current durable state is the Fedora 45-only reboot at 2026-12-21 14:30 Eastern Standard Time (EST).
The latest detailed migration and recovery history remains in
[`docs/HANDOFF-2026-12-20-f45-boot-recovery.md`](HANDOFF-2026-12-20-f45-boot-recovery.md);
this handoff is the operational starting point for a fresh session.

## Answers checked

- `lsblk`: only `/dev/sda` (`sda1` `/boot/efi`, `sda2` `/boot`, `sda3` `/`,
  `/home`, `/mnt/nvme`), `sr0`, and `zram0` swap; `/dev/sdb` is absent.
- `df -h / /home /mnt/nvme`: all three on `/dev/sda3` (221G, 46G used, 172G
  available). `/etc/fstab` references only internal `sda` UUIDs; no `sdb`
  references in `/etc/fstab`, system units, or user units.
- `systemctl --failed` and `systemctl --user --failed`: empty. All core system
  services and user self-heal timers active; `loginctl show-user owner -p
  Linger` reports `Linger=yes`.
- `fleet-baseline.py --audit`: `ws24`, `Lighthouse`, and `Darkhouse` all
  online, `taskbar=visible`, `findings=none`; `errors=0`. Baseline recaptured
  at `2026-12-21T14:30:19-05:00`.
- Static hostname set to `ws24`; reverse Secure Shell (SSH) from both peers
  returns `ws24`; `selfheal-peer-access.py` compares the live hostname.
- `web-health.sh` OK on `127.0.0.1`, `192.168.4.21`, `10.100.0.24`, and
  `100.119.125.16`; `n8n-observability.py --status` shows n8n, Prometheus, and
  Grafana healthy on loopback.
- Minimal migration report
  `/mnt/nvme/ws24-logs/f45-migration-apply-20261221T175006Z.md`:
  `058b61d871e126f2/repo` (0.86 GiB), `c014e170dbcae936` (0.90 GiB), and
  `6af8cd4d-b390-83ea-80a1-abdf7f0df839` (2.34 GiB) copied; rollback disk
  unmounted. Ownership fixed (`owner:owner`) and verified.
- `foil-cfd-site` at
  `/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site`
  is clean at `origin/main` commit `6ccbc5b` (2026-12-07); required files
  (`package.json`, `backend/main.py`, `src/hydro-main.tsx`,
  `src/hooks/useBackendProbe.ts`, `docker-compose.yml`, repository readme) present.
- Chat database audit: canonical `/mnt/nvme/opencode-data/opencode.db` has 210
  sessions, 34,776 messages, 141,826 parts; nine foil/cfd sessions dated
  2026-11-15 through 2026-12-07. Two omitted Fedora 43 worktrees remain on the
  rollback disk: `98ea97de-ba0a-4f10-bc3e-d8ef5372b007/repo` and
  `d565411ff353dd7f/repo/proxmox-dual-plane-mesh`.
- PR #8 checks: `gate`, `lint`, and `static` pass (push and pull request);
  `browser` skips; GitGuardian fails only on historical false-positive incident
  `43442536` at commit `e34e65b` (test fixture literal `"do-not-print"`).

## Verbatim evidence

$ python3 scripts/maintenance/fleet-baseline.py --audit
2026-12-21T14:30:19-05:00
ws24         online taskbar=visible findings=none
Lighthouse   online taskbar=visible findings=none
Darkhouse    online taskbar=visible findings=none
Laptop-new2  planned
audit: /mnt/nvme/syswatch/fleet-baseline-audit.json (errors=0)
exit=0

## What changed

- Finalized Fedora 45-only operation: disconnected `/dev/sdb`, verified reboot
  from internal `/dev/sda3`, set static hostname `ws24`, updated reverse-SSH
  verification to use the live hostname.
- Completed minimal migration (~4.1 GiB) and retained the rest of the Fedora 43
  disk as recovery source; fixed `058b...` parent ownership and enabled linger.
- Restored node parity, n8n/observability, Material UI (MUI) web build,
  certificate/Certificate Authority (CA) trust, SSH host keys, firewall zones, and self-heal layers
  (`system-autoheal.timer`, `device-manager-recover.timer`, `net-live.service`,
  restart drop-ins for `nebula` and `rustdesk`).
- Disabled the failing Lighthouse `accounts-daemon.service` and cleared
  Lighthouse failed units; cleared Darkhouse fullscreen windows with
  `x11-unfullscreen.py`.
- Fixed PR `lint` and `gate`: `docker-port-policy.sh` uses a `main()` wrapper
  and the handoff report passes `answer-audit` and `check-script-telemetry`.
- Updated the repository readme with where we are, how we got here, end-to-end usage, and
  the troubleshooting chart; marked the older migration handoff as superseded.

## What will fail

- **Expecting excluded Fedora 43 data on Fedora 45:** the rollback disk is
  disconnected; reconnect it only while powered off and use the read-only
  preflight/review scripts before copying anything.
- **Expecting the two omitted worktrees to exist:** `98ea97de-.../repo` and
  `d565.../repo/proxmox-dual-plane-mesh` remain on the rollback disk until
  recovered on request.
- **Expecting GitGuardian to clear from a new commit:** the check scans the
  historical commit `e34e65b`; dismiss incident `43442536` in the dashboard or
  approve a PR #8 history rewrite.
- **Expecting Lighthouse `accounts-daemon` features:** the service is disabled
  after its start-timeout/core-dump; re-enable it only after investigating the
  Network Security Services (NSS)/utmp crash.
- **Expecting Darkhouse taskbar visibility to stay permanent:** a new fullscreen
  video covers it again; run `x11-unfullscreen.py --display :0 --apply`.
- **Copying more data without a preflight:** the full Fedora 43 candidate set is
  281.83 GiB against 173.76 GiB free; measure and use the reviewed manifest.

## Outstanding work

1. **GitGuardian external false positive:** dismiss incident `43442536` in the
   GitGuardian dashboard at
   `https://dashboard.gitguardian.com/workspace/671254/incidents/43442536?occurrence=326047499`,
   or explicitly approve a PR #8 history rewrite. No code change can clear a
   historical commit scan.
2. **Optional absent units:** `rustdesk-hbbs.service`,
   `rustdesk-hbbr.service`, and `yggdrasil.service` are intentionally not
   installed on ws24 and show as skipped in `system-autoheal.py --status`.
3. **Lighthouse `accounts-daemon.service`:** disabled after repeated start
   timeout/core-dump in Network Security Services (NSS)/utmp lookup; not a baseline core service. Re-enable
   only after investigating the crash.
4. **Darkhouse fullscreen warning:** cleared; it can recur when a peer opens a
   fullscreen video. Run `x11-unfullscreen.py --display :0 --apply` remotely or
   exit fullscreen on the host.
5. **On-demand recovery from Fedora 43 disk:** reconnect `/dev/sdb` only while
   powered off; the omitted worktrees and all excluded data remain there.
   Do not copy more data unless requested.

## Rollback

- **Boot/storage:** Fedora 43 USB `/dev/sdb3` is untouched and disconnected;
  reconnect only while powered off and boot its entry if Fedora 45 boot
  validation fails. Fedora 45 boot uses internal `sda1`/`sda2`/`sda3` only.
- **Minimal migration:** copied files are backed up under
  `/mnt/nvme/ws24-logs/f45-migration-backup-20261221T175006Z/` for any
  pre-existing differing files; `f45-migration-apply.py --fix-ownership` fixed
  parent ownership.
- **Code/docs:** revert the latest commits with `git revert`; no production data
  is stored in git. Service rollback for self-heal changes: disable
  `system-autoheal.timer`/`device-manager-recover.timer` and remove the
  `/etc/systemd/system/nebula.service.d/20-restart.conf` and
  `/etc/systemd/system/rustdesk.service.d/20-restart.conf` drop-ins if needed.

## Next unit

**Unit: final external closure and steady-state verification.** Dismiss the
GitGuardian false positive (or obtain explicit approval for a PR #8 history
rewrite), then run the end-to-end verification in the repository readme and confirm
`fleet-baseline.py --audit` remains `errors=0` with no failed units. No further
data copy is planned; keep the Fedora 43 disk offline unless a named project or
file is requested.

## Caveats

- The Fedora 43 disk is offline; the two omitted worktrees and all excluded
  media/cache/backups are unavailable until it is reconnected.
- Lighthouse remains on Fedora 43 with its own baseline; its `accounts-daemon`
  is disabled and the fullscreen warning on Darkhouse is a host-side condition.
- The fleet baseline was recaptured on Fedora 45 at
  `2026-12-21T14:30:19-05:00`; panel hash drift can recur when the Xfce desktop rewrites
  panel state after a session change, in which case recapture the baseline.
- PR #8 `gate`, `lint`, and `static` pass; GitGuardian is the only red check and
  needs the external dashboard action above.
- Optional server/legacy units are intentionally absent on ws24; the two small
  PostgreSQL Docker volumes from Fedora 43 remain on the rollback disk.
