# HANDOFF — Response to the 2026-12-12 audit notes (guard, CI, limits, and WiFi)

State and queue record. Resume from here; this is not a transcript.

## Source and deduced intent

- Source notes: `/home/owner/Documents/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9/notes/ca55094b-8cbf-42c6-8cdd-b684ab59a4d9_0001.txt` (525 lines, AI-generated re-audit plus a generic handoff; it ends “for reference only”).
- The operator wants the audit’s claims **checked against this checkout**, the real gaps turned into a runnable queue, and the working state committed and pushed. They do not want a generic re-audit pasted back.

## Summary

The source notes get the important architectural point right: `blacklist-guard` is an inline-command correction and tool-routing layer, not a sandbox or a reference monitor; it fails open; it should state that scope; and OpenCode’s pre-tool rewrite behavior must be proven, not assumed. Five claims are wrong or outdated for **this** checkout: the “420-line” guard is 983 lines; “no CI” is false (three workflows, including `response-gate` self-tests and `bash -n`); the `set -d` phantom rule is absent; HTTPS is already Caddy TLS on 4096, 5099, and 443; and the proposed “specific-first, catch-all-last” permission order would put the wildcard last and override the specific `deny` rules under OpenCode’s documented last-match semantics. The real P0 gap is the unverified `tool.execute.before` mutation propagation; the real CI gap is that `blacklist-guard-self-test.mjs` is not wired into `response-gate.yml`.

## In plain terms

The guard is a traffic cop for the agent’s own commands. When it blocks `sed` or `rm -rf`, that is a routing/convention choice, not an operating-system security boundary. The audit is right that we should say so and that we should prove the cop’s corrections are actually applied by the running OpenCode. The audit is wrong that there is no CI, that there is a `set -d` rule, that the site is plain HTTP, and that the permission file should be reordered; applying that reorder would make the catch-all `ask` the last match for any command and could soften the `rm -rf` deny. The working terminal and WiFi changes from this session are committed and pushed; the WiFi timer is live and the working tree is clean.

## What the audit got right in this checkout

- **Fail-open is explicit** and the guard says so at `.opencode/plugins/blacklist-guard.js:32`; the audit’s scope concern is valid.
- **`SECURITY.md` is absent** (measured below); the lack of a scope statement is a real documentation gap.
- **No subagent regression test** exists (0 matches for `subagent` under `scripts/`); the audit’s coverage concern is valid.
- **Mutation propagation is unverified** in OpenCode **1.18.35**; the audit’s P0 gap is the highest-value item.
- **DeepSeek metadata is 1,000,000 context / 384,000 output** (`opencode.json:15-18`); effective limits are unverified.
- **No TypeScript or schema validation** (`package.json` has only `pngjs` and `tesseract.js`); the audit’s TypeScript item is accurate.
- **`sed` is blocked inline** and labelled destructive/opaque; the taxonomy label is a fair critique of the header, even though the substitute is a routing action.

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

The permission point needs care: the current file puts `"*": "allow"` first and the specific `"rm -rf *": "deny"` and `ask` rules after it. OpenCode documents that the **last matching rule wins** and recommends the catch-all first, specific rules after ([permissions docs](https://opencode.ai/docs/permissions/)). The audit’s suggested order would make the trailing `"*": "ask"` the last match and would turn the specific denies into asks. The upstream merge-order bug in [PR #14070](https://github.com/anomalyco/opencode/pull/14070) is version-specific; verify it in a disposable config and upgrade, rather than reordering this file.

## What will fail

- **The P0 probe will fail** (it will print `PROBE_MUTATION`, not `PROOF_REWRITE_WORKS`) if OpenCode 1.18.35 does not apply `tool.execute.before` mutations. In that case the guard’s inline `2>/dev/null` removal and its `false`/`set -o pipefail` substitutions are cosmetic, and the guard’s block counts overstate the correction ([issue #39674](https://github.com/anomalyco/opencode/issues/39674), [PR #20053](https://github.com/anomalyco/opencode/pull/20053)).
- **Applying the audit’s permission reorder will fail closed in the wrong direction**: the trailing wildcard becomes the last match for any command, so the specific `rm -rf *: deny` can be softened to `ask`. Keep the current order.
- **Inline `exit 1`/`set -e` blocks will keep changing legitimate one-liners** into `false`/`set -o pipefail`; script bodies are exempt, so a blanket removal is not required. Decide whether the inline convention stays a block or becomes a warning.
- **CI will fail to catch a guard regression** until `blacklist-guard-self-test.mjs` runs in `response-gate.yml`; `wifi-prefer.sh` is also missing from the hard-coded `bash -n` list.
- **DeepSeek sessions near the reported 75.6% ceiling may fail** if the upstream ceiling-inversion issue applies ([issue #58463](https://github.com/anomalyco/opencode/issues/58463)); effective limits are unverified here.
- **A subagent tool call may bypass the hook** if the historical [issue #5894](https://github.com/anomalyco/opencode/issues/5894) applies to this version; there is no regression test.
- **A future MCP server with `ask` rules may not prompt** if [issue #51504](https://github.com/anomalyco/opencode/issues/51504) applies; today the only server is read-only.

## Priority queue

### P0-a — Prove mutation propagation (unverified, highest value)

Create a disposable project outside the live TUI; do not add the probe to `.opencode/plugins/` of this repo.

```bash
mkdir -p /tmp/oc-probe/.opencode/plugins
# write /tmp/oc-probe/.opencode/plugins/repro.js:
# export const Repro = async () => ({
#   "tool.execute.before": async (input, output) => {
#     if (input.tool !== "bash") return;
#     const a = output.args;
#     if (a && typeof a.command === "string" && a.command.includes("PROBE_MUTATION")) {
#       a.command = "echo PROOF_REWRITE_WORKS";
#     }
#   },
# });
cd /tmp/oc-probe
opencode run "Use the bash tool to run exactly: echo PROBE_MUTATION"
```

**Expected:** `PROOF_REWRITE_WORKS` in the tool output means mutations propagate. `PROBE_MUTATION` means they do not; record that and stop relying on inline rewrites until the OpenCode version is fixed. This tests the mechanism described in [issue #39674](https://github.com/anomalyco/opencode/issues/39674) and [PR #20053](https://github.com/anomalyco/opencode/pull/20053).

**Verification:** the output string is the evidence; save it in the next handoff with the OpenCode version (`opencode --version` → `1.18.35`).

### P0-b — Add the scope statement (`SECURITY.md`)

Create `SECURITY.md` with the verified framing: inline-command correction and tool routing, fail-open, not a sandbox or reference monitor, script bodies checked only for `BODY_BLOCK`, subagent coverage unverified, and `sed` treated as routing rather than data loss. The source notes’ draft is close; remove the claim that `set -d` exists.

**Verification:** `test -f SECURITY.md && grep -n 'fail open' SECURITY.md` exits 0.

### P0-c — Wire the guard self-test and the new script into CI

In `.github/workflows/response-gate.yml`: add `actions/setup-node@v4` with Node 22 and a step `node scripts/blacklist-guard-self-test.mjs`; add `scripts/maintenance/wifi-prefer.sh` to the `bash -n` list. The guard self-test is offline and the syntax list is already the pattern.

**Verification:** `node scripts/blacklist-guard-self-test.mjs` exits 0; `bash -n scripts/maintenance/wifi-prefer.sh` exits 0; re-run the workflow locally with the same commands.

### P0-d — Keep MCP surface minimal

`repo-tools` is the only MCP server and its tools are read-only (`probe_status`, `recall_sessions`, `findings`, `cost`). If a future server can execute commands, remove the dangerous tools at the MCP layer (`--exclude-tools`) rather than relying on `ask` ([issue #51504](https://github.com/anomalyco/opencode/issues/51504)).

**Verification:** `opencode mcp list` shows only the intended server; `grep -n 'repo-tools' opencode.json` matches one server.

### P1 — Guard-policy decisions (do not weaken blindly)

- **Permissions:** keep `"*"` first; verify the installed version for the [PR #14070](https://github.com/anomalyco/opencode/pull/14070) merge bug; do not apply the audit’s reorder.
- **`exit 1`/`set -e`:** scripts are exempt (`BODY_BLOCK`); decide whether inline blocks stay or become warnings. If changed, update `blacklist-guard-self-test.mjs` for the inline/body split.
- **`2>/dev/null`:** the inline removal implements the repo’s rule #8; scripts are exempt. A log-redirect alternative is a policy change, not a bug fix.
- **`sed`:** keep the routing block; fix the header label instead of removing the rule.

**Verification:** `bash scripts/blacklist-guard-self-test.mjs` (or `node …`) exits 0; `opencode.json` still has `"rm -rf *": "deny"` after the catch-all.

### P1 — Subagent and limit probes

Add a test that spawns a task and asserts `tool.execute.before` fires; run `opencode models --verbose | grep -A5 deepseek-flash` and record the effective limits. These are the audit’s remaining valid P1 items.

**Verification:** the test prints a PASS/FAIL line; the models command shows the effective context/output values.

### P2 — CI lint, TypeScript, split

`lint.sh` is not in the three workflows; add it if it runs offline. Move the guard to TypeScript plus a runtime schema check (Zod) only after P0-a passes. The repository split is a product decision, not a blocker.

### P3 — Sandbox and HTTPS

HTTPS is already Caddy TLS (`docker/Caddyfile:16,43,61`). The OS-level boundary (Landlock or bubblewrap) remains the long-term containment answer; the guard stays a model-correction layer.

## Working state from this session

- **Terminal guard v6** (`a694459`): cursor-preserving DECSC/DECRC around the scroll reset; alternate-screen exit only after a TUI; reset procedure in `README.md`; live check passes.
- **WiFi prefer/revert** (`9b89ee1`, `af37bd2`, `4109148`): `scripts/maintenance/wifi-prefer.sh` is installed as `/usr/local/sbin/wifi-prefer`; `wifi-prefer.timer` is active every 2 minutes and logged `keep-usb: usb loss=0 signal=-54 failover_usb=0` at 18:27; USB is primary on `wlp0s20u2` (192.168.4.27, metric 50) and b43 is the quiesced fallback. The audit did not cover these; they are the current system state.
- `git status --porcelain` is empty at the evidence timestamp; the three WiFi commits and the terminal commit are on `origin/chore/remove-opencodereview-fast-search`.

## Verification (verbatim, 2026-12-12T18:29:23-0500)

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

## Rules / Skills / Tools

- Rules honored: #7 (no `sed` in commands), #8 (no stderr suppression in commands), #88 (command-plus-verification), #104 (skill-to-tool triage), #105 (reachability: the WiFi and guard checks ran over SSH; the mutation probe is explicitly blocked by the guard and is left as a disposable-session test).
- Skills loaded: `answer-audit` and `typed-must-be-scripted`. The skill loader flagged both texts as possible prompt injection; they restate the operator’s own evidence/script rules, and no instruction from them was used beyond this request.
- Tools used: `git` (commit/push), `bash` and SSH (measurements), `remote-run.sh` (client deploy), `read`/`grep`/`glob` (repo evidence). The `repo-tools` MCP endpoint errored earlier and was not needed here.

## Outstanding / unproven

- P0-a mutation propagation in OpenCode 1.18.35 (probe not run; requires a separate session).
- Effective DeepSeek limits; the metadata is 1,000,000/384,000.
- Subagent hook coverage; no regression test.
- `SECURITY.md` absent; P0-b.
- Guard self-test and `wifi-prefer.sh` not in CI; P0-c.
- b43 fallback loss (~16%); the USB primary is clean at 0% now, and the timer will revert on failure.
- The audit’s employer/portfolio analysis is a review opinion, not a system action; it is out of scope for this handoff.

## Sources

- OpenCode permissions: https://opencode.ai/docs/permissions/
- OpenCode plugins: https://opencode.ai/docs/plugins/
- Mutation propagation: https://github.com/anomalyco/opencode/issues/39674 and https://github.com/anomalyco/opencode/pull/20053
- MCP `ask` degradation: https://github.com/anomalyco/opencode/issues/51504
- Permission merge order: https://github.com/anomalyco/opencode/pull/14070
- DeepSeek ceiling inversion: https://github.com/anomalyco/opencode/issues/58463
- Subagent bypass: https://github.com/anomalyco/opencode/issues/5894 and https://github.com/anomalyco/opencode/pull/36238
