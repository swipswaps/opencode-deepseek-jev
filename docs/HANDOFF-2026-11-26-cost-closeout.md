# HANDOFF — cost closeout (2026-11-26)

**State:** harness **5/0** (`GATE` closed); triage **3** unresolved (prose-actionable, edit oldString, rules kill); 5099 healthy; guard `76f0d4dd50f5…` loaded.

**Cost diagnosis**

| Driver | Measurement |
|---|---|
| Tier-1 read-first corpus | ~38,169 tokens vs 35,000 budget (**+3,169**) |
| Total corpus | 363,265 bytes / ~90,811 tokens |
| Largest docs | `README.md` ~24.8k tok, `scripts/README.txt` ~27.3k tok (tier-2/on-demand), `HANDOFF.md` 47 KB, `RULES.md` 37 KB |
| Non-flash share | 10.3%, **$4.10** (flash is the configured baseline) |
| Error retries | 441 error tool calls / 427 later paired fixes |

The session is long, so the whole context is re-priced every turn. A fresh
session with this compact handoff and the long docs on demand is the cheapest
next step; switching back to flash and keeping the cache warm is the second.

**Next actions (task)**

1. `node scripts/lineage.mjs --triage` → expect **3**; the GATE is fixed by the 5/0 pass.
2. Prose-actionable: `python3 scripts/response-gate.py` must stay 0; it archives after 7 days without a new guard event.
3. Edit oldString: read the region before editing; the guard pre-check is the evidence; 7-day window.
4. Rules kill: use `kill -TERM`/`kill -KILL`, or accept/regenerate `learned-rules` without the rule.
5. Host/policy: ACL console, branch policy, G4/G5/G6/G7, TUNNEL, AUDIT — unchanged; run `scripts/host-access-probe.sh` for the host commands.

**First commands**

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
node scripts/lineage.mjs --triage
python3 scripts/response-gate.py
```

Open `https://10.100.0.24:5099/app/#lineage`; reload after the harness so the 3 rows return.

**Cost controls**

- Read this handoff + `RULES.md` only at session start; open `README.md`/`scripts/README.txt`/`HANDOFF.md` on demand.
- Keep the flash model (`deepseek-v4.1-flash`); check non-flash share with the harness cost section.
- Run `./scripts/doc-budget.sh` and the host `./scripts/cost-bottlenecks.sh` before adding more docs.
- The detailed state remains in `docs/HANDOFF-2026-11-26-recursive-self-improvement.md` and `docs/CITATIONS.md`.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-11-26-cost-closeout.md
76530c327f2ee6fcc815eb085ceae3c218716475 2026-11-30T16:32:34-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-11-26-cost-closeout.md
42
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records the cost diagnosis: long sessions re-price the whole context every turn, so a fresh session with a compact handoff and the long docs on demand is the cheapest next step.

What will fail: the `rules kill` signature has no occurrence timestamp, so `RECENT_MS` cannot age it out; it stays unresolved until accepted or the rule is regenerated.

Source: https://www.sqlite.org/wal.html

Outstanding: the three unresolved signatures (prose-actionable, edit oldString, rules kill) and the host/policy items (ACL console, branch policy, G4/G5/G6/G7, TUNNEL, AUDIT).

Verify: `python3 scripts/answer-audit.py --text docs/HANDOFF-2026-11-26-cost-closeout.md --require-telemetry --strict`; expected exit=0.
