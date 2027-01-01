# Maintenance suite — ws24 (JEF)

Detailed reference for the `maint` suite that recovers the OpenCode + DeepSeek +
Jev stack on ws24 and moves its data disk to the USB-3 SATA SSD.

## Why this exists

ws24 is a Toshiba laptop with a slow SMR HDD for `/` and `/home`, and an external
data disk on USB. The stack (Docker data-root, PostgreSQL, Firefox profile, the
OpenCode database) lives on that external disk. Originally the disk was a flaky
JMS583 NVMe bridge on a USB-2 (480 Mb/s) link; the suite moved the data to a
JMS578 SATA SSD and onto the USB-3 (5 Gb/s) port. Recovery must be automatic
after a boot where the USB disk is late, and the migration must be reversible.

## Layout (`scripts/maintenance/`)

- `maint` — dispatcher; self-elevates privileged subcommands (`recover`,
  `pivot`, `migrate`, `boot-guard`, `firewalld`, `wizard`, ...).
- `recover.sh` — stack recovery: mount gate → pgdata bind → `postgresql` →
  `containerd`+docker → user manager → web user unit → container-health wait →
  `syswatch.timer` → verbatim verify. Used by the boot guard.
- `migrate-storage.sh` — migrate the device behind `/mnt/nvme`; supports a whole
  ext4 device or a btrfs subvolume (`--subvol`), with `--reuse` to resume.
- `pivot-usb3ssd.sh` — guided one-command pivot (preflight → confirm → migrate →
  prompt power-off for the cable swap → post-boot verify unit).
- `boot-guard.sh` — install the boot recovery unit (`After=mnt-nvme.mount
  docker.service user@1000.service`).
- `firewalld-fix.sh` — repair/disable firewalld; removes an ordering-cycle drop-in.
- `ssh-keepalive.sh` (client) / `ssh-harden-server.sh` (ws24) — SSH keepalive + mosh.
- `inspect-ssd.sh` — read-only btrfs layout/space inspection.
- `check-invariants.sh` — PGDATA-on-USB, fstab, journal checks.
- `wizard-v3.sh` … `wizard-v8.sh` — the guided wizard; v8 is current.
- `device-manager.py` / `device-manager-install.sh` — SQLite-managed Wi-Fi
  lifecycle and bounded recovery. Defers `connecting*`, waits 45 s, requires
  two consecutive failures plus a 300 s hardware cooldown, serializes runs
  with an overlap lock, and uses a 60 s timer. For the primary role it also
  probes the default route and gateway (`ping -I iface`) each cycle: an
  attached-without-path radio is treated as disconnected only after two
  consecutive failed probes (hysteresis recorded as `path_probe` events), then
  disconnected and reconnected without a driver reload. Install with
  `sudo bash scripts/maintenance/device-manager-install.sh`; self-test with
  `python3 scripts/maintenance/device-manager.py --self-test`.
- `node-net-watchdog.py` / `node-net-fleet.py` — per-node network truth
  (gateway/route/driver/station evidence), bounded recovery with hysteresis
  and circuit breaker, and fleet collection into
  `data/observability/node-networks.json`. Takeover verifies conflicting
  legacy recovery units are inactive/disabled and fails closed otherwise;
  fleet collection selects the freshest state file. Commands:
  `python3 scripts/maintenance/node-net-fleet.py --once`,
  `python3 scripts/maintenance/node-net-fleet.py --deploy --only Lighthouse`,
  `python3 scripts/maintenance/node-net-watchdog.py --self-test`.
- `audit-rules-dedupe.py` — guarded offline dedupe of `/etc/audit/rules.d`
  fragments (keeps first natural-version occurrence, timestamped backups,
  recheck, read-only `augenrules --check`; never loads kernel rules). Commands:
  `python3 scripts/maintenance/audit-rules-dedupe.py --dry-run`,
  `sudo python3 scripts/maintenance/audit-rules-dedupe.py --apply`,
  `python3 scripts/maintenance/audit-rules-dedupe.py --self-test`.
- Top-level helpers: `scripts/host-preflight.sh`, `scripts/usb3-verify.sh`,
  `scripts/check-script-telemetry.py`, `scripts/move-opencode-db.sh`,
  `scripts/response-gate.sh`.

## Operations

```
maint recover                 # full stack, mount gate -> bind -> pg -> containerd/docker -> web -> syswatch
maint pre-update-guard        # before a kernel/GRUB update: ESP + /boot mounted, akmods built (--apply builds)
maint selfcheck               # compare repo suite vs /usr/local/lib/maint-suite (drift)
maint install-suite           # sync the suite to /usr/local (run WITHOUT sudo; it self-elevates)
maint reclaim                 # audit contention; --apply --docker/--relocate=cache|repo with manifests+rollback
maint verify-reclaim          # read-only proof: partials absent, sources present, no failed units, docker/disk/git clean
maint docker-rebuild-audit    # read-only: compose images missing after the prune, with rebuild/pull hint
maint net-fix [--apply]       # client: monitor hysteresis + IPv6 off + shred off; server: dispatcher tunnel filter
maint net-fix-fleet [--apply] # one command: apply + verify server and client (remote-run)
maint reboot-verify --install # user unit writes maint boot-report after login
maint reboot-verify --reboot  # self-elevating reboot; --report prints the newest log
maint pivot                   # guided migration to the USB-3 SSD (prompts for the physical swap)
maint pivot --status          # pending / mount / USB / recent log
maint pivot --verify          # after boot: sdc on USB-3, /mnt/nvme, data, services
maint pivot --rollback        # plug JMicron back; restore fstab
maint migrate --new-device /dev/disk/by-uuid/<uuid> --subvol @opencode --apply --reuse
maint firewalld --disable     # (cycle-free) or --apply/--deep/--revert
maint boot-guard --apply      # install/refresh the boot recovery unit
bash scripts/maintenance/ssh-keepalive.sh       # run on the CLIENT
bash scripts/maintenance/ssh-harden-server.sh   # run on ws24 (self-elevates)
python3 scripts/maintenance/node-net-fleet.py --once                    # collect all three nodes
python3 scripts/maintenance/node-net-fleet.py --deploy --only Lighthouse # verify takeover disables legacy recovery
python3 scripts/maintenance/device-manager.py --self-test
python3 scripts/maintenance/node-net-watchdog.py --self-test
maint preflight               # read-only PASS/FAIL
```

## Backchannel and n8n observability

Read-only snapshots and views for the Network backchannel and n8n tabs are
installed alongside the maintenance suite; see the canonical root guide
[`README.md`](../../README.md#how-to-use) before running anything armed.

```
python3 scripts/maintenance/observability-extras.py --self-test
python3 scripts/maintenance/observability-extras.py --once
systemctl --user is-active observability-extras.timer
python3 scripts/maintenance/observability-extras.py --install-user-timer  # if inactive

# Read-only contention snapshot; run twice ~60s apart for context (observe-only)
bash scripts/pressure-watch.sh

# Timer jitter/idle-IO mitigation for burst-heavy samplers
python3 scripts/maintenance/timer-stagger.py --plan
python3 scripts/maintenance/timer-stagger.py --apply

# Internal loopback n8n metrics + Prometheus/Grafana (official dashboards + alert rules)
python3 scripts/maintenance/n8n-observability.py --status
python3 scripts/maintenance/n8n-observability.py --up

# Heavy-poll sequential coordinator + hot SQLite placement (/mnt/nvme symlinks)
python3 scripts/maintenance/observability-cycle.py --status
python3 scripts/maintenance/observability-cycle.py --install-service
python3 scripts/maintenance/migrate-observability-storage.py --plan
python3 scripts/maintenance/migrate-observability-storage.py --plan-n8n

# In-app n8n editor bridge + reviewed community add-on
python3 scripts/maintenance/n8n-editor-proxy.py --install-service
python3 scripts/maintenance/n8n-plugins.py --status
python3 scripts/maintenance/n8n-plugins.py --install observability

# Crash/memory safeguards (resource gate + applied earlyoom policy)
python3 scripts/maintenance/resource-gate.py --check
python3 scripts/maintenance/resource-gate.py --run -- <heavy-command>
python3 scripts/maintenance/memory-guard.py --plan
sudo python3 scripts/maintenance/memory-guard.py --apply   # operator sudo required
python3 scripts/maintenance/service-steward.py --check     # observe-only PSI/cgroup findings
python3 scripts/maintenance/service-steward.py --plan
python3 scripts/maintenance/service-steward.py --self-test
python3 scripts/maintenance/usb-uas-guard.py --plan
sudo python3 scripts/maintenance/usb-uas-guard.py --apply   # operator sudo required; reboot afterward
python3 scripts/maintenance/github-auth-sync.py --status    # check gh auth + branch drift (no secrets printed)
python3 scripts/maintenance/github-auth-sync.py --login --web --push   # browser/device login, setup-git, push current branch
python3 scripts/maintenance/github-auth-sync.py --login --token-file /path/gh-token --push
python3 scripts/maintenance/repo-sync-activate.py --plan    # compare checkout with origin; show service activation plan
python3 scripts/maintenance/repo-sync-activate.py --apply   # fast-forward clean checkout + install user capture/auto-recover services
sudo python3 scripts/maintenance/repo-sync-activate.py --apply   # same plus root kernel-capture unit
python3 scripts/maintenance/kernel-console-capture.py --status
sudo python3 scripts/maintenance/boot-housekeeping.py --apply   # one-shot: root capture + old snapshots + GRUB cap/refresh
sudo python3 scripts/maintenance/fstab-gvfs-show.py --apply    # show internal /mnt/nvme sda3 in Thunar (x-gvfs-show)
python3 scripts/maintenance/f45-storage-helper.py --install-user-service  # unprivileged helper for :5099 F45 controls
sudo python3 scripts/maintenance/f45-storage-helper.py --install-automount  # add read-only fstab auto-mounts + Dolphin icons
bash scripts/maintenance/watch-f43-preflight.sh --once   # verbatim telemetry + ETA for a running f45 preflight (sudo for /proc io counters)
bash scripts/maintenance/watch-f43-preflight.sh --interval 5   # loop until preflight exits, then print newest report verdict lines
bash scripts/maintenance/watch-f43-preflight.sh --self-test
python3 scripts/maintenance/collect-error-evidence.py --build
node scripts/maintenance/duckdb-error-index.mjs --build
node scripts/maintenance/duckdb-error-index.mjs --search "btrfs sdb"   # ad-hoc DuckDB similarity (WASM startup ~7s)
bash scripts/maintenance/rebuild-error-index.sh   # both ETL steps; hourly via observability-cycle.py
bash scripts/maintenance/xdg-portal-xfce-fix.sh --status|--install|--uninstall|--self-test  # XFCE portal Requisite + Qt autostart env
python3 scripts/maintenance/fleet-baseline.py --capture   # baseline all mesh nodes (desktop/taskbar/config/services)
python3 scripts/maintenance/fleet-baseline.py --audit
python3 scripts/maintenance/fleet-baseline.py --show
python3 scripts/maintenance/issue-autorecover.py --once   # timer-driven safe recovery + solution_methods DB
python3 scripts/maintenance/issue-autorecover.py --status
python3 scripts/test-incident-explorer.py --self-test

python3 scripts/maintenance/wifi-backchannel.py --plan
python3 scripts/maintenance/wifi-backchannel.py --status

# bounded e2e: one hidden sudo prompt, 600s hold, cleanup on timeout/Ctrl-C
python3 scripts/maintenance/run-recorded-operator.py --name wifi-backchannel-use -- python3 scripts/maintenance/backchannel-e2e.py --arm --hold-seconds 600

# Playwright desktop/mobile verifies /app/#network and /app/#n8n
set -a; . ./.env.local; set +a
/home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py --self-test
/home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py
```

- The collector writes only `data/observability/backchannel.json` and
  `data/observability/n8n.json`; it never writes n8n or the radios. n8n is
  installed but stopped by default; do not expose `tcp/5678` or `~/.n8n/config`.
- Backchannel monitoring is on-demand: `latest PASS` is the last recorded armed
  run, not a continuous AP; use `mode AP`/`mode managed` in the host RF row and
  compare cumulative `iw station dump` counter deltas over two samples. See the
  root README for thresholds, security limits, and official/forum/GitHub
  references.
- Resource contention is tracked separately from connectivity: the collector
  adds `resources`/`resource_issues` to `backchannel.json` and `host_resources`
  to `n8n.json` (local `/proc` + 24h syswatch peaks; Darkhouse/Lighthouse
  current `/proc` over existing SSH). Flags use IO full ≥30%, load/CPU ≥2,
  memory available <15%, swap used ≥50%, D-state ≥5, with critical tiers in
  `RESOURCE_THRESHOLDS`. Current audit flags are ws24-only; investigate with
  `pressure-watch.sh` twice ~60s apart and do not auto-kill from the monitor.
  Triage also found `data/observability` SQLite stores on `/home` btrfs
  (`/dev/sdb3`) and synchronized timer bursts; `timer-stagger.py` adds jitter
  and idle-I/O to heavy user samplers. Moving observability DBs to `/mnt/nvme`
  with a container mount plan remains a maintenance-window follow-up.
- n8n metrics are enabled via `n8n-observability.py`: loopback-only
  `n8n-metrics.service` (`N8N_METRICS=true`, 127.0.0.1:5678), Prometheus
  (127.0.0.1:19090), Grafana (127.0.0.1:3001), and 14 vendored official
  `n8n-observability` dashboards (see `docker/n8n-observability/README.md`).
  n8n 1.95.3 exposes base metrics only; newer dashboard panels stay empty until
  a deliberate upgrade.
- Backchannel AP profiles set NetworkManager `ap-isolation=1`; optional
  `--tls-ca/--tls-cert/--tls-key` enables TLS 1.3 mutual-certificate transport
  with 0600 key checks (self-tested). Live radio e2e requires operator sudo.
- Both timer strategies are implemented: `timer-stagger.py` jitter/idle I/O on
  remaining user timers, and `observability-cycle.timer` runs topology-collect,
  node-net-fleet, mesh-soak-report, desktop-forensics, and lifecycle-watch
  sequentially with phase offsets, `OnUnitInactiveSec=15s`, jitter, and idle IO;
  the five legacy timers are disabled while `observability-extras.timer` and
  safety/recovery timers stay independent.
- Hot SQLite DBs `lifecycle.db` and `desktop-forensics.db` are symlinked to
  `/mnt/nvme/observability-data` (with `*.pre-nvme-*` backups and WAL/SHM on
  `/dev/sda3`); `lifecycle-watch.sh` has query indexes + `synchronous=NORMAL`,
  and `desktop-forensics.py` bounds journal size/autocheckpoint.
- n8n community add-on: `@nonagenticai/n8n-nodes-observability@0.2.3` is
  installed with scripts disabled and verified healthy; `n8n-plugins.py` is the
  allowlisted installer/status helper. Built-in metrics + official dashboards +
  Prometheus alert rules remain the alerting path; no Alertmanager receiver is
  configured yet. n8n DB is symlinked to `/mnt/nvme/n8n-data/database.sqlite`.
- In-app n8n editor: `n8n-editor-proxy.service` binds `172.28.0.1:5679`
  (Caddy-only allowlist `172.28.0.2`/`.3`, since Docker may reassign those on
  container recreate), verifies dashboard Basic auth, strips the header, and
  relays HTTP/WebSocket to loopback n8n; Caddy routes `/n8n/*` + `/rest/*` and
  `/app/#n8n-editor` embeds `/n8n/` with Open-new-tab.
- System view: `observability-extras.py` writes read-only `system.json` (apps/
  services/timers/containers/resources/storage and deduped redacted events);
  `/api/system` + `/app/#system` expose it with no action buttons.
- Journal searches on the nodes: `observability-extras.py` asks each node for
  the radio warnings of the last 2 h. A node searches at most every 10 min,
  never twice at once, last in the queue for processor and disk (`nice`,
  `ionice`, `flock`), and keeps the result in `$XDG_RUNTIME_DIR/jev-journal`.
  Never use `journalctl -n N --since DATE` for few matches: it goes back until
  it has N lines, through the whole journal if need be. Give only the date and
  use `tail`. On 2026-12-31 that kept the hard disk of Darkhouse 95 % busy.
- NetworkManager tray: `nm-applet` restored with active XFCE session env after
  clearing the `host-autoheal` circuit; System tab reports running/ok.
- 2026-12-18 16:00 ws24 hard freeze: unclean journals/pstore empty; last
  syswatch sample 16:00:34 showed load1 34.25, zram swap 6.85GB/7.2GB,
  mem_avail 1.18GB, D-state 10 under opencode/Firefox/tailscaled/Playwright
  load; earlyoom -m 4 -M 409600 never fired. resource-gate + cgroup limits,
  observability-cycle pressure backoff, service/container memory limits, and
  previous-boot System evidence implemented; memory-guard earlyoom policy
  applied by operator at 18:00 EDT (backup `/etc/default/earlyoom.bak-20261218T230030Z`,
  active PID 269448, NRestarts=0).
- 2026-12-18 19:11/19:20 crash (kernel panic with sdb/sdc): root/home is on
  external USB HDD ST1000LM035 behind JMicron JMS578 `152d:0578` using `uas`;
  boot quirk only covered wrong ID `152d:0583`. `usb-uas-guard.py` stages
  `usb-storage.quirks=152d:0578:u,152d:0583:u` in grub/modprobe/grubby and
  blacklists unused `wl` (Realtek-only wifi; kernel taint warning). Operator
  must run `sudo usb-uas-guard.py --apply` and reboot; System tab flags risk.
  Post-crash, Docker left Caddy in a stale running-with-no-task state with no
  port bindings; removing/recreating `opencode-caddy` and recreating
  `opencode-deepseek-web` restored `:5099`/`:4096` (restart Docker or recreate
  containers if this recurs after an unclean shutdown).
- 2026-12-18 20:55–21:12 reboot failures: guard script `ADD_ARGS` dropped
  `modprobe.blacklist=radeon` (left only `wl`), so boot loaded `radeon` alongside
  `amdgpu`; attempt 2 stopped at 20:59:45 after early userspace, attempt 1 had
  no kernel journal (3m10 gap). Boot 3 took 8m05 (containerd timeout/Docker
  4m25 on USB root). Fixed script to always add/remove `radeon,wl`, self-test
  guards it, and System flags `radeon loaded without blacklist`; operator must
  re-run `sudo usb-uas-guard.py --apply` and reboot. UAS quirk itself worked
  (Driver=usb-storage; `uas` may stay loaded unbound).

## Design notes

- **Mount name is stable.** Docker data-root, the Postgres bind, the opencode
  symlink, and the boot guard all use `/mnt/nvme`; the pivot only changes which
  UUID/subvolume backs it. Rollback is an fstab swap.
- **btrfs subvolume.** The Fedora 25 SSD keeps its `root00`/`home00`; the suite
  creates `@opencode` and copies into it (`rsync -aHAX` to preserve SELinux
  labels under Enforcing).
- **Submounts pin the disk.** `umount /mnt/nvme` fails on bind/overlay submounts
  even when `fuser` shows no process; the suite stops `containerd`, unmounts the
  pgdata bind, and uses `umount -R`, printing `findmnt -R` on failure.
- **Docker containers** run under `containerd`, which stays `active` when only
  `docker`/`docker.socket` are stopped; stopping `containerd` releases the
  overlay mounts.
- **rsync exit 23** means "some attrs not transferred" (e.g. the ext4
  `lost+found` SELinux xattr onto btrfs); `--exclude=/lost+found` and treating
  23 as non-fatal (then verifying SQLite/`pg_controldata`) is intentional.
- **Never create the symlink target.** If `/mnt/nvme` is not the verified disk,
  the recovery fails closed instead of writing into the internal HDD.
- **One recovery owner per node.** `node-net-watchdog` and
  `device-manager-recover` must not both drive NetworkManager: the old timer
  reactivates a radio while the watchdog is quiescing it. Takeover now verifies
  legacy timers/services are disabled and fails closed, and fleet collection
  reads the freshest state file rather than a stale legacy path.

## Verification

- Syntax: `bash -n` across all shell scripts, `python3 -c 'ast.parse(...)'` for Python.
- Telemetry: `scripts/check-script-telemetry.py <script>` → 0 findings; for a
  report, `--report <draft>` requires a verbatim `$ command` + ISO timestamp +
  `exit=<code>` block (also enforced by `answer-audit.py --require-telemetry`).
- Shellcheck: `shellcheck -S error` clean on the suite.
- Data/USB: `scripts/usb3-verify.sh` (USB-3 5000M, `/mnt/nvme` on a USB disk,
  data present) and `check-invariants.sh`.
- Boot: `systemd-analyze` and `systemd-analyze blame`.

## Gate scope

- Live replies and non-doc drafts: the full gate (`response-gate.py` /
  `maint lint`) — answer contract, actionable, command paths, placeholders,
  portability, host preflight.
- `docs/` historical reports: answer contract + report gate + host preflight.
  Execution heuristics (actionable/paths/placeholders/portability) are skipped
  because those files are records, not re-runnable operator advice.
- `scripts/install-git-hooks.sh` installs a pre-commit hook, and
  `.github/workflows/response-gate.yml` runs the same report contract in CI.

## References

- systemd unit ordering and mounts: `man 5 systemd.unit`, `man 5 systemd.mount`,
  `man 5 systemd.exec`; `man 8 umount`; `man 5 fstab`; `man 8 systemd-analyze`.
  https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html
- `nofail` / `x-systemd.device-timeout` / `x-systemd.requires-mounts-for`:
  `man 5 systemd.mount`, https://www.freedesktop.org/software/systemd/man/latest/systemd.mount.html
- rsync `-aHAX`, `--partial`, `--delete`, `--exclude`, exit code 23:
  `man 1 rsync`, https://rsync.samba.org/manual.html
- btrfs subvolumes: `man 8 btrfs-subvolume`, https://btrfs.readthedocs.io/
- Docker data-root: https://docs.docker.com/reference/cli/dockerd/ ; containerd:
  https://containerd.io/
- mosh: https://mosh.org/
- SSH keepalive: `man 5 ssh_config` (`ServerAliveInterval`,
  `ServerAliveCountMax`, `TCPKeepAlive`); `man 5 sshd_config`
  (`ClientAliveInterval`, `ClientAliveCountMax`).
  https://man.openbsd.org/ssh_config
- USB storage quirks (`usb-storage.quirks=VID:PID:flags`, the `u` flag disables UAS):
  https://docs.kernel.org/usb/mass-storage.html
  and https://docs.kernel.org/admin-guide/kernel-parameters.html
- SELinux file labels: `man 8 restorecon`; the `seclabel` mount option.
- OpenCode: https://opencode.ai/docs ; the recover script cites OpenCode PR
  #58227 for the "do not create the readme/db target on an unverified mount"
  guard.
- Fedora: https://docs.fedoraproject.org/

## Current status (measured 2026-12-11)

- `boot-efi.mount` is active (mounted); the ~38 s is the SMR `sda` device
  enumerating, not a mount failure. Remaining risk: a kernel/GRUB update while
  the ESP is late.
- `akmods.service` is `success` (`--from-init`, ~0.9 s) because `wl` and
  `v4l2loopback` are prebuilt for the running kernel; after a kernel update run
  `sudo akmods --force` before rebooting.
- `docker.service` remains the dominant boot cost; the auto-start set was trimmed
  to the six running essentials on 2026-12-11.
- Fedora 25 on the SSD is end-of-life; it is only a filesystem, not booted.
- `apply-fstab-nofail.sh` / `verify-fstab-nofail.sh` still reference the old
  JMicron UUID — do not run them after the pivot.
- Lint: `scripts/lint.sh` is green; 48 legacy `exit 1` sites are tracked in
  `scripts/scan-constraints.baseline` (any new one still fails), and
  `firefox-cache-off.sh` no longer uses `2>/dev/null`.
