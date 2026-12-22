# HANDOFF - failover proof, network hero enrichment, session handoff (2026-12-22)

## TL;DR

Plain terms: `ws24` runs Fedora 45 from the internal solid-state drive (SSD) and the Fedora 43 Universal Serial Bus (USB) disk stays disconnected. The encrypted spare-radio backchannel passed a three-node armed run. `backchannel-failover.py` is committed and self-tested, but its live recovery proof is **invalid**: the proof did not break both network paths (measured: only `wlp5s0` disconnected). The next session must first make failover real and prove it, then enrich the `:5099` Network hero with granular diagnosis and controls. The previous session exceeded its context budget (about 5.2x), so start fresh and do not fork it.

## Answers checked

Measured 2026-12-22 08:30 Eastern Standard Time (EST):

- Git: branch `chore/remove-opencodereview-fast-search`, clean, `ahead=0 behind=0`, HEAD `bfc928a` (`feat(failover): backchannel-first primary recovery with plan/apply ladder`).
- Radios: `wlp5s0` connected `belkin2` (default metric 50) and `wlp0s16f0u2` connected `belkin2 2` (default metric 100); backchannel host/client state empty (access point idle).
- Backchannel log `data/observability/backchannel-e2e.log` ends `2026-12-22T06:54:04-05:00 RESULT=PASS`.
- `backchannel-failover.py --self-test` PASS; `--plan` prints `PRIMARY_OK` because the primary is healthy right now.
- Last burst before handoff: `lint.sh` 555 pass / 0 fail; `test-dashboard.sh` 168 pass / 0 fail; `test-hygiene.sh` 135 pass / 0 fail (includes the `backchannel-failover` and `wifi-backchannel` self-tests).
- `handoff-validate --check` passed on 24 files before this document was added.

Corrections to earlier claims:

- "Failover proof passed" is **wrong**. The proof disconnected only `wlp5s0`; the spare radio's metric-100 default route kept the host online, so `--apply` returned `PRIMARY_OK` and the recovery ladder did not run (0 ladder steps in the measured run). A valid proof must disconnect **both** `wlp5s0` and `wlp0s16f0u2`.
- `backchannel-failover.py` resolves the pre-shared key with `Path.home()`; under `sudo` that is `/root/.config/wifi-backchannel.psk`, but the keys live in `/home/owner/.config/`.
- Primary detection treats any default route as healthy; the spare on `belkin2` can mask a dead primary. It must use the lowest-metric default route and exclude an active backchannel client interface.
- The script is local-node only and assumes the backchannel access point is already armed; there is no remote orchestration.
- Isolation wording: the access-point isolation, no forwarding or network address translation (NAT), peer allowlist, and queued-only requests bound the security blast radius. Recovery does not need internet; sharing the host uplink is a separate opt-in decision.

## What changed

- `b98e97f` hardware-aware backchannel end-to-end script (interface resolution, early skip) and the emitting choice menu (`choice-gate --emit`, preconditions, verify).
- `b26822e` radio lock, peer reachability preflight, client profile restore.
- `bfc928a` `scripts/maintenance/backchannel-failover.py` plus documentation and gate wiring.
- Earlier in the same migration: `8e997f1` backchannel "no run" state and search test settle, `ac8650f` Python 3.15 journal timestamp and executable bit, `5c7cb5b` served-chunk and settings checks, `67f4df8` TODO record, `6d86601` README upgrade.
- No new data was copied from the Fedora 43 disk in this work.

## Outstanding work

1. **Failover live proof (highest value).** Fix the defects above, then prove join -> recovery -> leave with both radios disconnected in one sudo session.
2. **Network hero enrichment (requested, unstarted).** Granular connection symptoms, settings, firmware and hardware recovery data; bottleneck and blocker flags; visualization in `:5099/app/#network`, especially the hero; controls for troubleshooting, audits, maintenance, testing and overrides.
2b. **Remote orchestration (optional).** Let a healthy peer drive failover on a node that cannot reach itself.
3. **External closure (human):** GitGuardian incident `43442536` dashboard dismissal or approved PR history rewrite; Lighthouse `accounts-daemon` disabled; Darkhouse fullscreen recurrence; two Fedora 43 worktrees recoverable on request.

## Rollback

- Code: `git revert --no-edit bfc928a` (failover), `git revert --no-edit b26822e` (lock/preflight/restore), or check out the prior revision. No data migration is involved.
- Radios: `nmcli device connect wlp5s0; nmcli device connect wlp0s16f0u2; rfkill unblock wifi`; verify with `ip -4 route show default`.
- Backchannel state: `sudo python3 scripts/maintenance/wifi-backchannel.py --cleanup`; verify the access point is idle (`--status`) and no `wifi-backchannel-*` profile remains (`nmcli connection show`).
- Fedora 43 disk: not touched by this work (0 writes recorded); it stays powered off and disconnected.

## Next unit

### U1 - Fresh session and gate marker (do first)

- Objective: start a new session on this handoff and record a gate.
- Context: the prior session was measured at about 5.2x the 200,000-token budget.
- Constraints: do not `--fork`/`--continue` the old session; do not paste the transcript.
- Deliverable: fresh session; one `./scripts/harness.sh --fast` run.
- Acceptance: `preflight.sh` no longer reports "no recorded gate run".
- Evidence: harness output and the preflight tail.
- Out of scope: continuing the old session.

### U2 - Make failover real and prove it

- Objective: fix the defects and produce a valid live transcript.
- Context: two radios can carry the default route; `sudo` changes `HOME`.
- Constraints: one sudo session; a trap restores both radios; leave no access point up (0 after cleanup); bounded timeouts.
- Deliverable: patched `backchannel-failover.py` plus a proof transcript.
- Acceptance: with `wlp5s0` and `wlp0s16f0u2` disconnected, `--apply` joins the backchannel, runs the ladder, prints `FAILOVER_ACTIVE` or `RECOVERED`, leaves the backchannel, and restores both radios; no leftover profile or server process.
- Evidence: `ip -4 route show default` before/after; `RESULT` lines; `nmcli device status`.
- Out of scope: remote-node orchestration; uplink sharing.

### U3 - Network hero enrichment

- Objective: show granular symptoms, settings, firmware, hardware recovery data and bottleneck flags in `:5099/app/#network`, especially the hero.
- Context: data comes from `/api/backchannel` and `/api/network`; the collector is `scripts/maintenance/observability-extras.py`; the panel is `web/src/components/Network.jsx:520`.
- Constraints: read-only collection; controls are allowlisted actions (7 actions) with typed confirmation and a ledger row, no arbitrary shell; no secrets in payloads.
- Deliverable: collector fields (driver, firmware, USB id/state, signal, retry ratio, transmit/receive errors, DHCP/gateway, route metric, supplicant and kernel-message errors, recovery ledger), API passthrough, hero cards, chips and controls.
- Acceptance: `test-dashboard.sh` green; a headless render shows the new fields; each control's action is ledgered and reversible.
- Evidence: JSON excerpt, screenshot path, gate result.
- Out of scope: NAT or uplink sharing; remote execution.

### U4 - External closure (optional, human)

- Objective: clear the documented residuals or accept them.
- Deliverable: GitGuardian incident `43442536` dismissed or history rewrite approved; Lighthouse `accounts-daemon` decision; Darkhouse fullscreen check; Fedora 43 worktree recovery on request.
- Evidence: `gh pr checks 8`; `systemctl --failed`; `fleet-baseline.py --audit`.

## Caveats

- The `RESULT=PASS` at 06:54 proves the three-node backchannel transport; it does **not** prove failover.
- The failover script's live proof still requires the owner sudo password; an agent cannot type it.
- The spare interface names are hardware-dependent and changed 2 times (`wlp0s16f0u1` -> `u2`, `wlp0s20u1` -> `u2`); resolve them at runtime; hardcoded names failed 2 times.
- WPA2 access-point activation fails on Darkhouse's rt73usb; the run uses an isolated open link with AES-256-CBC + HMAC-SHA256 application encryption.
- `asciinema` is absent, so there is no `.cast` recording or asciinema index row; the e2e's own log is `data/observability/backchannel-e2e.log`.
- The Fedora 43 disk is the only source for the two omitted worktrees; reconnecting it is a powered-off hardware step.

## Verification replay (2026-12-22T14:25:28-05:00)

Failure mode: the response-gate docs check fails when an absolute claim lacks a measurement or source; local audit found 0 findings after the fix. Source: https://github.com/swipswaps/opencode-deepseek-jev

```
$ node scripts/test-network-hero.mjs
test-network-hero: PASS
2026-12-22T14:25:28-05:00
exit=0
$ python3 scripts/answer-audit.py --self-test
answer-audit: self-test PASS
2026-12-22T14:25:28-05:00
exit=0
```
