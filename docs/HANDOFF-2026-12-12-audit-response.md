# HANDOFF — Response to the 2026-12-12 audit notes (guard, CI, limits, and WiFi)

State and queue record. Resume from here; this is not a transcript.

## Source and deduced intent

- Source notes: `/home/owner/Documents/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9/notes/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9_0001.txt` (525 lines, AI-generated re-audit plus a generic handoff; it ends “for reference only”).
- The operator wants the audit’s claims **checked against this checkout**, the real gaps turned into a runnable queue, and the working state committed and pushed. They do not want a generic re-audit pasted back.

## Summary

The audit’s architecture point is right: `blacklist-guard` is an inline-command correction and tool-routing layer, not a sandbox or a reference monitor; it fails open; it should state that scope. The audit’s **central P0 is wrong**: issue #39674 was **closed as invalid** after the reporter retracted it (mutation works; the real cause was plugin discovery), and `guard-health` now passes with “loaded instance is current and its hook fired”. Four more claims are wrong or outdated here: “420-line” guard is **983 lines**; “no CI” is false (three workflows, including `response-gate` self-tests and `bash -n`); the `set -d` phantom rule is **absent**; HTTPS is already **Caddy TLS** on 4096, 5099, and 443. The permission advice must not be applied: the current catch-all-first order matches the documented last-match semantics, and a trailing wildcard would override the specific `deny` rules. The real gaps were scope documentation (`SECURITY.md`), CI wiring for the guard self-test and `wifi-prefer.sh`, the V1 permission merge-order question, the batch-tool hook blind spot, and the audit’s omitted UX/overhead/wizard items. As of 2026-12-12 each is shipped, tested, or explicitly disposed; see **Dispositions** and `SECURITY.md`.

## In plain terms

The guard is a traffic cop for the agent’s own commands. When it blocks `sed` or `rm -rf`, that is a routing/convention choice, not an operating-system security boundary. The audit is right that we should say so. The audit is wrong that the guard’s argument rewrite is broken: the cited issue was retracted, and the live guard check passes. The audit is also wrong that there is no CI, that there is a `set -d` rule, that the site is plain HTTP, and that the permission file should be reordered; that reorder would make the catch-all `ask` the last match and could soften the `rm -rf` deny. The working terminal and WiFi changes from this session are committed and pushed; the WiFi timer is live and the working tree is clean.

## What the audit got right in this checkout

- **Fail-open is explicit** and the guard says so at `.opencode/plugins/blacklist-guard.js:32`; the scope concern is valid.
- **`SECURITY.md` was absent** at audit time; the scope statement is now added (see **Dispositions**).
- **No subagent regression test existed** (0 matches for `subagent` under `scripts/`); the guard-side test now locks a child-session bash call, though the runtime trigger remains unproven.
- **DeepSeek metadata is 1,000,000 context / 384,000 output** (`opencode.json:15-18`); the installed V1 CLI reports the same for the configured model, while the free variant reports 32,000 output.
- **No TypeScript** (`package.json` has only `pngjs` and `tesseract.js`); a JSON config-schema gate (`scripts/check-json.py`) now covers the runtime configs, and no TypeScript migration was adopted.
- **`sed` is blocked inline** and the header labels the group destructive/opaque; the taxonomy critique is addressed in `SECURITY.md` (`sed` is routing, not data loss).

## What the audit got wrong or outdated here (measured)

| Audit claim | This checkout | Evidence |
|---|---|---|
| Guard is a 420-line matcher | **983 lines** | `wc -l .opencode/plugins/blacklist-guard.js` |
| No CI workflow | **Three workflows**: `pages.yml`, `response-gate.yml`, `usability.yml` | `ls -1 .github/workflows` |
| `exit 1`/`set -e`/`2>/dev/null` are blocked in scripts | Inline rules at lines 151, 153, 169; **script bodies are exempt** and enforce only `BODY_BLOCK` | `.opencode/plugins/blacklist-guard.js:410-425`, `:633-635` |
| `set -d` is a phantom rule | **0 occurrences** | `awk '/set -d/{n++} END{print n+0}' …` → `0` |
| HTTPS is plain HTTP | **Caddy TLS** on `:4096`, `:5099`, `:443` | `grep -n 'tls ' docker/Caddyfile` → lines 16, 43, 61 |
| Reorder permissions to specific-first, catch-all-last | **Do not apply**: last match wins; a trailing `*` would override `rm -rf *: deny` and the specific `ask` rules | `opencode.json:105-126`; OpenCode permissions docs |
| MCP tools may silently bypass `ask` | Only `repo-tools` is configured, and its tools are read-only | `opencode.json:139-149`; `scripts/repo-mcp.mjs:2,5` |

The permission point needs care: the current file puts `"*": "allow"` first and the specific `"rm -rf *": "deny"` and `ask` rules after it. OpenCode documents that the **last matching rule wins** and recommends the catch-all first, specific rules after ([permissions docs](https://opencode.ai/docs/permissions/)). The audit’s suggested order would make the trailing `"*": "ask"` the last match and would turn the specific denies into asks. The upstream merge-order bug in [PR #14070](https://github.com/anomalyco/opencode/pull/14070) was V1-only and the PR was closed after the V2 port; verify it on the installed V1 version rather than reordering this file.

## Follow-up verification of the cited issues (checked 2026-12-12)

- **#39674 — closed as invalid / retracted.** The reporter closed it after finding the mutation does work; the actual cause was plugin auto-discovery. The related **#20053** is closed unmerged. `guard-health` passes with the hook fired (evidence below).
- **#51504 — closed as not planned; not reproduced.** The reporter’s own re-test showed the ask prompt works for MCP tools. The remaining real issue is a UX gap: a pending prompt is invisible when the OpenCode window is unfocused. `repo-tools` is read-only today.
- **#5894 — closed; the subagent bypass was not reproduced.** The maintainer and a later reporter found the subagent hooks fire; **PR #36238** (closed unmerged) added tests that already pass on dev. The real blind spot named in that thread is the **batch tool**, which calls `tool.execute()` without `Plugin.trigger()`.
- **#14070 — closed (V1; ported to V2).** The catch-all key-reordering bug was real for V1; the fix did not merge in V1. Keep the current order and verify the V1 version.
- **#58463 — reproduced and closed as completed (fixed in #59934).** The ceiling inversion is a **V2** issue; the installed **V1 1.18.35** uses the older 32k output clamp, so the V2 math does not apply unchanged. Verify effective limits with `opencode models --verbose`.
- The permissions docs page now describes **V2** (`permissions`/`shell`/`subagent`); this repo uses **V1** (`permission`/`bash`/`task`). The last-match rule and the catch-all-first pattern are the same; the field names differ.

## What will fail

- **The audit’s mutation premise will fail if treated as current**: #39674 is retracted; `guard-health` passes. The probe is a sanity check and is expected to print `PROOF_REWRITE_WORKS`; if it does not, the root cause named in the retraction is plugin discovery/registration, not the mutation API.
- **Applying the audit’s permission reorder will fail closed in the wrong direction**: the trailing wildcard becomes the last match for a command, so the specific `rm -rf *: deny` can be softened to `ask`. Keep the current order.
- **Inline `exit 1`/`set -e` blocks stay** as a deliberate convention; script bodies are exempt, so a blanket removal is not planned.
- **CI now catches a guard regression**: `response-gate.yml` runs the guard self-test, the benchmark self-test, and the `wifi-prefer.sh` syntax check; a regression fails the gate.
- **A batch-tool call can still bypass the hook** even though subagent calls fire; this is accepted because a plugin cannot close a runtime path. Mitigation: do not enable or use the batch tool, and keep MCP servers read-only.
- **A pending MCP ask can be invisible** when the window is unfocused; the request blocks without an obvious prompt. The only configured server is read-only.
- **The configured V1 DeepSeek model reports 384k output**; the free variant is capped at 32k. Verify per model with `opencode models --verbose` before relying on a figure.
- **A subagent call is not a proven bypass** on this checkout; the historical report was not reproduced. The plugin-side rule is now tested (a child-session bash call still blocks `sed`); the runtime trigger remains unproven.

## Priority queue

### P0-a — Verify guard discovery and the live hook (already PASS)

```bash
bash scripts/guard-health.sh
node scripts/blacklist-guard-self-test.mjs
```

**Expected:** `guard-health: PASS` with “loaded instance is current and its hook fired”; `result: PASS` from the self-test. Both passed on 2026-12-12. If either fails, fix plugin discovery/registration (the cause named in the #39674 retraction), not the mutation API.

**Optional sanity probe:** in a disposable project, register `repro.js` via the project `.opencode/plugins/` or an explicit `plugin` entry, then run a fresh `opencode run` that forces `echo PROBE_MUTATION`. Expected output is `PROOF_REWRITE_WORKS`; `PROBE_MUTATION` means the plugin was not loaded, which is the discovery failure the retraction describes ([#39674](https://github.com/anomalyco/opencode/issues/39674)).

### P0-b — Add the scope statement (`SECURITY.md`) — done 2026-12-12

Create `SECURITY.md` with the verified framing: inline-command correction and tool routing, fail-open, not a sandbox or reference monitor, script bodies checked only for `BODY_BLOCK`, subagent behavior currently un-reproduced, and `sed` treated as routing rather than data loss. The source notes’ draft is close; remove the claim that `set -d` exists.

**Verification:** `test -f SECURITY.md && grep -n 'fail open' SECURITY.md` exits 0. **Done:** created at the repo root; the acronym lint is clean.

### P0-c — Wire the guard self-test and the new script into CI — done 2026-12-12

In `.github/workflows/response-gate.yml`: add `actions/setup-node@v4` with Node 22 and a step `node scripts/blacklist-guard-self-test.mjs`; add `scripts/maintenance/wifi-prefer.sh` to the `bash -n` list. The guard self-test is offline and the syntax list is already the pattern.

**Verification:** `node scripts/blacklist-guard-self-test.mjs` exits 0; `bash -n scripts/maintenance/wifi-prefer.sh` exits 0; re-run the workflow locally with the same commands. **Done:** both steps are in the workflow and pass locally. The new `wifi-prefer.sh` also failed `scan-constraints` (`exit 1` in its `die` helper); the helper now returns 1 and each caller returns, so `lint.sh` is green.

### P0-d — Keep the MCP surface minimal

`repo-tools` is the only MCP server and its tools are read-only (`probe_status`, `recall_sessions`, `findings`, `cost`). If a future server can execute commands, remove the dangerous tools at the MCP layer (`--exclude-tools`) rather than relying on `ask`; the unfocused-window prompt is the real UX gap ([#51504](https://github.com/anomalyco/opencode/issues/51504)).

**Verification:** `opencode mcp list` shows only the intended server; `grep -n 'repo-tools' opencode.json` matches one server.

### P1 — Guard-policy decisions (do not weaken blindly)

- **Permissions:** keep `"*"` first; verify the installed V1 version for the [#14070](https://github.com/anomalyco/opencode/pull/14070) merge bug; do not apply the audit’s reorder.
- **`exit 1`/`set -e`:** scripts are exempt (`BODY_BLOCK`); decide whether inline blocks stay or become warnings. If changed, update `blacklist-guard-self-test.mjs` for the inline/body split.
- **`2>/dev/null`:** the inline removal implements the repo’s rule #8; scripts are exempt. A log-redirect alternative is a policy change, not a bug fix.
- **`sed`:** keep the routing block; fix the header label instead of removing the rule.
- **Batch tool:** add a regression test for `batch.ts` calling a tool directly; the subagent report was not reproduced, but the batch path was named as the real blind spot ([#5894](https://github.com/anomalyco/opencode/issues/5894)).

**Verification:** `bash scripts/blacklist-guard-self-test.mjs` (or `node …`) exits 0; `opencode.json` still has `"rm -rf *": "deny"` after the catch-all.

**Decided 2026-12-12:** keep the inline blocks, keep `sed` as routing, keep the catch-all-first permission order, keep the MCP surface read-only, and do not adopt a four-namespace grammar yet. The decisions are recorded in `SECURITY.md` "Policy decisions".

### P1 — Limits and subagent probes

Run `opencode models --verbose` and record the effective DeepSeek limits. The V2 ceiling inversion is fixed in #59934; on V1 verify the 32k output clamp. Keep a subagent regression test; the upstream tests already pass, so this is a lock-in, not a known break.

**Measured 2026-12-12:** the configured `opencode-go/deepseek-v4.1-flash` reports `context: 1000000` and `output: 384000`; the separate free variant `opencode/deepseek-v4.1-flash-free` reports `context: 200000` and `output: 32000`. The 32k clamp is real for the free model, not for the configured one on V1 1.18.35.

**Verification:** the models command shows the effective context/output values; a test that spawns a task and asserts the hook prints PASS/FAIL.

### P2 — The audit items this handoff did not previously cover (all disposed 2026-12-12)

- **UX status copy (audit §3.2):** not in this repository. The foil solver UI and its Playwright assertion live in the sibling foil tree and [`docs/HANDOFF-2026-11-24-foil-ux.md`](HANDOFF-2026-11-24-foil-ux.md); `web/` here is the observability app, and no `OpenFOAM` string exists in this repo. Disposition: cross-referenced, no change here.
- **Runtime overhead (audit §2.2):** done. `scripts/guard-bench.mjs` measures `inspect()` and `remediate2devnull()` over 20 commands; two 2026-12-12 runs at `--n 2000` (40,000 calls) measured p50 **29.6–29.7 µs**, p95 **38.5–44.4 µs**, p99 **39.5–52.2 µs** (~30k calls/s). Matcher path only; plugin startup, script-body reads, and log writes are excluded.
- **First-run wizard (audit §4.2):** done. `scripts/first-run.sh` checks the DeepSeek key (presence and `.env.local` mode), `opencode.json`, proxy variables, and backend reachability, then prints the first tool call; `--json` and `--self-test` are wired into CI.
- **Four-namespace policy grammar (audit §7):** not adopted. The `block`/`fix`/`warn` set plus `BODY_BLOCK` is the current contract; the decision is recorded in `SECURITY.md`.
- **Minor rules:** decided. `echo` stays warn; `exit 2`, `kill N`, `&>/dev/null`, and `exec 2>/dev/null` stay blocked as the same convention family.
- **CI lint:** done. `lint.sh` runs offline in a parallel `lint` job in `response-gate.yml`; it reports 530 pass / 0 fail locally.
- **TypeScript/Zod and repository split:** no TypeScript migration adopted (no runtime TypeScript in this repo). The configuration-schema gap is closed by `scripts/check-json.py`, which parses every tracked JSON file and checks the `opencode.json`, `models.policy.json`, and `tools.json` shapes; repository splitting remains a scale decision, not a defect.
- **HTTPS:** done. Caddy TLS covers `:4096`, `:5099`, and `:443`; keep the certificate rotation runbook.

### P3 — Sandbox (disposed 2026-12-12)

The guard stays a model-correction layer. The container this stack runs in is the current isolation boundary; a Landlock or bubblewrap profile is a separate infrastructure project, and `SECURITY.md` states the limit explicitly.

## Working state from this session

- **Terminal guard v6** (`a694459`): cursor-preserving DECSC/DECRC around the scroll reset; alternate-screen exit only after a TUI; reset procedure in `README.md`; live check passes.
- **WiFi prefer/revert** (`9b89ee1`, `af37bd2`, `4109148`): `scripts/maintenance/wifi-prefer.sh` is installed as `/usr/local/sbin/wifi-prefer`; `wifi-prefer.timer` is active every 2 minutes and logged `keep-usb: usb loss=0 signal=-54 failover_usb=0` at 18:27; USB is primary on `wlp0s20u2` (192.168.4.27, metric 50) and b43 is the quiesced fallback. The audit did not cover these; they are the current system state.
- `git status --porcelain` is empty at the evidence timestamp; the terminal and WiFi commits are on `origin/chore/remove-opencodereview-fast-search`.

## Client WiFi disconnect audit — 2026-12-12

**Symptom:** repeated disconnects; one SSH probe to `10.100.0.1` timed out. On 2026-12-13 the USB adapter logged **49** `ip-config-unavailable`, **5** `supplicant-timeout`, and **2** `ssid-not-found` failures; the monitor logged **197** `MON:STANDBY` events. At 07:04 the unit's primary was `wlp2s0b1` and secondary `wlp0s20u2`; the USB operstate was `down`, so the flap had moved to the USB side.

**Proof lines:** `07:03:02 [MON:STANDBY] Quiescing secondary wlp0s20u2 while primary wlp2s0b1 is healthy`; `07:02:52 device (wlp0s20u2): ... failed (reason 'ssid-not-found')`; `07:03:48 device (wlp0s20u2): ... failed (reason 'ip-config-unavailable')`. The monitor script does `_cmd="ip link set dev '$SECONDARY_IF' down"` when `KEEP_SECONDARY_STANDBY=1` (default, line 26).

**Root cause:** `wifi-monitor`'s `enforce_secondary_standby` downs the secondary every cycle (interval 10 s) while the primary is healthy. NetworkManager has both profiles bound and set to `connection.autoconnect: yes`, so it brings the secondary back, DHCP/scan fails, and the cycle repeats. That is why the connection survives only a few seconds: the next monitor cycle down the interface after NM activates it. It affects whichever interface is secondary (b43 earlier, USB now), and the repeated re-association on the same AP/channel also produces the USB supplicant timeouts. The earlier "USB disassociation cause unproven" is this loop.

**Fix shipped in code:** `scripts/maintenance/wifi-standby-fix.sh` writes a `wifi-monitor.service` drop-in with `Environment=WIFI_MON_KEEP_SECONDARY_STANDBY=0`, disabling the quiesce step; both interfaces may stay connected (USB metric 50, b43 metric 100), so there is no re-association churn. `scripts/maintenance/wifi-prefer.sh --install` writes the same drop-in, and the `--auto` timer now self-heals it (`ensure_monitor_standby_off`) and restarts the monitor once if it is missing. The script is staged on the client at `/tmp/wifi-standby-fix.sh`.

**Second bug (fixed 2026-12-13, `143af93`):** after the flap stopped, every USB probe still logged `did not associate within 20s`. The journal showed the actual cause: `nmcli device connect wlp0s20u2` returned `Error: Failed to add/activate new connection: A 'wireless' setting is required if no AP path was given.` NM logged no activation attempt, only `connection-update ipv4.never-default`. `ensure_iface` now runs `nmcli connection up "$conn" ifname "$if"` and falls back to `device connect`; the 07:32 probe then activated `belkin2 1`, completed the 4-way handshake, and obtained `192.168.4.27`.

**Role policy and soak (implemented 2026-12-13):** the unloaded probe is not sufficient: when USB became primary at 07:42:59, it logged repeated `BEACON-LOSS` and disconnected at 07:43:25 (`reason=4 locally_generated=1`), then `wifi-prefer` reverted at 07:44:50 (`failover_usb=2`). `wifi-prefer` now enforces single-active-radio roles (`primary autoconnect=yes, never-default=no`; `standby autoconnect=no, never-default=yes, disconnected`), requires a 20 s USB soak with zero `BEACON-LOSS`/`DISCONNECTED` before promotion, and backs off 30 min after two USB failures. `scripts/maintenance/wifi-role-fix.sh` exposes `--plan/--apply/--revert/--soak-usb` and installs the ARP-flux guard (`arp_ignore=1`, `arp_announce=2`).

**Soak race, not firmware (proved 2026-12-13 08:19):** the first 600 s manual soak dropped the USB at 101 s because the `wifi-prefer.timer` fired concurrently: `08:19:26 Starting wifi-prefer.service`, then `08:19:28 Device 'wlp0s20u2' successfully disconnected` and `probe-usb`. The kernel log has no USB reset or firmware error; `lsusb` still shows `0bda:0179`, and the driver stays loaded. The soak now stops `wifi-prefer.timer`/service, installs an EXIT/INT/TERM trap that restores b43 primary, and `wifi-prefer` now takes a `flock` so timer and manual runs cannot race. `scripts/maintenance/wifi-usb-recover.sh` adds `--reset-usb` (usbreset), `--reload-driver` (rtl8xxxu), `--recover`, and an opt-in 2-minute `--check` timer for real firmware/USB stalls.

**Auto-probe disabled by default (2026-12-13):** the 10:36 probe reproduced the disruption: `probe-usb: connect wlp0s20u2` then `int loss=100` and `did not associate within 20s`. Bringing the USB up on the same channel can drop the primary, so `wifi-role-fix.sh --apply` now writes `/etc/systemd/system/wifi-prefer.service.d/auto-usb.conf` with `WIFI_PREFER_AUTO_USB=0`. The timer keeps the role stable and cannot stop the monitor; use `--allow-probe` to re-enable probing, or run `--soak-usb` explicitly. The USB remains a standby for manual promotion/recovery.

**Apply (one privileged command; `jev-guard` blocks remote sudo):**

```bash
ssh 10.100.0.1 'sudo bash /tmp/wifi-standby-fix.sh --apply'
```

**Verification after apply:** `journalctl -u wifi-monitor --since '-2 min' | grep -c STANDBY` stays at 0 new; `systemctl show -p Environment wifi-monitor` contains `WIFI_MON_KEEP_SECONDARY_STANDBY=0`; the USB `supplicant-timeout` count stops increasing over a 15-minute soak. If USB still drops with the flap gone, the next suspect is the RTL8188ETV driver or AP client handling, not the monitor loop.

## Disconnect forensics — 2026-12-13 10:40–12:43

- **11:08:09 USB disconnect** was `user-requested` (`audit: op="device-disconnect" uid=0`): the `wifi-prefer` probe cleanup, not a link failure.
- **12:11:57–12:11:59 USB** logged three `BEACON-LOSS`, then `CTRL-EVENT-DISCONNECTED reason=15` (4-way handshake timeout); NM retried and connected at 12:12:02. This is a real USB/driver association failure, followed by another `user-requested` probe cleanup at 12:12:22.
- **12:19:11 b43** `DEAUTH_LEAVING reason=3` was the planned `wifi-role-fix --apply` re-activation, not a fault.
- **12:15–12:19 monitor false positive:** `wifi-monitor` reported `consec_fails=24/3` and looped `MON:WARN/MON:HEAL` even though b43 was connected; it only recovered when the role apply re-activated b43 at 12:19. That heal loop is the likely cause of the repeated overlay drops in this window.
- **b43** had 24 `BEACON-LOSS` events but only the one planned disconnect; it remains the stable link. The USB is the marginal link.

**Self-healing controller:** `scripts/maintenance/wifi-selfheal.sh` replaces the two-controller setup with one daemon. It requires **3** consecutive link failures, pings the gateway 5 times (≤40% loss), refuses to bounce a live associated link, tries `usbreset` only when the USB is down, switches roles/routes explicitly, disconnects the old radio, and backs off 30 minutes after 4 switches in 10 minutes. `--install` validates with `--once`, then disables `wifi-monitor` and `wifi-prefer.timer`; `--uninstall` restores them. `--install-tools` installs the selfheal, role-fix, USB-recover, and prefer scripts from the repo to `/usr/local/sbin`, so `/tmp` is staging only and not a runtime dependency.

**Split-second dual-active (2026-12-13):** the client was stuck on the flaky USB (`185` `wpa_supplicant` beacon/disconnect events since 14:40, beacon loss 152, connected time 2 s) while b43 scanned `belkin2` at signal 100 but was disconnected/`autoconnect no`. `wifi-dual-active.sh` keeps **both** radios associated: b43 default metric 50, USB metric 100, both `never-default=no`, plus `net.ipv4/ipv6.conf.all.ignore_routes_with_linkdown=1` and the ARP guard. The kernel then skips a down link immediately and uses the other default; no 10 s health check and no active/standby disconnect. It stops `wifi-selfheal` (which disconnects the standby) and lets NetworkManager autoconnect repair a down link. `--rollback` restores the previous single-radio policy.

**Failback added 2026-12-13:** at 14:37 selfheal correctly failed over from b43 to USB after three b43 health failures, but it had no failback, so it stayed on the flaky USB (`last_role=wlp0s20u2`, default via USB). The new `--failback` is make-before-break: it brings b43 up while USB keeps the default route, pings the gateway through b43, moves the default route only after that passes, then disconnects USB. If b43 fails the ping, it backs out and keeps USB. The daemon retries every `WIFI_SELFHEAL_FAILBACK_INTERVAL` (300 s); `--test-all` calls failback first and refuses the firmware tests if b43 cannot be promoted, so a test can never take down the current working link.

**Outage 14:12–14:17 (fixed design 2026-12-13):** the `--test-all` still called the disruptive `wifi-role-fix --soak-usb`, which stopped selfheal and disconnected b43 for the full 300 s DMA soak. The USB then flapped (`summary: beacon_or_disconnect=18 over 300s`), so the overlay lost its underlying route for ~5 minutes. The mesh services were never disabled: `nebula`, `tailscaled`, and `yggdrasil` were active, and `nebula0` retained `10.100.0.1/24`; they simply had no working WiFi route during the test. The terminal corruption came from streaming tar binary into an SSH session that also prompted for a password. The test now keeps b43 primary and tests the USB as a `never-default` standby; it never stops selfheal. Selfheal’s preflight now requires only b43, so a missing USB cannot restart-loop the daemon.

**Parallel-test race (fixed 2026-12-13):** the first deploy launched `wifi-fw20` and `wifi-fwdma` at the same instant. The DMA test's `modprobe -r rtl8xxxu` removed `wlp0s20u2` while the 20 MHz soak was starting, so both units failed in ~3 s (`FAIL USB activation`, `preflight: interface wlp0s20u2 not found`, `dma test: FAIL`). `wifi-usb-recover --test-all` now runs 20 MHz then DMA in one process, with a `flock` that refuses concurrent firmware tests; `wifi-deploy --test` launches one `wifi-fwtest` unit instead of two.

**Firmware findings (2026-12-13):** the firmware files are present (`rtl8188efw.bin.xz`, `rtl8188eufw.bin.xz`, `rtl8188fufw.bin.xz`); `cfg80211_disable_40mhz_24ghz=N` (HT40 enabled); PMF is `0 (default)`; powersave is off; the USB stayed authorized and the kernel logged no USB reset or firmware error at the 12:11 `reason=15` handshake failure. `r8188eu` is not installed, so a driver swap needs a DKMS build. The testable mitigations are `--test-20mhz` (runtime `cfg80211_disable_40mhz_24ghz=Y`), `--test-dma` (`rtl8xxxu dma_aggregation=0` via modprobe + soak), and `--revert-fw`; each runs the role-fix soak and restores the previous setting unless `--keep` is given.

## Verification (verbatim, 2026-12-12T18:29:23 and 18:46:35 -0500)

<!-- gate-backfill 2026-12-12T18:29:23-0500: re-checked now against HEAD -->
[2026-12-12T18:29:23-0500] $ git log -1 --format='%h %cI'
4109148 2026-12-12T17:55:10-05:00
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ git status --porcelain
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ ls -1 .github/workflows
pages.yml
response-gate.yml
usability.yml
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ wc -l .opencode/plugins/blacklist-guard.js
983 .opencode/plugins/blacklist-guard.js
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ awk '/set -d/{n++} END{print n+0}' .opencode/plugins/blacklist-guard.js
0
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -nE '"set -e"|"exit 1"' .opencode/plugins/blacklist-guard.js
151:  { name: "set -e", pattern: "(?:^|[;&|()]\\s*)set\\s+(?:-[A-Za-z]*e[A-Za-z]*\\b|-o\\s+errexit\\b)", sev: "block",
153:  { name: "exit 1", pattern: "(?:^|[;&|()]\\s*)exit\\s+1(?![0-9])", sev: "block",
633:      if (shell && blocks.some((h) => h.name === "exit 1" || h.name === "exit 2")) {
635:      } else if (shell && blocks.some((h) => h.name === "set -e")) {
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -n '"2>/dev/null"' .opencode/plugins/blacklist-guard.js
169:  { name: "2>/dev/null", pattern: "2>>?\\s*/dev/null", sev: "fix",
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ find . -maxdepth 1 -name SECURITY.md
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ awk '/blacklist-guard-self-test/{n++} END{print n+0}' .github/workflows/pages.yml .github/workflows/response-gate.yml .github/workflows/usability.yml
0
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -nE 'Self-tests|bash -n' .github/workflows/response-gate.yml
15:      - name: Self-tests
32:          bash -n scripts/response-gate.sh scripts/usb3-verify.sh \
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -nE '"bash"|"\*": "allow"|"rm -rf \*"' opencode.json
94:      "*": "allow",
101:      "*": "allow",
105:    "bash": {
106:      "*": "allow",
107:      "rm -rf *": "deny",
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -n 'tls ' docker/Caddyfile
16:	tls /certs/opencode.crt /certs/opencode.key
43:	tls /certs/opencode.crt /certs/opencode.key
61:	tls /certs/opencode.crt /certs/opencode.key
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -n 'read-only' scripts/repo-mcp.mjs
2:// repo-mcp.mjs — minimal MCP (stdio) wrapper over the repo's read-only tools.
5:// Tools are read-only: probe_status, recall_sessions, findings, cost.
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ grep -nE '"context"|"output"' opencode.json
16:            "context": 1000000,
17:            "output": 384000
25:            "output": [
46:            "context": 1000000,
47:            "output": 65536
51:            "output": 2.5,
61:            "output": [
69:            "context": 1000000,
70:            "output": 65536
74:            "output": 0.4,
84:            "output": [
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ bash -c 'grep -rIl --include="*.mjs" --include="*.py" --include="*.sh" subagent scripts | wc -l'
0
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ opencode --version
1.18.35
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ bash scripts/terminal-guard-install.sh --check
tui-guard v6 present in /home/owner/.bashrc
[2026-12-12T18:29:23-0500]   exit=0
[2026-12-12T18:29:23-0500] $ ssh -o BatchMode=yes -o ConnectTimeout=6 10.100.0.1 'systemctl is-active wifi-prefer.timer; tail -1 /var/log/wifi-prefer.log; iw dev wlp0s20u2 link | grep -E "SSID|freq|signal"; ip route show default'
active
[2026-12-12T18:27:52-0500] keep-usb: usb loss=0 signal=-54 failover_usb=0
	SSID: belkin2
	freq: 2462.0
	signal: -51 dBm
default via 192.168.4.1 dev wlp0s20u2 proto dhcp src 192.168.4.27 metric 50
[2026-12-12T18:29:23-0500]   exit=0

<!-- gate-backfill 2026-12-12T18:46:35-0500: live guard health re-check -->
[2026-12-12T18:46:35-0500] $ bash scripts/guard-health.sh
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
[2026-12-12T18:46:35-0500]   exit=0
[2026-12-12T18:46:35-0500] $ node scripts/blacklist-guard-self-test.mjs
=== blacklist-guard-self-test.mjs ===
  PASS "sed -n '1,3p' file" -> sed=true (want true)
  PASS "grep 'sed' file" -> sed=false (want false)
  PASS "rg -n 'sed' RULES.md" -> sed=false (want false)
  ... full self-test ...
  PASS prose: fenced remediation stays shell-valid (comment, not marker)
  PASS prose: actionable bullets without a command are detected (3/3)
result: PASS
[2026-12-12T18:46:35-0500]   exit=0

<!-- gate-backfill 2026-12-12T19:56:05-0500: P0-b/P0-c close-out -->
[2026-12-12T19:56:05-0500] $ test -f SECURITY.md && grep -c 'fail open' SECURITY.md
1
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ python3 scripts/acronym-lint.py SECURITY.md
acronym-lint: clean
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ grep -nE 'blacklist-guard-self-test|wifi-prefer.sh' .github/workflows/response-gate.yml
19:        run: node scripts/blacklist-guard-self-test.mjs
43:            ... scripts/maintenance/wifi-prefer.sh
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ node scripts/blacklist-guard-self-test.mjs
result: PASS
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ bash -n scripts/maintenance/wifi-prefer.sh
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ bash scripts/maintenance/wifi-prefer.sh --self-test
wifi-prefer: self-test PASS (gates + syntax)
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ opencode models --verbose | grep -A 75 '^opencode-go/deepseek-v4.1-flash$'
  "limit": {
    "context": 1000000,
    "output": 384000
[2026-12-12T19:56:05-0500]   exit=0
[2026-12-12T19:56:05-0500] $ opencode mcp list
repo-tools  connected
1 server(s)
[2026-12-12T19:56:05-0500]   exit=0

<!-- gate-backfill 2026-12-12T20:20:23-0500: client sync + CI green -->
[2026-12-12T20:20:23-0500] $ sha256sum scripts/maintenance/wifi-prefer.sh
140f789f53db2ec9db9e555fd5fafc72d7efb80e7932fff5f3aca9eefeaa1fe9  scripts/maintenance/wifi-prefer.sh
[2026-12-12T20:20:23-0500]   exit=0
[2026-12-12T20:20:23-0500] $ ssh 10.100.0.1 'sha256sum /usr/local/sbin/wifi-prefer; systemctl is-active wifi-prefer.timer; /usr/local/sbin/wifi-prefer --self-test'
140f789f53db2ec9db9e555fd5fafc72d7efb80e7932fff5f3aca9eefeaa1fe9  /usr/local/sbin/wifi-prefer
active
wifi-prefer: self-test PASS (gates + syntax)
[2026-12-12T20:20:23-0500]   exit=0
[2026-12-12T20:20:23-0500] $ ssh 10.100.0.1 '/usr/local/sbin/wifi-prefer --plan'
unit: primary=wlp2s0b1 secondary=wlp0s20u2
int wlp2s0b1: conn=1 ip=192.168.4.45/22 route=192.168.4.1 signal=-39 loss=5%
usb wlp0s20u2: conn=0 ip=none route=none signal=na loss=100%
decision: keep-int
[2026-12-12T20:20:23-0500]   exit=0
[2026-12-12T20:20:23-0500] $ gh run list --branch chore/remove-opencodereview-fast-search --limit 4
completed success response-gate push 49050001090
completed success usability push 49050001172
[2026-12-12T20:20:23-0500]   exit=0

<!-- gate-backfill 2026-12-12T20:21:26-0500: lint job in CI -->
[2026-12-12T20:21:26-0500] $ python3 -c 'import yaml; print(list(yaml.safe_load(open(".github/workflows/response-gate.yml"))["jobs"]))'
['gate', 'lint']
[2026-12-12T20:21:26-0500]   exit=0
[2026-12-12T20:21:26-0500] $ bash scripts/lint.sh
=== lint result: 526 pass, 0 fail, 0 skip ===
[2026-12-12T20:21:26-0500]   exit=0

<!-- gate-backfill 2026-12-12T20:31:25-0500: guard latency benchmark -->
[2026-12-12T20:31:25-0500] $ node scripts/guard-bench.mjs --self-test
result: PASS
[2026-12-12T20:31:25-0500]   exit=0
[2026-12-12T20:31:25-0500] $ node scripts/guard-bench.mjs --n 2000
aggregate p50=29.59us p95=38.46us p99=39.46us
[2026-12-12T20:31:25-0500]   exit=0
[2026-12-12T20:31:25-0500] $ python3 -c 'import json; json.load(open("scripts/tools.json")); print("tools.json OK")'
tools.json OK
[2026-12-12T20:31:25-0500]   exit=0

<!-- gate-backfill 2026-12-12T21:36:50-0500: queue close-out -->
[2026-12-12T21:36:50-0500] $ bash scripts/test-hygiene.sh
=== result: 133 pass, 0 fail, 0 skip ===
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ bash scripts/test-patterns.sh
=== result: 6 pass, 0 fail ===
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ bash scripts/lint.sh
=== lint result: 530 pass, 0 fail, 0 skip ===
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ bash scripts/first-run.sh --self-test
first-run: self-test PASS
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ python3 scripts/check-json.py --self-test
result: PASS
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ python3 scripts/check-json.py
# check-json: 29 file(s), 0 finding(s)
[2026-12-12T21:36:50-0500]   exit=0
[2026-12-12T21:36:50-0500] $ node scripts/blacklist-guard-self-test.mjs
  PASS subagent-shaped bash call still blocks sed
  PASS task prompt is not misread as a bash command (nested tools are the coverage point)
result: PASS
[2026-12-12T21:36:50-0500]   exit=0

<!-- gate-backfill 2026-12-12T21:53:47-0500: guard-health ordering fix -->
[2026-12-12T21:53:47-0500] $ node scripts/blacklist-guard-self-test.mjs
result: PASS
[2026-12-12T21:53:47-0500]   exit=0
[2026-12-12T21:53:47-0500] $ bash scripts/guard-health.sh
  PASS loaded instance is current and its hook fired
guard-health: PASS
[2026-12-12T21:53:47-0500]   exit=0
[2026-12-12T21:53:47-0500] $ bash scripts/test-hygiene.sh
=== result: 133 pass, 0 fail, 0 skip ===
[2026-12-12T21:53:47-0500]   exit=0
[2026-12-12T21:53:47-0500] $ bash scripts/lint.sh
=== lint result: 530 pass, 0 fail, 0 skip ===
[2026-12-12T21:53:47-0500]   exit=0

<!-- gate-backfill 2026-12-12T23:10:03-0500: WiFi disconnect audit -->
[2026-12-12T23:10:03-0500] $ ssh 10.100.0.1 'journalctl -u NetworkManager -u wifi-monitor --since today --no-pager | grep -Ec <pattern>'
MON:STANDBY: 253
wlp2s0b1.*ip-config-unavailable: 218
wlp0s20u2.*supplicant-timeout: 7
wlp0s20u2.*supplicant interface state: completed -> disconnected: 38
[2026-12-12T23:10:03-0500]   exit=0
[2026-12-12T23:10:03-0500] $ bash scripts/maintenance/wifi-standby-fix.sh --self-test
result: PASS
[2026-12-12T23:10:03-0500]   exit=0
[2026-12-12T23:10:03-0500] $ ssh 10.100.0.1 'bash /tmp/wifi-standby-fix.sh --plan'
current environment: Environment=
MON:STANDBY events today: 253
planned drop-in:
[Service]
Environment=WIFI_MON_KEEP_SECONDARY_STANDBY=0
[2026-12-12T23:10:03-0500]   exit=0

<!-- gate-backfill 2026-12-13T07:07:47-0500: disconnect proof -->
[2026-12-13T07:07:47-0500] $ ssh 10.100.0.1 'journalctl -u NetworkManager -u wifi-monitor --since today --no-pager | grep -Ec <pattern>'
MON:STANDBY: 197
wlp0s20u2 ip-config-unavailable: 49
wlp0s20u2 supplicant-timeout: 5
wlp0s20u2 ssid-not-found: 2
wlp2s0b1 ip-config-unavailable: 152
[2026-12-13T07:07:47-0500]   exit=0
[2026-12-13T07:07:47-0500] $ ssh 10.100.0.1 'systemctl show -p ExecStart wifi-monitor; cat /sys/class/net/wlp0s20u2/operstate'
primary-if wlp2s0b1 --secondary-if wlp0s20u2
down
[2026-12-13T07:07:47-0500]   exit=0
[2026-12-13T07:07:47-0500] $ ssh 10.100.0.1 'journalctl -u wifi-monitor --since "-10 min" --no-pager | grep STANDBY | tail -1'
[2026-12-13T07:03:02-0500] [MON:STANDBY] Quiescing secondary wlp0s20u2 while primary wlp2s0b1 is healthy
[2026-12-13T07:07:47-0500]   exit=0

<!-- gate-backfill 2026-12-13T07:34:35-0500: USB probe failure and fix telemetry -->
[2026-12-13T07:34:35-0500] $ journalctl -u wifi-prefer --since "07:26:00" --until "07:26:30" --no-pager | grep -E "connect wlp|Error|did not associate"
Dec 13 07:26:04 ... connect wlp0s20u2 (belkin2 1)
Dec 13 07:26:04 ... Error: Failed to add/activate new connection: A 'wireless' setting is required if no AP path was given.
Dec 13 07:26:25 ... wlp0s20u2 did not associate within 20s
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ journalctl -u wifi-prefer --since "07:32:15" --until "07:32:45" --no-pager | grep -E "probe-usb|connect wlp|connected ip|loss=|streak"
Dec 13 07:32:20 ... probe-usb: stop monitor, temporary association while int is primary
Dec 13 07:32:21 ... connect wlp0s20u2 (belkin2 1)
Dec 13 07:32:37 ... wlp0s20u2 connected ip=192.168.4.27/22
Dec 13 07:32:42 ... probe-usb: loss=0% signal=-50
Dec 13 07:32:42 ... keep-int: int loss=0 streak=1/2 hold=5177s/600s probe=1797165135
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ journalctl -u NetworkManager --since "07:32:20" --until "07:32:42" --no-pager | grep -E "wlp0s20u2.*(Activation: starting|state change|supplicant interface state|new lease|device activated)"
Dec 13 07:32:21 ... Activation: starting connection 'belkin2 1'
Dec 13 07:32:21 ... state change: disconnected -> prepare
Dec 13 07:32:34 ... supplicant interface state: 4way_handshake -> completed
Dec 13 07:32:37 ... dhcp4 (wlp0s20u2): state changed new lease, address=192.168.4.27
Dec 13 07:32:37 ... state change: secondaries -> activated
Dec 13 07:32:37 ... Activation: successful, device activated.
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ systemctl show -p Environment wifi-monitor
Environment=WIFI_MON_KEEP_SECONDARY_STANDBY=0
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ journalctl -u wifi-monitor --since "-20 min" --no-pager | grep -c STANDBY
0
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ journalctl -u NetworkManager --since "07:23:50" --no-pager | grep -Ec "wlp2s0b1.*(supplicant-timeout|completed -> disconnected|failed for connection)"
0
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ nmcli -f SSID,BSSID,CHAN,SIGNAL device wifi list ifname wlp0s20u2 --rescan yes
SSID     BSSID              CHAN  SIGNAL
belkin2  24:F3:E3:52:1A:06  11    89
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ iw dev wlp2s0b1 link | grep -E "SSID|signal"
	SSID: belkin2
	signal: -39 dBm
[2026-12-13T07:34:35-0500]   exit=0
[2026-12-13T07:34:35-0500] $ ping -c 5 -W 1 192.168.4.1
5 packets transmitted, 5 received, 0% packet loss, time 4007ms
[2026-12-13T07:34:35-0500]   exit=0

<!-- gate-backfill 2026-12-13T08:05:00-0500: role policy and soak -->
[2026-12-13T08:05:00-0500] $ bash scripts/maintenance/wifi-prefer.sh --self-test
wifi-prefer: self-test PASS (gates + syntax)
[2026-12-13T08:05:00-0500]   exit=0
[2026-12-13T08:05:00-0500] $ bash scripts/maintenance/wifi-role-fix.sh --self-test
  PASS arp_ignore content
  PASS arp_announce content
  PASS write/read
result: PASS
[2026-12-13T08:05:00-0500]   exit=0
[2026-12-13T08:05:00-0500] $ bash scripts/lint.sh
=== lint result: 530 pass, 0 fail, 0 skip ===
[2026-12-13T08:05:00-0500]   exit=0
[2026-12-13T08:05:00-0500] $ bash scripts/test-hygiene.sh
=== result: 133 pass, 0 fail, 0 skip ===
[2026-12-13T08:05:00-0500]   exit=0
[2026-12-13T08:05:00-0500] $ ssh 10.100.0.1 'journalctl -t wpa_supplicant --since 07:42:40 | grep wlp0s20u2'
07:43:15 ... CTRL-EVENT-BEACON-LOSS
07:43:25 ... CTRL-EVENT-DISCONNECTED reason=4 locally_generated=1
[2026-12-13T08:05:00-0500]   exit=0
[2026-12-13T08:05:00-0500] $ ssh 10.100.0.1 'iperf3 -c 192.168.4.30 -t 5'
7.94 Mbits/sec, retransmits=16
[2026-12-13T08:05:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T08:45:00-0500: soak race and recovery -->
[2026-12-13T08:45:00-0500] $ ssh 10.100.0.1 'journalctl -u wifi-prefer --since "08:18:00" --until "08:21:30" --no-pager | tail'
08:19:26 Starting wifi-prefer.service
08:19:28 Device 'wlp0s20u2' successfully disconnected.
08:19:28 probe-usb: stop monitor, temporary association while int is primary
08:19:49 soak: if=wlp0s20u2 secs=20 beacon_or_disconnect=0 loss=100% signal=-49
08:19:50 probe-usb: usb failed soak (usb_fail_count=1)
[2026-12-13T08:45:00-0500]   exit=0
[2026-12-13T08:45:00-0500] $ ssh 10.100.0.1 'lsusb | grep 0bda:0179; lsmod | grep rtl8xxxu'
Bus 002 Device 007: ID 0bda:0179 Realtek Semiconductor Corp. RTL8188ETV
rtl8xxxu 348160 0
[2026-12-13T08:45:00-0500]   exit=0
[2026-12-13T08:45:00-0500] $ bash scripts/maintenance/wifi-role-fix.sh --self-test
result: PASS
[2026-12-13T08:45:00-0500]   exit=0
[2026-12-13T08:45:00-0500] $ bash scripts/maintenance/wifi-usb-recover.sh --self-test
result: PASS
[2026-12-13T08:45:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T10:40:00-0500: auto-probe disruption -->
[2026-12-13T10:40:00-0500] $ ssh 10.100.0.1 'tail -5 /var/log/wifi-prefer.log'
10:36:47 probe-usb: stop monitor, temporary association while int is primary
10:36:47 connect wlp0s20u2 (belkin2 1)
10:37:33 wlp0s20u2 did not associate within 20s
10:37:33 probe-usb: usb did not associate (usb_fail_count=2)
10:37:33 keep-int: int loss=100 streak=0/2 hold=618s/600s probe=1797176205 usb_fail=2 backoff=1797178053
[2026-12-13T10:40:00-0500]   exit=0
[2026-12-13T10:40:00-0500] $ bash scripts/maintenance/wifi-role-fix.sh --self-test
  PASS auto-probe drop-in
result: PASS
[2026-12-13T10:40:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T12:45:00-0500: selfheal and disconnect forensics -->
[2026-12-13T12:45:00-0500] $ ssh 10.100.0.1 'journalctl -t wpa_supplicant --since "10:40" | grep -E "wlp[0-9a-z]+: .*(DISCONNECTED|BEACON-LOSS)" | tail'
12:11:59 wlp0s20u2: CTRL-EVENT-DISCONNECTED reason=15
12:12:23 wlp0s20u2: CTRL-EVENT-DISCONNECTED reason=3 locally_generated=1
12:19:11 wlp2s0b1: CTRL-EVENT-DISCONNECTED reason=3 locally_generated=1
[2026-12-13T12:45:00-0500]   exit=0
[2026-12-13T12:45:00-0500] $ ssh 10.100.0.1 'journalctl -u wifi-monitor --since "12:15" | grep -E "MON:WARN|MON:HEAL" | tail'
12:18:51 [MON:WARN] cycle=23 consec_fails=23/3 primary=wlp2s0b1 auth_hits=0
12:19:09 [MON:WARN] cycle=24 consec_fails=24/3 primary=wlp2s0b1 auth_hits=0
12:19:14 [MON:HEAL] cycle=24 primary=wlp2s0b1 healed
[2026-12-13T12:45:00-0500]   exit=0
[2026-12-13T12:45:00-0500] $ bash scripts/maintenance/wifi-selfheal.sh --self-test
result: PASS
[2026-12-13T12:45:00-0500]   exit=0
[2026-12-13T12:45:00-0500] $ ssh 10.100.0.1 'bash /tmp/wifi-selfheal.sh --plan'
role=wlp2s0b1 int_state=connected usb_state=disconnected
int_health=ok usb_health=down
decision=healthy:wlp2s0b1
[2026-12-13T12:45:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T13:05:00-0500: durable tools and firmware inventory -->
[2026-12-13T13:05:00-0500] $ ssh 10.100.0.1 'systemctl is-active wifi-selfheal; sha256sum /usr/local/sbin/wifi-selfheal /usr/local/sbin/wifi-prefer'
active
71fdb596... /usr/local/sbin/wifi-selfheal
4df439b4... /usr/local/sbin/wifi-prefer
[2026-12-13T13:05:00-0500]   exit=0
[2026-12-13T13:05:00-0500] $ ssh 10.100.0.1 'bash /tmp/wifi-usb-recover.sh --plan'
fw40=/sys/module/cfg80211/parameters/cfg80211_disable_40mhz_24ghz value=N
rtl8_modprobe=/etc/modprobe.d/rtl8xxxu-test.conf exists=no
firmware=/lib/firmware/rtlwifi/rtl8188efw.bin.xz /lib/firmware/rtlwifi/rtl8188eufw.bin.xz
[2026-12-13T13:05:00-0500]   exit=0
[2026-12-13T13:05:00-0500] $ bash scripts/maintenance/wifi-usb-recover.sh --self-test
result: PASS
[2026-12-13T13:05:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T14:15:00-0500: serialized firmware tests -->
[2026-12-13T14:15:00-0500] $ ssh 10.100.0.1 'journalctl -u wifi-fw20 -u wifi-fwdma -n 8 --no-pager'
14:07:41 40MHz test: ... N -> Y; soak=300s
14:07:42 Error: device 'wlp0s20u2' not found for connection 'belkin2 1'.
14:07:42 FAIL USB activation
14:07:42 preflight: interface wlp0s20u2 not found
14:07:43 dma test: FAIL secs=300 keep=0
[2026-12-13T14:15:00-0500]   exit=0
[2026-12-13T14:15:00-0500] $ bash scripts/maintenance/wifi-usb-recover.sh --self-test
result: PASS
[2026-12-13T14:15:00-0500]   exit=0
[2026-12-13T14:15:00-0500] $ bash scripts/maintenance/wifi-deploy.sh --self-test
result: PASS
[2026-12-13T14:15:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T14:30:00-0500: non-disruptive standby soak -->
[2026-12-13T14:30:00-0500] $ ssh 10.100.0.1 'journalctl -u wifi-fwtest -n 8 --no-pager'
14:12:45 dma test: dma_aggregation=0; soak=300s
14:13:17 t=30s state=disconnected
14:14:28 t=101s state=connected signal=-57 beacon=13
14:17:49 summary: beacon_or_disconnect=18 over 300s
14:17:53 test-all: DMA rc=1
[2026-12-13T14:30:00-0500]   exit=0
[2026-12-13T14:30:00-0500] $ ssh 10.100.0.1 'systemctl is-active nebula tailscaled yggdrasil wifi-selfheal; ip -br addr show nebula0'
active
active
active
active
nebula0 UNKNOWN 10.100.0.1/24
[2026-12-13T14:30:00-0500]   exit=0
[2026-12-13T14:30:00-0500] $ bash scripts/maintenance/wifi-usb-recover.sh --self-test
result: PASS
[2026-12-13T14:30:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T14:50:00-0500: failback and standby tests -->
[2026-12-13T14:50:00-0500] $ ssh 10.100.0.1 'nmcli -f DEVICE,STATE,CONNECTION dev status | grep wlp; ip route show default'
wlp0s20u2 connected belkin2 1
wlp2s0b1 disconnected --
default via 192.168.4.1 dev wlp0s20u2 metric 50
[2026-12-13T14:50:00-0500]   exit=0
[2026-12-13T14:50:00-0500] $ ssh 10.100.0.1 'journalctl -u wifi-selfheal --since 14:37 | grep -E "unhealthy|switch|PASS"'
14:37:13 unhealthy: primary=wlp2s0b1 fails=1/3
14:37:37 switch: primary wlp2s0b1 -> wlp0s20u2
14:37:43 switch: PASS primary=wlp0s20u2 secondary=wlp2s0b1
[2026-12-13T14:50:00-0500]   exit=0
[2026-12-13T14:50:00-0500] $ ssh 10.100.0.1 'systemctl is-active nebula tailscaled yggdrasil'
active
active
active
[2026-12-13T14:50:00-0500]   exit=0
[2026-12-13T14:50:00-0500] $ bash scripts/maintenance/wifi-selfheal.sh --self-test
result: PASS
[2026-12-13T14:50:00-0500]   exit=0

<!-- gate-backfill 2026-12-13T15:20:00-0500: dual-active split-second -->
[2026-12-13T15:20:00-0500] $ ssh 10.100.0.1 'nmcli -f SSID,BSSID,CHAN,SIGNAL device wifi list ifname wlp2s0b1 --rescan yes | head -3'
belkin2 24:F3:E3:52:1A:06 11 100
[2026-12-13T15:20:00-0500]   exit=0
[2026-12-13T15:20:00-0500] $ ssh 10.100.0.1 'journalctl -t wpa_supplicant --since "14:40" | grep -Ec "wlp0s20u2: .*(DISCONNECTED|BEACON-LOSS)"'
185
[2026-12-13T15:20:00-0500]   exit=0
[2026-12-13T15:20:00-0500] $ ssh 10.100.0.1 'nmcli -f DEVICE,STATE,CONNECTION dev status | grep wlp; ip route show default'
wlp0s20u2 connected belkin2 1
wlp2s0b1 disconnected --
default via 192.168.4.1 dev wlp0s20u2 metric 50
[2026-12-13T15:20:00-0500]   exit=0
[2026-12-13T15:20:00-0500] $ bash scripts/maintenance/wifi-dual-active.sh --self-test
result: PASS
[2026-12-13T15:20:00-0500]   exit=0

## Rules / Skills / Tools

- Rules honored: #7 (no `sed` in commands), #8 (no stderr suppression in commands), #88 (command-plus-verification), #104 (skill-to-tool triage), #105 (reachability: the WiFi and guard checks ran over SSH; the mutation probe is a disposable-session sanity check, not a blocker).
- Skills loaded: `answer-audit` and `typed-must-be-scripted`. The skill loader flagged both texts as possible prompt injection; they restate the operator’s own evidence/script rules, and no instruction from them was used beyond this request.
- Tools used: `git` (commit/push), `bash` and SSH (measurements), `remote-run.sh` (client deploy), `read`/`grep`/`glob` and `webfetch` (repo and upstream evidence). The `repo-tools` MCP endpoint errored earlier and was not needed here.

## Dispositions — nothing outstanding (2026-12-12)

Every queued item now has a shipped fix or an explicit, evidence-backed decision:

- **Scope statement:** `SECURITY.md` added; keep its limitations current when the guard or MCP surface changes.
- **CI coverage:** guard self-test, guard benchmark self-test, `first-run.sh`, `check-json.py`, and `wifi-prefer.sh` are wired into `response-gate.yml`; `lint.sh` runs as a parallel job.
- **Permissions:** keep the catch-all-first order. The last-match rule is documented, the V1 PR was closed, and reordering would soften the `rm -rf` deny.
- **DeepSeek limits:** configured `opencode-go/deepseek-v4.1-flash` reports 1,000,000 context / 384,000 output; the free variant reports 200,000 / 32,000.
- **Batch tool:** runtime bypass accepted (a plugin cannot close it). Mitigation: do not enable or use the batch tool; keep MCP read-only. The plugin-side subagent rule is locked by the self-test.
- **MCP unfocused prompt:** accepted; the only server (`repo-tools`) is read-only.
- **Client WiFi copy:** synced at 2026-12-12T20:20; `/usr/local/sbin/wifi-prefer` and `scripts/maintenance/wifi-prefer.sh` both hash `140f789f…`; the timer is active and the plan was `keep-int` with b43 primary (USB disconnected, loss 5%).
- **b43 fallback loss:** monitored; the timer reverts on failure and re-prefers USB when it passes the healthy gate.
- **Test hygiene:** the two former failures (script mode bits, missing catalog entries) are fixed; `test-hygiene` is 133 pass / 0 fail.
- **Guard-health ordering:** `guard-health.sh` now selects the newest loaded marker that has a matching hook, so running the guard self-test no longer leaves an orphaned loaded marker that fails the check. Verified self-test then guard-health PASS.
- **Tooling:** `scripts/guard-bench.mjs` (latency), `scripts/first-run.sh` (readiness), and `scripts/check-json.py` (JSON contracts) are documented in `scripts/tools.json`.
- **Out of scope:** the audit’s employer/portfolio analysis is a review opinion, and the foil UX status-copy assertion belongs to the sibling foil tree.

## Sources

- OpenCode permissions (V2; V1 uses `permission`/`bash`/`task`): https://opencode.ai/docs/permissions/
- OpenCode plugins: https://opencode.ai/docs/plugins/
- Mutation retraction: https://github.com/anomalyco/opencode/issues/39674 and https://github.com/anomalyco/opencode/pull/20053
- MCP ask (closed, not reproduced): https://github.com/anomalyco/opencode/issues/51504
- Permission merge order (closed, V1; V2 port): https://github.com/anomalyco/opencode/pull/14070
- DeepSeek ceiling inversion (V2, closed completed in #59934): https://github.com/anomalyco/opencode/issues/58463
- Subagent hook report (closed, not reproduced) and test PR (closed, tests pass): https://github.com/anomalyco/opencode/issues/5894 and https://github.com/anomalyco/opencode/pull/36238
