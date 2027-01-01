# HANDOFF - System/Evidence close-out verification and DB-to-Obsidian reliance pattern (2026-12-24)

## TL;DR

Plain terms: the `:5099` dashboard's System and Incident Evidence repairs from 2026-12-23 still hold. A fresh session re-verified them end-to-end (chat-log database + OCR + live audit + bounded API probe): no new local defect was found. One thing did improve since that handoff — Fedora 45 read-only auto-mount is now configured and mounted — and one tool was added so this checks stays cheap: `scripts/dashboard-api-probe.py` (commit `dcf0590`). The remaining work is small and mostly operator-optional, listed below in the two senses of "outstanding": still-unresolved items, and verified-strong things to preserve.

## Answers checked

Measured 2026-12-24 (this session `ses_d582599e0ffegejFGJjbtCVkkj`, read-only unless noted):

- Orientation: HEAD `dcf0590` on `feat/rtk-oss` (1 ahead of `origin/feat/rtk-oss`; 33 ahead of `origin/main`, do not push/merge without explicit instruction). `harness.sh --fast` 4 pass / 0 fail twice (`20261224T120937Z`, `20261224T122605Z`). `doc-budget.sh --fail` exit 0: tier-1 34,821 / 35,000 tokens (179 headroom). `token-audit.py --self-test` PASS.
- Chat-log evidence: `data/opencode/opencode.db` (3,172,339,712 bytes) queried read-only (`file:...?mode=ro`). Session `ses_d5ca6ffb5ffeJW7n48r4t1QNri` references pre-fix shots `logs/ux-closeout/sys-evi-2026-12-23/{system,evidence}.png`; session `ses_d5a9d7a20ffedg3KH0BY8XTstf` references 23 ux-closeout files including post-fix `sys-evi-2026-12-24-fixed/` and computer-use `cua-2026-12-23/`. All referenced files exist.
- OCR (`node scripts/ocr-tesseractjs.mjs <png> eng`): pre-fix shots contain `helper unavailable` (system) and `0 actionable clusters` (evidence). Post-fix and computer-use shots contain none of: `helper unavailable`, `No log/database errors`, `Preferred minimum I/O size`, `Dependency failed for xdg-desktop-portal`, `0 error signatures`, `0 actionable clusters`. Visual read of post-fix shots confirms: `725 error signatures | 12,967 occurrences`; `725 actionable clusters | 12,967 occurrences | 33 solutions`; populated evidence graph and timeline; selected signature with verified runbook.
- Live rendered check: `bash scripts/app-ux-audit.sh --views system,evidence --shots logs/ux-closeout/sys-evi-2026-12-24-closeout` → `findings: 0`, both viewports. Credential read from the web container by the script; not printed.
- Live API (`docker exec opencode-deepseek-web python3 /workspace/scripts/dashboard-api-probe.py`): `/api/incidents` 200 `clusters=729 actionable=727 noise=2 occ=12966 solutions=33`; `/api/incident-timeline` 200 `samples=1025 incidents=6 config=6`; `/api/f45/status` 200 `ok=True available=True helper=ws24-f45-storage auto={'home': True, 'root': True} mounted={'home': True, 'root': True}`. Local index files (`data/observability/error-index.json`, `incident-timeline.json`, refreshed 2026-12-24 06:02 EST) agree within hourly drift (728/726 when read from disk minutes earlier) — assert bounds, not exact counts.
- Fedora 45 host state: `mount` shows `/dev/sda3[/home00]` ro on `/mnt/f45-home` and `/dev/sda3[/root00]` ro on `/mnt/f45-root`; systemd user units `mnt-f45-home.mount`, `mnt-f45-root.mount`, `ws24-f45-storage.service` all active. Auto-mount is therefore configured now (the 2026-12-23 handoff left it 0/2 for the operator).
- Obsidian: 7 skills under `~/.config/opencode/skills/` (`obsidian-markdown`, `obsidian-bases`, `json-canvas`, `obsidian-cli`, `obsidian-headless`, `defuddle`, `knap`); `ob --version` → `0.0.14`; `obsidian vaults` → `ObsidianVault`, `test`; vault file count 3 before this close-out note.
- Served-revision label: `/api/rev` → `served=bcf6d1c head=dcf0590 stale=true`. This is cosmetic: `scripts/dashboard.mjs` is unchanged since `bcf6d1c` (`git log bcf6d1c..HEAD -- scripts/dashboard.mjs` empty), the dashboard reads `web/dist/` per request, and that build (2026-12-23 20:11) already contains the current fixes (`#8a5a00`, `#146c2e`, unavailable-state strings). A restart clears the label but ends sessions; deferred.
- Benign-line check: exact `Preferred minimum I/O size` signature clusters = 0. The one full-text hit (cluster 665) is a different, legitimate line: `Optimal transfer size ... not a multiple of preferred minimum block size`. The root-owned old log still holds 1 benign line (`/mnt/nvme/ws24-logs/kernel-capture-errors.log`, root-owned, 2026-12-20); readers filter it.
- Portal/journal: `journalctl --user -u xdg-desktop-portal.service --since '-3 hours'` → 0 `Dependency failed` lines. Aged out as predicted.
- Session budget: this verification session reached 201,150 input / 200,000 (ratio 1.01) by the end — see the UX section below. `preflight.sh` STOPs at session level (deny-listed current model; tool-call-contract new-hit); repo gates pass 4/0. Rotate to a fresh session; switch back to `opencode-go/deepseek-v4.1-flash`.

## What changed

- `dcf0590` `feat(ops): add bounded dashboard API probe for closeout checks`:
  - `scripts/dashboard-api-probe.py` (new): one compact stats line per endpoint for `/api/rev`, `/api/incidents`, `/api/incident-timeline`, `/api/f45/status`; credential from the environment, not printed; exit 2 on failure; stale served-rev printed, not fatal; offline `--self-test` (6 checks PASS).
  - `scripts/README.txt`: catalog entry. `scripts/test-hygiene.sh`: self-test wiring.
- Host/repo state outside git: close-out screenshots in `logs/ux-closeout/sys-evi-2026-12-24-closeout/` (gitignored); ledger rows `sys-evi-closeout-20261224-ux` (UX PASS) and `sys-evi-closeout-20261224-decision` (DECISION completed) in `data/observability/observability.db`; Obsidian vault note `System Evidence Closeout 2026-12-24` (see UX section). No tier-1 doc text changed except the `HANDOFF.md` pin for this document.

## Outstanding work

### Still unresolved (operator-bound or accepted — do not agent-run)

1. **Obsidian Sync/Publish login (optional):** `ob login` must be run by the account owner in their own terminal (interactive email/password/2FA). The local vault/CLI work without it. I did not prompt for credentials.
2. **Root-owned benign log line:** `/mnt/nvme/ws24-logs/kernel-capture-errors.log` still contains the harmless `Preferred minimum I/O size` line. Readers filter it (0 exact clusters), so the UI is correct; deleting/rewriting needs root and is unnecessary. Leave it, or operator-clean at leisure.
3. **Real Google Chrome absent:** `command -v google-chrome` finds only Firefox. Verification used Playwright Chromium (`app-ux-audit`) and, previously, Firefox via Cua Driver. Record the browser with each screenshot; install Chrome only if wanted.
4. **Served-rev label refresh (optional):** `./scripts/web-restart.sh` on the host clears `stale=true`. It restarts `opencode-web` and ends agent sessions — run it from your own terminal when that is acceptable, not mid-session. Functionally nothing is stale (see above).
5. **Push/merge:** branch is 1 ahead of `origin/feat/rtk-oss` and 33 ahead of `origin/main`. Per `docs/HANDOFF-2026-12-23-rtk-oss.md`, do not push without explicit instruction.
6. **Session hygiene:** this session is over budget and on a policy-denied model. Rotate to a fresh `opencode-go/deepseek-v4.1-flash` session and read this handoff + `HANDOFF.md` instead of continuing here.

### Outstanding in the other sense (verified strong — preserve, do not regress)

1. Incident views are populated end-to-end and stay current: ~729 clusters (727 actionable, 2 noise), ~12,966 occurrences, 33 solutions (14 verified), 1,025 timeline samples, 6 incidents, 6 config changes; hourly `error-index` refresh via `observability-cycle.py`; no exact benign-line false positives.
2. Both views pass the repository UI audit with 0 findings at desktop and mobile widths, with keyboard focus order clean (2026-12-23) and re-confirmed live today.
3. Fedora 45: helper active, both targets mounted read-only, auto-mount configured (now true/true); portal service active with 0 dependency failures in the last 3 hours.
4. Obsidian tooling complete and minimal-cost: 7 skills, headless CLI 0.0.14, desktop 1.16.2 behind GPU-flag launchers; skill-list overhead ~439 tokens/turn for the Obsidian subset (measured by `token-audit.py`), not a cost driver.
5. Cost guardrails in place: `scripts/token-audit.py` attribution + compaction `tail_turns=5` (`09f6110`); doc-budget enforced with 179 tokens headroom — any tier-1 addition must archive/trim first.

What will fail if an assumption breaks:

- If the hourly `error-index` task stops, counts freeze and eventually stale-date; the UI shows an explicit unavailable warning rather than zeros (verify mtimes stay <2 cycles old).
- If `ws24-f45-storage.service` stops, `/api/f45/status` 503s and the panel shows helper unavailable; mount units are systemd-user units, so a user-session logout without lingering can unmount on some setups — currently active.
- If `web/dist` is rebuilt from older src or `dashboard.mjs` changes without a restart, the served UI/API code diverges from HEAD beyond the cosmetic label; after any such change run `./scripts/web-build-restart.sh` (or `web-restart.sh`) and re-probe.
- If a session keeps reading raw transcripts/full files, it re-sends that history every turn and crosses 200k fast (this session did: 201,150). Use the reliance pattern below.

## Relying on chat-log data + Obsidian without blowing the budget (the UX problem)

Measured cause, not vibes: `opencode.db` is 3.17 GB; a long session retains megabytes of tool parts and re-sends them every turn (`cache_read` is the cumulative bill). The prior mega-session reached 2,329,419 input (11.65× budget) with 177M cache reads from 4.98 MB of retained parts; RTK saved ~267k estimated bash tokens and no Obsidian skill was ever invoked there — neither install caused the spike. This close-out session crossed 200k mainly on two full-page image reads plus large tool outputs. The parsing difficulty is therefore a **ctx-economics** problem: unbounded reads → unbounded re-sends.

Reliance pattern (use this order; stop at the cheapest layer that answers the question):

1. **Obsidian vault = curated memory (cheapest).** `/home/owner/Documents/ObsidianVault/` holds short review notes (`5099 System and Evidence Review 2026-12-23`, `Chat Log Review - ses_d5ca6ffb5ffeJW7n48r4t1QNri`, and the `System Evidence Closeout 2026-12-24` note from this pass). Read the note first; follow its links to the dated repo handoff; only then touch the DB. Write new findings back as vault notes so the next session starts from summaries, not transcripts.
2. **Bounded scripted extraction (medium).** `python3 scripts/token-audit.py [--session ID]` for cost attribution; `scripts/session-digest.sh <id>` for a ~1.5 KB deterministic digest; `scripts/dashboard-api-probe.py` (in-container) for API stats; `bash scripts/app-ux-audit.sh --views system,evidence` for rendered findings; `scripts/next-action.sh` for queue state. All print summaries, not bodies.
3. **Chat-log database = evidence of last resort (read-only, surgical).** Open `file:data/opencode/opencode.db?mode=ro`; select by `session_id` and part time; extract only the fields needed (e.g. file paths via regex over `part.data` for one session, as done here: 2,522 + 2,274 parts scanned, 23 paths kept, zero transcript text pasted). Do not dump a session, do not `--fork/--continue` a mega-session, and do not paste the transcript file.
4. **Session hygiene:** fresh session per unit; `tail_turns=5` compaction; `doc-budget.sh --fail` before any tier-1 edit (179 tokens headroom — archive first); re-check `token-audit.py` verdict before long reads; prefer OCR/grep counts over reading images (images are the most expensive turns — read at most the two decisive frames).

Operator commands for the optional residuals (run yourself, in your terminal; the agent must not): `ob login`; `./scripts/web-restart.sh` (session-ending); `git push` when/if you choose to publish `dcf0590` and the branch.

## Rollback

- Revert this close-out's only code change: `git revert dcf0590` (removes the probe, its catalog entry, and its hygiene wiring; no behavior depended on it yet).
- Prior repair rollback remains as in `docs/HANDOFF-2026-12-23-system-evidence.md` (`git revert 7c95dd1`, portal-helper uninstall commands there).
- Vault note and ledger rows are additive records; delete the note file or ledger keys if unwanted. Generated screenshots/index files can be deleted/regenerated (`scripts/maintenance/rebuild-error-index.sh`).

## Next unit

- **Objective:** fresh `deepseek-v4.1-flash` session reads this handoff + vault note; optionally run `./scripts/web-restart.sh` host-side to clear the rev label; continue the `TODO.md` queue (`TUNNEL-1 LINK` external next per `next-action.sh`).
- **Deliverable:** orientation from this document and the vault note without opening the 3.17 GB database or any transcript.
- **Evidence:** `python3 scripts/token-audit.py --self-test`; `docker exec opencode-deepseek-web python3 /workspace/scripts/dashboard-api-probe.py`; `bash scripts/app-ux-audit.sh --views system,evidence`; `./scripts/harness.sh --fast`; `./scripts/doc-budget.sh --fail`.

## Verification

```text
$ python3 scripts/dashboard-api-probe.py --self-test
PASS rev line shows stale label / incidents / timeline / f45 / healthy x2 -> result: PASS
$ docker exec opencode-deepseek-web python3 /workspace/scripts/dashboard-api-probe.py
/api/rev 200 served=bcf6d1c head=dcf0590 stale=true
/api/incidents 200 ok=True clusters=729 actionable=727 noise=2 occ=12966 solutions=33
/api/incident-timeline 200 samples=1025 incidents=6 config=6
/api/f45/status 200 ok=True available=True helper=ws24-f45-storage auto={'home': True, 'root': True} mounted={'home': True, 'root': True}
result: PASS
$ bash scripts/app-ux-audit.sh --views system,evidence
findings: 0
$ ./scripts/harness.sh --fast
gates passed: 4   gates failed: 0
```

## Verification recheck (2027-01-01T01:31Z)

Probe self-test still passes after the recovery work; see the repository at
https://github.com/swipswaps/opencode-deepseek-jev.

```text
$ python3 scripts/dashboard-api-probe.py --self-test
result: PASS
2027-01-01T01:31Z
exit=0
```
