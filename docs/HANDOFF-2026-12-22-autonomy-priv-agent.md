# HANDOFF - autonomy: root request agent and the password-free failover proof (2026-12-22)

## TL;DR

Plain terms: the recurring Wi-Fi password popup was caused by a duplicate NetworkManager (NM) profile for the same network with an empty pre-shared key (PSK); the duplicate is deleted and the prompt is gone. Privileged recovery now runs through a root-owned request agent instead of `sudo`, so autonomous paths never ask a human for a password. The live failover proof passed unattended: the primary link was disconnected, the encrypted spare-radio backchannel stayed joined, the recovery ladder restored the primary, and a shared probe confirmed `up: true` through the gateway. Commits `8f14624` and `8d29f90` are pushed. Remaining work is the larger Network hero (dashboard) redesign and the documented external residuals.

## Answers checked

Measured 2026-12-22 10:15-10:47 Eastern Standard Time (EST):

- Popup attribution: `nmcli` showed two profiles with the same SSID `belkin2` - `belkin2` (PSK length 16) and `belkin2 2` (PSK length 0, `autoconnect yes`). `nm-applet` and `xfce-polkit` are session autostarts and no keyring directory exists, so the dialog was the applet's Wi-Fi secret request for the empty-PSK duplicate. After deleting `belkin2 2` at 10:15, only `belkin2` is active on `wlp5s0`.
- Agent: ws24 `priv-agent.py --status` reports `unit_active: active`, `client_ok: true`, 19 ledger rows at 10:47. Darkhouse reports `KillMode=process`, all seven root scripts in `/usr/local/sbin` (including `ledger.py`), and a `noop` request returning 0.
- Failover proof: `backchannel-e2e.py --arm --hold-seconds 10 --failover-proof` ended `RESULT=PASS` with `failover proof: apply rc=0`, `probe attempt 1 rc=0 {"addr":"192.168.4.21","gw":"192.168.4.1","iface":"wlp5s0","up":true}`, and `RECOVERED`.
- Gates: `lint.sh` 557 pass / 0 fail; `test-hygiene.sh` 139 pass / 0 fail; `observability-extras.py --self-test` PASS (including the new failover-proof parse checks); `npm run build` in `web/` succeeded.
- `handoff-validate --check` runs after this document is recorded.

Corrections to earlier claims:

- The popup was the NM/nm-applet Wi-Fi secret dialog, **not** sudo or fingerprint authentication; the earlier attribution was wrong.
- The first agent-based proof failed for two measured reasons, not a network flake: the background backchannel server was killed when the agent's `oneshot` service exited (systemd kills the whole service cgroup by default), and the root-owned `backchannel-failover.py` copy resolved its repository root to `/usr`, so it could not find its sibling tools.
- The peer installer failed with `Argument list too long` because the whole base64 payload was one SSH argument; transport is now a tar stream over standard input.

## What changed

- `8f14624` `backchannel-failover.py`: owner key path via `SUDO_USER`, lowest-metric primary, source-address-bound probe oracle, clean SIGPIPE; `backchannel-e2e.py --failover-proof`.
- `8d29f90` autonomy unit:
  - `scripts/maintenance/priv-agent.py`: allowlisted request queue under `/var/lib/ws24`, systemd `.path`/`.service` units, strict argument validators, rate limit, ledger, peer install; `KillMode=process` so spawned daemons survive.
  - `scripts/maintenance/priv-request.py`: non-root enqueue/wait client (no sudo).
  - `scripts/maintenance/pty-record.py`: stdlib asciicast-v2 recorder used when `asciinema` is absent.
  - `scripts/maintenance/backchannel-e2e.py`: every local and Darkhouse privileged step goes through the agent; the proof polls the shared probe three times.
  - `scripts/check-autonomy.py`: lint guard against password prompts in autonomous paths.
- Follow-ups in the same session: `scripts/tools.json` entries for the four new tools; `observability-extras.py` now exports failover-proof fields and an `agent` snapshot into `backchannel.json`; `Network.jsx` shows failover-proof and agent chips plus the last agent result and corrects the old "never auto-executed" caption.

## Outstanding work

1. **Network hero (U3 continuation).** The panel now shows proof and agent state; the larger granular diagnosis, controls, and overrides for `:5099/app/#network` remain.
2. **External closure (human):** GitGuardian incident `43442536` dismissal or approved PR history rewrite; Lighthouse `accounts-daemon` decision; Darkhouse fullscreen recurrence; two Fedora 43 worktrees recoverable from the disconnected disk.

## Rollback

- `git revert 8d29f90` (the autonomy unit); `git revert 8f14624` if the earlier failover fix must go too.
- Agent units: `sudo python3 scripts/maintenance/priv-agent.py --uninstall-service` on ws24; repeat on Darkhouse over SSH.
- Duplicate Wi-Fi profile: recreate it from `/tmp/opencode/belkin2-2.backup.txt` (UUID `19e2fe37-b155-443c-ab36-4c6a30e8f8ec`); the PSK itself lives in the remaining `belkin2` profile.
- Backchannel leftovers: `python3 scripts/maintenance/wifi-backchannel.py --cleanup`.

## Next unit

- Objective: finish the Network hero with granular connection symptoms, recovery data, bottleneck flags, and controls.
- Deliverable: `Network.jsx` hero with live probe and controls, backed by `observability-extras.py` fields, with tests.
- Evidence: `./scripts/lint.sh`; `./scripts/test-hygiene.sh`; `npm run build` in `web/`; a live browser check of `:5099/app/#network`.

## Caveats

- One-time sudo password entry is still required to install or upgrade the agent; the agent cannot grant itself privileges. That is the only remaining prompt by design.
- The agent executes root-owned copies under `/usr/local/sbin`; repository edits take effect only after a reinstall.
- WPA2 access-point activation still fails on Darkhouse's `rt73usb`; the run uses an isolated open link with AES-256-CBC + HMAC-SHA256 application encryption.
- Interface names are hardware-dependent and have changed twice; always resolve them.
- Lighthouse privileged steps still use `sudo -n`.
- With the duplicate profile gone, the spare radio no longer auto-joins the LAN (NM does not run one profile on two devices); the backchannel test joins it on demand.
