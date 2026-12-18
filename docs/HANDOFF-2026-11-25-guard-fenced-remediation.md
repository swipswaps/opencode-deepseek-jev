# Handoff — guard fenced-block remediation (2026-11-25)

## Trigger

A "one-paste closeout audit" heredoc for `foil-cfd-site` was delivered as a
fenced `bash` block. It passed `bash -n` in the draft, but the operator's copy
contained:

```
[blacklist-guard blocked exit 1 - use main() wrapper returning a code; final line main "$@"]
```

placed where `exit 1` had been. That line contains `(`, so `bash -n` on the
delivered text returned:

```
syntax error near unexpected token `('
```

The whole audit did not run. The stored assistant part (pre-hook) still had
`exit 1`; the output hook (`experimental.text.complete` ->
`remediateProse` -> `processCode`) performed the substitution on delivery.

## Root causes (two)

1. **Corruption on remediation.** `processCode` replaced a whole line in a
   fenced block with an English marker. A marker is not a shell statement, and
   inside an `if` body a bare comment is not a statement either.
2. **Indented constructs evaded the guard.** The `^` alternates were
   string-start-only, so `  exit 1` in a heredoc was not even matched. This cut
   both ways: it hid the construct from the guard and made the rewrite
   inconsistent with what the guard claimed to block.

## Fix (in `blacklist-guard.js`)

- Compile every rule with the `m` flag and normalise leading indentation before
  matching, so line-anchored constructs in multi-line input are seen.
- In a shell fence, remediate to a real statement plus a leading comment:
  - `exit N` -> `false  # blacklist-guard blocked ...`
  - `set -e` -> `set -o pipefail  # ...`
  - other block rules -> `:  # ...`
  - non-shell fences -> `# ...` (Python-safe; no worse than before elsewhere).
- `remediateProse` now passes the fence language to `processCode`.

## Proof

```bash
node --check .opencode/plugins/blacklist-guard.js
node scripts/blacklist-guard-self-test.mjs        # PASS, incl. new cases
./scripts/guard-health.sh --self-test             # PASS
cmp -s .opencode/plugins/blacklist-guard.js ~/.config/opencode/plugins/blacklist-guard.js
```

New assertions: `  exit 1` and `\n  exit 1` are matched; quoted `'exit 1'` is
not; a remediated `bash` fence containing `exit 1` in an `if` body passes
`bash -n` and contains no `[blacklist-guard` marker.

## New tool

`~/.config/opencode/skills/agent-host-ops/audit-foil-closeout.sh` replaces the
heredoc: self-locating, `main()` wrapper, `set -o pipefail`, read-only by
default, `--apply-protection` gated, and `--self-test` covering the offline
control flow plus a fake "Funnel on" refusal. It asserts the funnel is empty,
HEAD's CI is green, required listeners exist, and the `e2e` check is required
with strict on.

## Remaining

- Restart the web server so the loaded plugin is the new SHA; until then the
  running session uses the in-memory copy.
- Run the audit on the host:

```bash
bash "$HOME/.config/opencode/skills/agent-host-ops/audit-foil-closeout.sh"
```

- ACL and account consolidation remain admin-console work (the audit prints the
  proposed policy; it does not apply it).

## Host-run corrections (2026-11-26)

The first host run (`ws24`, HEAD `1c3500e`) exposed three defects in the audit
tool itself; all were fixed and the host output is now a fixture in
`--self-test`.

1. **Funnel false positive.** `classify_funnel` treated any `https://` as ON.
   Current CLIs print the serve table under `funnel status` with the marker
   `(tailnet only)` when Funnel is off, so the host was wrongly failed. The
   classifier now needs an explicit Funnel marker for ON, treats
   `tailnet only`/`no funnel` as OFF, and returns `unknown` (WARN) otherwise.
   The exact host output is a regression fixture.
2. **CI assertion was dead.** `parse_ci` did not print `state=present`, so
   `sec_ci` warned and returned before checking the conclusion. Added the state,
   and compare the 12-char run SHA as a prefix of the short HEAD (the old
   equality could not match 7 vs 12 chars).
3. **Unprotected/404 looked present.** `parse_protection` accepted any JSON
   (including `{"message":"Branch not protected"}`) as `state=present`. It now
   requires the protection shape.

The same run confirmed the live state: Funnel is tailnet-only, `:8443` is
listening, the secure origin is `app=200 api=200`, and main already has
`contexts=e2e`, `strict=true`, `enforce_admins=false`. `:8000` is `laya-serve`
(pid 1818), not foil.

The apply path now also snapshots the current protection object and refuses to
overwrite required reviews/restrictions without `--force-protection`, because
GitHub's `PUT` replaces the whole object and `DELETE` is not a restore.

## Prose-only recommendations (2026-11-26 `//re:`)

The existing contract already forbids prose-only advice (RULES #88, the
`typed-must-be-scripted` skill §0, `agent-host-ops` RULES #15). The gap was
detection: `check-placeholders.py` checks the shape of commands that are
present, not whether an actionable bullet supplied one.

- `scripts/check-actionable.py` scans list items for an action verb and
  requires a fenced block, a script path, or a line-leading command. Wired into
  `test-hygiene.sh`; `tools.json` entry added. On the exact 2026-11-26 review it
  reported **3/3** findings.
- `blacklist-guard.js` exports `actionableAdvice()` and records
  `prose-actionable` on assistant output (advisory, not a rewrite); self-test
  covers the same 3/3 and the negative cases.
- The three recommendations now have files:
  - `quarantine-untracked.sh` — dry-run/`--apply`/`--self-test`; moves one
    untracked file to `~/.local/state/foil-quarantine/<ts>/`, and does not delete.
  - `tailnet-acl-check.sh` + `acl_check.py` — prints the patch, verifies the
    live ACL read-only via `TS_API_KEY`/`--key-file` (not printed), and
    self-tests the huJSON parser. The console click remains human.
  - Guard reload is the existing `scripts/web-restart.sh` (waits for the loaded
    sha) or, for the CLI, exit/relaunch plus `./scripts/guard-health.sh --check`.

## Container path handed to the host (2026-11-26)

The next `//re:` was exact: `python3 /workspace/scripts/check-actionable.py
--self-test` failed on the host with `No such file or directory`. `/workspace`
is the **container mount**; the host source is
`/home/owner/Documents/9e3e0363-.../repo` (`findmnt -T /workspace` proves it).
The command worked in the container and did not exist on the host, so the
"verified" claim was verified in the wrong environment (`typed-must-be-scripted`
§3, `agent-host-ops` rule 3).

Existing checks did not see it: `check-placeholders.py` checks placeholders,
`check-actionable.py` checks command presence, `path-hygiene.sh` checks
ellipsis/placeholders, and the guard's `scriptTargets` fails open on a missing
path. New detector: `scripts/check-command-paths.py` scans fences, inline code,
and command lines; flags forbidden roots (`--forbid-root /workspace`) and
missing paths, with `--map` for the container-to-host mount. Wired into
`test-hygiene.sh` and `tools.json`; self-test covers existing, missing,
forbidden, mapped, prose-ignored, and inline cases.

Correct host form:

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
python3 scripts/check-actionable.py --self-test
```

## Learning loop (2026-11-26)

The same class fired again with a `/tmp/opencode/...` fixture in the next
command; the detector checked the paths *inside* a file but not its own input
path. The corpus now feeds the checkers.

- `scripts/learn-paths.py` mines `No such file directory` / `can't open file` /
  `command not found`, extracts file paths, classifies roots, and records a
  portable win ledger. Real DB run: 594 failure parts, 59 paths, container-only
  roots `/workspace`, `/tmp/opencode`, `/home/node`.
- `scripts/learn-loop.sh --write` regenerates `data/observability/
  learned-paths.json` (checker) and `learned-rules.json` (guard). It does not
  advance a gate cursor.
- `check-command-paths.py --target host` (default) reads the learned roots,
  so `/workspace` and `/tmp/opencode` are forbidden without flags, and it
  refuses a container-only **input fixture** before `open`, printing a
  host-safe `mktemp` recipe instead of `[Errno 2]`.
- Wired into `test-hygiene.sh` and `tools.json`; `learn-paths` and `learn-loop`
  self-tests pass. RULES: run the loop after a failure or a win.

Follow-up from the host run: the refusal hint itself was prose followed by
`F=$(...)`, so a full copy-paste executed `create` and a syntax error. It is
now two `#` comment lines plus one runnable command; `bash -n` on the whole
block passes. `learn-paths.py` now prints `\rlearn-paths: N parts, M paths`
every 50 rows on a TTY (`--progress` forces, `--quiet` hides), so the DB scan
is visible rather than a stall.

## Enforcement gate (2026-11-26)

Detection is not enforcement. `scripts/response-gate.py` extracts the latest
**assistant** text (joining `message.role=assistant`; the first version read the
user's paste), runs `check-actionable.py` and `check-command-paths.py --target
host --no-exists`, and exits 1 on findings. It caught:

- a `/tmp/opencode/...` command in the previous answer (real finding);
- a false positive on a plain evidence fence (fixed: only shell-tagged fences
  are command blocks; `text`/output blocks are skipped);
- a false positive on a backticked script-with-args (fixed: script + flag is
  command-backed);
- a false positive on `/home/owner/...` while the gate runs in the container
  (fixed: `--no-exists` for the container-side policy check);
- a constraint bullet containing `subprocess.run` read as the verb "run"
  (fixed: strip inline code before verb detection, and drop the generic "use").

A draft of the final answer passed `response-gate: 0`. Wired into
`test-hygiene.sh` and `tools.json`; RULES says run it before handoff. This is
the enforceable layer: the operator can run it, the hygiene gate runs its
self-test, and the guard records `prose-actionable` on output.

## Octothorpe rule (2026-11-26)

The gate first printed `path line 11: ...` as a bare line; copied into bash it
became `syntax error near unexpected token '('`. The DB shows 48 parts with
that syntax error and 14 with a pasted `path line`. Fix:

- gate findings are `#`-prefixed (`# path line ...`, `# response-gate: ...`);
- `text`/`output` fences may contain only `#` comments;
- `bash`/`sh` fences are parsed with `bash -n` (catches the old marker class);
- `check-actionable.py` and `check-command-paths.py` prefix their findings too.

Self-test cases: `evidence fence without # is a finding`, `evidence fence with
# is clean`, `bad shell fence is a finding`, `good shell fence is clean`. A
draft of the final answer passes with `# response-gate: 0 finding(s)`.



Correct host form for the checker (fixture created on the host):

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
F=$(mktemp /tmp/check-XXXX.md)
printf '%s\n' '```' 'python3 /workspace/scripts/x.py' '```' > "$F"
python3 scripts/check-command-paths.py --target host "$F"
rm -f "$F"
```






## Failure/win lineage (2026-11-26)

`:5099/app/#lineage` is the navigable surface for the learning loop.

- `scripts/lineage.mjs` builds a derived, redacted graph:
  - `guard.log` (block/advisory/injection failures; fix/prose wins; echo warn skipped),
  - `observability.db.ledger` (`GATE`/`ADVISORY`/`GUARD`/`closeout` FAIL/PASS),
  - `learned-paths.json` (chat-DB failures with session/message/part samples, plus wins),
  - `learned-rules.json` (avoid shapes).
- `GET /api/lineage` serves `{counts, sources, nodes, edges}` with a 5 s cache;
  `GET /api/lineage?id=` returns a node and its neighbors. Nodes cap at 500,
  edges at 1500. Commands/details are redacted.
- `web/src/components/Lineage.jsx` is a D3 force graph (D3 is already vendored
  at `/vendor/d3.min.js`; no new dependency, no three.js). Filters: kind,
  status, source, search; a detail drawer shows evidence and session/part IDs;
  a related-outstanding list and a table fallback keep it navigable; keyboard
  focus and ARIA labels are on the nodes.
- Live: the server's SSE payload carries `lineageRev` (max source mtime, incl.
  `observability.db-wal`); `useLive` exposes it and the view refetches when it
  changes, with a 10 s fallback poll. Existing positions are preserved, so a
  delta does not re-layout the graph.

Proof: `node scripts/lineage.mjs --self-test` PASS; `--write` produced 500
nodes / 263 edges from 176 guard, 285 ledger, 39 chat nodes; `lineageRev`
changed on a touched source; `npm run build` PASS. Restart the dashboard
(`./scripts/web-restart.sh`) to load the new API and refresh the app.

D3 vs three.js: the graph is a relationship map; 2D force layout is legible,
keyboard-accessible, and already vendored. three.js would add WebGL and
occlusion without improving navigation; it remains an optional hero only.

## Live lineage (2026-11-26)

The first lineage build was a snapshot plus a capped count: a new chat failure
either waited for `learn-loop.sh --write` or replaced another node inside the
500 cap, so the KPI looked flat. The chain is now:

1. `scripts/lineage.mjs` `chatNodes()` reads the last 400 `part` rows from the
   chat DB, maps tool `state.status=error` to failures and `self-test: PASS` /
   `RESULT: PASS` to wins, and carries session/message/part IDs. This is the
   live tail; `learned-paths.json` remains the history.
2. `lineageRev()` includes the chat DB and `-wal` mtime in addition to
   `guard.log`, the ledger, `learned-*.json`, and `last-gate.json`.
3. The SSE payload carries `lineageRev`; `useLive` exposes it; the Lineage view
   refetches on change and also polls every 5 s. Counts are computed over all
   nodes before the 500-node graph cap, so a new event changes `open`/`wins`.
4. The Overview summary uses `useRemote("/api/lineage", 15000, lineageRev)` so
   the `#overview` card advances with the same revision.

Proof on a test dashboard with the real DB: inserting a chat tool error changed
`failures` 559 → 560 and `chat-live` 5 → 6; `node scripts/lineage.mjs --write`
reported 560 failures / 470 wins (graph 500). `node scripts/lineage.mjs
--self-test` passes the live-tail fixture. The running `:5099` process predates
this server change; `./scripts/web-restart.sh` is required.

## UX audit and layout (2026-11-26)

Playwright (chromium 1255, manual libs) at 1440×900 and 390×844 found: the
7-item mobile bottom nav overflowed and cut Overview; the KPI grid was 3×2 at
1440; the pulse actions were oversized outlined boxes; Overview had no lineage
entry; Lineage overflowed on mobile and was a 500-node hairball. Changes:

- Mobile nav: 5 primary items (Overview, Activity, Sessions, Lineage, More) with
  a More menu for Todos, Usability, Settings, Classic view; explicit `minWidth:
  0`; no page overflow at 390.
- Overview: 6-across KPI strip, 8px rhythm (16/24), H2 card titles, compact text
  pulse actions, "Failures & wins" summary with top signatures and a link,
  Health footer link, `minHeight: 44` targets.
- Lineage: table by default on mobile, 200-node focus with "Show all", diamond
  failure / circle win shapes (not color alone), hover titles, a hit target
  around each node, live chip, loading/empty states, SVG overflow containment,
  and the data total separate from the 500-node graph cap.
- `Stack flexWrap="wrap"` is a no-op in MUI v9 (system prop); use
  `sx={{ flexWrap: "wrap" }}`. The pages touched use the `sx` form.

## Playwright dependency decision (2026-11-26)

The sandbox had the Playwright browser cache but not `libnss3`/`libnspr4`,
ATK, X, GBM, or ALSA. `apt-get download` + `dpkg-deb -x` into `/tmp` and
`LD_LIBRARY_PATH` was a discovery spike for this audit, not a durable fix.
Terraform is the wrong layer (it provisions infrastructure, not OS packages);
Ansible is host configuration and needs a target/root the sandbox lacks. The
durable options are the existing host Chrome over CDP (`chrome-cdp-up.sh` /
`chrome-cdp-attach.sh`) or a pinned official `mcr.microsoft.com/playwright`
image. No Ansible/Terraform artifact was added.

## Signature triage (2026-11-26)

`lineage.mjs` now separates events from issues. `triageNodes()` groups by
`source:signature`, then:

- a later win for the same signature closes the group (`fixed`);
- a guard `block`/`injection` is `caught`;
- ledger `ADVISORY:*` is `accepted` (monitor), not a backlog item;
- ledger session IDs are normalised (`ses_*` -> `<session>`);
- chat/chat-live test, container, host, or stale paths are `accepted`;
- other guard advisories/rules stay `open`.

`node scripts/lineage.mjs --triage` prints and writes
`data/observability/lineage-triage.json`; the API and UI show the distinct
outstanding signatures separately from the raw failure events. On the real
store: **562 events -> 3 outstanding** (`ledger GATE:` 18, `guard edit
oldString` 82, `rules kill` 1); 107 caught, 217 accepted, 152 fixed. The test
dashboard at :5214 rendered "3 outstanding" and the three rows.

## Citations, labels, session links, ssh (2026-11-26)

- Citations: `docs/CITATIONS.md` maps each deduction to code + an HTTP official
  reference or ISBN; the Lineage "Method & sources" panel links SQLite,
  OpenCode, D3, MUI, WAI-ARIA, Material, NN/g. The raw DB rows remain evidence.
- Labels: internal keys stay `open|caught|accepted|fixed`; the UI now says
  "Unresolved", "Blocked by guard", "Archived (monitor/test)", "Resolved later".
  `failure` is "raw failure records"; `outstanding` is "unresolved signatures".
- Session links: `/session?id=` is not a served route. `sessionHref()` builds
  `host:4096/server/<b64>/session/<id>` (the Sessions helper); the part has no
  deep-link, so the drawer copies the part ID.
- SSH: `scripts/host-access-probe.sh` records the evidence. The image has no
  `openssh-client`; `/tmp/sshroot` is wiped on restart; the key file exists but
  a key is not a client. Docker is absent too. Host/policy actions run on the
  host; the probe prints the exact commands.
- Layman reducer: 562 raw failure records are receipts; 3 unresolved signatures
  are the actual backlog. 107 blocked by the guard, 217 archived
  (monitor/test), 152 resolved by a later win. The 7-day window is a review
  policy (`RECENT_MS`), not proof of resolution.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-11-25-guard-fenced-remediation.md
cedc26655f0da70f040c4463290fcf04cb80dce7 2026-12-01T15:21:35-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-11-25-guard-fenced-remediation.md
362
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records why a fenced bash closeout was corrupted by the guard's in-place rewrite, how indented constructs evaded the guard, and the fixes plus the detection and enforcement tools added afterward.

What will fail: the remediation is a static substitution, so it can still corrupt a fenced block whose language or `if`-body shape the marker does not fit, and a non-shell fence receives a `#` comment that may not be valid in every language.

Source: https://www.gnu.org/software/bash/manual/bash.html

Outstanding: restart the web server so the loaded plugin is the new SHA, run the audit on the host, and finish ACL/account consolidation in the admin console.

Verify: `python3 scripts/answer-audit.py --text docs/HANDOFF-2026-11-25-guard-fenced-remediation.md --require-telemetry --strict`; expected exit=0.
