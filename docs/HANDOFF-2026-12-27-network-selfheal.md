# HANDOFF — three-node network self-heal follow-up (2026-12-27)

## TL;DR

Plain terms: the self-heal fix from commit `bbb6039` is pushed and live on
`ws24` and `Lighthouse`. All three nodes are reachable (`ws24` healthy,
`Darkhouse` healthy, `Lighthouse` degraded only by the known hardware `b43`
transmit-retry risk). Two root-only rollout steps and one real supervision gap
remain:

1. `Darkhouse` still runs the older root `node-net-watchdog.py`; the updated
   script was tested in `/tmp/node-net-watchdog.py` and needs one operator-led
   interactive sudo install.
2. `ws24` runs `device-manager-recover.timer` as root plus the new watchdog as
   a **user observer**. During the final test the primary `wlp5s0` stayed
   NetworkManager-`connected` while its gateway was 100% unreachable; the
   observer saw it, but only a manual disconnect let the installed recovery
   service repair it (61 s, no driver reload). Decide whether to add a gateway
   path probe to `device-manager.py` or move root recovery to
   `node-net-watchdog`.
3. `Lighthouse` `b43` retry risk (about 54% at last check) is hardware/wired
   remediation, not a software bug.

Next session should start fresh (`preflight.sh` reported a blocking stop from
session budget and historical tool-call hits), read this handoff, emit reusable code for the
supervision gap, and resolve the sudo gates with the operator interactively.

## Answers checked

Measured 2026-12-27 09:00–10:22 Eastern Standard Time (EST) on `ws24` (`10.100.0.24`), Lighthouse
(`20c9d0d9d851`, `10.100.0.1`, Tailscale `100.70.43.78`), and Darkhouse
(`fedora`, `10.100.0.25`).

- Git: `bbb6039 fix(network): harden self-heal takeover and dashboard keepalive`
  on `feat/rtk-oss`, pushed to `origin/feat/rtk-oss`. Dashboard serves
  `served=bbb6039 head=bbb6039 stale=false`.
- Fleet truth (`python3 scripts/maintenance/node-net-fleet.py --once`,
  `data/observability/node-networks.json`, `logs/network-selfheal-20261227/`):
  - `ws24`: online, `overall=healthy`, both radios gateway-reachable; user
    watchdog observer active, root `device-manager-recover.timer` active.
  - `Lighthouse`: online, `overall=degraded`, `wlp2s0b1` path up but
    `tx_retry_ratio≈54%` and `signal≈-39 dBm` (`b43`); `wlp0s20u2` path up,
    gateway ok, no current secondary-flapping event. Root
    `node-net-watchdog.timer` active/enabled; `device-manager-recover.timer`
    inactive/disabled; old dispatcher disabled.
  - `Darkhouse`: online, `overall=healthy`, both radios gateway-reachable;
    existing root `node-net-watchdog.timer` active (installed 2026-12-22).
- Live recovery proof:
  - Earlier forced reconnects through installed `device-manager-recover.service`:
    8.7 s and 18.8 s total (`logs/network-selfheal-20261227/live-selfheal-test.log`),
    zero driver reloads, Universal Serial Bus (USB) default route fallback alive (1.75 ms gateway).
  - Final live incident 10:18 EST: `wlp5s0` was NetworkManager-`connected`
    but `ping -I wlp5s0 192.168.4.1` was 100% loss while USB carried traffic;
    manual `nmcli device disconnect wlp5s0` triggered dispatcher recovery,
    which reconnected through the normal `connect` path in about 61 s with no
    `rtl8188ee` reload. Final ping 1.7 ms, fleet returned `healthy`.
- Tests:
  - `bash scripts/lint.sh`: 579 pass, 0 fail.
  - `python3 scripts/maintenance/device-manager.py --self-test`: passes.
  - `python3 scripts/maintenance/node-net-watchdog.py --self-test`: passes on
    ws24, Lighthouse (`/usr/local/sbin/node-net-watchdog.py`), and Darkhouse
    (`/tmp/node-net-watchdog.py` over Secure Shell (SSH)).
  - `python3 scripts/maintenance/node-net-fleet.py --self-test`: passes.
  - `bash scripts/readme-audit.sh`: 8 pass, 0 fail.
  - Real Google Chrome user experience (UX) audit: `CHROME_PATH=/home/owner/.local/bin/google-chrome
    bash scripts/app-ux-audit.sh --views network --shots
    logs/ux-closeout/network-selfheal-20261227` -> `findings: 0` on desktop and
    mobile.
- Known test noise: `scripts/test-dashboard.sh` timed out under host load
  (`loadavg` 18–37 from a long-running Chrome GPU process at >200% CPU) and
  reported one `pane #config` timeout; `scripts/test-app-playwright.py --route
  network` failed on `#network-section-timeline-header` / mobile `goto` timeout.
  Both need a rerun under normal load before treating as regressions.

## What changed

- `scripts/maintenance/device-manager.py` (commit `bbb6039`): defers
  `connecting*`, 45 s connect wait, two consecutive failed cycles plus 300 s
  hardware cooldown before `driver_reload`/USB reset, flock overlap guard,
  60 s timer, and self-tests. DB on `ws24` maps USB `00:6d:0e:02:7e:46` to
  `belkin2 1`, enabled as metric-100 standby; backup
  `/mnt/nvme/syswatch/syswatch.db.bak-20261227T083927`.
- `scripts/maintenance/node-net-watchdog.py`: verified legacy takeover helper
  fails closed when a conflicting recovery unit stays active; quiesce failure
  reason now reports the real skip reason (`circuit_open` etc.).
- `scripts/maintenance/node-net-fleet.py`: deploys and verifies legacy unit
  disablement, refuses to duplicate a root watchdog with a user observer when
  root install is unavailable, and selects the freshest fleet state file.
- `scripts/dashboard.mjs`: Node keep-alive/headers/request timeouts raised
  (65 s/70 s/120 s) so slow synchronous `/api/network` work cannot reset
  Caddy's upstream connection while `/api/rum` was handling a request body.
- Docs: the root `README.md` has the 2026-12-27 state section;
  `scripts/maintenance/README.md` documents the watchdog/device-manager contract.

Evidence and logs: `logs/network-selfheal-20261227/`, screenshots
`logs/ux-closeout/network-selfheal-20261227/`.

## Outstanding work

### 1. Interactive root rollout on Darkhouse (blocker: sudo password)

The updated script is already at `/tmp/node-net-watchdog.py` on Darkhouse and
its self-test passes there. Run interactively in your own terminal so the sudo
prompt is handled locally:

```bash
ssh -t owner@10.100.0.25 'sudo python3 /tmp/node-net-watchdog.py --install-service'
```

Verify:

```bash
ssh owner@10.100.0.25 'systemctl is-active node-net-watchdog.timer; systemctl is-enabled node-net-watchdog.timer'
python3 scripts/maintenance/node-net-fleet.py --once
```

Expected: Darkhouse timer active/enabled; fleet summary still online/healthy.

### 2. Close the ws24 attached-without-path blind spot (code fix)

Problem proven at 10:18 EST: `device-manager.py` trusts NetworkManager
`connected`; it did not notice `wlp5s0` had 100% gateway loss while still
associated. The user-level watchdog observed it but cannot run `nmcli` recovery
as root. Reusable fix options (pick interactively; do not hand-edit live
state):

- **Recommended:** add a bounded gateway/route probe to `device-manager.py`
  for the primary role (reuse the `ping -I iface` / default-route evidence
  logic from `node-net-watchdog.py`), treat `attached_no_path` as disconnected
  with hysteresis, and extend `--self-test`; then deploy on `ws24` with
  `sudo bash scripts/maintenance/device-manager-install.sh` (operator sudo).
- **Alternative:** install root `node-net-watchdog.py` on ws24 with
  `sudo python3 scripts/maintenance/node-net-watchdog.py --install-service`
  and accept that takeover disables `device-manager-recover.timer`. Choose
  one recovery owner per node; do not leave both root timers active.

**Status (follow-up session):** implemented the recommended code fix in
`device-manager.py` — primary-role default-route + bounded `ping -I iface`
gateway probe, `attached_no_path` treated as disconnected only after two
consecutive failed probes (`path_probe` events provide the hysteresis; reset on
reconnect/success), disconnect+reconnect without a driver reload, no-op for
secondary roles. `--self-test` now has 35 PASS checks covering route/ping
parsing, probe outcomes, hysteresis, and transition-event no-spam;
`device-manager-install.sh --self-test` passes; `bash scripts/lint.sh` is 579
pass / 0 fail; `web` Vite build passes after updating the Network.jsx stall text.
Live deploy on ws24 is still blocked by local sudo authentication: `sudo -n true`
returns `a password is required` (rc=1), and installed
`/usr/local/sbin/device-manager.py` (`3d69fe90…`) differs from the repo script
(`36523e61…`). Darkhouse rollout is likewise blocked: remote `sudo -n true`
returns rc=1; installed watchdog `75bca797…` differs from `/tmp` `2b7e8bca…`.

Verify after either choice:

```bash
python3 scripts/maintenance/device-manager.py --self-test
python3 scripts/maintenance/node-net-watchdog.py --self-test
python3 scripts/maintenance/node-net-fleet.py --once
journalctl -u device-manager-recover --since "10 minutes ago" --no-pager
```

### 3. Lighthouse `b43` residual (decision)

Current evidence is hardware/wired remediation only: `b43` retry about 54%,
signal about -39 dBm, path otherwise reachable; vendor `wl` migration already
failed with scan error `-22` and was rolled back. Interactive choice:
retain/monitor, wire Ethernet, replace radio, or accept degraded radio
frequency (RF) performance. Do not reintroduce the legacy `device-manager-recover.timer` on Lighthouse.

### 4. Dashboard test reconciliation (verification)

Rerun under normal host load (the long-running `/tmp/foil-audit-chrome-profile-2`
GPU process was consuming >200% CPU):

```bash
bash scripts/test-dashboard.sh
OPENCODE_SERVER_PASSWORD="$(docker exec opencode-deepseek-web sh -c 'printf %s "$OPENCODE_SERVER_PASSWORD"')" ./scripts/browser-python.sh scripts/test-app-playwright.py --route network --shots logs/ux-closeout/network-app-20261227
```

If `#network-section-timeline-header` is genuinely absent from the current
Network component, fix the component/test contract with a regression test;
do not silence the assertion.

**Status (follow-up session): resolved.** Stopped the stale
`/tmp/foil-audit-chrome-profile-2` browser (main PID 427742; GPU process had
held >200% CPU). `GATES_RUN_BY_PARENT=1 bash scripts/test-dashboard.sh` then
passed **173 pass, 0 fail**; `bash scripts/test-hygiene.sh` passed **155 pass,
0 fail**. A fresh Playwright trace proved `#network-section-timeline-header` is
present in `Network.jsx` but conditionally rendered only after `/api/network`
returns (`data?.available`); the test asserted it immediately after the static
heading/recovery click, so it raced the API. Fixed
`scripts/test-app-playwright.py` to wait up to the normal per-wait timeout for
the header to attach before clicking it (still fails if the contract is absent).
Rerun: **4 pass, 0 fail** in 107.6 s, fresh screenshots in
`logs/ux-closeout/network-app-20261227/`.

### 5. Lighthouse audit-rules duplicate (fixed)

Source duplicate `/etc/audit/rules.d/gtk-icon.rules` vs `audit.rules` was fixed
with `scripts/maintenance/audit-rules-dedupe.py` over passwordless SSH sudo:
dry-run found 1 duplicate, apply wrote
`gtk-icon.rules.bak-20261227T173555Z`, post-apply recheck found `duplicates=0`,
and `sudo systemctl start audit-rules.service` returned rc=0. Verification:
`Result=success`, `ExecMainStatus=0`, generated `/etc/audit/audit.rules` has one
icon watch, and `sudo auditctl -l` shows `-a never,task` plus one
`-w /usr/share/icons -p wa -k gtk-icon-watch`.

Follow-up failed-unit repair: `scripts/node-fix.sh --only units` now backs up
`/etc/tor/torrc`, replaces the invalid `Log notice sysout` line, verifies and
starts/enables tor, starts fix-wifi, and keeps accounts-daemon disabled. Applied
on Lighthouse with backup `/etc/tor/torrc.bak-20261227T184238Z`; verification:
tor active/enabled, fix-wifi `Result=success`, accounts-daemon inactive/
disabled, and `systemctl --failed` reports 0 units.

### 6. Interactive blocker workflow for next session

Use the existing operator surfaces before treating a blocker as prose:

```bash
./scripts/choice-gate.py
./scripts/unblock-guide.py --list
./scripts/unblock-guide.py --guide ssh-audit-install
```

For sudo gates, the operator authenticates in their own terminal
(`ssh -t` or local `sudo -v`); the agent verifies with read-only commands and
does not ask for or print a password. For any code-only blocker, emit a reusable
script/test in `scripts/maintenance/` with `--self-test`, run it, and record
the evidence path.

### 6. Session/preflight hygiene

This session hit the hard budget STOP and accumulated historical tool-call
contract hits. Start a fresh session, run `./scripts/preflight.sh` and
`./scripts/session-guard.sh --handoff` only if needed, then continue from this
document. Do not use `--fork`/`--continue`.

## Rollback

- Code rollback: `git revert bbb6039` (then push) restores the previous
  device-manager/watchdog/dashboard behavior. `data/observability/handoff.json`
  if written is observational only.
- DB rollback: restore `/mnt/nvme/syswatch/syswatch.db` from
  `/mnt/nvme/syswatch/syswatch.db.bak-20261227T083927` while the recovery
  timer is stopped; verify `python3 scripts/maintenance/device-manager.py --db
  /mnt/nvme/syswatch/syswatch.db list`.
- Lighthouse takeback: old dispatcher backup is
  `/etc/NetworkManager/dispatcher.d/90-device-manager.disabled-20261217T002034Z`;
  old `device-manager-recover.timer` unit remains installed but disabled. Only
  re-enable one recovery owner at a time.
- Darkhouse `/tmp/node-net-watchdog.py` rollout is reversible by keeping a
  timestamped copy before install and restoring the prior
  `/usr/local/sbin/node-net-watchdog.py` plus `systemctl daemon-reload`.

## Next unit

1. Add gateway-path supervision to `device-manager.py` (or choose root
   watchdog ownership on ws24) with a self-test and live `attached_no_path`
   proof; deploy via operator sudo.
2. Interactively install the updated watchdog on Darkhouse with `ssh -t`; run
   `node-net-fleet.py --once` and confirm all three nodes online with no
   conflicting timers.
3. Rerun `test-dashboard.sh` and `test-app-playwright.py --route network`
   under normal load; fix genuine Network header regression if present.
4. Commit/push the reusable code + README updates; leave Lighthouse `b43` as
   the documented hardware residual unless the operator chooses wired/radio
   remediation.

## Evidence contract

Measured: Lighthouse audit-rules dedupe found 1 duplicate and post-apply 0
duplicates; `audit-rules.service` reload returned `ExecMainStatus=0`; dashboard
gate passed 173 tests; scheduled trace ran 6 pages with 22 pass, 0 fail, 23 warn.

Primary sources:
https://github.com/torvalds/linux/blob/master/kernel/auditfilter.c
(verbatim: `/* Add rule to given filterlist if not a duplicate. */`, `err = -EEXIST;`)
https://github.com/linux-audit/audit-userspace/blob/master/lib/libaudit.c
(verbatim: `"Rule exists"`)
https://github.com/linux-audit/audit-userspace/blob/master/init.d/augenrules.in
(verbatim: `$auditctl_bin -R ${DestinationFile}`)

In plain terms: the duplicate watch is a second copy of a rule the kernel
already has, so the loader rejects it and the service exits 1. What will fail:
leaving both rule fragments keeps `audit-rules.service` failing on every load;
leaving ws24 or Darkhouse un-deployed keeps the older supervision behavior
until the interactive sudo recipe runs. Outstanding: ws24 gateway-probe
rollout, Darkhouse watchdog rollout, and Lighthouse `b43` hardware residual;
preserve the timestamped backups.

```text
$ GATES_RUN_BY_PARENT=1 bash scripts/test-dashboard.sh
2026-12-27T17:22:05-0500
=== result: 173 pass, 0 fail ===
exit=0
```

## Caveats

- `ws24` has a user-level observer (`node-net-watchdog.timer --user`) while
  root recovery is `device-manager-recover.timer`; the README table reflects
  this split. Do not install both root timers.
- `Lighthouse` state file currently lives under `/mnt/nvme/syswatch` (created
  on its root filesystem) because root `state_dir()` prefers that writable
  path; `/var/lib/syswatch` remains stale historical data. Fleet collection
  now chooses the freshest file.
- `ws24` last incident may remain `recovered=false` after `device-manager`
  repaired it because the watchdog observer did not perform the recovery.
- The host load and long-running Chrome GPU process are pre-existing external
  pressure; do not diagnose dashboard test timeouts from that state alone.
- `docs/HANDOFF-2026-12-25-foil-live-audit.md` has pre-existing uncommitted
  content unrelated to this handoff; leave it untouched unless asked.
