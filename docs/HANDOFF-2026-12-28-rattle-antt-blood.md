# HANDOFF — Rattle/AnTT + Blood design review and answer audit (2026-12-28)

## TL;DR (TL, DR - Too Long; Didn't Read)

Plain terms: the notes in `~/Documents/rattle-antt-blood/notes/` record a long
design conversation about borrowing Rattle/AnTT proof-discipline and Blood
effect/incremental-cache ideas for the Jev Engineering Framework (JEF) harness.
No code from that conversation exists in this repository. The real repository
already has the gate layer under `scripts/`; the transcripts propose colliding
root-level filenames, missing binaries, and untested drafts.

Measured state at 2026-12-28T21:39Z: branch `feat/rtk-oss`, commit `17ef785`,
one unrelated dirty file `docs/HANDOFF-2026-12-25-foil-live-audit.md`, and
`last-gate.json` restored to `4 pass / 0 fail @20261224T192739Z`. The last
recorded gate is 17 commits behind the current commit. Tier-1 documentation is 34,062 of
35,000 tokens (938 tokens headroom), so new durable docs should stay in
tier-2 `docs/` unless tier-1 is explicitly trimmed.

This session's probe added tool-call-contract hits; preflight reported `ready:0`
after the probe. Hand off before paid work, re-check `preflight.sh`, and then
write a reconciliation record before implementing any slice.

## Answers checked

Measured 2026-12-28T21:29Z through 21:39Z:

- `rattle-antt-blood_0002.txt`: 268,443 bytes, 6,586 lines, mtime 13:25 -0500;
  it extends `0001` (20,305 bytes, 207 lines) with the design conversation.
- `~/Documents/rattle-antt-blood/repo/` is empty.
- Git: `feat/rtk-oss` at `17ef785`; 0 commits ahead of `origin/feat/rtk-oss`,
  57 ahead of `origin/main`; the dirty file is unrelated foil-audit documentation.
- No root `harness.sh`, `session-guard.sh`, `scan-constraints.py`,
  `turn-sandbox.sh`, `test-contracts.sh`, `schemas/`, `contracts/`, or `.state/`
  exists. Existing equivalents live under `scripts/` with different interfaces.
- Dependencies: `jq`, `shellcheck`, `node`, `python3`, `bwrap`, and `unshare`
  exist; `unshare --user --net true` exits 0; `blood`, `bjq`, `bgrep`, `bfd`,
  `bawk`, and Python `jsonschema` are absent.
- Official references checked: Rattle/AnTT READMEs (research preview, contracts,
  two kernels, fresh-cache slow recheck, build costs, no guarantees for
  unproved builds) at <https://github.com/anthropics/rattle>, the Blood
  repository readme and issue #2184 (early pre-alpha, `needs`/`provide`,
  incremental cache, effect-polymorphism limits) at
  <https://github.com/anomalyco/blood>, OpenCode skills documentation
  (`.opencode/skills/<id>/SKILL.md`, path-derived IDs), and public Hacker
  News/GitHub discussion; repo source
  <https://github.com/swipswaps/opencode-deepseek-jev>.
- Correction: the prior answer did not measure the proposed skill's token
  delta, so do not claim it breaches the tier-1 budget without that
  measurement.
- Correction: no execution output appears in the notes, but the transcript's
  tests were not run here; a literal success message in a script is not proof
  of a passing run.

## What changed

- No source files or transcript drafts were added or edited.
- A probe of `scripts/harness.sh --fast --json` exceeded a 180-second tool limit
  and wrote an aborted last-gate state; `lint.log` showed lint itself completed
  with 581 pass, 0 fail, 0 skip (slowest check about 118 seconds). Restored
  `data/observability/last-gate.json` to the prior complete marker.
- The observability ledger retains the probe's `GATE_ABORT` event.
- Existing dirty file `docs/HANDOFF-2026-12-25-foil-live-audit.md` was left
  untouched.
- This handoff document and the corresponding `HANDOFF.md` pointer are the only
  new documentation edits.

## Outstanding work

1. Hand off this session because `preflight.sh` reports the tool-call-contract
   new-hits stop; in a fresh session confirm `ready:1, critical:0` before any
   paid work.
2. Write a tier-2 reconciliation record mapping each transcript concept
   (fast/slow kernel, `requires`/`ensures`, `?` holes, linear handoff,
   `needs`/`provide`, incremental cache) to the actual `scripts/` owner and a
   port/adapt/reject decision. Do not paste root-level drafts or overwrite
   existing scripts.
3. If a slice is approved, implement one additively with offline fixtures first
   (for example a read-only single-hole projector or cold-cache verifier),
   using only available dependencies.
4. Refresh the real gate baseline in a fresh session:
   `GATE_TIMEOUT=600 ./scripts/harness.sh --fast --json`.
5. Keep the unrelated foil-audit dirty file out of this work; land or discard it
   separately.

## Rollback

No repository source changes were made by this review. If the restored gate
marker needs reverting to the probe state, its aborted value was
`{"ts":"20261228T213123Z","passed":0,"failed":0,"state":"aborted","gate":"lint"}`.
To remove this handoff document, delete it, remove its `HANDOFF.md` pointer, and
re-run `python3 scripts/handoff-validate.py --write` so the hash record points
to the prior newest handoff.

## Next unit

Reconcile the Rattle/AnTT and Blood design with the real JEF `scripts/`
architecture in a tier-2 plan document, then choose at most one additive,
fixture-tested slice. Acceptance: the plan names existing owners, records the
path/name collisions and missing dependencies, keeps `doc-budget.sh --json`
`over:0`, and does not modify existing gates before a spike passes.

## Caveats

- The 6,586-line transcript was sampled, not line-audited.
- The transcript's proposed tests were not executed here; code fences and a
  literal success message in the script are not proof.
- What will fail: invoking `./scripts/session-guard.sh --handoff` without
  `--session ID` exits 2; pasting root drafts collides with `scripts/` owners;
  absent `blood`/`bjq`/`bgrep`/`bfd`/`bawk`/`jsonschema` break the drafts;
  `GATE_TIMEOUT=600` under a 180-second tool limit aborts the harness.
- The recorded last gate predates 17 commits; lint alone passed during the
  probe, but the composite harness was not allowed to finish.
- Rattle/AnTT and Blood are research/pre-alpha projects; use their patterns, not
  their toolchains or cryptography guarantees.
- Current session tool-call-contract hits make `preflight.sh` fail closed until
  a fresh session or explicit resolution.

## Evidence

```text
[2026-12-28T21:53Z] $ ./scripts/preflight.sh --json
{"ready":1,"critical":0,"warn":0,"min_balance":"1.00"}
[2026-12-28T21:53Z] exit=0

[2026-12-28T21:55Z] $ bash scripts/doc-budget.sh --json
{"tier1_tokens":34144,"tier2_tokens":101692,"total_bytes":543361,"total_tokens":135836,"budget":35000,"over":0}
[2026-12-28T21:55Z] exit=0

[2026-12-28T21:55Z] $ python3 scripts/handoff-validate.py --check
handoff-validate: PASS docs/HANDOFF-2026-12-28-rattle-antt-blood.md (33 file(s))
[2026-12-28T21:55Z] exit=0
```
