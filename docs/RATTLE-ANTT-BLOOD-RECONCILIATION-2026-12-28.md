# Rattle/AnTT + Blood reconciliation record (tier 2, 2026-12-28)

Tier-2 plan record under `docs/`; it does not change the tier-1 read-first
corpus. Measured 2026-12-28T22:00Z on branch `feat/rtk-oss` at commit
`17ef785`.

## Plain terms

The prior transcript proposed borrowing two ideas: Rattle/AnTT's proof-discipline
loop (a fast checker, a cold recheck, typed holes, and linear resources) and
Blood's effect declarations (`needs`/`provide`) plus definition-addressed
incremental checking. This record maps each idea to the script that already owns
that job in the Jev Engineering Framework (JEF) harness, then records a
port/adapt/reject decision, path collisions, and absent dependencies. Three
additive slices are implemented: `scripts/next-hole.py` (read-only single-hole
projector over existing JSON), `scripts/cold-check.py` (cache-bypassed offline
recheck), and `scripts/gate-cache.py` (definition-addressed incremental verdict
cache wired into `harness.sh --incremental`, opt-in and off by default). All
three self-tests are registered in `test-hygiene.sh`; no existing gate behavior
changed.

Sources: the Rattle/AnTT repository
<https://github.com/anthropics/rattle> (research preview; its README marks the
project unmaintained) and the Blood repository
<https://github.com/anomalyco/blood> (early pre-alpha). The local transcript is
`~/Documents/rattle-antt-blood/notes/rattle-antt-blood_0001.txt` (20,305 bytes,
206 lines) and `..._0002.txt` (268,443 bytes, 6,586 lines); `~/Documents/rattle-antt-blood/repo/`
is empty.

## Transcript concepts sampled

- Fast/slow kernels: `0001.txt:63-67` and `0002.txt:63-67` propose keeping
  `harness.sh` + `last-gate.json` as the fast path and adding a cold-cache
  recheck inside `session-guard.sh --handoff`.
- `requires`/`ensures` contracts: `0001.txt:69-73` and `0001.txt:92-98`
  map `requires` to `preflight.sh` + `models.py` + `doc-budget.sh`, and
  `ensures` to `blacklist-guard.js` + `scan-constraints.py`.
- Typed `?` holes: `0001.txt:75-79` proposes structured goal diagnostics from
  `harness.sh`, with one bounded hole per turn against `issue-solutions.py`.
- Linear resources: `0001.txt:81-85` proposes single-consumption `HANDOFF.md`
  semantics and foreign-boundary tagging.
- Blood `needs`/`provide`: `0001.txt:177-181` and `0002.txt:247-321` propose a
  declarative `schemas/contracts.schema.json` plus `contracts/*.contract.json`
  with effect handlers (`MemFsSandbox`, `DenyNet`).
- Incremental cache: `0001.txt:183-186` proposes definition-addressed
  invalidation for `last-gate.json`.
- Blood command-line accelerators: `0001.txt:170-175` proposes `bjq`, `bgrep`,
  `bfd`, and `bawk` in `harness.sh`, `preflight.sh`, and `doc-budget.sh`.
- Bounded model checking: `0001.txt:188-191` proposes Blood `verify` for the
  `session-guard.sh` state machine.

## Reconciliation matrix

| Transcript concept | Real JEF owner (file:line) | Decision | Reason and next step |
| --- | --- | --- | --- |
| Fast kernel | `scripts/harness.sh:276-286` runs `lint`, `test-hygiene`, `test-patterns`, `check-placeholders`, and (unless `--fast`) `test-dashboard`; `--json` emits `{ts,rev,passed,failed,gates[]}` (`harness.sh:13`, `harness.sh:345`); `scripts/gate-bound.py:33-34,98-104` measures per-gate deadlines; `data/observability/last-gate.json` is a run verdict (`harness.sh:331`). | Adapt (already owned) | Keep `scripts/harness.sh` as the fast path. Do not add a second kernel. Note: `last-gate.json` is a timestamp/verdict marker, not a content-hash proof cache. |
| Cold slow kernel | `scripts/session-guard.sh:280-305` only writes the handoff brief and requires `--session ID` (`session-guard.sh:282-284`); `scripts/handoff-brief.sh` produces the redacted brief; `scripts/handoff-validate.py:115-149` checks handoff schema + Secure Hash Algorithm 256-bit (SHA-256); `scripts/hardening-gate.sh` runs review/evidence/handoff/guard; `scripts/closeout-gate.py:126-243` checks root/built/served/gates/retest/tracked/citations; `scripts/cold-check.py` is the new read-only cache-bypassed recheck (13/13 offline self-test checks, isolated temp state, ignores `last-gate.json`). | Adapt: implemented `scripts/cold-check.py` | The wrapper leaves `session-guard.sh --handoff` untouched and adds the cold path as a separate tool: default checks (scan-constraints, source-guard, capabilities live, handoff-validate, next-hole self-test) or `--full` gates, with per-check timeout and `--json`. It records no state in the repo. |
| `requires` preconditions | `scripts/preflight.sh:156-167` checks last-gate state, `:175-196` balance, `:202-218` model policy, `:240-247` context budget, `:265-274` clipboard, `:277-288` guard health, `:295-305` the tool-call ratchet. `scripts/models.py` and `scripts/models.policy.json` own the model verdict. `scripts/doc-budget.sh` is a gate in `commit-ready.sh:70`, `test-hygiene.sh:1504-1513`, and `verify-tier-budget.sh:101-107`, not in `preflight.sh`. | Adapt (already owned); reject new schema | Imperative fail-closed checks already exist. A declarative `contracts.schema.json` would duplicate them, drift, and need `jsonschema` (absent). |
| `ensures` postconditions | `.opencode/plugins/blacklist-guard.js:1-31,148-179` rewrites/blocks the agent's own bash calls at execution; `scripts/scan-constraints.py:53-60,107-120,274-303` classifies shell code/string/comment for `scripts/*.sh`; `scripts/test-hygiene.sh:89-93,406-414,758-770` runs the static scan, guard self-test, and live capability gate; `scripts/tool-call-contract-gate.py:7-22,130-175` is the per-session new-hits ratchet; `scripts/audit-tool-calls.py` is the report; `scripts/closeout-gate.py` is the completion gate. | Adapt (already owned); reject new schema | Existing enforcement covers runtime, static, session, and completion layers. `scan-constraints.py` scans configured file globs (default `scripts/*.sh`), not `git diff` or untracked files repo-wide; do not claim diff-level coverage. |
| Typed `?` holes / single-hole loop | `scripts/harness.sh --json` emits `gates[]`; `scripts/answer-audit.py:101-154` emits structured findings in `--json`; `scripts/audit-tool-calls.py:205-211` emits JSON; `scripts/issue-solutions.py` pairs error signatures with proven follow-up commands; `scripts/next-action.sh` prints the next durable unit; `scripts/choice-gate.py:1-27` is the bounded menu; `scripts/session-health.mjs` reports risks; `scripts/capabilities.mjs:10-18,67-75` reports DEGRADED/MISSING; `scripts/next-hole.py` is the new read-only projector over these JSON shapes (20/20 offline self-test checks, `--self-test`). | Adapt: implemented `scripts/next-hole.py` | The projector normalizes harness gates, answer-audit findings, tool-call counts, and capability status into one deterministic `active_hole` + `remaining` count; it adds no gate behavior, writes nothing, and leaves `next-action.sh`/`choice-gate.py` as the durable queue and menu owners. |
| Linear `HANDOFF.md` / single consumption | `scripts/session-guard.sh:280-305` writes and credits the brief; `scripts/handoff-brief.sh` redacts and leak-checks; `scripts/handoff-validate.py:89-149` records per-file SHA-256 in `data/observability/handoff.json`; `scripts/loop-lock.sh:8-24,130-149` is the single-writer time-to-live (TTL) lease; `scripts/loop-state.sh:3-15,58-91` checkpoints the dev-loop segment; `scripts/durable-run.sh` is the step store. | Adapt (existing controls); reject consumed-handoff log now | Existing controls already separate writers and validate the newest handoff. A new `.state/consumed-handoffs.log` adds state and does not map cleanly to the branch/PR flow; defer. |
| Blood `needs`/`provide` effects | `.opencode/plugins/blacklist-guard.js` is the runtime capability bound; `scripts/capabilities.json` + `scripts/capabilities.mjs` track implementation/registration/test/evidence; `scripts/sandbox-detect.sh` downgrades host-only checks; `scripts/browser_bench.py` selects a browser driver by benchmark; `bwrap` and `unshare` exist and `unshare --user --net true` returned exit 0 at 2026-12-28T22:00Z. | Reject new contracts layer and blanket sandbox now | `bwrap` and `unshare` are present, but wrapping the gate or the model call changes existing behavior; the transcript itself records that `--unshare-net` blocks the model Application Programming Interface (API) (`0002.txt:3765`). Defer any sandbox spike. |
| Definition-addressed incremental cache | `data/observability/last-gate.json` is whole-run; `data/observability/gate-timings.json` + `scripts/gate-bound.py` cache timing samples; `data/observability/docs.json` (`doc-budget.sh:91-101,129-135`) caches the documentation corpus hash; `data/observability/handoff.json` caches handoff hashes; `scripts/gate-cache.py` is the new dependency-digest verdict cache (23/23 offline self-test checks) wired into `scripts/harness.sh --incremental`. | Reject Blood CLI drop-ins; adapt implemented `scripts/gate-cache.py` | `blood`, `bjq`, `bgrep`, `bfd`, `bawk` are absent; `jq` is present and `rg` is absent. Measured gate time justifies caching the static `lint` gate (host samples in `data/observability/gate-timings.json`: p95 above 180 s; a plain run measured 200 s at 2026-12-28T23:06Z). The cache key hashes the gate script, declared dependency globs, and tool stat state; a prior PASS is reused only on an exact digest match, and any miss, corrupt cache, unknown gate, or non-cacheable gate fails closed. Live-state gates (`test-hygiene`, `test-patterns`, `check-placeholders`, `test-dashboard`) are deliberately not cacheable because a file digest cannot prove their database/UI inputs unchanged. |
| Blood `verify` model checker | No current owner; `scripts/loop-lock.sh` and `scripts/loop-state.sh` provide crash-safe lease/checkpoint behavior, and `scripts/closeout-gate.py` checks completion evidence. | Reject | `blood` is absent and pre-alpha. Current tests are behavioral; a finite-state model needs a new tool and a real invariant specification. |
| Skill layout (`AGENTS.md`, `.opencode/skill/`) | `.opencode/skills/<id>/SKILL.md` already exists for 11 skills, including `jev-harness`; `doc-budget.sh:35-37` charges auto-loaded skills to tier 1. `AGENTS.md` and `.opencode/skill/` are absent. | Reject new skill file now | The corrected layout is already in use (`0001.txt:129`). Editing `jev-harness/SKILL.md` or adding `AGENTS.md` spends tier-1 headroom (856 tokens measured at 22:00Z). |

## Path and name collisions

The transcript drafts root-level files that collide by name or role with the
existing `scripts/` owners. Measured at 2026-12-28T22:00Z: `harness.sh`,
`session-guard.sh`, `scan-constraints.py`, `turn-sandbox.sh`,
`test-contracts.sh`, `schemas/`, `contracts/`, and `.state/` are absent at the
repository root; `scripts/harness.sh`, `scripts/session-guard.sh`, and
`scripts/scan-constraints.py` already exist.

- Pasted root drafts (`./harness.sh`, `./session-guard.sh`,
  `./scan-constraints.py`) would sit beside, not replace, `scripts/` owners and
  break the repo convention `./scripts/<tool>.sh`.
- The transcript also rewrites existing tools in place
  (`0002.txt:1360` lists patched `session-guard.sh`, `scan-constraints.py`,
  `harness.sh`, and `schemas/contracts.schema.json`) and creates `.state/`,
  `schemas/`, `contracts/contracts/verifier.sha256` (`0002.txt:1313`,
  `0002.txt:574`). Applying those drafts would modify gates that are already
  shipped and validated.
- `.opencode/skills/jev-harness/SKILL.md` already exists; the transcript's
  `0002.txt:800` skill rewrite targets a tier-1 auto-loaded file.
- `docs/HANDOFF-2026-12-28-rattle-antt-blood.md` already records the collision
  analysis; this record supersedes its open reconciliation item.

## Absent or surprising dependencies

Measured 2026-12-28T22:00Z with `command -v`:

- Present: `jq`, `shellcheck`, `node`, `python3`, `bwrap`, `unshare`,
  `sqlite3`, `git`, `sha256sum`.
- Absent: `blood`, `bjq`, `bgrep`, `bfd`, `bawk`, `rg`, and Python
  `jsonschema` (`ModuleNotFoundError: No module named 'jsonschema'`).
- `unshare --user --net true` returned exit 0, so the namespace probe works;
  that does not make the transcript's drafts safe to paste.

## Corrections to the transcript premises

1. `last-gate.json` has `{ts,passed,failed,failed_gates,state}`; it has no file
   or dependency hashes (`data/observability/last-gate.json` at 22:00Z).
2. `session-guard.sh --handoff` does not run a cold audit; it generates a brief
   and requires `--session ID` (`scripts/session-guard.sh:280-284`).
3. `preflight.sh` does not execute `doc-budget.sh`; the budget is gated in
   `commit-ready.sh`, `test-hygiene.sh`, and `verify-tier-budget.sh`.
4. `scan-constraints.py` scans directories/globs, not git changesets.
5. The transcript's tests were not executed in this pass; script success
   strings in the notes are not proof (`0002.txt:1317` and `0002.txt:2170`
   only propose running them).

## What will fail

- Running `scripts/session-guard.sh --handoff` without `--session ID` exits 2
  (`session-guard.sh:282-284`).
- Adding tier-1 prose or editing `.opencode/skills/jev-harness/SKILL.md` risks
  `doc-budget.sh --fail` because headroom is 856 tokens (34,144/35,000).
- Pasting the transcript's contracts schema fails strict validation without
  `jsonschema`, and its `DenyNet`/`MemFsSandbox` labels do not enforce anything
  on their own (`0002.txt:531`).
- Pasting root drafts creates duplicate/unreviewed gates that do not run under
  the existing `./scripts/harness.sh` path.
- Expecting `harness.sh --incremental` to skip `test-hygiene`, `test-patterns`,
  `check-placeholders`, or `test-dashboard` fails by design: `gate-cache.py`
  refuses those live-state gates (exit 2), so only the static `lint` gate can
  be served from a cached PASS. Passing `--incremental` without a prior
  recorded PASS simply runs `lint` and records it.

## Slice decision

Three additive slices are implemented and pass their offline fixtures:
`scripts/next-hole.py` (20/20 self-test checks) projects the existing
`harness.sh`, `answer-audit.py`, `audit-tool-calls.py`, and `capabilities.mjs`
JSON into one deterministic active hole; `scripts/cold-check.py` (13/13
self-test checks) runs cache-bypassed offline checks with all tool state in a
temporary directory and ignores `last-gate.json`; `scripts/gate-cache.py`
(23/23 self-test checks) implements per-gate definition-addressed invalidation
and is wired into `harness.sh --incremental` (opt-in, default off). The
gate-cache self-test covers deterministic keys, pass recording, dependency
add/change/remove invalidation, unrelated-file tolerance, failure and corrupt
cache fail-closed behavior, state isolation, tool-state changes, refusal of
live-state gates, and a fixture `harness.sh --fast --incremental` run proving
that unchanged `lint` is skipped while live-state gates still run. All three
are documented in `scripts/README.txt` and `scripts/tools.json`, and all three
self-tests are registered in `test-hygiene.sh`; default harness behavior is
unchanged unless `--incremental` is passed.

## Outstanding

- Done: committed the handoff docs, this record, `scripts/next-hole.py`,
  `scripts/cold-check.py`, `scripts/gate-cache.py`, the opt-in
  `harness.sh --incremental` hook, and their catalog/self-test wiring (dirty
  foil handoff excluded). The earlier gate baseline was refreshed
  2026-12-28T22:50Z at `19f155c` (4 pass / 0 fail: lint 583/0, test-hygiene
  158/0, test-patterns 6/0, check-placeholders PASS). A verification run after
  adding gate-cache passed 4 / 0 at 2026-12-28T23:06Z with lint 584/0 and
  test-hygiene 159/0 (the extra check is the gate-cache self-test), and the
  committed baseline at `c70cd67` passed 4 / 0 at 2026-12-28T23:17Z with the
  same lint 584/0 and test-hygiene 159/0 counts.
- Not done: the remaining deferred ideas (sandbox wrapper, consumed-handoff
  log, Blood `verify` model checker) stay rejected or deferred as recorded
  above; none is needed for this slice.
- Worth keeping: the existing four-layer enforcement (runtime guard, static
  scan, session ratchet, completion gate) and the tier-1 budget discipline; do
  not replace them with declarative duplicates.
- Unresolved: the dirty `docs/HANDOFF-2026-12-25-foil-live-audit.md` remains
  untouched and must be landed or discarded separately.
- CI follow-up (2026-12-28): `.github/workflows/response-gate.yml` now runs the
  `gate-cache.py`, `gate-timings-report.py`, `next-hole.py`, and `cold-check.py`
  self-tests and fails the job when `doc-budget.sh --json` reports `over` above
  0. This wires the incremental-cache guard, the timing monitor, and the
  documentation headroom guard into the existing offline GitHub Actions gate.
  The committed baseline at `326a1a5` passed 4 / 0 at 2026-12-29T00:03Z (lint
  584/0, test-hygiene 159/0), and the timing-report slice baseline at `68f3e37`
  passed 4 / 0 at 2026-12-29T00:21Z (lint 585/0, test-hygiene 160/0).
- Timing monitor (2026-12-28): `scripts/gate-timings-report.py` reads
  `data/observability/gate-timings.json` and prints per-gate, per-environment
  sample count, min, p50, p95, max, and mean (10/10 self-test checks). The
  current host p95 is lint 252 s, test-hygiene 303 s, test-dashboard 162 s; if
  lint stops being the slow cacheable gate, revisit the cache decision. The
  report is read-only and writes nothing.

## Verification

Run these after any edit to this record:

    python3 scripts/answer-audit.py --text docs/RATTLE-ANTT-BLOOD-RECONCILIATION-2026-12-28.md --strict --require-telemetry
    python3 scripts/gate-cache.py --self-test
    bash scripts/doc-budget.sh --json
    python3 scripts/handoff-validate.py --check

Expected: answer-audit exit 0 with 0 findings; doc-budget `over:0`; handoff
validation PASS on the newest handoff (this record is tier 2 and does not
replace the handoff).

Evidence captured 2026-12-28T22:00Z:

```text
[2026-12-28T22:00Z] $ ./scripts/preflight.sh --json
{"ready":1,"critical":0,"warn":0,"min_balance":"1.00"}
[2026-12-28T22:00Z] exit=0

[2026-12-28T22:00Z] $ bash scripts/doc-budget.sh --json
{"tier1_tokens":34144,"tier2_tokens":101692,"total_bytes":543361,"total_tokens":135836,"budget":35000,"over":0,"hash":"c2140bc398b5a347308e74128258eacbef381ed3151aea12ccf437f9eacdb0fd","changed":0}
[2026-12-28T22:00Z] exit=0

[2026-12-28T22:00Z] $ python3 scripts/answer-audit.py --text docs/RATTLE-ANTT-BLOOD-RECONCILIATION-2026-12-28.md --strict --require-telemetry
# answer-audit: 0 finding(s), audit_mode=true
[2026-12-28T22:00Z] exit=0

[2026-12-28T22:00Z] $ python3 scripts/handoff-validate.py --check
handoff-validate: PASS docs/HANDOFF-2026-12-28-answer-audit.md (34 file(s))
[2026-12-28T22:00Z] exit=0

[2026-12-28T22:02Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261228T220209Z","rev":"17ef785","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 581 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 156 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-28T22:02Z] exit=0

[2026-12-28T22:18Z] $ python3 scripts/next-hole.py --self-test
next-hole.py self-test PASS (20/20)
[2026-12-28T22:18Z] exit=0

[2026-12-28T22:22Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261228T222222Z","rev":"05b27e5","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 582 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 157 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-28T22:22Z] exit=0

[2026-12-28T22:48Z] $ python3 scripts/cold-check.py --self-test
cold-check.py self-test PASS (13/13)
[2026-12-28T22:48Z] exit=0

[2026-12-28T23:06Z] $ python3 scripts/gate-cache.py --self-test
gate-cache.py self-test PASS (23/23)
[2026-12-28T23:06Z] exit=0

[2026-12-29T00:21Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261229T002158Z","rev":"68f3e37","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 585 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 160 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-29T00:21Z] exit=0

[2026-12-29T00:45Z] $ python3 scripts/gate-timings-report.py --self-test
gate-timings-report.py self-test PASS (10/10)
[2026-12-29T00:45Z] exit=0

[2026-12-29T00:45Z] $ python3 scripts/gate-timings-report.py
gate                 env         n   min_s   p50_s   p95_s   max_s  mean_s
check-placeholders   host       30     1.0     2.0    17.0    20.0     4.3
lint                 host       30     1.0   176.0   252.0   259.0   164.0
test-dashboard       host        7   131.0   141.0   162.0   162.0   142.9
test-hygiene         host       30     0.0   229.0   303.0   320.0   190.6
test-patterns        host       30     1.0     9.0    13.0    14.0     8.4
[2026-12-29T00:45Z] exit=0

[2026-12-29T00:03Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261229T000317Z","rev":"326a1a5","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 584 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 159 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-29T00:03Z] exit=0

[2026-12-28T23:35Z] $ python3 scripts/gate-cache.py --self-test && python3 scripts/next-hole.py --self-test && python3 scripts/cold-check.py --self-test
gate-cache.py self-test PASS (23/23)
next-hole.py self-test PASS (20/20)
cold-check.py self-test PASS (13/13)
[2026-12-28T23:35Z] exit=0

[2026-12-28T23:35Z] $ bash scripts/doc-budget.sh --json
{"tier1_tokens":34144,"tier2_tokens":102127,"total_bytes":545102,"total_tokens":136271,"budget":35000,"over":0,"hash":"271089c645fac8b94ac41b5e55a3050e3819f053bdddb9d60f824d79fef4fc58","changed":0}
[2026-12-28T23:35Z] exit=0

[2026-12-28T23:17Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261228T231702Z","rev":"c70cd67","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 584 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 159 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-28T23:17Z] exit=0

[2026-12-28T23:06Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261228T230655Z","rev":"0ce8311","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 584 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 159 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-28T23:06Z] exit=0

[2026-12-28T22:50Z] $ GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json
{"ts":"20261228T225015Z","rev":"19f155c","passed":4,"failed":0,"end":true,"gates":[{"name":"lint","rc":0,"result":"=== lint result: 583 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-hygiene","rc":0,"result":"=== result: 158 pass, 0 fail, 0 skip ===","bound":600,"timed_out":false},{"name":"test-patterns","rc":0,"result":"=== result: 6 pass, 0 fail ===","bound":600,"timed_out":false},{"name":"check-placeholders","rc":0,"result":"=== result: PASS check-placeholders","bound":600,"timed_out":false}]}
[2026-12-28T22:50Z] exit=0
```
