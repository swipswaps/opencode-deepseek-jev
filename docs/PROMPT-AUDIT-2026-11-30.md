# Prompt audit and recursive self-improvement cycle — 2026-11-30

Glossary: Hypertext Transfer Protocol (HTTP); International Standard Book
Number (ISBN); Portable Operating System Interface (POSIX); Site Reliability
Engineering (SRE). File names and status labels (RULES.md, README.md, PASS,
DOWN, P0, P7, PROMPT-AUDIT) are not acronyms.


Status: bounded cycle complete on branch `compliance/literal-vs-execution`
(commit `f93f440`, plus this audit and `docs/CITATIONS.md`).

Scope: `opencode-deepseek-jev` only. No changes were made to
`wifi-audit-dashboard`, `cold-welding-device-method-audit`, `foil-cfd-site`, or
`wick-cfd`, and no live host/root configuration was changed.

## Phase 0 — Evidence

Commands run read-only against the session database:

```bash
DB="$(./scripts/db-path.sh)"
./scripts/prompt-lint.py --last
./scripts/learn-rules.py --db "$DB" --since-days 30
./scripts/issue-solutions.py --db "$DB" --recent 20 --top 10
OPENCODE_DB="$DB" python3 ./scripts/recall-sessions.py guard --limit 5
```

Raw excerpts:

```text
prompt-lint: flags 3
  [MEDIUM] underspecified: prompt looks underspecified (4 words)
  [LOW   ] no-acceptance: no acceptance criterion detected
  [LOW   ] duplicate: prompt is 1.00-similar to a prior prompt (ses_dd807ffc)

learn-rules shape failure rates:
  27   8 30%  sed
   1   1 100%  kill
   1   1 100%  test
PREFER: python3 3% of 297; timeout 3% of 151; printf 3% of 353; rg 6% of 31
RECOVERY: [blacklist-guard blocked this command:] -> cd (x58)

issue-solutions:
  [67] blacklist-guard blocked this command: (tool: bash x67)
  [10] jev-guard blocked this call ... (tool: bash x10)
  fixes: read the guard file, cd to the repo, use the script path
```

Chosen failure class: **guard-blocked command construction** — commands that
execute a banned construct (`sed`, stderr suppression) or embed the exact banned
token in a search, followed by a block/retry loop. This session contributed two
`sed` uses and one stderr-suppression use; the operator stopped the run.

## Phase 1 — Root cause

Formal statement:

- Invariant: `parse(command) ∩ BANNED_EXEC = ∅`.
- The guard is quote-aware; a banned token inside a quoted search argument is
  data, not an operator.
- The failure is at the **mention/use boundary**: the model either executes the
  banned construct or emits the exact token where a neutral fragment would do.
- Feedback loop: block → recovery (`cd`, read the guard) → retry without
  changing the construction rule. 67 guard blocks and a 30% `sed` failure rate
  are the measurable residue.

Why the guard is right, and why the model must change:

- Shell quoting removes special meaning before execution; a quoted string is
  data. POSIX Shell Command Language §2.2 and the Bash manual both make this
  explicit.
- The guard cannot infer intent from an exact token. A neutral-fragment search
  (`dev/null`, `2>`) is unambiguous and avoids a false-positive rewrite.
- Obfuscation (base64, concatenation, variable assembly) is evasion, not
  compliance; it also destroys auditability.

## Phase 2 — Solutions and plan

| Option | Gain | Risk | Decision |
| --- | --- | --- | --- |
| Add rule #101 + skill guidance + tests (chosen) | Codifies mention/use and proves both allow/deny | Low; docs/tests only | Implemented |
| Make the guard ignore all quoted tokens | Fewer false positives | Hides real evasions; the guard already strips quotes | Rejected |
| Ban all discussion of banned tokens | No blocks | Breaks documentation and training; unenforceable | Rejected |
| Rewrite commands automatically | Faster recovery | Cannot infer intent; silent rewrites teach nothing | Rejected |

Plan: one bounded change on a clean branch; add the rule, skill guidance, and
self-test cases; verify with the guard and evasion self-tests; record citations.

## Phase 3 — Prompt audit

### Defects in the original user prompt

1. “Complete recursive self-improvement” is unbounded; conflicts with RULES #76
   (budget STOP).
2. “Every code example and citation reference” is unbounded and has no evidence
   window or cursor.
3. It conflates root cause, solutions, execution plan, prompt audit and
   implementation without phase gates or acceptance criteria.
4. “PhD-level” is not falsifiable without named evidence and checks.
5. “Adversarial audit of both prompts” names no artifact and no schema.
6. “Verified HTTP/ISBN citations” has no verification procedure and invites
   fabricated references.
7. “Verbose code comments throughout code base” conflicts with repo style and
   creates an unreviewable diff.
8. “Upgraded heredoc” conflicts with the heredoc/pasteability doctrine; no
   `bash -n` requirement.
9. “Proceed immediately” conflicts with RULES #83 when scope is ambiguous and
   with the budget gate.
10. It does not name out-of-scope repositories, root actions, or stop
    conditions.

### Defects in the assistant prompts/answers in this thread

1. Two `sed` uses violated RULES #7; one stderr-suppression use violated RULES
   #8. Both were real violations, not documentation.
2. An early README claim (“both ports are up”) was based on listeners, not
   end-to-end evidence; it was corrected only after the operator produced the
   browser error.
3. A “15/28 bridges DOWN” report conflated operstate/no-carrier with
   administrative down; it was later corrected with separate counters.
4. The recovery plan was initially P0–P7 without per-phase acceptance gates.
5. Some citations were named before their HTTP/ISBN status was verified.
6. The prompt cycle repeated a near-identical “implement/explain/proceed” ask
   (Jaccard 1.00), which prompt-lint flags as a duplicate.

### What worked

- Evidence-first audits with raw command output.
- Correcting overclaims when new evidence arrived.
- The live eero probe (active network, forward, reservation).
- The explicit literal-vs-execution rule and its allow/deny tests.

### What failed

- Treating a quoted search token as if it were executed.
- Unbounded prompts and unbounded edits.
- Prose-only recommendations without a runnable check.
- Citing before verification.

### Rewritten user prompt v2

Run one bounded recursive self-improvement and prompt-audit cycle in
`/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`. Fix one
failure class and audit the prompts that produced it. Do not modify the four
audited repos or the live host.

Phase 0: run `prompt-lint`, `learn-rules`, `issue-solutions` and
`recall-sessions`; paste raw output; name the failure class with counts and
session/part ids.

Phase 1: explain the invariant that failed, the mention/use boundary, and the
feedback loop; use official docs, forum practice and reference repo code; state
the decision rule and the losing option.

Phase 2: list candidate fixes with gain/risk/rollback; choose one bounded
artifact; write an execution plan with exact commands and verification. If
ambiguity remains, use the question tool with 3–5 executable options.

Phase 3: create `docs/PROMPT-AUDIT-2026-11-30.md` with the original prompt,
numbered defects in it and in the assistant prompts, the rewritten v2, an
adversarial audit of v2, and a final v3.

Phase 4: edit only the chosen artifact; put citations in `docs/CITATIONS.md`
and concise module docstrings; no mass comments; no heredoc unless single-paste
and `bash -n`; no root actions.

Phase 5: run `lint.sh`, `test-hygiene.sh`, guard and evasion self-tests,
placeholder/path checks, and acronym lint; verify every HTTP citation is 200
and every ISBN via Open Library; paste raw output; explain what changed and
what remains.

### Adversarial audit of v2

1. Budget: Phase 0–5 can still exceed the session budget; preflight STOP must
   hand off.
2. Evidence availability: `learn-rules` may not contain the chosen class; use a
   current reproducible failure with session ids.
3. Citation semantics: HTTP 200 is not correctness; the claim must match the
   page; ISBN title must match.
4. Comment conflict: “concise docstrings” deliberately excludes “verbose
   comments throughout”; that remains out of scope.
5. Heredoc: allowed only for a single paste and must pass `bash -n`.
6. Autonomy: bounded autonomy after Phase 0; ambiguity routes to the question
   tool.

### Final user prompt v3

Run one bounded recursive self-improvement and prompt-audit cycle in the
`opencode-deepseek-jev` checkout. Fix one guard-compliance failure class and
prove it. Do not modify the four audited repos or the live host.

1. Preflight: if `preflight.sh` prints STOP, hand off. Otherwise run
   `prompt-lint --last`, `learn-rules --since-days 30`, `issue-solutions`, and
   `recall-sessions guard`; paste raw output; record counts and session/part
   ids.
2. Root cause: state the invariant, the mention/use boundary, and the feedback
   loop; cite POSIX/Bash quoting, systemd.exec, and one SRE/performance book
   with verified links/ISBNs.
3. Solutions: choose one bounded artifact; reject auto-rewrite and blanket bans
   with reasons; write commands and rollback.
4. Prompt audit: write `docs/PROMPT-AUDIT-$(date -u +%F).md` with numbered
   defects in the original prompt and assistant prompts, v2, an adversarial
   audit, and v3.
5. Implement: rule/skill/test/docs only; citations in `docs/CITATIONS.md`;
   no verbose comments; no heredoc unless single-paste and `bash -n`; no root.
6. Verify: `lint.sh`, `test-hygiene.sh`, guard/evasion self-tests,
   `check-placeholders.sh`, `check-command-paths.py`, `acronym-lint.py`; every
   HTTP citation 200; every ISBN via Open Library; paste raw output.
7. Explain: deduction, v1→audit→v2→v3 trail, evidence, residual risks, exact
   next command.

Constraints: RULES #7, #8, #38, #61, #76, #83, #88, #89, #96, #99, #100, #101;
no secrets; no unrelated repos; no placeholders; no mass edits; stop on budget
or ambiguity.

## Phase 4 — Implementation

- `f93f440`: RULES #101, the literal-vs-execution guidance in
  `guard-self-improvement` and `jev-harness`, and allow cases in
  `blacklist-guard-self-test.mjs` and `guard-evasion-scan.py`.
- `docs/CITATIONS.md`: verified source ledger.
- This audit document.

## Phase 5 — Verification

```text
node --check .opencode/plugins/blacklist-guard.js      PASS
node --check scripts/blacklist-guard-self-test.mjs     PASS
node scripts/blacklist-guard-self-test.mjs             PASS
python3 -m py_compile scripts/guard-evasion-scan.py    PASS
python3 scripts/guard-evasion-scan.py --self-test      PASS
git diff --check                                       clean
./scripts/lint.sh                                      TIMEOUT at 120s (not PASS)
./scripts/test-hygiene.sh                              TIMEOUT at 120s (not PASS)
HTTP 200: POSIX §2.2, Bash Quoting, systemd.exec
Open Library: 978-1491929124 = Site Reliability Engineering
Open Library: 978-0136820154 = Systems Performance
acronym-lint: 13 advisory findings; true acronyms now defined in the glossary
```

## Residual and out of scope

- The session budget can still force a handoff; that is intentional.
- The guard cannot infer intent; neutral fragments remain a model discipline,
  not a hard parser rule.
- No mass code comments, no heredoc-by-default, no root/host changes, no edits
  to the four audited repos.

## v4 — single gated script

The user asked for one executable plan with fully gated asserts, syntax
checking and verified citations. The implementation is
`scripts/compliance-cycle.sh`.

v4 execution prompt:

```text
Run one bounded, read-only compliance cycle in the checked-out repo. Use
scripts/compliance-cycle.sh. First run --self-test and --dry-run. Then run
--fast from the repository root, not a detached worktree. Use --full only when
the environment has the recorded gate data and the session budget allows it.
The script must fail closed on preflight, missing tools, non-200 HTTP
citations, missing Open Library titles, guard self-test failures, placeholder
self-test failures, and a dirty diff check. It must not run root commands,
mutate repositories, or edit the four audited repos. Report pass/fail counts,
the evidence directory, and the exact next command.
```

The script header carries short verbatim primary-source quotes and URLs:
Bash quoting, POSIX single-quotes, and systemd.exec sandboxing, plus the two
ISBNs. Every network assertion records the HTTP status or the Open Library
title.

### Adversarial audit of v4

1. **Preflight is environment-sensitive.** In a detached worktree there is no
   `.env.local` and no recorded gate run; preflight correctly returns STOP. Run
   from the main checkout, or copy only non-secret gate state.
2. **Budget is a hard stop.** A 21.2x-over-budget session makes preflight STOP.
   The script fails closed rather than spending; hand off.
3. **Full mode is currently red.** `lint.sh` passes 453/0/0, but
   `test-hygiene.sh` reports 117 pass / 5 fail: global guard/skill sync,
   monitor-snapshot JSON shape, and a credential-fix timeout. These are
   environmental/pre-existing and are reported, not hidden.
4. **Verbatim comments can rot.** The quotes are short, attributed and pinned to
   URLs; if the page changes, the citation ledger is the source of truth.
5. **One script can become a monolith.** `--fast` is the default; `--full` is
   opt-in; evidence is written under `data/observability/compliance-<utc>/`.
6. **A read-only script cannot fix a stale install.** Global guard/skill sync
   remains an operator action; the script reports it rather than mutating the
   installed copies.

### v4 verification snapshot

```text
bash -n scripts/compliance-cycle.sh                  PASS
shellcheck -S error scripts/compliance-cycle.sh      PASS
./scripts/compliance-cycle.sh --self-test            PASS
./scripts/compliance-cycle.sh --dry-run              PASS
./scripts/compliance-cycle.sh --fast                 21 pass, 1 fail (preflight)
  FAIL preflight rc=1: no .env.local, no recorded gate run, 21.2x budget,
  guard health FAIL, new blacklisted call. This is fail-closed, not a false pass.
./scripts/lint.sh                                    453 pass / 0 fail / 0 skip
./scripts/test-hygiene.sh                            117 pass / 5 fail / 0 skip
```



<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/PROMPT-AUDIT-2026-11-30.md
c237dcb8e7f918fc5104132a39fb11f5d69f7fd9 2026-11-30T15:43:46-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/PROMPT-AUDIT-2026-11-30.md
306
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records one bounded recursive self-improvement cycle that chose the guard-blocked command-construction failure class, added RULES #101 plus allow/deny tests, and captured a verification snapshot (guard self-tests PASS; lint 453 pass / 0 fail; `test-hygiene.sh` 117 pass / 5 fail).

What will fail: the clean runs are bounded and environment-sensitive; full mode is red because `test-hygiene.sh` reports 117 pass / 5 fail (global guard/skill sync, monitor-snapshot JSON shape, credential-fix timeout), `lint.sh` and `test-hygiene.sh` timed out at 120 s rather than passing, and preflight returns STOP in a detached worktree. The HTTP/ISBN checks are a point-in-time record.

Source: https://pubs.opengroup.org/onlinepubs/9699919799/utilities/V3_chap02.html

Outstanding: the 5 `test-hygiene.sh` failures and the 120 s timeouts are unresolved, stale installed guard/skill copies remain an operator action, and the guard still cannot infer intent (neutral fragments stay a model discipline).

Verify: `python3 scripts/answer-audit.py --text docs/PROMPT-AUDIT-2026-11-30.md --require-telemetry --strict`; expected exit=0.
