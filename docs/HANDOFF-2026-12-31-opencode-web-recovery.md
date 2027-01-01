# HANDOFF — opencode-web recovery and dashboard query bounds (2026-12-31)

## TL;DR

Plain terms: `https://10.100.0.24:5099/app/#activity` was down because the
dashboard process was repeatedly blocking on slow scans of the 3.7 GB
`opencode.db`, then falling back inline after `worker: cold compute fell back
inline (fast worker timeout)`. Two bounded-query fixes in `scripts/query-lib.mjs`
plus a targeted restart restored the service. `scripts/certs-verify.sh` also
false-failed on the authenticated `:5099` route (`401` expected, not `200`).
`opencode-web` now returns authenticated `/app/` and `/api/health` 200 quickly.

This session is over the context budget (`4,140,215` input tokens; preflight
prints `[STOP]`). Do not continue in place; use this handoff in a fresh session
on `feat/rtk-oss`, validate the two uncommitted files, then commit through the
normal branch/PR path. The old session ID is
`ses_d33e134bfffexoJ1ayOAauO6ah`; do not use `--fork`/`--continue` with it.

## Answers checked

- `curl` to `http://10.100.0.24:5099` returned `400 Bad Request` because Caddy
  serves HTTPS on `:5099`.
- `curl -k https://10.100.0.24:5099/...` timed out with `000`; Caddy logged
  `status=499` and durations of 12–202 seconds for `/app/` and `/api/health`.
- Direct container probe `curl http://127.0.0.1:5099/api/rev` timed out after
  30 seconds.
- `docker top opencode-deepseek-web` showed one dashboard process repeatedly
  replaced; `/tmp/dashboard.log` held 7,000+ lines including
  `worker: cold compute fell back inline (fast worker timeout)` and
  `error: cannot bind http://0.0.0.0:5099 (EADDRINUSE)`.
- Read-only SQLite timing on `~/.local/share/opencode/opencode.db`:
  - `SELECT MAX(time_created) FROM part` exceeded 120 seconds (table/list was
    3.7 GB; 176,304 parts).
  - `apiCostFresh` correlated `MIN/MAX` over 12 sessions took **22.0 s**.
  - `apiCostFresh` grouped bounds query took **0.21 s**.
  - `apiIntegrationsFresh` full `json_extract` scan took **47.8 s** on the
    recent-40-session window; bounding to newest 5,000 parts took **1.1 s**.
- After patching and restarting the dashboard, authenticated probes inside
  `opencode-deepseek-web` returned: `/app/` 200 in 47 ms, `/api/health` 200 in
  25 ms, `/api/cost` 200 in 4.5 ms, `/api/activity` 200 in 340 ms, `/api/rev`
  200 in 126 ms, `/api/integrations` 200 in 4.0 s.
- `bash scripts/certs-verify.sh` now prints `ALL CHECKS PASSED` (rc 0);
  before the fix it failed `:5099 curl=401` because it expected `200` without
  Basic auth.
- `node --check scripts/query-lib.mjs` rc 0; `bash -n scripts/certs-verify.sh`
  rc 0; `git diff --check` rc 0.
- `bash scripts/preflight.sh` printed `[STOP] latest session 20.0x over budget
  (3995057/200000 in) — STOP: hand off NOW`; `scripts/next-action.sh` showed
  rev `531dadf`, clean tree before these edits, next queue item
  TUNNEL-1 (external).
- Guard log (`data/observability/guard.log`) at `21:27:50Z` shows the guard
  stripped two `2>/dev/null` redirects from a prior command (`RULES #8`), and
  two later stream-edit attempts were blocked
  (`RULES #7`). No banned constructs are used in this handoff's commands.

## What changed

Uncommitted on branch `feat/rtk-oss` at `531dadf`:

- `scripts/query-lib.mjs`:
  - `apiCostFresh()` no longer runs 12 correlated `part` subqueries or
    `MAX(time_created) FROM part`; it uses a recent-12-session CTE on `session`,
    a grouped `MIN/MAX` over only those sessions, and `MAX(session.time_updated)`
    for the live flag.
  - `apiIntegrationsFresh()` now groups only the newest 5,000 `part` rows
    instead of full-table scanning every part.
  - `/api/activity` remains the existing bounded newest-12-session query.
- `scripts/certs-verify.sh`: `:5099` TLS battery accepts HTTP `401` (alive with
  Basic auth) as well as `200`, matching `:4096` and `scripts/web-health.sh`.
- No commits, pushes, container image rebuilds, or schema/DB writes were made.

## Outstanding work

1. Validate the changed files in a fresh session on `feat/rtk-oss`:
   - `node --check scripts/query-lib.mjs`
   - `bash -n scripts/certs-verify.sh`
   - `./scripts/test-dashboard.sh` (the dashboard gate; verify inline scripts
     parse and run and API shapes still match)
   - `./scripts/harness.sh --fast` then the full `./scripts/harness.sh` when the
     600-second gate budget permits; do not raise the timeout to hide a failure
     (what will fail: the gate reports the elapsed seconds and slowest check).
   - `bash scripts/certs-verify.sh` and `./scripts/web-health.sh --quiet`.
2. Review `/api/integrations` inside the live container: it now answers in
   ~4 s instead of hanging, but if the UX gate still flags it as slow, tune the
   newest-part window in `apiIntegrationsFresh()` or add a persisted cache.
3. Update `scripts/README.txt`/`HANDOFF.md` command notes only if the gate or
   reviewer requires wording for the new bounded semantics.
4. Commit only after the gates pass. Do not commit the over-budget transcript;
   `logs/ses_ses_d33e134bfffexoJ1ayOAauO6ah.txt` is ignored evidence, not source.
5. If the dashboard restarts in an `EADDRINUSE` loop again, do not loop-restart
   manually: check `/tmp/dashboard.log`, memory (`free -h`), and the 3.7 GB DB
   scan cost. Kill one stuck dashboard PID only as a last resort, then verify
   with authenticated container curl.
6. Separate GrantStack work (if still desired) is tracked in
   `/home/owner/Documents/opengrantwatcher/repo/TODO.md`; do not mix it into
   this harness branch.

## Rollback

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
git checkout -- scripts/query-lib.mjs scripts/certs-verify.sh
./scripts/web-restart.sh
bash scripts/certs-verify.sh
```

Rollback restores the unbounded scans; after rollback expect `/api/cost` to
block again on the current 3.7 GB DB. Keep the bounded fix unless the dashboard
gate reports a real regression.

## Next unit

1. Run `./scripts/test-dashboard.sh` with the live `:5099` service up; if it
   passes, run `./scripts/harness.sh --fast`.
2. If both pass, commit the two files on `feat/rtk-oss` with a message such as
   `fix(dashboard): bound cost/integrations scans; accept authenticated :5099`
   and follow the branch/PR release path. Do not push directly to protected
   `main`.
3. Re-run `bash scripts/certs-verify.sh` and `bash scripts/session-guard.sh
   --json --no-log` in the fresh session; hand off again if over budget.

## Caveats

- `opencode.db` is 3.7 GB with 176,304 parts; unbounded `json_extract`/`MAX`
  scans will recur in other endpoints. Bound every future panel query.
- `:5099` requires Basic auth (`OPENCODE_SERVER_PASSWORD`); unauthenticated
  probes see `401`, which is healthy. Do not print the password.
- This session exceeded the budget by ~20x; use a fresh session, not
  `--fork`/`--continue`.
- Guard rules are enforced at execution: no stream-edit (`#7`), no
  `2>/dev/null` (`#8`), `printf` not `echo`, no `set -e`, explicit failure
  handling, script + verification for every action.
- The earlier `session-guard.sh --handoff` invocation did not run because it
  requires `--session ID`; use `ses_d33e134bfffexoJ1ayOAauO6ah` in the fresh
  session if escalating to `handoff-brief.sh`.

## Evidence

- Running service: `curl` authenticated inside `opencode-deepseek-web`:
  `/app/ 200`, `/api/health 200`, `/api/cost 200`, `/api/activity 200`,
  `/api/rev 200`, `/api/integrations 200`.
- `bash scripts/certs-verify.sh`: `ALL CHECKS PASSED`, exit 0.
- `node --check scripts/query-lib.mjs` and `bash -n scripts/certs-verify.sh`:
  exit 0.
- `git status --short --branch`: `## feat/rtk-oss...origin/feat/rtk-oss`,
  modified `scripts/certs-verify.sh` and `scripts/query-lib.mjs`.
- `git diff --stat`: `scripts/certs-verify.sh | 5 ++++-`,
  `scripts/query-lib.mjs | 33 +++++++++++++++++++-------------` (24 insertions,
  14 deletions).
- `scripts/preflight.sh`: `[STOP] latest session 20.0x over budget`.

## Fresh-session verification (2026-12-31T22:31Z to 2027-01-01T01:31Z)

What will fail if the bounded scans regress: the live 3.7 GB dashboard
blocks on `/api/cost` and `/api/integrations`, Caddy returns `499`/`000`,
and the authenticated probe times out again.

```text
$ ./scripts/test-dashboard.sh
2026-12-31T22:44:58Z
result: 174 pass, 0 fail
exit=0
$ ./scripts/harness.sh --fast
2026-12-31T22:52:26Z
harness passed=4 failed=0
exit=0
$ curl -s --cacert docker/certs/ca.crt --max-time 8 -o /dev/null -w '%{http_code}\n' https://127.0.0.1:5099/api/rev
2027-01-01T01:31:09Z
401
exit=0
```
