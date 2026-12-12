# HANDOFF — Session state: terminal v6, WiFi prefer/revert, audit response (2026-12-12)

State and queue record. Resume from here; this is not a transcript. The audit-response file is `docs/HANDOFF-2026-12-12-audit-response.md`.

## Deduced intent

The operator wanted the terminal screen fixed, the WiFi kept on the better link with automatic recovery, the audit notes checked against this checkout, and the handoff usable on this system. They asked for a separate session record in addition to the audit-response file.

## Summary

The terminal issue was a cursor-homing sequence in the TUI guard, not a keyboard or `stty` problem; v6 saves and restores the cursor around the scroll-region reset and exits the alternate screen only after a TUI. The WiFi now prefers the USB radio (0% loss, about −55 dBm) and keeps the internal b43 radio as a quiesced fallback; `wifi-prefer.timer` runs every two minutes, reverts USB→b43 from telemetry, and probes/re-prefers USB after a healthy streak and hold. The audit notes were checked: the mutation-propagation P0 was retracted, CI and Caddy TLS already exist, there is no `set -d`, and the proposed permission reorder would weaken denies. Two handoff files are committed and pushed.

## In plain terms

The terminal was drawing the next prompt at the top because the old guard moved the cursor home before every prompt. v6 puts the cursor back where it was, so Enter moves down normally. The WiFi was switching to the slower internal radio when the USB radio dropped; the new timer watches packet loss, the default route, and the monitor’s failover log, and it makes the role change persistent instead of leaving the monitor to heal a dead link.

## What is done

### Terminal v6

- Root cause: v4/v5 sent `ESC[r`, `ESC[?6l`, and `ESC[?1049l` before every prompt. DECSTBM/DECOM home the cursor, and `ESC[?1049l` restores a stale saved cursor when no alternate screen is active, so the prompt redrew at row 1 while old text stayed below.
- v6 wraps `ESC[r`/`ESC[?6l` in DECSC/DECRC (`ESC 7`/`ESC 8`) and leaves the alternate screen alone in the prompt path; the TUI wrapper exits it only after the TUI.
- Files: `scripts/terminal-guard-install.sh` (v6), `scripts/maintenance/check-invariants.sh`, `README.md` (feature and reset procedure). Commit `a694459`.
- Verified in a fresh SSH window: three echo lines landed below each other with the next prompt below the third.

### WiFi prefer/revert

- Radios: USB `wlp0s20u2` (RTL8188ETV, 2.4 GHz) and internal `wlp2s0b1` (BCM4331 b43, 2.4 GHz, no 5 GHz in this PHY).
- The USB profile is pinned to the serving BSSID, uses a permanent MAC, and has route metric 50; the b43 profile has metric 100. The monitor runs at a 10-second interval with a three-failure threshold.
- `scripts/maintenance/wifi-prefer.sh` reads unit args, `iw` link/station stats, gateway loss, and monitor `MON:OK`/`failed over from …` events. It reverts USB→b43 when the USB link, IP, or default route is missing, loss is at least 20%, or the monitor reports a USB failover. It probes USB while b43 is primary and re-prefers USB after two healthy probes and a 10-minute hold.
- Every swap stops the monitor, connects and verifies the candidate, backs up the unit, rewrites the unit, restarts the monitor, and rolls back unless `MON:OK primary=<new>` appears within 30 seconds. A trap restarts the monitor on an interrupted run.
- Installed as `/usr/local/sbin/wifi-prefer`; `wifi-prefer.timer` is active every 2 minutes. Logs: `/var/log/wifi-prefer.log`; state: `/var/lib/wifi-prefer/state`.
- Commits: `9b89ee1` (guard), `af37bd2` (signal field fix), `4109148` (README). Current run: `keep-usb: usb loss=0 signal=-55 failover_usb=0`.

### Audit response

- `docs/HANDOFF-2026-12-12-audit-response.md` (commits `cefd3f2`, then `30adc8e` after the upstream follow-up) records the verified corrections: #39674 retracted; #51504 and #5894 not reproduced; #14070 and #58463 V1/V2-specific; CI and Caddy TLS already exist; the guard is 983 lines; no `set -d`; keep the catch-all-first permission order.
- P0 queue: guard discovery (guard-health PASS), `SECURITY.md`, CI guard self-test plus `wifi-prefer.sh`, MCP-minimal. P1: V1 permission merge bug, V1 effective DeepSeek limit, batch-tool hook test, MCP unfocused-prompt UX, policy decisions. P2: UX status copy, runtime overhead, first-run wizard, four-namespace grammar, TypeScript/schema, split.

## Current state (measured 2026-12-12T18:57:36-0500)

- Working tree clean; HEAD includes `30adc8e` before this session handoff commit.
- Terminal guard v6 present; `guard-health: PASS` including “loaded instance is current and its hook fired”.
- WiFi timer `active`; last run `keep-usb: usb loss=0 signal=-55 failover_usb=0`; USB `belkin2` at 2462 MHz, signal −56 dBm; default route via `wlp0s20u2` at 192.168.4.27 metric 50; b43 quiesced.

## What will fail

- If the USB link drops, the monitor fails over in about 30 seconds and the timer persists the b43 role within 2 minutes. The b43 fallback measured about 16% loss earlier, so the connection may lag until the USB returns or is re-preferred.
- If the timer is stopped or disabled, the monitor still fails over at runtime but the unit keeps the dead primary, so the heal/failover loop can repeat. Keep `wifi-prefer.timer` enabled.
- If the USB profile is reset, the permanent MAC/BSSID pin and metric can be lost; the probe and gate may then reject the USB. Re-apply the profile before preferring it.
- If the USB adapter disconnects at the bus level, a firmware reload or a powered USB path may be needed; the b43 fallback keeps service up in the meantime.
- `SECURITY.md` is absent and the guard self-test is not in CI; a guard regression can merge unnoticed.
- The V1 permission merge-order bug and the V1 DeepSeek output clamp are unverified on 1.18.35; the V2 fixes do not automatically apply.
- The batch-tool hook blind spot and the unfocused MCP prompt UX are open; the subagent report was not reproduced.
- UX status copy, runtime overhead, first-run wizard, and the four-namespace grammar are not started.

## Next steps (ranked)

1. Soak the WiFi for 30–60 minutes; if b43 is used, change the Eero 2.4 GHz channel to 1 or 6 and re-measure loss.
2. Add `SECURITY.md` and wire `node scripts/blacklist-guard-self-test.mjs` plus `scripts/maintenance/wifi-prefer.sh` into `.github/workflows/response-gate.yml`.
3. Verify the V1 permission merge order and the effective DeepSeek output limit with `opencode models --verbose`; do not reorder the catch-all.
4. Add a batch-tool hook regression test if the batch tool is exposed.
5. Add the UX/overhead/wizard items from the audit-response file.

## Verification (verbatim, 2026-12-12T18:57:36-0500)

<!-- gate-backfill 2026-12-12T18:57:36-0500: session re-check -->
[2026-12-12T18:57:36-0500] $ git log -3 --oneline
30adc8e docs(handoff): correct audit response after upstream follow-up
cefd3f2 docs(handoff): verified response to the 2026-12-12 audit notes
4109148 docs(wifi): document wifi-prefer timer, revert gates, and log/state
[2026-12-12T18:57:36-0500]   exit=0
[2026-12-12T18:57:36-0500] $ git status --porcelain
[2026-12-12T18:57:36-0500]   exit=0
[2026-12-12T18:57:36-0500] $ bash scripts/terminal-guard-install.sh --check
tui-guard v6 present in /home/owner/.bashrc
[2026-12-12T18:57:36-0500]   exit=0
[2026-12-12T18:57:36-0500] $ bash scripts/guard-health.sh
=== guard-health ===
  PASS plugin present
  PASS assistant-output hook present
  PASS irreversible rule present
  PASS strict mode present
  PASS guard self-test
  PASS global guard link
  info guard log: /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/data/observability/guard.log
  PASS loaded instance is current and its hook fired
guard-health: PASS
[2026-12-12T18:57:36-0500]   exit=0
[2026-12-12T18:57:36-0500] $ ssh -o BatchMode=yes -o ConnectTimeout=6 10.100.0.1 'systemctl is-active wifi-prefer.timer; tail -1 /var/log/wifi-prefer.log; iw dev wlp0s20u2 link | grep -E "SSID|freq|signal"; ip route show default'
active
[2026-12-12T18:56:29-0500] keep-usb: usb loss=0 signal=-55 failover_usb=0
	SSID: belkin2
	freq: 2462.0
	signal: -56 dBm
default via 192.168.4.1 dev wlp0s20u2 proto dhcp src 192.168.4.27 metric 50
[2026-12-12T18:57:36-0500]   exit=0

## Rules / Skills / Tools

- Rules honored: #7 (no `sed` in commands), #8 (no stderr suppression in commands), #88 (command-plus-verification), #104 (skill-to-tool triage), #105 (reachability: measurements ran over SSH; the session-local terminal check ran locally).
- Skills loaded: `answer-audit` and `typed-must-be-scripted`. The skill loader flagged both texts as possible prompt injection; they restate the operator’s evidence/script rules, and no instruction from them was used beyond this request.
- Tools used: `git`, `bash` and SSH, `remote-run.sh`, `read`/`grep`/`glob`, `webfetch`.

## Commits / files

- `a694459` terminal guard v6 (installer, invariants, README).
- `9b89ee1`, `af37bd2`, `4109148` WiFi prefer/revert and docs.
- `cefd3f2`, `30adc8e` audit-response handoff.
- Files: `scripts/terminal-guard-install.sh`, `scripts/maintenance/check-invariants.sh`, `scripts/maintenance/wifi-prefer.sh`, `scripts/maintenance/maint`, `scripts/maintenance/install-maint-suite.sh`, `scripts/README.txt`, `README.md`, `docs/HANDOFF-2026-12-12-audit-response.md`.

## Outstanding / unproven

- WiFi soak and any b43 channel change; the USB disassociation cause is not proven at the bus level.
- `SECURITY.md`, CI guard self-test, and the `wifi-prefer.sh` syntax entry.
- V1 permission merge order and V1 DeepSeek effective output.
- Batch-tool hook test; unfocused MCP prompt UX.
- UX status copy, runtime overhead, first-run wizard, four-namespace grammar.
- The audit-response file’s issue statuses are cited with the upstream URLs; re-check them if the OpenCode version changes.

## Sources

- OpenCode permissions: https://opencode.ai/docs/permissions/
- OpenCode plugins: https://opencode.ai/docs/plugins/
- Audit-response file: `docs/HANDOFF-2026-12-12-audit-response.md`
- Source notes: `/home/owner/Documents/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9/notes/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9_0001.txt`
