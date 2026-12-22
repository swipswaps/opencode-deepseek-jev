# HANDOFF — ws24 USB-root recovery, evidence automation, and root/home SSD migration (2026-12-20)

> **Superseded:** ws24 now boots Fedora 45 from the internal SATA SSD
> (`/dev/sda3`); the minimal selective migration was applied 2026-12-21 and the
> USB Fedora 43 volume `/dev/sdb3` remains the recovery source. Current durable
> handoff: [`docs/HANDOFF-2026-12-20-f45-boot-recovery.md`](HANDOFF-2026-12-20-f45-boot-recovery.md).

Historical state record for resuming the ws24 control host. This is not a transcript.
Historical measured state is after the controlled reboot at 08:41 EST, 2026-12-20 (Fedora 43 USB boot).

## TL;DR

ws24 is stable on the current boot: the USB JMS578 root disk is bound to
`usb-storage` (UAS disabled for `152d:0578`), the Fedora 45 internal-SSD
`root00`/`home00` views are mounted read-only, kernel console capture writes to
NVMe, no system or user units are failed, and the loopback dashboard/API/editor
endpoints are responding. Safe user-space recovery now runs every 60 seconds and
records solution methods plus recurring flags; a DuckDB-WASM error index and
Incident Evidence view are live; Fleet taskbar/desktop baseline audits cover
ws24, Lighthouse, and Darkhouse.

The remaining structural problem is storage: the running Fedora 43 root/home
(and `root`/`home` subvolumes) still live on the external USB HDD `/dev/sdb3`
(JMS578). The internal SATA SSD `/dev/sda3` has Fedora 45 `root00`/`home00` and
`@opencode` plus **176 GiB free**, while `/dev/sdb3` currently uses **280 GiB**;
a wholesale clone therefore **does not fit**. A migration needs a backup,
space/usage measurement, and a maintenance window. No destructive migration has
been started.

## In plain terms (layman)

The computer is working well right now, but the main operating system and
personal files still live on a fragile USB hard drive. The fast internal SSD
has a newer Fedora 45 system and 176 GiB free, while the USB files use 280 GiB,
so a straight copy does not fit. First make a backup and measure real usage;
then either switch to the internal Fedora 45 and copy only needed files, or use
Btrfs-native snapshot copy tools with updated boot/fstab/initramfs/GRUB and keep
the USB disk as a rollback. Do not raw-copy the disk.

## What will fail

- **A wholesale copy will fail on space:** copying 280 GiB from `sdb3` into
  176 GiB free on `sda3` exhausts the target (`df` measurement 2026-12-20).
- **Skipping fstab/UUID/initramfs/GRUB updates will fail to boot:** Btrfs
  send/receive does not copy the ESP or ext4 `/boot`; Fedora Discussion reports
  kernel-update boot failures when relocated UUID/subvolume and GRUB/initramfs
  are inconsistent (<https://discussion.fedoraproject.org/t/system-wont-boot-after-new-kernel-installed-previously-relocated-to-new-disc/105080>).
- **Raw `dd` cloning can fail/boot incorrectly:** alignment, UUID, and separate
  ESP/boot handling differ; Fedora Discussion reports failed clone attempts and
  recommends subvolume-aware/fresh-install methods
  (<https://discussion.fedoraproject.org/t/cloning-drive-to-new-ssd/87729>).
- **Continuing on USB root can fail under I/O load:** earlier JMS578/sdb
  resets caused sdb/sdc/panic events; the UAS quirk now reduces that risk but
  does not remove the USB HDD failure domain.
- **Deleting USB subvolumes/snapshots or changing boot order before verifying
  leaves no rollback.**

## Verbatim telemetry (measured 2026-12-20)

[2026-12-20T10:02:57-0500] $ python3 scripts/maintenance/fleet-baseline.py --audit
ws24         online taskbar=visible findings=none
Lighthouse   online taskbar=visible findings=none
Darkhouse    online taskbar=visible findings=none
Laptop-new2  planned
audit: /mnt/nvme/syswatch/fleet-baseline-audit.json (errors=0)
[2026-12-20T10:02:57-0500] exit=0

[2026-12-20T10:03:03-0500] $ systemctl --failed --plain --no-legend; systemctl --user --failed --plain --no-legend; systemctl is-active firewalld docker containerd
system_failed_rc=0
user_failed_rc=0
active
active
active
[2026-12-20T10:03:03-0500] exit=0

[2026-12-20T10:03:26-0500] $ findmnt -no TARGET,OPTIONS /mnt/f45-root
/mnt/f45-root ro,nosuid,nodev,noexec,noatime,seclabel,ssd,discard=async,space_cache=v2,subvolid=257,subvol=/root00
[2026-12-20T10:03:26-0500] exit=0

[2026-12-20T10:03:26-0500] $ findmnt -no TARGET,OPTIONS /mnt/f45-home
/mnt/f45-home ro,nosuid,nodev,noexec,noatime,seclabel,ssd,discard=async,space_cache=v2,subvolid=256,subvol=/home00
[2026-12-20T10:03:26-0500] exit=0

[2026-12-20T10:03:04-0500] $ python3 scripts/maintenance/issue-autorecover.py --status
{"active_issues": [], "generated_at": "2026-12-20T10:02:08-05:00", "recurring": [], "storage": {"active_issues": 0, "auto_safe_methods": 5, "recurring_issues": 0, "solution_methods": 16}}
[2026-12-20T10:03:04-0500] exit=0

## Deduced user intent (chat database audit)

Audit target: canonical OpenCode store resolved by `./scripts/db-path.sh`
(`/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/data/opencode/opencode.db`,
2,475,233,280 bytes = 2.4 GiB; `209` sessions, `34,187` messages, `139,085` parts).
The audit was read-only and bounded to the 40 most recently updated sessions
(no account/credential rows were read; secrets were not printed). Evidence:
`docs/evidence/chat-db-audit-2026-12-20.json` and
`docs/evidence/chat-issue-audit-2026-12-20.json`.

- Recent 40 sessions: 10,462 messages (859 user, 9,603 assistant), 2,648 text
  parts, 8,798 reasoning parts, 13,205 tool parts, 1,239 patch parts.
- User-text keyword hits show the intent order: UX (116), push (108), verify
  (101), commit (98), timeout (86), Playwright (70), USB (67), handoff (61),
  reboot (23), rollback (20), baseline (19), sdb3 (18), migrate (15), Fedora 45
  (11), migration (9), taskbar (7), DuckDNS (7), noise (4), DuckDB (1),
  internal-SSD/root-home (1 each in that narrow recent window; all-text hits:
  migration 327, migrate 303, internal SSD 82, root/home 94, DuckDB 65,
  auto-recover 66).
- Bounded `scripts/issue-solutions.py --recent 40 --top 12`: 325 error parts,
  325 paired fixes, 18 recurring signatures (top: guard block 206, guard
  policy block 53, edit oldString mismatch 14, aborted tool 13, HTTP status 9).
- **Intent:** the operator wants an evidence-driven, reproducible, autonomous
  ws24: explicit verification and commits, low-latency UX without hidden/time-out
  hacks, deduplicated actionable errors and persisted fixes, automatic safe
  recovery with recurring flags, fleet-wide baselines, and a durable plan to move
  root/home off the unreliable USB HDD to the internal SSD. The operator
  explicitly values measured decisions over arbitrary timeout values and prefers
  one bounded command over manual command cascades.

## Answers checked

- `fleet-baseline.py --capture` and `--audit`: baseline at
  `/mnt/nvme/syswatch/fleet-baseline.json`; audit at 09:10 EST shows ws24,
  Lighthouse, and Darkhouse all **taskbar visible, findings none**, errors 0;
  Laptop-new2 `10.100.0.26` is planned/offline.
- Boot (`journalctl -b 0`): kernel `usb-storage.quirks=152d:0578:u,152d:0583:u`
  and `modprobe.blacklist=radeon,wl`; JMS578 logs “UAS is ignored … using
  usb-storage”, `Driver=usb-storage`, no `sdb`/`sdc`/Btrfs errors; root capture
  `/mnt/nvme/ws24-logs/kernel-console.log` is ~4.0 MB and
  `kernel-capture-errors.log` contains only USB disconnect history (no Btrfs I/O
  errors in this boot).
- Services: `firewalld`, `containerd`, `docker`, `ws24-f45-readonly`,
  `ws24-kernel-capture` active; `systemctl --failed` and `systemctl --user
  --failed` both empty; `opencode-boot-recover.service` completed successfully
  08:47 after containerd/docker ordering was corrected.
- Storage: `/mnt/f45-root` = `/dev/sda3[/root00]`,
  `/mnt/f45-home` = `/dev/sda3[/home00]`, both
  `ro,nosuid,nodev,noexec,noatime`; `/mnt/nvme` = `/dev/sda3[/@opencode]` rw;
  `/` and `/home` = `/dev/sdb3[/root]` and `[/home]` rw.
- Automation/telemetry: `ws24-autorecover.timer` active (60s); ledger
  `/mnt/nvme/syswatch/remediation.db`: 16 methods, 5 auto-safe, 14 verified;
  active issues 0, recurring 0; `/api/system` errors 0, warnings 15 historical
  (24h peaks/slow-start/USB history), current resource flags none (load 6.55/4
  CPU, IO 26%, D-state 2, swap 3.16 GB, available RAM 2.86 GB at 09:11).
- Web/UI: `:5099` and `:4096` return expected 401 unauthenticated; last-5m
  Caddy 502/DNS timeout count 0 (6 startup-time 502s occurred before web was
  ready); Playwright System and Incident Evidence desktop/mobile tests PASS;
  README audit 8/0.

## What changed

- **Boot/storage recovery:** `scripts/maintenance/usb-uas-guard.py` (UAS quirks
  for `152d:0578` + `radeon,wl` blacklist), `kernel-console-capture.py` (root
  NVMe kernel capture), `boot-housekeeping.py` (legacy snapshot cleanup, default
  Btrfs subvolume repair for snapshot 372, GRUB limit 10 + atomic refresh,
  grub-btrfsd), `fstab-gvfs-show.py`, and `f45-storage-helper.py` (hybrid
  read-only F45 mounts + root-password-gated helper + per-mount
  `remount,bind,ro` enforcement).
- **Docker/systemd safety:** `docker-order-guard.py` removed the conflicting
  `firewalld.service.d/after-docker.conf` drop-in; Docker now orders after
  containerd/firewalld. System/user failed units are zero after the reboot.
- **Evidence/telemetry:** `collect-error-evidence.py`, `duckdb-error-index.mjs`
  (DuckDB-WASM 1.5.4, offline ETL; native DuckDB wheels SIGILL on this older
  CPU), `incident-knowledge.json`, `web/src/components/IncidentExplorer.jsx`
  (D3 graph + 15-min swimlanes + timeline markers), `DuckDbErrorSearch.jsx`
  (searchable error clusters + verified/proposed solutions on System),
  `RemediationPanel.jsx`, `/api/incidents`, `/api/incident-timeline`,
  `/api/remediation`.
- **Safe auto-recovery:** `issue-autorecover.py` v3 (rule version 3) with
  bounded actions: restore taskbar from fullscreen occlusion, restart panel with
  re-probe settle, remove only definitive stale `opencode-caddy`/web containers,
  restart `opencode-web` when ports are down, reset stale RustDesk wrapper
  failed state; root-required issues are flagged with stored methods and call
  `flag_root` only (self-test: 5 auto-safe / 16 stored methods, no sudo path).
  Probe classification distinguishes definitive `no containerd Task set` from
  timeout/inconclusive errors; actions, issues and recurring reasons are stored
  in SQLite + JSONL + JSON snapshot.
- **Fleet baseline:** `fleet-baseline.py` captures all mesh nodes (local ws24 +
  SSH Lighthouse/Darkhouse, ctypes/libX11 fallback for hosts without wmctrl);
  baseline/audit artifacts under `/mnt/nvme/syswatch/` and repo `data/observability/`.
- **UX/collector fixes:** System/Incident UX audit changes (theme contrast,
  small-button targets, 11px labels, top-of-page DuckDB search), lifecycle
  stale-unhealthy filtering, journal noise filter, Caddy `dial_timeout 15s`,
  current-vs-historical resource severity split.
- **Documentation/evidence:** this handoff plus
  `docs/evidence/chat-db-audit-2026-12-20.json` and
  `docs/evidence/chat-issue-audit-2026-12-20.json`; README upgraded with the
  current verified state and migration references.

## Root/home migration to the internal SSD

### Measured layout and constraints (2026-12-20)

| Device | Size / FS | Current use | Contents |
|---|---|---|---|
| `/dev/sdb3` (USB HDD, JMS578) | 930 GiB Btrfs `974787f9-…` | 280 GiB used / 644 GiB free | Fedora 43 (EOL) `root` mounted `/`, `home` mounted `/home`; `/boot` on `sdb2` ext4 (393M/974M), ESP `sdb1` (20M/599M) |
| `/dev/sda3` (internal SATA SSD) | 221 GiB Btrfs `b481d3f6-…` | 42 GiB used / 176 GiB free (69 GiB allocated, ~152 GiB unallocated) | Fedora 45 (supported through 2027-12-08) `root00`, `home00`; `@opencode` mounted `/mnt/nvme` rw; `sda2` F45 `/boot` 2 GiB ext4, `sda1` F45 ESP 2 GiB vfat |

The running OS is Fedora 43 KDE (support expired); Fedora 45 Xfce is already
installed and internally bootable (`Boot0003` in UEFI, current default order
still starts the external USB Fedora 43 `Boot0005`). The full USB Btrfs usage is
larger than the internal free space, so **do not attempt a raw clone or a full
send/receive of all subvolumes**. Exact `/home`/`/var` sizes still need a
root-level bounded measurement (owner `du` timed out over the USB HDD); use
that before choosing data sets.

### Recommended staged approach

1. **Backup and inventory first (no destructive step):**
   - Stop writes to Docker/Postgres/n8n/OpenCode, take/verify a backup of
     `/home/owner` (critical repos, browser profiles, app config), Postgres,
     n8n data, Docker data-root, and current root `/etc` + `/boot`.
   - With root, measure per-path usage (`du -xsh` or Btrfs qgroup) and classify
     what must migrate; archive/delete only with explicit confirmation.
   - Keep the USB HDD and its `root`/`home` subvolumes plus `/boot`/ESP intact as
     rollback; do not `dd` raw disks (Fedora forum reports alignment/UUID and
     boot failures) and do not delete snapshots until the new boot is proven.
2. **Choose target architecture in a maintenance window:**
   - **Option A (recommended for support/latency): keep Fedora 45 on the
     internal SSD as the target OS** (already has `root00`/`home00`, `sda1`
     ESP, `sda2` boot) and migrate only the required data/config from Fedora 43
     USB root/home after pruning/archiving. This avoids moving an EOL Fedora 43
     system and uses the internal boot chain; validate F45 boots first from the
     UEFI menu before removing the USB fallback.
   - **Option B (preserve Fedora 43): copy subvolumes with Btrfs-native
     snapshot/send/receive** into new subvolumes on `sda3` (e.g. `@f43-root`,
     `@f43-home`); avoid raw `dd` (Fedora Discussion reports alignment/UUID/boot
     failures: <https://discussion.fedoraproject.org/t/cloning-drive-to-new-ssd/87729>);
     copy `/boot`/ESP or reuse a verified boot
     partition; update `/etc/fstab` UUID/subvolume and kernel rootflags; chroot
     to regenerate initramfs/GRUB (`grub2-editenv - create`,
     `grub2-mkconfig -o /boot/grub2/grub.cfg`, `dracut --regenerate-all
     --force`), then test with the old USB boot entry still available.
   - **Option C (lowest immediate risk, partial gain): move only hot data**
     (OpenCode/DB/Docker/Postgres already largely NVMe; move heavy `/home`
     directories or archive to `/mnt/nvme` or another disk) while root/boot stay
     on USB; this improves latency but does **not** remove the USB boot/panic
     risk.
3. **Validation gates after migration:** UEFI/internal boot entry, `findmnt
   --verify`, `/proc/cmdline` root UUID/subvol correct, both F45 and F43 mounts
   as intended, `systemctl --failed`/`--user --failed` empty, Docker after
   containerd/firewalld, endpoints 401/200, auto-recover active/recurring 0,
   `fleet-baseline --audit` clean, kernel capture no sdb/sdc/Btrfs errors, and
   snapshot rollback/backup restoration tested. Roll back by booting the USB
   entry or restoring fstab/GRUB from the timestamped backups.

## Outstanding work

### Sense 1 — outstanding defects/residual risks (known now)

- **Root/home remain on the USB HDD (`sdb3`)**: this is the dominant
  reliability/panic/latency risk; the internal SSD migration above is not
  started. Root disk USB remains a single point of failure.
- **Capacity constraint:** `sdb3` uses 280 GiB vs `sda3` 176 GiB free; full
  migration cannot fit without measurement, pruning, archival, or switching to
  Fedora 45 with selective data migration.
- **Dual-OS boot order:** UEFI still defaults to external Fedora 43
  (`Boot0005`); Fedora 45 internal (`Boot0003`) is installed but not the
  default. Do not change until its boot is tested and backed up.
- **Historical telemetry still visible:** resource 24h peaks (IO 83.9%, load
  27.2, memory min 0.62 GB, swap max 6.11 GB, D-state 28) and slow-start/USB-disconnect history remain warnings until the 24h window ages out; current
  flags at 09:11 are none. `swap` still carries old pages (~3.16 GB) and the
  OpenCode TUI is active (~0.9 GB RSS).
- **Boot is still slow on USB root:** first boot after 08:41 had containerd
  initial failure/restart (08:43–08:44), Docker active at 08:46, and six Caddy
  502s during 08:43–08:47 startup; after ready, last-5m 502 count is 0. Root
  capture works, but `efi_pstore` remains disabled (`pstore_disable=Y`) so
  panic console capture still depends on the NVMe logger.
- **`firewalld` was inactive on the prior boot** (now active after reboot);
  `opencode-boot-recover.service` previously failed (now completed successfully
  at 08:47); `rustdesk.service` autostart wrapper can fail when Flatpak is
  already running (auto-reset rule now handles stale failed state).
- **Fleet scope:** auto-recovery runs locally on ws24; remote Lighthouse and
  Darkhouse only have read-only baseline probes/audit (no remote remediation).
- **Not all historical logs are in chat DB:** chat DB audit is bounded to recent
  40 sessions; the 2.4 GiB DB grows; no credentials were read/printed.

### Sense 2 — outstanding backlog (not started / next queue)

1. **Root/home SSD migration preflight + scripted maintenance window** (highest
   priority; needs operator sudo, backup, root-level size measurement, explicit
   approval). Decide Option A (Fedora 45 internal + selective data) vs Option B
   (Btrfs-native F43 subvolume copy) vs Option C (hot-data-only partial move).
2. **Root-level migration automation** following Btrfs-native rules: preflight
   space check, stop DB/Docker/OpenCode, consistency gate, `btrfs send/receive`
   or rsync with resume, fstab backup + `findmnt --verify`, chroot
   `dracut --regenerate-all --force`/`grub2-mkconfig`/`grub2-editenv - create`,
   atomic UEFI boot-order switch with USB rollback, post-reboot baseline/tests.
3. **Scheduled DuckDB/evidence refresh** (currently manual
   `collect-error-evidence.py --build` + `duckdb-error-index.mjs --build`), plus
   solution-outcome feedback into `solutions` scoring.
4. **Fleet-wide automation:** schedule `fleet-baseline.py --audit`, add safe
   remote recovery rules for Lighthouse/Darkhouse after explicit approval, and
   reconcile any fullscreen/taskbar warnings.
5. **Boot-time reduction follow-up:** prebuild/trim Docker/containerd startup,
   verify no Caddy startup 502s after the next clean boot, and decide whether to
   enable/validate EFI pstore (`efi_pstore.pstore_disable=0`) or accept NVMe
   capture as the evidence path.
6. **Hardware/network residual:** Lighthouse b43 RF/wired remediation, no
   WPA2/WPA3 AP hardware, Postgres DSN/role, no open backchannel by default.
   See existing handoffs/plans for those parallel tracks.

## Rollback

- **Boot/config changes:** `/etc/default/grub.bak-*`, `/etc/modprobe.d/*.bak-*`,
  `/etc/fstab.bak-*`; GRUB/kernel backups under `/mnt/nvme/ws24-logs/`
  (`grub.cfg.bak-*`, `snapshot-cleanup-backup-*.json`,
  `firewalld-after-docker.conf.bak-20261219T201157Z`); restore drop-in only if
  intentionally reverting the ordering fix. Root capture can be stopped with
  `sudo systemctl disable --now ws24-kernel-capture.service`; user auto-recovery
  with `systemctl --user disable --now ws24-autorecover.timer`.
- **F45/read-only:** `ws24-f45-readonly.service` and the two fstab entries are
  additive; unmount `/mnt/f45-root` / `/mnt/f45-home` and restore previous fstab
  backup if removing.
- **Migration:** keep `/dev/sdb3` root/home/boot/ESP untouched as rollback and
  preserve old UEFI entries (`Boot0005` external Fedora 43, `Boot0003` internal
  Fedora 45). Keep new Btrfs subvolumes read-only until boot verification; restore
  fstab/GRUB/ESP backups or boot the USB entry on failure. Do not delete old
  subvolumes or snapshots before verification; keep all 280 GiB/USB rollback
  data intact until verified.
- **Code/docs:** commit that lands this handoff can be reverted with `git revert
  <commit>` after review; no production data is in git.

## Next unit

**Unit: root/home SSD migration preflight only (non-destructive).** With
operator approval and sudo:
1. Take a verified backup and stop write-heavy services in a maintenance window.
2. Measure root/home/subvolume usage (`du -xsh`, Btrfs qgroup/subvolume list) and
   compare against 176 GiB free on `sda3`.
3. Select Option A/B/C from the migration section, write a reviewed script and
   second handoff; do not start the copy or delete anything in this unit.
4. Meanwhile keep the 60s auto-recovery timer, fleet baseline audit, and read-only
   System/Incident Evidence checks active; re-run `fleet-baseline --audit` after
   any intentional desktop/package change.

## Caveats

- Migration has **not** been executed; all statements about target capacity are
  from `df`/`lsblk`/`btrfs filesystem usage` measurements at 09:40–09:42 EST.
  Owner-level `du` on `/home/owner` timed out over the USB disk; get root-level
  bounded measurements before planning copy sizes.
- Forum posts and community scripts are treated as engineering evidence, not
  authority: Fedora Discussion warns that Btrfs send/receive does not copy ESP or
  ext4 `/boot`, that UUID/subvolume/fstab and GRUB/initramfs must be updated, and
  that raw `dd` cloning can misalign/problem-boot; `layout-scripts/btrfs-layout`
  and Btrfs Assistant provide practical guardrails (space checks, fstab
  validation, GRUB top-level assumptions, rollback) but must be reviewed for
  this host's dual-OS layout. Official Btrfs docs define `btrfs send/receive` and
  subvolume semantics; systemd docs define mount/fstab behavior.
- Chat audit is read-only and bounded to recent 40 of 209 sessions; it did not
  read credentials/account tables or print message bodies. Evidence JSON contains
  aggregate keyword counts and session titles only.
- The earlier timeout values are failure bounds, not root-cause fixes; current
  fixes are the validated UAS/radeon config, Docker/firewalld ordering repair,
  read-only mount enforcement, probe classification, and versioned recovery
  ledger.
- `firewalld` is active on this boot and system/user failed-unit lists are empty;
  re-check them after any future reboot or package update.

## References (official docs, forum reports, GitHub code)

- Btrfs subvolumes/send/receive/mount options:
  <https://btrfs.readthedocs.io/en/latest/Subvolumes.html>,
  <https://btrfs.readthedocs.io/en/latest/btrfs-send.html>,
  <https://btrfs.readthedocs.io/en/latest/ch-mount-options.html>
- systemd mount/fstab generation:
  <https://www.freedesktop.org/software/systemd/man/latest/systemd.mount.html>,
  <https://www.freedesktop.org/software/systemd/man/latest/systemd-fstab-generator.html>
- Fedora Discussion — moving root/home/boot to NVMe and GRUB/initramfs update
  pitfalls: <https://discussion.fedoraproject.org/t/system-wont-boot-after-new-kernel-installed-previously-relocated-to-new-disc/105080>
- Fedora Discussion — cloning a Fedora drive to SSD (use Btrfs subvolumes, not
  raw `dd`; ESP/ext4 boot not copied by Btrfs tools):
  <https://discussion.fedoraproject.org/t/cloning-drive-to-new-ssd/87729>
- Fedora Discussion — migrating `/home` to a dedicated Btrfs drive:
  <https://discussion.fedoraproject.org/t/upgrading-btrfs-home-mount-with-dedicated-drive/70749>
- `layout-scripts/btrfs-layout-script` (space check, fstab validation, GRUB
  top-level/default-subvolume handling, confirmation gates):
  <https://github.com/layout-scripts/btrfs-layout-script>
- Btrfs Assistant (subvolume/snapshot restore and rollback UI;
  `garuda-linux/btrfs-assistant` mirror / current GitLab project):
  <https://github.com/garuda-linux/btrfs-assistant>,
  <https://gitlab.com/btrfs-assistant/btrfs-assistant>
- Kernel USB mass-storage quirks and UAS disabling:
  <https://docs.kernel.org/usb/mass-storage.html>
- Local evidence files: `docs/evidence/chat-db-audit-2026-12-20.json`,
  `docs/evidence/chat-issue-audit-2026-12-20.json`,
  `/mnt/nvme/syswatch/fleet-baseline-audit.json`,
  `/mnt/nvme/syswatch/remediation.db`.
