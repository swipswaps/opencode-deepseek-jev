# Tool + UX audit from the chat store

Read-only audit of the OpenCode store
(`~/.local/share/opencode/opencode.db`, opened `mode=ro`; 58,991 parts,
106 sessions). "Repo-scoped" means sessions whose `directory` is `/workspace`
or this repo's host paths (33,917 parts). The mesh/ops sessions live in the
same store but are a different repo.

## What the agent actually uses

| tool | calls |
|---|---|
| `bash` | 8,114 |
| `edit` | 3,145 |
| `read` | 1,756 |
| `todowrite` | 674 |
| `write` | 449 |
| `grep` | 125 |
| `webfetch` / `websearch` | 93 / 48 |
| `question` | 76 |
| MCP `repo-tools` | 10 |

The durable loop's own tools (`next-action`, `loop-state`, `auto-handoff`,
`issue-bridge`) are recent and therefore rare in the history; that is expected,
not evidence they are unused.

## Scripts named in chat but absent here

Almost every `scripts/*` with **NO-FILE** belongs to the peer/ops repo
(`proxmox-dual-plane-mesh`) or an older host layout — do **not** add them here:

    mesh*.sh, mesh-*.py, wifi-audit.sh, eero-forward.py, cloudflare-dns.sh,
    duckdns-update.sh, hostinger-*.sh, net-path.sh, roam-test.sh,
    rotate-ssh-ca.sh, nm-50-mesh-recover.sh

The two local-looking names are renames/archives:

- `scripts/check_constraints.sh` -> `scripts/scan-constraints.py` (live)
- `scripts/archive/one-shot/push_notes_v18.sh` (one-shot, not tracked here)

`rotate-ssh-ca.sh` remains peer/mesh-only; this repo's live signer is
`scripts/host-cert-sign.sh` (the CA key stays on the host).

## Suggested-but-deferred UX/a11y work (now partly closed)

Mentions in repo-scoped text: `keyboard` 132, `contrast` 33, `APG` 26,
`a11y` 21, `accessib` 19, `WCAG` 16, `reduced-motion` 7, `axe` 2. A prior
session explicitly split out "Lighthouse/axe/clinic" and deferred
"screen-reader certification, reduced-motion, contrast redesign,
treemap/sankey keyboard inspection".

| Item | Status now |
|---|---|
| Deterministic WCAG basics (names, landmarks, heading order, focus, contrast) | **done** — `scripts/a11y-audit.mjs`, gated by `test-dashboard.sh` |
| Gantt drill rectangles: keyboard + accessible name | **done** — Enter/Space + `aria-label` |
| Reduced motion | **N/A by measurement** — no motion CSS; the audit fails if one is added without a guard |
| Treemap/sankey keyboard inspection | **done** — marks are focusable with `aria-label`; Enter/Space shows the same tooltip; the table twins stay; `test-dashboard.sh` asserts the contract |
| Screen-reader certification / axe / Lighthouse | **host-only** — needs a browser; keep as a periodic host audit, do not add to the container |

## Tools the census says are missing (decision, not a bug)

`tool-census.sh` (offline, re-run 2026-12-23) reports missing:
`strands-decider`, `ollama`, `llama.cpp`, `nimble`, Python `browser_use`, and
Python `playwright`; Playwright browsers are present
(`chromium-1260`, `chromium_headless_shell-1260`, `ffmpeg-1013`).
Decision: the browser stack stays **host-only** (`panels-tour.py`,
`ux-test.py`, `ux-audit.py`); no heavy browser/model runtime is added to the
served container. `nimble` is commercial and not wanted for localhost work.

## Catalog state

- `scripts/tools.json`: **226** entries (recounted 2026-12-23; was 159 on
  2026-11-11). `test-hygiene.sh` enforces that every tracked top-level script
  is documented, so the catalog cannot silently drift.
- `scripts/` top-level: **340 tracked entries (326 script files)** on
  2026-12-23 (was 151).
- `capabilities.mjs`: **15 GREEN / 0 DEGRADED / 0 MISSING** at its last run
  (the E1 gate; re-run `./scripts/capabilities.mjs` on the host for live state).

## Recommended order

1. ~~Run `panels-tour.py` on the host and commit the media (PR-02).~~ Done
   2026-10-19: six panels + a 717 KiB tour.
2. Arm the durable agents on the host (`durable-agents.sh --install`, PR-03).
3. Wire README media-existence into `test-hygiene.sh` (cheap, prevents rot).
4. Decide whether to add per-mark keyboard activation for treemap/sankey
   (usability), or accept the table twins as the accessible path.
5. If a browser is available on the host, run axe/Lighthouse as a periodic,
   non-blocking audit; do not make a network browser a container gate.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/plans/TOOL-AUDIT.md
caac758b026c19551b104ff06a952bd1aa36ef6b 2026-11-10T19:53:06-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/plans/TOOL-AUDIT.md
81
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records a read-only census of 58,991 parts across 106 sessions showing which agent tools are actually used (bash 8,114; edit 3,145) and which script and UX gaps are real rather than peer-repo noise.

What will fail: this is a point-in-time snapshot, so the low counts for the durable-loop tools are expected from recency rather than disuse; the host-only work (axe/Lighthouse and screen-reader certification, durable agents) is not done in the container.

Source: https://www.w3.org/WAI/WCAG22/quickref/

Outstanding: arm the durable agents on the host (`durable-agents.sh --install`), wire README media-existence into `test-hygiene.sh`, decide on per-mark keyboard activation for treemap/sankey, and run axe/Lighthouse as a periodic host audit.

Verify: `python3 scripts/answer-audit.py --text docs/plans/TOOL-AUDIT.md --require-telemetry --strict`; expected exit=0.
