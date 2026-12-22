# Choices guide — 2026-12-22

`scripts/choices-guide.py` is a reusable terminal walkthrough for pending
operator decisions in [`scripts/choices.json`](../scripts/choices.json). It is
the interactive, full-disclosure companion to `scripts/choice-gate.py`.

## Coverage

The guide reads the live config, so it covers all 10 current choices and any
future choice added there:

- `console-credential` — revoke/rotate or accept the old console token.
- `browser-tabs` — reload browser tabs or print URLs manually.
- `chat-db-residual` — rescan or accept historical chat-DB rows.
- `tunnel-reprobe` — probe or watch the external tunnel issue.
- `model-injection` — keep policy, red-team, or tighten.
- `gitguardian-closure` — open the GitGuardian incident and dismiss, accept the
  documented false positive, or defer; the PR #8 check is unresolved until a
  dashboard action changes it.
- `lighthouse-accounts-daemon` — collect read-only unit/coredump evidence,
  re-enable, or accept disabled.
- `darkhouse-fullscreen` — read the X11 plan, clear now, or accept recurrence.
- `f43-worktree-recovery` — run the block-device preflight, accept omitted
  worktrees, or defer.
- `backchannel-live-e2e` — run offline self-test/status, bounded live e2e, or
  defer.

## Full disclosure

Each choice screen shows the question, why the choice exists, recommendation,
current guide status, choice-gate status, and every option with:

- label, kind, auto flag, and risk classification;
- exact command lines (clearly marked **NOT run by this guide**);
- read-only preconditions and any blocked reason;
- manual verification command(s);
- recorded selection, note, verification exit code, and the exact
  `choice-gate.py --apply` sync command once answered.

Risk labels are `decision-only` (no command), `command-review` (operator runs
manually), and `changes-state` (write/open/apply command; never auto-run).

## Safety contract

- The guide **never executes action commands or verify commands**.
- It only probes configured `precondition` guard commands (read-only guards
  already used by choice-gate) before recording an option.
- A failed precondition blocks recording and keeps the previous answer.
- The interactive flow asks for explicit `y` before saving an answer.
- Manual verification is recorded with `--record-exit`; the guide never
  fabricates success or runs the verify command.
- Guide state is separate from choice-gate state. After answering, copy the
  printed `./scripts/choice-gate.py --apply <choice>=<option>` command to sync
  the shared `data/observability/choices.json` state when appropriate.

## Usage

```bash
python3 scripts/choices-guide.py --self-test
python3 scripts/choices-guide.py --list
python3 scripts/choices-guide.py --list --json
python3 scripts/choices-guide.py --choice lighthouse-accounts-daemon
python3 scripts/choices-guide.py                # interactive on a TTY
python3 scripts/choices-guide.py --interactive
python3 scripts/choices-guide.py --answer lighthouse-accounts-daemon=diagnose \
  --note "collect read-only evidence first"
# operator runs printed verify command manually, then:
python3 scripts/choices-guide.py --record-exit lighthouse-accounts-daemon=0
```

No prompts run when stdin is not a TTY unless `--interactive` is passed.

## Persisted state

Default: `data/observability/choices-guide.json` (runtime data, ignored by git).
Override with `--state PATH`.

- `choices.<id>`: `selected`, `label`, `kind`, `risk`, `status`,
  `decision_at`, `note`, `commands`, `verify`, `verify_rc`, `precondition`.
- `history[]`: timestamped answer/blocked/record-exit actions with rc and note.
- `sessions[]`: mode and process `exit_code` (interactive quit/completed,
  noninteractive answer, record-exit).
- `updated`: last state write timestamp.

Statuses: `open`, `action-pending`, `accepted`, `deferred`, `verified`,
`verify-failed`.

## Exit codes

- `0`: list/choice/answer/verify-exit 0, or interactive quit/completion.
- `1`: blocked answer, invalid answer, or recorded nonzero verify exit.
- `2`: usage or unreadable choices config.

Example measured self-test:

```text
[2026-12-22T20:44:00Z] $ python3 scripts/choices-guide.py --self-test
choices-guide: self-test PASS (disclosure + no action run + blocked guard + state + exit codes)
[2026-12-22T20:44:01Z] exit=0
```
