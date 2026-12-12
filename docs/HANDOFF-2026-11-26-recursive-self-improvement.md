# HANDOFF — recursive self-improvement (2026-11-26)

**Repo:** `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`
**HEAD:** `c66fd26` (working tree has the tools below)
**Dashboard:** `https://10.100.0.24:5099/app/#lineage`
**Guard:** loaded `76f0d4dd50f5…` from the repo `guard.log`; `guard-health` PASS.
**Updated 2026-11-26 20:04Z:** harness **5/0**; triage **3**; the ledger `GATE:`
group is closed. Cost and context state is in
`docs/HANDOFF-2026-11-26-cost-and-context.md`.

## Objective

Continue the autonomous loop with the tools already built: mine the chat/guard/
ledger DB, triage raw events into **signatures**, surface the unresolved ones,
close them with evidence, and do not emit prose-only advice. The immediate queue
is the three unresolved signatures below.

## Current truth (do not re-derive from memory)

```text
# node scripts/lineage.mjs --triage --write
# outstanding signatures: 3
# OPEN guard actionable prose without a command events=2  (guard advisory)
# OPEN guard edit oldString not found events=82           (guard advisory)
# OPEN rules kill events=1                                (learned avoidance rule)
# FIXED ledger GATE: events=20 (later win; 5/0 at 20261126T195253Z)
# counts: failure=567 win=483 outstanding=3 openEvents=85
#         caught=111 archived 216, resolved later 155
```

The ledger `GATE:` group closed on the later 5/0 PASS; the two `GATE_ABORT`
rows are the interrupted shell timeouts, followed by that PASS. Cost and
context evidence is in `docs/HANDOFF-2026-11-26-cost-and-context.md`; the
tier-1 budget is green at 33,927 / 35,000 tokens.

Raw events are evidence, not a backlog. The labels are deliberate: **Unresolved**
/ **Blocked by guard** / **Archived (monitor/test)** / **Resolved later**;
`failure` is "raw failure records"; `outstanding` is "unresolved signatures".
The 7-day `RECENT_MS` is a review policy, not proof.

## Tools (use these; do not replace them with prose)

| Tool | Use | Proof |
|---|---|---|
| `scripts/lineage.mjs --triage` | Distinct signatures + reasons | prints the 4; writes `data/observability/lineage-triage.json` |
| `scripts/response-gate.py` | Pre-send prose/path/octothorpe gate on the latest assistant text | `--self-test` PASS |
| `scripts/check-actionable.py` | Actionable bullet without a command | `--self-test` PASS |
| `scripts/check-command-paths.py` | Host/container path mismatch | `--self-test` PASS |
| `scripts/host-access-probe.sh` | Host vs container + ssh/docker evidence | `--self-test` PASS; now prints `environment=host|container` |
| `scripts/audit-source.sh` | Scan any checkout (external foil repo) for process-execution bypasses | `--self-test` PASS; foil backend PASS after the Popen fix |
| `scripts/ux-audit.mjs` + `docker/playwright.yml` | Repro Playwright audit | pinned official image or `CDP_URL` |
| `scripts/learn-loop.sh --write` | Refresh learned paths/rules | does not advance a cursor |
| `scripts/web-restart.sh` | Load server changes and verify served=HEAD | PASS |

## Deliverables (ordered by expected gain)

1. **Prose-actionable (2 events; advisory).** The guard caught agent output
   without a command. Every final answer must pass
   `python3 scripts/response-gate.py`; a clean gate is the evidence. It closes
   after 7 days without a new guard event.
2. **GATE (closed).** The harness passed 5/0 at `20261126T195253Z`, producing the
   later ledger PASS that closed the group. Do not reopen it from a failed
   telemetry line alone.
3. **edit oldString (82).** The edit tool must read the file region immediately
   before an edit. The guard's pre-check is the evidence; the 7-day window
   archives it only after no recurrence.
4. **kill (1).** Use `kill -TERM` / `kill -KILL`; no bare PID kills. It has no
   occurrence timestamp, so `RECENT_MS` cannot age it out: accept it or
   regenerate `learned-rules.json` without it.
5. **Host/policy (unchanged).** ACL console, branch policy, G4/G5/G6/G7,
   TUNNEL, AUDIT. The container cannot apply these:
   `bash scripts/host-access-probe.sh` prints the host commands; run
   `doctor.sh --full`, `harness.sh`, `gh-protect-main.sh`, and
   `tailnet-acl-check.sh --check` on the host.
6. **Probe environment.** The old probe called a host run "container host=ws24".
   It now prints `environment=host|container`; use that before claiming the
   container lacks ssh. The container has no `openssh-client`; the host has
   `/usr/bin/ssh` and the docker socket. The key is not a client; host
   `authorized_keys`, route, and BatchMode remain.

## Constraints

- RULES.md, `typed-must-be-scripted`, and `agent-host-ops`. No `sed`, no
  `2>/dev/null`, no top-level `exit N`, no prose-only bullets.
- Every recommendation gets a script path or an exact command plus a
  verification line; every run is linted (`bash -n`, `node --check`,
  `scan-constraints.py`, `npm run build`).
- Host commands are not run from the container. Use the probe output.
- Do not delete raw events; triage changes status, not history.

## Acceptance

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
bash scripts/host-access-probe.sh          # environment=host on the host
node scripts/lineage.mjs --triage          # 4 -> fewer with reasons
python3 scripts/response-gate.py           # 0 findings on the final text
./scripts/web-restart.sh                   # served=HEAD, guard loaded
```

Then open `https://10.100.0.24:5099/app/#lineage`: the "Unresolved issue
signatures" panel must show the remaining rows; each opens a drawer with the
session link (`host:4096/server/BASE64/session/SESSION_ID`) and "Copy part ID".

## Evidence and citations

- `docs/CITATIONS.md`: every claim maps to code + an HTTP reference or ISBN.
- Code: `triageNodes()` / `RECENT_MS` in `scripts/lineage.mjs`; `chatNodes()`;
  `learn-paths.py`; `blacklist-guard.js`; `sessionHref()` in `web/src/lib.js`.
- Official: SQLite SELECT/WAL, OpenCode docs, D3 force, MUI Stack, WAI-ARIA APG,
  Material navigation, NN/g dashboards, Playwright auth.

## Out of scope

Applying the ACL in the console, `enforce_admins=true`/required PRs, G4/G5
routing, G6 host doctor, G7 n8n/Blockly, TUNNEL external link, and AUDIT-1's
full document. Those need the host/console and remain explicitly open.

## First prompt for the next session

> Read this handoff and `docs/CITATIONS.md`. Run the four acceptance commands.
> For each unresolved signature, cite the code path and the DB evidence in the
> response, and attach the next runnable command. Do not claim closure without a
> later win, a gate PASS, or a recorded 7-day no-recurrence window.

## Gate query fix and latest host run (2026-11-26)

The host `response-gate.py` hung inside `latest_text`: it filtered
`part.session_id` and sorted by `time_created`, which scans the >1 GB host
store. Fixed to walk `rowid` insertion order (`order by p.rowid desc limit
2000`) and filter the session inside that window. `--self-test` and the
container run are 0 findings; the host rerun is fast.

The host probe now prints `environment=host`; it correctly reports ssh/docker
on the host. The container still has no ssh client, no `/tmp/sshroot`, and no
docker socket. The 5099 service was restarted (`served=c66fd26 stale=false`)
and the triage is now **3 unresolved**: guard prose-actionable (2), guard edit
oldString (82), rules kill (1). The ledger `GATE:` group is fixed by the 5/0
pass. Labels/links/sources are the ones from the previous section; the
`test-dashboard` gate verified the panel at 167/0, and the API returned the
three signatures in 0.42 s. The cost/context companion is
`docs/HANDOFF-2026-11-26-cost-and-context.md`.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-11-26-recursive-self-improvement.md
76530c327f2ee6fcc815eb085ceae3c218716475 2026-11-30T16:32:34-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-11-26-recursive-self-improvement.md
142
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records the recursive-loop contract: mine the chat, guard, and ledger databases, triage raw events into signatures, surface the unresolved ones, and close them with evidence rather than prose.

What will fail: the host/console items (ACL application, branch protection, G4/G5/G6/G7, TUNNEL, AUDIT) cannot be applied from the container, so they remain open until run on the host.

Source: https://www.w3.org/WAI/ARIA/apg/

Outstanding: the three unresolved signatures; the ACL console, branch policy, G4/G5/G6/G7, TUNNEL, and AUDIT stay host/console-only.

Verify: `python3 scripts/answer-audit.py --text docs/HANDOFF-2026-11-26-recursive-self-improvement.md --require-telemetry --strict`; expected exit=0.
