# HANDOFF - guarded RTK OSS integration and restart verification (2026-12-23)

## TL;DR

Plain terms: RTK OSS is installed and wired behind the existing command guard,
so commands are checked before a validated rewrite runs. The host and the
rebuilt container both have RTK 1.4.0; the host was built from the pinned source
because this CPU lacks AVX2. The container verifier, the live container hook,
and the host guard all pass. `web-restart.sh` no longer claims success from an
old guard log marker: it requires a marker written after the restart. The full
harness passed 5/0 at `bcf6d1c`; the docs-only TODO commit is `87cb3f4`. Six
local commits are not pushed. There is no known RTK code work left; the next
queue item (`AUDIT-1`) is mostly operator/external work, and this session is
over budget and must rotate to a fresh session.

## Answers checked

Measured 2026-12-23 (container and host):

- Host install: `./scripts/install-rtk.sh --apply --from-source` passed;
  `/home/owner/.local/bin/rtk --version` reports `rtk 1.4.0`; host `--verify`
  and `--check` pass. The official v1.4.0 musl binary SIGILLs (exit 132) on this
  AMD A6-5200 because it lacks AVX2, so the source build uses pinned commit
  `53db0fe8254ac6589b4c7f8ff8e4d00b880a3a56`, `RUSTFLAGS="-C target-cpu=x86-64"`,
  and `--no-default-features`.
- Docker/container: `./docker/build.sh` rebuilt
  `opencode-deepseek-jev:robust`; container has `/usr/local/bin/rtk` 1.4.0 and
  `/usr/share/doc/rtk/LICENSE`; `install-rtk.sh --verify` and `--check` pass.
  Commit `457baf9` fixed `--verify` to honor `RTK_BIN` and `rtk` on `PATH` (the
  container path), with self-tests for both fallbacks.
- Live container hook proof: Node/plugin execution rewrote `git status` to
  `rtk git status`; repo-local DBs were
  `RTK_DB_PATH=/workspace/data/observability/rtk/history.db` and
  `RTK_RECALL_DB=/workspace/data/observability/rtk/recall.db`;
  `RTK_TELEMETRY_DISABLED=1`, `RTK_HOOK_AUDIT=0`.
- Host guard: OpenCode PID `1505351` loaded guard hash
  `bce25d440b877daf216393a62212eb9c2c0a98baf597534459cec684bd03c030`; a matching
  `hook` fired in session `ses_d617dc19fffensvICwxS5PEiR0` at
  `2026-12-23T04:53:32Z`; `./scripts/guard-health.sh` passes. The earlier
  stale-PID guard-health failure was from old PID `11753`, now superseded.
- Restart guard: `bcf6d1c` added a pre-restart `guard_snapshot` and
  `guard_fresh_loaded_log` so only a post-restart matching `loaded` marker
  counts. Live `./scripts/web-restart.sh` reported `HEAD: bcf6d1c`,
  `:5099 serves current checkout` (`stale=False`), then an honest WARN because
  no fresh guard marker appeared within 30 s (web plugins load on first session,
  not at process start).
- Gates: `./scripts/lint.sh` 566 pass / 0 fail / 0 skip;
  `./scripts/test-hygiene.sh` 143 pass / 0 fail; `./scripts/harness.sh --fast`
  4 pass / 0 fail; full `./scripts/harness.sh` 5 pass / 0 fail at `bcf6d1c`.
  After `87cb3f4`, `./scripts/doc-budget.sh --fail` passed at ~34,901 / 35,000
  tier-1 tokens (~99 tokens headroom); `next-action` showed `ahead=6 dirty=0`.
- Session gates: `session-guard.sh` reports FAIL for the current session
  `ses_d617dc19fffensvICwxS5PEiR0` at 5,179,343 input tokens (25.9x the 200,000
  budget) and the deny-listed free-tier model. `preflight.sh` still also reports
  tool-call contract new-hits; both require a fresh session.
- RAG reference repo `/home/owner/Documents/2282af3557819803/repo/production-local-rag`
  is clean on `main`; no changes were made there.

Corrections to earlier claims:

- `web-restart.sh` previously printed PASS from a stale `loaded` marker; the
  marker is now required to be newer than the pre-restart snapshot.
- The container verify failure was a path-resolution bug, not a missing binary;
  accepting the managed path, `RTK_BIN`, or PATH makes the container pass.
- Host guard-health FAIL was stale process state, not a guard load failure.

## What changed

- `145ba49` `feat(rtk): integrate guarded rtk-oss with repo-local telemetry`:
  guard-first RTK bridge in `.opencode/plugins/blacklist-guard.js` (repo-scoped,
  `OPENCODE_RTK=on|shadow|off`, `RTK_DISABLED=1`, pure-prefix validation,
  fail-open, no command text in logs); `opencode.json` default; pinned source
  build in `docker/Dockerfile`; entrypoint/root guard copy; `scripts/install-rtk.sh`;
  `scripts/rtk-gain.sh`; tests and docs.
- `457baf9` `fix(rtk): verify any installed rtk binary and trim tier-1 docs`:
  `install-rtk.sh --verify` checks managed target, `RTK_BIN`, then PATH; adds
  fallback self-tests; trims `HANDOFF.md`, `README.md`, `scripts/README.txt`.
- `bcf6d1c` `fix(restart): require fresh guard-loaded marker after web restart`:
  `scripts/web-restart.sh` fresh-marker logic and self-tests; updated
  `scripts/test-hygiene.sh`, `HANDOFF.md`, `scripts/README.txt`.
- `87cb3f4` `docs(todo): record rtk-oss integration and trim done archive`:
  records RTK-OSS-1/RTK-DOCKER-1 in `TODO.md`; moves older Done entries to
  `docs/todo-archive-2026.md` to keep tier-1 under budget.

## Outstanding work

1. **Next queue unit `AUDIT-1` (mostly operator/external):** full triage in
   `docs/AUDIT-TRIAGE-2026-11-10.md` and `docs/HANDOFF-2026-11-11.md`. External
   items include secret rotation, OpenSSH patch, the 24-48 h B43 measurement,
   host/firmware/device checks, and the external tunnel; locally scoped items
   mentioned but not yet planned include `EVAL-1` (`scripts/test-tools.sh`,
   `scripts/runbook.sh`) and `TOOL-1` (`docs/plans/TOOL-AUDIT.md`).
2. **Rotate the session:** current session is over budget and on a deny-listed
   model. Open a fresh session, read this handoff, use the generated brief;
   do not use `--fork` or `--continue` this session.
3. **Web guard proof after reload:** open/reload an OpenCode web session, then
   run `./scripts/guard-health.sh` to confirm a fresh web-loaded marker. Avoid
   `/session` probes on this large DB.
4. **Six local commits not pushed:** `145ba49`, `457baf9`, `bcf6d1c`,
   `87cb3f4`, plus the two earlier commits on `feat/rtk-oss`. Do not push
   without explicit user instruction. This handoff write (new dated handoff,
   `HANDOFF.md` pin, archive) is also uncommitted.

## Rollback

- Revert the RTK work: `git revert 87cb3f4 bcf6d1c 457baf9 145ba49` (apply in
  newest-first order), then rebuild the container with `./docker/build.sh` and
  restart with `./scripts/web-restart.sh`.
- Host RTK removal: `./scripts/install-rtk.sh --uninstall`; remove only the
  managed `/home/owner/.local/bin/rtk` and license if uninstall is not desired.
- Web restart rollback alone: `git revert bcf6d1c`, then
  `./scripts/web-restart.sh`.
- No database migration or RAG-repo change is involved.

## Next unit

- Objective: start `AUDIT-1` full triage and classify each finding as
  operator/external or locally doable.
- Deliverable: updated triage disposition in `TODO.md` (respecting the tight
  tier-1 budget; archive old entries first) and a short actionable list; scope
  `EVAL-1`/`TOOL-1` only if local work is requested.
- Evidence: `./scripts/next-action.sh`, `./scripts/preflight.sh`,
  `./scripts/doc-budget.sh --fail`, and any audit-specific checks selected.

## Caveats

- Host CPU lacks AVX2; do not substitute the official musl binary for the
  pinned source build. Do not run `rtk init -g`.
- The repository guard blocks `sed`, `2>/dev/null`, top-level `exit`,
  `subprocess.run`, bare `kill`, `rm -rf`, and warns on `echo`; use the
  established Python/awk/grep/printf substitutions.
- Web plugin load is session-triggered; `web-restart.sh` intentionally warns
  until a post-restart session loads it. Do not mistake that warning for a
  failed process restart.
- The container lacks `curl`; use an explicit Node one-liner for bounded HTTP
  checks. Do not print `.env.local` secrets such as `OPENCODE_SERVER_PASSWORD`.
- The full harness and lint counts above are measured at `bcf6d1c`;
  `87cb3f4` changed only TODO/archive docs, and doc-budget passed after it.
- Tier-1 docs have only about 99 tokens of headroom; archive before adding
  handoff/TODO text. The preflight session/model STOPs require a fresh session,
  not a code change.
- The generated fresh-session brief is
  `logs/brief-ses_d617dc19fffensvICwxS5PEiR0.md`; the full transcript remains
  in `logs/ses_ses_d617dc19fffensvICwxS5PEiR0.txt`. Do not paste the transcript.

## Verification recheck (2027-01-01T01:31Z)

What will fail if the pinned source build is replaced by the official musl
binary: `SIGILL`, exit 132, on this CPU (no AVX2). Reference:
https://github.com/swipswaps/opencode-deepseek-jev

```text
$ /home/owner/.local/bin/rtk --version
rtk 1.4.0
2027-01-01T01:31Z
exit=0
```
