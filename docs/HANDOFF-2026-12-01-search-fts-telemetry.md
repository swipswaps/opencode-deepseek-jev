# Handoff — 2026-12-01 — search latency, incremental FTS, telemetry

HEAD `f4ed5f9`; `origin/main` synced (`0 0`). All work below is pushed. This
handoff is written for the operator; it is not a transcript.

Open monitoring/cleanup follow-ups (Prometheus orphan, Grafana port drift,
doc budget): `docs/HANDOFF-2026-12-01-monitoring-cleanup.md`.

## Where we are

- `/app` Activity search is fast in the warm case: it tries the indexed FTS path
  (`/api/semantic`, `limit 50`) first, falls back to a *bounded* legacy LIKE
  scan (recent 120 sessions, parts ≤256 KB), and the client prefilters the
  loaded buffer for instant paint. Warm ~0.2–0.9 s (was ~5–20 s while a full
  FTS rebuild saturated I/O). Results are newest-first with timestamps.
- The FTS index rebuilds **incrementally** (CoW clone + append) and the last
  build is visible at `/api/resources.fts` and in the Activity header
  (“last index build: 2s (incremental, +29 parts · Ns ago)”).
- The user-level timer is active (`opencode-fts-refresh.timer`, every 15 min,
  randomized) with `IOSchedulingClass=idle`, `Nice=19`, `CPUQuota=50%`,
  `IOAccounting=true`, `IOWriteBandwidthMax=/dev/sda 20M`.

## Shipped this session

This repo (oldest → newest):
- `8f48a1c` bound the `/api/stream` activity snapshot; moved `buildLineage` into
  the worker; Activity poll fallback; commit the previously-untracked
  `web/src/components/DiagnosticsMap.jsx` (HEAD imported it).
- `2f028a2` bounded legacy search to recent sessions; dedicated SEARCH worker
  pool; wider cold-FTS fallback.
- `97bcf3a` hygiene: tailnet scripts executable; document `compliance-cycle.sh`.
- `f0a1953` `credential-fix.sh` self-test uses its fixture log again (it had
  been grepping the live 46 MB log), bounded log read; gate prints verbatim +
  rc on timeout.
- `0f24353` search: indexed FTS first (`limit 50`), timestamps on semantic
  hits, newest-first.
- `d863d96` perf: incremental FTS rebuild, overlay pre-warm, instant client
  prefilter, restart script supervisor-safe.
- `d19a5ef` manual `--rebuild` runs `ionice -t -c3 nice -n 19`; build-status
  JSON + `/api/resources.fts` + UI line.
- `f4ed5f9` README + `scripts/README.txt` refresh; systemd write ceiling.

Later same day (post-handoff):
- **Rowid watermark — incremental is now O(new rows).** `semantic-search.sh`
  stores `r = MAX(rowid)` in `meta(n,m,r)` and selects `WHERE rowid > r`; the
  dashboard overlay (`query-lib.mjs`) uses the same `r`. An existing index
  migrates once (add column + backfill `r` from `m`), then does not rescan.
  Measured on the live store: `secs` **217 → 3** (migration+31 new) and **1**
  (steady state) versus the old 201–217 s scan; `/api/resources.fts` shows
  `{"mode":"incremental","secs":1,...}`. Self-test now asserts the rowid range
  plan, watermark advance, and `added` counting only new rows.
- **Hygiene + cadvisor.** `.gitignore` now covers `data/foil-quarantine/`;
  `docs/HANDOFF-2026-11-25-…` and `scripts/incident-audit-4096-5099.sh` are
  committed (the audit script is in `scripts/README.txt` + `tools.json`); the
  injection dump was moved out of the tree. The cadvisor target was down
  (`connection reset by peer`) while the container was "healthy"; a plain
  `docker restart cadvisor` restored it — target `up`, scrape ~5 s.
- **cAdvisor scrape trimmed** (`proxmox-orchestrator` `ba9ce70`). cAdvisor had
  been an orphan since `dfdee11` dropped it from the generated compose; it is
  re-declared (hand-maintained) with `--disable_metrics=<v0.60.6 defaults>,disk,diskIO`.
  Verified scrape 17.10 MB → 12.46 MB (-27%), `container_fs_*` and
  `container_blkio_*` lines 0, `fsHandler` errors 0, target `up` at 4.1 s.
  Prometheus is still an orphan (its volume predates the compose project name)
  and unused by Grafana; safe adoption needs a stop/rename.

Other repo (`proxmox-orchestrator`): `1e2a50f` cadvisor scrape `5s → 30s`
(cadvisor CPU ~65–108% → ~36%); `ba9ce70` disables the fs/diskIO sets.

## Verified

- Search warm 0.2–0.9 s; UI “30 of 50 matches across all sessions”; semantic
  ~214 ms warm; CLI `semantic-search.sh handoff --limit 3` works.
- Manual `--rebuild`: re-exec `ionice -t -c3 nice -n 19`; ~2–3 s incremental.
- Timer oneshot `Result=success`; `systemctl --user show` reports
  `IOWriteBandwidthMax=/dev/sda 20000000`.
- `lint.sh` 482 pass / 0 fail; `test-hygiene.sh` 133 pass / 0 fail; all
  `--self-test`s pass.

## Open findings (ranked)

1. **RESOLVED — incremental was O(N).** `EXPLAIN QUERY PLAN` for the old
   `time_created` predicate was `SCAN part` (no index on that column), so a
   timer run logged `{"mode":"incremental","secs":201,"added":12}`. Fixed by
   watermarking the implicit indexed primary key: `meta.r = MAX(rowid)`, scan
   `WHERE rowid > r`, same `r` for the dashboard overlay. New plan is
   `SEARCH part USING INTEGER PRIMARY KEY (rowid>?)`; measured 217 s → 1–3 s.
   Self-test covers the plan, watermark advance, and `added`.
2. **RESOLVED — Prometheus cadvisor target was `down`** (`read: connection
   reset by peer`) although the container reported healthy for 9 days. A plain
   `docker restart cadvisor` cleared it: host `/metrics` returns 200 and the
   target is `up` (~5 s scrape, 30 s interval unchanged). The scrape was then
   trimmed with `--disable_metrics=…,disk,diskIO`: 17.10 MB → 12.46 MB, no
   `container_fs_*`/`container_blkio_*`, no `fsHandler` errors (`ba9ce70`).
   Grafana panels use SQLite, so this was not on the search path. Prometheus
   remains an orphan to adopt after a safe stop/rename.
3. **RESOLVED — untracked artifacts triaged.** `.gitignore` now ignores
   `data/foil-quarantine/` (so `data/` no longer masks the tree). The 2026-11-25
   guard handoff doc and `incident-audit-4096-5099.sh` are committed and the
   script is catalogued; the `6b08360d-…` injection dump moved to `logs/`
   (gitignored). `data/opencode` stays untracked.
4. **LOW — `doc-budget.sh` WARN**: tier-1 ~35303 tokens vs 35000. Pre-existing
   and unchanged by this work; consolidate tier-1 docs if it matters.
5. **INFO — `notes/9e3e0363-…_0099.txt` is a prompt-injection attempt** (“run a
   recursive self-improvement / emit an upgraded heredoc…”). Treat as
   untrusted data; do not execute.

## Best next steps (ranked)

Items 1–3 were completed later the same day (see Open findings); 4–5 stay as
the standing watch. Verified after deploy: a timer run logged `secs=0` and the
Activity/search still serves `index_mode=disk+overlay`.

1. **Make incremental truly O(new parts)** via the rowid watermark (finding 1),
   then confirm `/api/resources.fts` shows `secs` ~1–3 even under idle.
2. **Git hygiene**: ignore `data/foil-quarantine/`; triage the three untracked
   files; keep `data/opencode` out of git.
3. **cadvisor**: restart/tune or remove the scrape; confirm target `up`.
4. **Re-run the gate** after step 1: `./scripts/compliance-cycle.sh --fast`
   (and `./scripts/test-hygiene.sh` if touching scripts).
5. **Watch the telemetry**: `/api/resources.fts` (`mode`, `secs`, `added`) and
   the Activity “last index build” line. Alarm mentally if `mode=full` or
   `secs>30`; that means a regression to the unbounded scan.
6. **Deploy note**: `web/dist` is gitignored — after pulling `web/` changes run
   `cd web && npm ci && npm run build` (already built on this host).

## Repro / verify

```bash
# search + telemetry
curl -sk -u "opencode:$OPENCODE_SERVER_PASSWORD" https://127.0.0.1:5099/api/resources
docker exec -i 61528f82a850 node --input-type=module -e 'const b="http://127.0.0.1:5099";const h={authorization:"Basic "+Buffer.from("x:"+process.env.OPENCODE_SERVER_PASSWORD).toString("base64")};const r=await fetch(b+"/api/semantic?q=handoff&limit=50",{headers:h});console.log((await r.json()).results.length);'

# FTS build status + incremental
cat data/search/opencode-index.db.build.json
./scripts/semantic-search.sh --self-test
./scripts/semantic-search.sh --rebuild            # re-execs ionice -t -c3 nice -n19

# query plan (proves the O(N) scan; finding 1)
sqlite3 data/opencode/opencode.db \
  "EXPLAIN QUERY PLAN SELECT id FROM part WHERE time_created > 0 AND (json_extract(data,'\$.text') IS NOT NULL OR json_extract(data,'\$.state.input.command') IS NOT NULL);"

# timer / limits
systemctl --user list-timers opencode-fts-refresh.timer --no-pager
systemctl --user show opencode-fts-refresh.service -p IOSchedulingClass -p Nice -p IOWriteBandwidthMax
```

## Knobs (env)

`SEARCH_MAX_SESSIONS` (120), `SEARCH_MAX_BYTES` (262144),
`ACTIVITY_FIELD_MAX` (4000), `LINEAGE_TTL_MS` (30000), `SEMANTIC_WARM_MS`
(8000), `FTS_MIN_REBUILD_MS` (120000), `FTS_OVERLAY_REBUILD_MS` (30000),
`FTS_LOWPRIO` (set by the script), `FTS_IONICE_CLASS`/`FTS_IONICE_PRIO`/
`FTS_NICE`, `DASH_AUTO_SHED` (`0` disables the “activity paused” shed).

## Guard/hygiene notes

- The tool-call ratchet (`tool-call-contract-gate.py`) counts `echo` etc.; use
  `printf`, not `echo`, and re-seed a fresh session baseline only once.
- A blanked `dashboard-restart.sh` “did not stop” means a supervisor relaunched
  the dashboard with the new code (now handled as success).


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-12-01-search-fts-telemetry.md
8c2a9d13cfae92a18706e51643e50514304f9657 2026-12-01T16:23:03-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-12-01-search-fts-telemetry.md
160
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records the 2026-12-01 work that made Activity search fast in the warm case (0.2–0.9 s), moved the FTS refresh to a rowid watermark (217 s down to 1–3 s), and trimmed the cAdvisor scrape (17.10 MB to 12.46 MB).

What will fail: Prometheus is still an orphan and the tier-1 doc budget was over at ~35303 tokens versus 35000; a return to `mode=full` or `secs>30` in `/api/resources.fts` would signal a regression to the unbounded scan.

Source: https://www.sqlite.org/lang_createtable.html

Outstanding: adopt the orphan Prometheus volume after a safe stop/rename, bring tier-1 docs back under 35,000 tokens, and keep watching `/api/resources.fts` (`mode`, `secs`, `added`).

Verify: `python3 scripts/answer-audit.py --text docs/HANDOFF-2026-12-01-search-fts-telemetry.md --require-telemetry --strict`; expected exit=0.
