# Stack diagnostics: what is happening, where, and why

**Date:** 2026-11-28
**Tool:** `scripts/stack-diagnostics.py`
**Snapshot:** `data/observability/diagnostics.json`
**History:** `data/observability/observability.db` table `diagnostics`
**D3:** `https://10.100.0.24:5099/app/#lineage` → Diagnostics toggle
**Screenshot:** `logs/ux-closeout/lineage-diagnostics-20261128.png`

## 1. The failure this replaces

The first self-healing loop printed a flat sample line:

```text
dash=401/0.003 proxy=200/0.003 api=200/0.004 solver=true mesh=true
secure_app=200/0.12 secure_api=200/0.08 serve=ok funnel=off
guard=loaded=ecc8c2d0bfbe/file=ecc8c2d0bfbe/stale=0 backend=running/0
```

That line is telemetry, but it is not an explanation. It does not say which
layer owns the value, which command or file produced it, what the value means,
or what is missing. A reader cannot tell a healthy 401 from a dead proxy, a
stale guard from a loaded one, or a host-only probe that was skipped from one
that failed.

## 2. Audit: what was missing, omitted, or ignored

| Gap | Flat sample | Consequence |
|---|---|---|
| Provenance | values only | no `where` or `why`; the operator cannot verify the claim |
| Host pressure | absent | load, memory, disk, CPU/IO/memory pressure invisible |
| Tailnet identity | only Serve/Funnel text | tailnet name, DNS name, peer count, online state invisible |
| Listener identity | no PIDs | cannot tell which process owns 4174/8002 |
| Backend JSON | only HTTP code | `status`, solver, mesh, VTK flags not surfaced |
| Secure origin | no TLS/HTTPS detail | the 8443 app and API were not proven independently |
| Guard | hash only | last verdicts, global copy, mode, and stale/loaded distinction lost |
| Agent | absent | the latest session, context budget, cost, and cache were ignored |
| Chat DB | absent | failure/win counts, open signatures, and the session link were invisible |
| Gates | aggregate only | last-gate, doc budget, source guard, tailnet policy, foil audit not itemized |
| History | no persistence | no trend, no D3, no queryable rows |
| Environment | host-only probes reported as failures | container runs looked broken when they were only out of scope |

The most important omission was the **agent layer**: the current session was
already over 12 M input tokens against a 200 k budget, a 5,986% overrun costing
about $2.66. The flat line did not show that. A monitoring tool that hides the
agent's own context budget is not monitoring the system that pays for it.

The second omission was **why**. A status without the source command, file, or
SQL query is a claim, not evidence. The fix carries `why` and `source` on every
item and renders them in the D3 drawer.

## 3. The PhD loop: deduce, contract, audit, upgrade, implement, explain

### Deduce

The highest-gain change is not another probe. It is provenance and a single
queryable snapshot: every layer, every check, every value, every source, every
latency, and every status in one JSON document and one database table. The
losing option is to keep adding fields to the flat line; it grows without
becoming explainable.

### Contract v1

Collect host, tailnet, edge, app, guard, agent, chat DB, and gate layers. Every
item has `check`, `status`, `value`, `why`, `source`, and `ms`. Write a snapshot
for the D3 Lineage and a table for SQL. Read the chat DB read-only. Do not
print secrets. Degrade host-only probes to SKIP in a container.

### Audit of v1

1. Host-only probes were FAILs in the container, not SKIPs, so the snapshot
   looked broken.
2. `SKIP` ranked above `PASS` in the layer summary, so a layer with a healthy
   check and an out-of-scope check was mislabelled.
3. The chat DB counts came from a stale `lineage.json` and disagreed with the
   triage open count.
4. The D3 had no consumer for the snapshot; the JSON was write-only.
5. The chat-live parser treated any `error:` text as failure even when the
   command exited 0; a successful `web-restart` with a duplicate-listener
   warning became a false unresolved signature.
6. The database write could contend with the dashboard; it now uses a 15 s busy
   timeout and reports a clear WARN instead of hanging; the first pass timed out
   before creating the table, and the rerun succeeded.

### Prompt v2 (implemented)

- Add `HOST_ONLY` detection: proxy, backend, and secure-origin probes become
  SKIP in a container instead of FAIL.
- Layer status is FAIL, then WARN, then PASS, then INFO, then SKIP; SKIP never
  overrides a real PASS.
- Reconcile `outstanding` and `openEvents` with `lineage-triage.json`; flag a
  stale `lineage.json` explicitly.
- Emit D3-compatible nodes and edges with `source: "diagnostics"`,
  `kind: "diag"`, layer and check roles, `why`, `evidence`, `latency`, and
  `session`.
- Write `diagnostics.json` and `observability.db:diagnostics`; the snapshot
  includes the latest session id and never writes the chat DB.
- Fix the chat-live parser: a completed command with exit 0 is not a failure,
  even if its output contains the word `error`.
- Treat `/tmp/` scratch commands and `sqlite3` schema/count probes as
  test/agent paths in triage; they are evidence, not product failures.

## 4. The tool

Layers and representative checks:

| Layer | Checks | Source examples |
|---|---|---|
| `host` | load1, memory, disk, uptime, pressure-cpu/io/memory | `/proc/loadavg`, `/proc/meminfo`, `shutil.disk_usage`, `/proc/pressure/*` |
| `tailnet` | identity, peers, serve, funnel | `tailscale status --json`, `tailscale serve status`, `tailscale funnel status` |
| `edge` | dashboard, proxy, backend, pid-4174, pid-8002 | HTTPS-first HTTP probe, `ss -ltnp` |
| `app` | backend-health, secure-app, secure-api | `/api/health` JSON, the Tailscale DNS name |
| `guard` | loaded, events, global-copy | `guard.log`, SHA-256 of the repo and global plugin |
| `agent` | session, context, cost, title | read-only `opencode.db` session row |
| `chat_db` | counts, each open signature | `lineage.json`, `lineage-triage.json` |
| `gates` | latest guard/last-gate/doc-budget/source-guard/tailnet-policy/dashboard/foil records | `selfheal.log` |
| `gates` (also holds `actions`) | the last five self-healing actions | `selfheal.log` |

The snapshot and database have **eight layers** (host, tailnet, edge, app,
guard, agent, chat_db, gates); the last five actions are stored as `gates`
items. The layer summary counts are what the D3 layer nodes show.

Status meanings: `PASS` measured healthy, `WARN` measured but degraded or
stale, `FAIL` measured broken, `SKIP` out of scope or absent, `INFO` a fact
without a health verdict.

## 5. D3 integration

`scripts/lineage.mjs` reads `diagnostics.json` and merges its nodes and edges.
Diagnostics are excluded from failure/win/triage counts, so the failure and win
counts remain the chat/guard/ledger picture; the diagnostic graph is additive.

`web/src/components/Lineage.jsx` adds a Diagnostics kind toggle, a
diagnostics source filter, a status-colour legend, and a drawer that shows
`value`, `why`, `source`, `latency`, and the linked session. Clicking a
diagnostic node opens the same session link as the chat nodes.

The API proof:

```bash
curl -s -u ":$OPENCODE_SERVER_PASSWORD" \
  'http://127.0.0.1:5099/api/lineage?limit=500' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["counts"]); print(d["sources"]); print(len([n for n in d["nodes"] if n.get("source")=="diagnostics"]))'
```

The current result is `sources` containing `diagnostics: 40`, 40 diagnostic
nodes, and `outstanding: 2`.

## 6. Database integration

The observability database owns the diagnostic history:

```bash
sqlite3 data/observability/observability.db \
  "SELECT layer, check_name, status, substr(value,1,40), substr(why,1,40), session_id FROM diagnostics ORDER BY ts DESC, layer, check_name LIMIT 20;"
```

The chat DB is read-only. The diagnostic rows carry its latest session id so
the D3 drawer can open the session; the chat database itself is never written.
`diagnostics.json` is the current snapshot; the table is the queryable history
(pruned to seven days on each write).

## 7. Usage

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
python3 scripts/stack-diagnostics.py                 # one pass, readable tree
python3 scripts/stack-diagnostics.py --json          # one pass, machine JSON
python3 scripts/stack-diagnostics.py --write         # persist JSON + DB
python3 scripts/stack-diagnostics.py --watch 10      # repeat and persist
python3 scripts/stack-diagnostics.py --self-test
```

Run `--write --watch 10` while investigating; run `--write` once from a timer
if only the D3 and history are wanted. The full self-healing loop remains
`scripts/selfheal-monitor.sh --apply`; the diagnostics tool explains the state,
the self-heal tool repairs the state.

## 8. Current evidence and findings

The container snapshot is honest about scope: `edge` dashboard `401/9ms` is
PASS; proxy/backend and the secure origin are SKIP because there is no
Tailscale or Docker socket in that environment. The host run supplies those
values.

The `agent` layer is FAIL in the current session: over 12 M input tokens against
200 k, about 5,986%, cost about $2.66. That is the context-budget finding the
old flat line omitted. The `chat_db` layer shows 2 open signatures
(prose-actionable 9, edit oldString 83) and reconciles the open count with the
triage file; the stale `lineage.json` raw counts are marked WARN.

The D3 screenshot `logs/ux-closeout/lineage-diagnostics-20261128.png` shows the
Diagnostics toggle, the legend, the diagnostic nodes (`agent · context`,
`edge · dashboard`, `chat_db · open:guard:edit`, `host · pressure-cpu`,
`gates · guard`, `guard · loaded`), and 2 unresolved signatures. The page must
be live/unpaused to stream; the initial load already carries the snapshot.

## 9. Verification and limits

`python3 scripts/stack-diagnostics.py --self-test` proves the JSON/DB/graph
contract. `node scripts/lineage.mjs --self-test` proves diagnostics do not
pollute failure/win/triage counts and that an exit-0 command with an error line
is not a failure. `bash scripts/lint.sh` and `npm run build` in `web/` cover the
script and D3 consumer.

The chat DB is read-only by rule. The tool never prints secrets. Host-only
probes are SKIP in a container. The diagnostic nodes are not a new health gate;
they are evidence, and the self-heal tool remains the only actor that changes
services.
