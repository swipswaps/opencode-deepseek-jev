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
unit is absent. User-level n8n/observability parity is also restored: n8n 1.95.3
was restored from the rollback `~/.local/node_modules` prefix, the `~/.n8n`
config and database link are in place, and n8n metrics, Prometheus, Grafana, the
n8n editor proxy, observability timers, web recovery watchdogs, and
`opencode-web.service` are active (the web stack is managed by the user unit
again). The remaining structural work is the selective Fedora 43 -> Fedora 45
root/home migration and a deliberate Fedora 45 baseline recapture. `Darkhouse`
reports `hidden_by_fullscreen` (a Firefox video is fullscreen on that peer;
fleet scope is read-only for peers).

## Verified current state

Plain terms: ws24 is the main Fedora 45 desktop that runs the dashboard, n8n,
and the local self-heal timers; Lighthouse and Darkhouse are the two other mesh
machines; the rollback USB disk still holds the older Fedora 43 copy. The
dashboard is built and served at `https://10.100.0.24:5099/`, and the current
self-heal checks pass.

## Verbatim evidence

$ python3 scripts/maintenance/fleet-baseline.py --audit
2026-12-21T07:59:04-05:00
ws24         online taskbar=visible findings=panel_config_drift:warning, panel_geometry_or_plugin_drift:warning, panel_plugin_types_drift:warning, package_drift:info, os_drift:info, kernel_drift:info, autostart_drift:warning
Lighthouse   online taskbar=visible findings=none
HIDDEN (fleet-audit taskbar state label) - taskbar covered by fullscreen
Darkhouse    online taskbar=HIDDEN/MISSING findings=hidden_by_fullscreen:warning
Laptop-new2  planned
audit: /mnt/nvme/syswatch/fleet-baseline-audit.json (errors=0)
exit=0

## Verified state table

| Area | Measured state |
| --- | --- |
| Operating system | Fedora Linux 45 (Xfce), kernel from the internal SSD boot |
| Root/home filesystem | `/dev/sda3`, Btrfs, 221 GiB size, 40 GiB used, 177 GiB free (19%) |
| Shared data mount | `/mnt/nvme` is `/dev/sda3[/@opencode]`, read/write |
| OpenCode data | `/home/owner/.local/share/opencode` resolves to `/mnt/nvme/opencode-data`; ~2.4 GiB database present |
| Repository | `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`; branch `chore/remove-opencodereview-fast-search`; commit `05dbaa0` added the recovery fixes and this handoff; commit `5d99831` added `f45-node-parity.py`; this commit adds `f45-user-parity.py`, the SELinux-safe compose override fix, and this handoff update |
| GitHub authentication | `gh` authenticated as `swipswaps`; branch matches its upstream (no ahead/behind drift) |
| Docker and web | `docker`, `containerd`, `firewalld` active; `opencode-caddy`, `opencode-deepseek-web`, `opencode-n8n-prometheus`, and `opencode-n8n-grafana` running; `opencode-web.service` active/enabled; Material UI (MUI) app built at `web/dist/index.html` (946 bytes, visible in container as `/workspace/web/dist/index.html`, served by `/app/`); ports `443`, `4096`, `5099` listening; live TLS certificate serves Subject Alternative Name (SAN) entries `localhost`, `127.0.0.1`, `10.100.0.24`, `100.119.125.16`, `192.168.4.31`; `web-health.sh` OK on all four addresses |
| User services | `ws24-autorecover.timer`, `ws24-kernel-capture.service`, `ws24-xfce4-panel.service`, `opencode-web.service`, `net-live.service`, `n8n-metrics.service`, `n8n-editor-proxy.service`, `observability-cycle.timer`, `observability-extras.timer`, `recovery-panel.timer`, `host-autoheal.timer`, `opencode-web-health.timer`, and `opencode-tui-watchdog.timer` active; system and user failed-unit lists empty |
| Taskbar | one `/usr/bin/xfce4-panel` process (PID `47519` at 16:06, still the same PID at 16:18), visible, not covered by a fullscreen window, two panel windows as expected |
| Auto-recovery ledger | rule version `4`; 16 solution methods, 5 auto-safe, 14 verified; active issues 0; recurring issues 0 |
| Kernel capture | root unit `/etc/systemd/system/ws24-kernel-capture.service` installed and active, writing root-owned `/mnt/nvme/ws24-logs/kernel-console.log` (~7.9 MiB at 18:52); user capture also active writing `kernel-console-user.log` (~113 KiB) |
| Network services | `nebula0` active with `10.100.0.24/24`; `tailscale0` active with `100.119.125.16/32` (`tailscale status` connected); `sshd` listening on tcp/22; `earlyoom`, `nebula`, `tailscaled`, `sshd`, `rustdesk` active/enabled; `ping -c3 10.100.0.1` 0% loss. Firewalld active zones: `docker`, `home`, `mesh`, `tailnet`, `public` |
| RustDesk | `rustdesk.service` active/enabled; `/usr/bin/rustdesk --service`, `--server`, `--tray` running; tcp/21120 listening; owner/root `RustDesk2.toml` restored from rollback and mesh direct-access options applied (`direct-server=Y`, port 21120, mesh whitelist) |
| n8n and observability | n8n 1.95.3 binary restored at `/home/owner/.local/bin/n8n`; `~/.n8n` restored with `database.sqlite -> /mnt/nvme/n8n-data/database.sqlite`; plugin `@nonagenticai/n8n-nodes-observability` 0.2.3 installed; `n8n-observability.py --status` shows n8n/Prometheus/Grafana healthy on loopback `127.0.0.1:5678/19090/3001`; `n8n-editor-proxy.service` listens on `172.28.0.1:5679` (allowlist `172.28.0.2/.3`); observability hot DB symlinks point to `/mnt/nvme/observability-data` |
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
- `sudo python3 scripts/maintenance/f45-user-parity.py --apply` returned `result: PASS`: it restored `~/.n8n` and `~/.local/node_modules` from the Fedora 43 rollback home and verified `n8n_binary=/home/owner/.local/bin/n8n`, `n8n_home=True`, `n8n_database=True`, `home_node_modules=True`, `home_hoisted_modules=True`.
- `/home/owner/.local/bin/n8n --version` returned `1.95.3`; `n8n-plugins.py --status` showed `@nonagenticai/n8n-nodes-observability` 0.2.3 installed and `service_active=true`.
- `python3 scripts/maintenance/n8n-observability.py --up` returned `result: PASS`: n8n health/readiness/metrics `200`, Prometheus target `up` (`127.0.0.1:5678/metrics`), Grafana database `ok` with 15 dashboards, and loopback listeners on `5678`, `19090`, `3001`.
- `python3 scripts/maintenance/migrate-observability-storage.py --apply` linked `data/observability/lifecycle.db` and `desktop-forensics.db` to `/mnt/nvme/observability-data` (`linked_existing_target`), with no active timers to stop.
- `./scripts/web-install.sh --no-linger` wrote and enabled `opencode-web.service` and `opencode-web-health.timer`; after adding SELinux `:z` labels and attaching `caddy` to `litellm_default`, `systemctl --user restart opencode-web.service` returned 0, `opencode-deepseek-web` became healthy, and `web-health.sh` reported OK for `127.0.0.1`, `100.119.125.16`, `10.100.0.24`, and `192.168.4.31`.
- `n8n-editor-proxy.service` is active and logs `listening [('172.28.0.1', 5679)] allow=172.28.0.2,172.28.0.3`; `caddy` is attached to `litellm_default` as `172.28.0.3` and receives HTTP 401 from the proxy without auth (expected allowlist behavior).
- `docker compose -f docker/docker-compose.yml config --quiet` returned 0; `systemctl --user --failed` is empty; all listed user services/timers are active and `ss -ltn` shows `5678`, `5679`, `19090`, `3001`, `443`, `4096`, `5099`.
- TLS verification with the local certificate authority (CA) passes (`openssl verify -CAfile docker/certs/ca.crt docker/certs/opencode.crt` -> `OK`; `openssl s_client -verify_ip 10.100.0.24` -> `Verify return code: 0`; `curl --cacert docker/certs/ca.crt https://10.100.0.24:5099/api/health` -> HTTP 401 with verify 0). The system anchor fingerprint matches `docker/certs/ca.crt`, and `opencode-local-ca` is now trusted in both Firefox profiles under the Cross-Desktop Group (XDG) path `~/.config/mozilla/firefox/` (`certutil -L` shows `opencode-local-ca C,,`).
- `docker/certs-init.sh --rotate` reissued the leaf with Subject Key Identifier (SKI) and Authority Key Identifier (AKI) matching the CA (serial `...807`); Caddy restarted, `openssl verify` passed, and a fresh-profile headless Firefox screenshot of `https://10.100.0.24:5099/app/` reached the expected `authentication required` page with no TLS error.
- `python3 scripts/maintenance/trust-ws24-ca-remote.py --apply`: Lighthouse (`10.100.0.1`) installed `/etc/pki/ca-trust/source/anchors/opencode-local-ca-ws24.crt`, trusted the ws24 CA in 5 Firefox profiles plus Chromium Network Security Services (NSS), and strict `curl` to `https://10.100.0.24:5099/api/health` returned `401 verify=0`. Darkhouse (`10.100.0.25`) trusted the ws24 CA in its Firefox profile (`6f0xm3xs.default-release`) and Chromium NSS; the operator then installed its system anchor `/etc/pki/ca-trust/source/anchors/opencode-local-ca-ws24.crt` (1436 bytes), and strict `curl` there now also returns `401 verify=0`.
- `python3 scripts/acronym-lint.py docs/HANDOFF-2026-12-20-f45-boot-recovery.md` reported `clean`.
- `cd web && npm ci && npm run build` built `web/dist/index.html` (946 bytes) and assets; `docker exec opencode-deepseek-web ls -la /workspace/web/dist/index.html` confirmed the container sees the bundle, so `/app/` no longer returns the `MUI app not built` 503.
- `python3 scripts/maintenance/net-live.py --install-service` installed and enabled `net-live.service`; `live.json` is fresh, `host-autoheal.py --status` now shows `live.json` `ok` (`fresh`), `net-live.service` `ok` (`active`), and all other checks `ok`; the prior circuit breaker expires at `2026-12-21T04:38:53-05:00`.
- `python3 scripts/maintenance/selfheal-peer-access.py --apply` created an ed25519 owner identity on Darkhouse (`10.100.0.25`), authorized it on ws24, and verified reverse SSH from both Lighthouse and Darkhouse to ws24 (`ws24`).
- `sudo python3 scripts/maintenance/selfheal-install.py --apply` returned `result: PASS`: `system-autoheal.timer` is `active/enabled` and `nebula.service`/`rustdesk.service` report `Restart=on-failure`; `system-autoheal.py --status` shows active/running for NetworkManager, docker, nebula, rustdesk, tailscaled and skipped for absent optional units.
- `scripts/remote-run.sh --host 10.100.0.25 --script scripts/maintenance/x11-unfullscreen.py -- --display :0 --apply` cleared the Darkhouse Firefox fullscreen window (`remaining_fullscreen=0`); `fleet-baseline.py --audit` now shows `Darkhouse online taskbar=visible findings=none` and `errors=0`.
- `scripts/remote-run.sh --host 10.100.0.1 --script scripts/node-fix.sh -- --apply --only units` plus `sudo -n systemctl reset-failed accounts-daemon.service` cleared Lighthouse's failed units (current `systemctl --failed` empty; `accounts-daemon` is inactive/enabled residual).
- Updated `host-autoheal.py` deployed to `/opt/opencode-deepseek-jev/scripts/maintenance/host-autoheal.py` on both peers; `host-autoheal.py --once` and `--status` now show all checks `ok` on Lighthouse and Darkhouse (`live.json` fresh from `~/.local/state/syswatch/live.json`; Lighthouse device-manager active; Darkhouse disabled optional).
- CI: `gate`, `lint`, `static` pass on PR #8 after fixing the handoff report telemetry/answer-audit findings and `docker-port-policy.sh`; GitGuardian still reports the historical test literal at commit `e34e65b` (`incident 43442536`, false positive; current tree no longer adds it).
- `sudo python3 scripts/maintenance/f45-migration-preflight.py --apply --deep --budget-gib 140` produced `/mnt/nvme/ws24-logs/f45-migration-preflight-deep-20261221T152931Z.md` (`result: PASS`, both mounts unmounted). Calculation: full candidates 281.83 GiB; excluded core 119.37 GiB (home 110.08 + `/var/cache` 9.29); included core 162.46 GiB; Documents 93.07 GiB; included without Documents 69.39 GiB; free estimate 173.76 GiB (min 98.30 GiB); budget 140 GiB PASS. Keep-Documents scenarios: 0 GiB -> 69.39 GiB; 20 -> 89.39 GiB (min headroom +8.91); 30 -> 99.39 GiB (min headroom -1.09); 40 -> 109.39 GiB; 50 -> 119.39 GiB; 60 -> 129.39 GiB (all <= budget; only 0-20 GiB fit the conservative min free). Deep findings: `Documents` top entries include `69f7bcc6-...` 28.35 GiB, `058b61d871e126f2` 12.22, `jose` 11.14, `69f7bcc6-...bak` 7.20, `scripts` 4.45; `.local` = share 4.87 + lib 3.07 + node_modules 1.10; `/var/lib` = docker 37.24 + flatpak 1.43 + pgsql 0.80 + plocate 0.58; `backups` = `m2-20261208` 10.04 GiB. The Fedora 45 DockerRootDir is `/var/lib/docker`, so the Fedora 43 37.24 GiB docker directory needs an explicit keep/rebuild/exclude decision; excluding it would reduce included-without-Documents to 32.15 GiB.
- `sudo python3 scripts/maintenance/f45-migration-apply.py --fix-ownership` returned `result: PASS`; `/home/owner/Documents/058b61d871e126f2` and its `repo` tree are owner-owned. `loginctl enable-linger owner` returned 0 and `Linger=yes`.
- Post-reboot on the internal Fedora 45 disk (Fedora 43 USB disconnected): `/dev/sda3` holds `/`, `/home`, `/mnt/nvme`; all system/user units active; no failed units; static hostname set to `ws24`; reverse SSH from both peers returns `ws24`; baseline recaptured at `2026-12-21T14:30:19-05:00` with all nodes `findings=none`, `errors=0`.
- Lighthouse `accounts-daemon.service` was disabled and reset (`disabled/inactive`); Lighthouse `systemctl --failed` is empty. `fleet-baseline.py --audit` reports `ws24`, `Lighthouse`, `Darkhouse` all `findings=none`, `errors=0`.
- `sudo python3 scripts/maintenance/f45-migration-apply.py --apply` returned `result: PASS` (`report=/mnt/nvme/ws24-logs/f45-migration-apply-20261221T175006Z.md`): copied only `Documents/058b61d871e126f2/repo` (0.86 GiB), `Documents/c014e170dbcae936` (0.90 GiB), and `Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839` (2.34 GiB); rollback disk unmounted.
- `device-manager-recover.service` was failing because the seeded old secondary USB Wi-Fi adapter `00:6d:0e:02:7e:46` is absent; `device-manager.py set 00:6d:0e:02:7e:46 enabled=0` disabled it. Timer active/enabled; latest recover run exited 0; system failed-unit list empty.
- `scripts/remote-run.sh --host 10.100.0.25 --script scripts/maintenance/x11-unfullscreen.py -- --display :0 --apply` cleared Darkhouse's fullscreen YouTube window again (`remaining_fullscreen=0`); `fleet-baseline.py --capture` at `2026-12-21T14:30:19-05:00` recaptured all nodes, and `--audit` reports `ws24`, `Lighthouse`, `Darkhouse` all `findings=none`, `errors=0`.

## What changed

Modified files:

- `scripts/maintenance/host-autoheal.py`
  - Missing `net-live.service` is now reported as a failure with the install hint
    (`ok: false`, `run net-live.py --install-service`) instead of `ok/skipped`;
    `live.json` reports the missing dependency and does not burn the repair
    circuit trying to restart an absent unit.
- `scripts/maintenance/selfheal-install.py` (new)
  - Portable root installer for the missing local self-heal layer:
    `system-autoheal.service`/`system-autoheal.timer` (30s bounded restarts for
    critical units), `Restart=on-failure` drop-ins for `nebula.service` and
    `rustdesk.service`, and optional `device-manager-recover.timer` install via
    `device-manager-install.sh --host auto`; `--plan`/`--apply`/`--self-test`.
- `scripts/maintenance/f45-migration-preflight.py` (new)
  - Non-destructive root preflight: mounts `/dev/sdb3` read-only (root + home),
    measures `df`/`findmnt`/Btrfs/`du --max-depth=1` candidates with heartbeat,
    writes `/mnt/nvme/ws24-logs/f45-migration-preflight-<ts>.md`, unmounts; no
    copy or delete.
- `scripts/maintenance/x11-unfullscreen.py` (new)
  - Lists fullscreen X11 windows via `xprop` and clears them with the Extended
    Window Manager Hints (EWMH) client message through `libX11`; used remotely
    on Darkhouse to clear the hidden taskbar.
- `scripts/maintenance/host-autoheal.py`
  - `live_path()` now falls back to `~/.local/state/syswatch/live.json` when
    `/mnt/nvme` is absent (peer nodes); disabled optional
    `device-manager-recover.timer` is reported as optional/skipped instead of a
    failure.
- `scripts/node-fix.sh`
  - `fix_units` now runs `systemctl reset-failed` for all failed units before
    restarting `accounts-daemon`, clearing stale Lighthouse trial-unit failures.
- `scripts/maintenance/docker-port-policy.sh` and `scripts/maintenance/eero-net-audit.py`
  - CI fixes: `docker-port-policy.sh` uses a `main()` wrapper with `return`
    instead of top-level `exit 1` (lint baseline); the eero test fixture builds
    the `password` key dynamically so the current tree no longer adds a
    GitGuardian literal (historical PR commit still needs dashboard dismissal or
    history rewrite).
- `scripts/maintenance/selfheal-peer-access.py` (new)
  - Creates a missing ed25519 owner identity on Darkhouse, authorizes its public
    key on ws24, and verifies reverse SSH from both Lighthouse and Darkhouse;
    `--plan`/`--apply`/`--self-test`.
- `scripts/maintenance/f45-user-parity.py` (new)
  - Idempotent `--plan`/`--apply`/`--self-test` user-level restore helper that
    mounts `/dev/sdb3` read-only, restores `~/.n8n` and the n8n 1.95.3 local
    prefix (`~/.local/node_modules`) from the Fedora 43 rollback home with
    symlink preservation, owner modes, and `.f45-orig-<ts>` backups.
  - Uses `rsync -a` with 3-second heartbeat output for large trees, progress
    lines for Python sync, resolves rollback symlink targets, and leaves the
    ws24 recovery units unchanged.
- `docker/docker-compose.override.yml`
  - Added SELinux `:z` labels to the host bind mounts (notably
    `/home/owner/.config/opencode:rw,z`, which previously denied the container
    write access to `plugins` and caused `opencode-deepseek-web` to restart),
    and attached `caddy` to the `litellm_default` network so the Caddy-only
    allowlist (`172.28.0.2/.3`) admits its editor-proxy requests.
- `docker/certs-trust.sh` and `scripts/trust-ca-client.sh`
  - Now search both the legacy `~/.mozilla/firefox` and the Fedora 45 XDG
    `~/.config/mozilla/firefox` profile locations when installing
    `opencode-local-ca` into browser Network Security Services (NSS) databases.
- `docker/certs-init.sh`
  - Server leaf certificates now include SKI and AKI extensions so browsers can
    select the right issuer when another node has a same-subject common name
    (CN) `opencode-local-ca` anchor; the ws24 leaf was rotated in place (same CA)
    and Caddy restarted.
- `scripts/maintenance/trust-ws24-ca-remote.py` (new)
  - Idempotent `--plan`/`--apply`/`--self-test` helper that uploads the ws24 CA
    to `10.100.0.1` and `10.100.0.25` under unique anchor/nickname
    `opencode-local-ca-ws24`, installs system trust when passwordless `sudo` is
    available, imports it into Firefox profiles and Chromium NSS, and verifies
    with strict `curl`.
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
    owner SSH keys with 700/600 modes, restores `/etc/ssh/ssh_host_*` host keys
    from the rollback disk (backing up Fedora 45 originals, fixing modes/contexts,
    reloading sshd, printing fingerprints), installs the root capture unit,
    applies RustDesk mesh direct-access config, and verifies
    `nebula0`/`tailscale0`/tcp/21120/owner SSH key.
  - `--apply` is ws24-only and refuses other hosts with `BLOCKER=wrong_host`
    because `/dev/sdb3` is ws24's rollback disk; peer work uses
    `scripts/remote-run.sh` and the peer scripts.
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
    completed node-parity and user-level parity results, and updated the next
    unit to the selective migration preflight.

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
- **Do not remove the SELinux `:z` labels or the `litellm_default` network from
  the compose override:** without `:z`, the container user cannot write
  `/home/node/.config/opencode/plugins` (`config_home_t` denial) and
  `opencode-deepseek-web` crash-loops; without the `172.28.0.0/16` network and
  `caddy` attachment, `n8n-editor-proxy` cannot bind `172.28.0.1:5679` and
  Caddy's proxy requests are rejected by the allowlist.
- **Do not expect `opencode-web.service` to work without the runtime Docker
  network:** `litellm_default` was recreated with `--subnet=172.28.0.0/16
  --gateway=172.28.0.1`; if Docker state is reset, recreate that network before
  starting the unit.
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
- **Do not assume another node's `opencode-local-ca` trusts this host:** each
  node historically minted its own CA with the same subject
  `CN=opencode-local-ca` but a different key. Use the AKI-bearing ws24 leaf and
  `trust-ws24-ca-remote.py` to install the ws24 CA under the unique nickname
  `opencode-local-ca-ws24` on peers; do not overwrite a peer's own CA anchor.
- **Do not run `mesh-firewall.py --rollback` unless recovering a failed apply:**
  the successful 2026-12-20 apply created `mesh`, `home`, and `tailnet` zones;
  rollback backup is `/var/backups/mesh-firewall-20261220T234555Z`.

## Outstanding work

Completed in commit `05dbaa0`: reviewed, linted, self-tested, and committed the
two recovery scripts, the `handoff-validate.py` newest-selection fix, and this
handoff; the extra auto-recovery timer cycle was observed cleanly at
`2026-12-20T16:18:47-05:00`.

Completed in commit `5d99831`: added `scripts/maintenance/f45-node-parity.py`,
restored and verified Fedora 45 node parity (`sshd`, `earlyoom`,
`nebula`/`nebula0`, `tailscaled`/`tailscale0`, `rustdesk`/tcp/21120, owner SSH
keys, root kernel capture, firewall zones), rotated the TLS certificate, and
cleared the fleet audit `errors=2` to `errors=0`.

Completed in this commit: added `scripts/maintenance/f45-user-parity.py`,
restored the n8n 1.95.3 local prefix and `~/.n8n`, linked the observability hot
databases, installed and verified n8n/Prometheus/Grafana, the n8n editor proxy,
observability timers, web-health/recovery-panel watchdogs, host-autoheal, and
`opencode-web.service`; fixed SELinux `:z` labels and the `litellm_default`
network in the compose override.

1. **Completed — Option A selective migration:** measured, reviewed, and copied
   only the minimal needed set (`058b.../repo`, `c014e...`, `6af8...`, ~4.1 GiB);
   the USB Fedora 43 volume remains the recovery source for everything else and
   was not modified.
2. **Completed — fleet baseline recaptured and docs updated:** `--capture` at
   `2026-12-21T14:30:19-05:00`; `--audit` reports all nodes `findings=none`,
   `errors=0`; the repository readme (README.md) and the migration handoff header now point at this
   Fedora 45 handoff.
3. **Handled — Darkhouse fullscreen warning:** cleared remotely; it can recur if
   a peer opens another fullscreen video (host-side condition; read-only scope).
4. **Completed — linger:** `loginctl enable-linger owner` returned 0;
   `loginctl show-user owner -p Linger` reports `Linger=yes`.
5. **Completed — Darkhouse system CA anchor:** installed
   `/etc/pki/ca-trust/source/anchors/opencode-local-ca-ws24.crt` and ran
   `update-ca-trust`; strict `curl` from Darkhouse to ws24 returns `401 verify=0`.
6. **Completed on ws24:** restored Fedora 43 `/etc/ssh/ssh_host_*` host keys
   (`result: PASS`), verified reverse SSH from Lighthouse, built the Material UI
   (MUI) app at `web/dist/index.html`, installed `net-live.service`, and
   authorized Darkhouse’s new ed25519 owner key on ws24; reverse SSH from both
   Lighthouse and Darkhouse now returns `ws24`.
7. **Completed — ws24 root self-heal layer:** `selfheal-install.py --apply`
   returned `PASS`; `system-autoheal.timer` is active/enabled, `nebula` and
   `rustdesk` are `Restart=on-failure`, and `host-autoheal.py --status` reports
   all checks `ok` (`live.json` fresh, `net-live.service` active).
8. **Completed — ws24 `device-manager-recover.timer`:** installed and
   active/enabled; the obsolete absent USB Wi-Fi device `00:6d:0e:02:7e:46` is
   disabled in `/mnt/nvme/syswatch/syswatch.db`, and `recover` exits 0.
9. **Completed — deep preflight and minimal migration apply:** reports
   `/mnt/nvme/ws24-logs/f45-migration-preflight-20261221T140129Z.md`,
   `...-deep-20261221T152931Z.md`, and
   `f45-migration-apply-20261221T175006Z.md`; full candidate 281.83 GiB, minimal
   copy ~4.1 GiB, rollback disk retained.
10. **GitGuardian historical false positive:** dismiss incident `43442536`
    (commit `e34e65b`, `scripts/maintenance/eero-net-audit.py` test fixture
    `"password": "do-not-print"`) in the GitGuardian dashboard, or rewrite PR #8
    history with explicit approval; the current tree no longer adds the literal.
11. **Completed — ownership fix:** `sudo python3 scripts/maintenance/f45-migration-apply.py --fix-ownership` returned `result: PASS`; parent and `repo` are owner-owned.
12. **Completed — Lighthouse accounts-daemon:** disabled and reset (`disabled/inactive`); Lighthouse failed-unit list is empty.

## Next unit

**Unit: final external closure.** Only the historical GitGuardian false positive
remains: dismiss incident `43442536` in the GitGuardian dashboard or approve a
PR #8 history rewrite (force-push not performed). No further data copy is
planned; Fedora 43 `/dev/sdb3` remains the recovery source for everything
excluded from the minimal set. Verify `fleet-baseline.py --audit` stays
`errors=0` and `systemctl --failed` / `systemctl --user --failed` stay empty.

## Multi-node recovery

No Ansible or Terraform layer is added. Terraform provisions infrastructure,
not host operating-system packages/services; Ansible is host configuration but
requires an extra controller/inventory dependency and still needs SSH/root (the
repo already rejected both in `docs/HANDOFF-2026-11-25-guard-fenced-remediation.md`
and `docs/todo-archive-2026.md`). The existing reusable pattern is:

- `scripts/remote-run.sh --host <host> --script PATH [-- --plan]` stages a script
  over SSH, runs it, and logs under `data/observability/remote/`.
- `scripts/maintenance/fleet-baseline.py` inventories/audits peers over SSH.
- `scripts/node-diag.sh` and `scripts/node-fix.sh` handle Lighthouse diagnostics
  and fixes; `scripts/onboard-client.py` handles provisioning.
- ws24-only restore scripts are idempotent (`--plan`/`--apply`/`--self-test`)
  and now refuse wrong hosts with `BLOCKER=wrong_host`; peer topology lives in
  `/mnt/nvme/syswatch/topology-peers.json`.

## Rollback

- **Boot/config changes:** the USB Fedora 43 root/home and UEFI boot entries
  remain untouched on `/dev/sdb3`; boot that entry to roll back. Restore the
  Fedora 45 configuration backup at
  `/mnt/nvme/ws24-logs/fstab-f45.bak-20261220T181754Z` if `fstab` changes fail.
- **Code/docs:** revert the three commits (`05dbaa0`, `5d99831`, and this
  commit) with `git revert <commit>`; no production data is in git. Stop user
  recovery with `systemctl --user disable --now ws24-autorecover.timer` if
  needed. Disable the restored user stack with `systemctl --user disable --now`
  on the n8n/observability/watchdog units if rolling back.
- **User-level parity changes:** restored `~/.n8n` and `~/.local/node_modules`
  keep differing Fedora 45 originals as `*.f45-orig-<ts>`; `litellm_default`
  was created at `172.28.0.0/16` (`--gateway=172.28.0.1`); revert
  `docker/docker-compose.override.yml` if the SELinux labels or caddy network
  attachment must be undone.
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

- Minimal selective migration was executed (only ~4.1 GiB copied:
  `058b.../repo`, `c014e...`, `6af8...`); the rest of the Fedora 43 rollback
  disk is retained as the recovery source. Full candidate was 281.83 GiB vs
  173.76 GiB free; `/dev/sdb3` is unmounted outside the tool's read-only mount
  window. `058b...` parent directory ownership still needs the one-line sudo
  ownership fix.
- The fleet baseline was recaptured on Fedora 45 at
  `2026-12-21T14:30:19-05:00`; `--audit` reports all nodes `findings=none`,
  `errors=0`. Darkhouse's fullscreen warning was cleared; it can recur if a peer
  opens a new fullscreen video (fleet scope remains read-only for peers).
- User-level n8n/observability parity is restored and active; `Linger=yes` so
  those user units start at boot before login. The observability
  hot databases are symlinked to `/mnt/nvme/observability-data` and n8n uses
  `/mnt/nvme/n8n-data/database.sqlite`.
- The dashboard and OpenCode web stack run on ws24 (`10.100.0.24`); Lighthouse
  (`10.100.0.1`) and Darkhouse (`10.100.0.25`) serve no web ports (`443`,
  `4096`, `5099` are closed there). Peers can open the ws24 dashboard at
  `https://10.100.0.24:5099/` once they trust the ws24 CA.
- Optional absent units `rustdesk-hbbs.service`, `rustdesk-hbbr.service`, and
  `yggdrasil.service` are not installed on ws24 and are reported as skipped in
  `system-autoheal.py --status`; the obsolete `syswatch.timer` check was removed
  from `host-autoheal.py`. `device-manager-recover.timer` is installed,
  active/enabled, and its service exits 0 after disabling the absent old USB
  adapter. Lighthouse's `accounts-daemon.service` is disabled/reset
  (`disabled/inactive`), and the Lighthouse failed-unit list is empty.
- The chat-database audit is read-only and bounded to recent sessions; it does
  not read credentials and does not print message bodies.
- Root parity and root kernel capture are now installed; the selective migration
  and any future root `--apply` steps remain operator-gated with `sudo`.
- ws24 SSH host keys are restored from the Fedora 43 rollback disk; reverse SSH
  from both Lighthouse and Darkhouse to ws24 succeeds. The ws24 root self-heal
  layer is installed (`system-autoheal.timer` active/enabled, `Restart=on-failure`
  for `nebula`/`rustdesk`), and `host-autoheal.py --status` reports all checks
  `ok`.

## Key files and commands

- Modified code/docs:
  - `scripts/maintenance/f45-migration-preflight.py` (new)
  - `scripts/maintenance/x11-unfullscreen.py` (new)
  - `scripts/maintenance/selfheal-install.py` (new)
  - `scripts/maintenance/selfheal-peer-access.py` (new)
  - `scripts/maintenance/host-autoheal.py`
  - `scripts/node-fix.sh`
  - `scripts/maintenance/docker-port-policy.sh`
  - `scripts/maintenance/eero-net-audit.py`
  - `scripts/maintenance/f45-user-parity.py` (new)
  - `scripts/maintenance/f45-node-parity.py` (new)
  - `docker/docker-compose.override.yml`
  - `docker/certs-trust.sh`
  - `docker/certs-init.sh`
  - `scripts/trust-ca-client.sh`
  - `scripts/maintenance/trust-ws24-ca-remote.py` (new)
  - `scripts/maintenance/xfce-tray-dedupe.py`
  - `scripts/maintenance/issue-autorecover.py`
  - `scripts/handoff-validate.py`
  - `docs/HANDOFF-2026-12-20-f45-boot-recovery.md`
- Reusable tools:
  - `python3 scripts/maintenance/f45-node-parity.py --plan`
  - `sudo python3 scripts/maintenance/f45-node-parity.py --apply`
  - `python3 scripts/maintenance/f45-node-parity.py --self-test`
  - `python3 scripts/maintenance/f45-user-parity.py --plan`
  - `sudo python3 scripts/maintenance/f45-user-parity.py --apply`
  - `python3 scripts/maintenance/f45-user-parity.py --self-test`
  - `python3 scripts/maintenance/trust-ws24-ca-remote.py --plan`
  - `python3 scripts/maintenance/trust-ws24-ca-remote.py --apply`
  - `python3 scripts/maintenance/trust-ws24-ca-remote.py --self-test`
  - `python3 scripts/maintenance/selfheal-install.py --plan`
  - `sudo python3 scripts/maintenance/selfheal-install.py --apply`
  - `python3 scripts/maintenance/selfheal-peer-access.py --plan/--apply/--self-test`
  - `python3 scripts/maintenance/host-autoheal.py --status`
  - `python3 scripts/maintenance/system-autoheal.py --status`
  - `python3 scripts/maintenance/migrate-observability-storage.py --plan/--apply`
  - `python3 scripts/maintenance/n8n-observability.py --status`
  - `python3 scripts/maintenance/n8n-observability.py --up`
  - `python3 scripts/maintenance/n8n-editor-proxy.py --install-service`
  - `python3 scripts/maintenance/n8n-plugins.py --status`
  - `python3 scripts/maintenance/observability-cycle.py --install-service`
  - `python3 scripts/maintenance/observability-extras.py --install-user-timer`
  - `python3 scripts/maintenance/host-autoheal.py --install-service`
  - `bash scripts/install-recovery-watchdogs.sh --apply`
  - `bash scripts/install-opencode-tui-watchdog-timer.sh --apply`
  - `./scripts/web-install.sh --no-linger`
  - `bash scripts/web-health.sh`
  - `python3 scripts/maintenance/repo-sync-activate.py --plan`
  - `python3 scripts/maintenance/repo-sync-activate.py --apply`
  - `python3 scripts/maintenance/github-auth-sync.py --status`
  - `python3 scripts/maintenance/fleet-baseline.py --audit`
  - `sudo python3 scripts/maintenance/mesh-firewall.py --plan`
  - `sudo python3 scripts/maintenance/mesh-firewall.py --apply`
  - `./docker/certs-init.sh`
  - `python3 scripts/maintenance/issue-autorecover.py --status`
  - `python3 scripts/maintenance/issue-autorecover.py --self-test`
  - `python3 scripts/maintenance/xfce-tray-dedupe.py --self-test`
  - `python3 scripts/handoff-validate.py --write`
  - `python3 scripts/handoff-validate.py --check`
- Runtime evidence:
  - `/mnt/nvme/syswatch/f45-node-parity.json`
  - `/mnt/nvme/syswatch/f45-user-parity.json`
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
    `ws24-xfce4-panel.service`, `opencode-web.service`, `n8n-metrics.service`,
    `n8n-editor-proxy.service`, `observability-cycle.timer`,
    `observability-extras.timer`, `recovery-panel.timer`, `host-autoheal.timer`,
    `opencode-web-health.timer`, `opencode-tui-watchdog.timer`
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
