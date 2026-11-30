# Citations

This file reconciles the lineage/UX citation ledger staged in the main working
tree with the compliance citations verified on 2026-11-30. The compliance
section was verified in this cycle; the lineage/UX section is preserved from
the staged main version and was not re-verified here.

## Compliance hardening: literal vs execution

| Claim | Source | Verification |
| --- | --- | --- |
| Shell quoting removes the special meaning of quoted characters before command execution; a quoted string is data, not an operator. | POSIX Shell Command Language, §2.2 Quoting: <https://pubs.opengroup.org/onlinepubs/9699919799/utilities/V3_chap02.html> | HTTP 200 |
| Bash performs quote removal in the same way; quoting is the mechanism that separates a literal from an operator. | GNU Bash Reference Manual, Quoting: <https://www.gnu.org/software/bash/manual/html_node/Quoting.html> | HTTP 200 |
| systemd service hardening (`ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=`, `CapabilityBoundingSet=`) is documented, testable behavior. | systemd.exec(5): <https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html> | HTTP 200 |
| Reliability/observability practice: alert on current state, keep evidence, and make failures testable. | Beyer et al., *Site Reliability Engineering*, O'Reilly, ISBN 978-1491929124 | Open Library returned title “Site Reliability Engineering” |
| Systems-performance framing for queueing/latency and measured acceptance criteria. | B. Gregg, *Systems Performance*, 2nd ed., ISBN 978-0136820154 | Open Library returned title “Systems Performance” |

## Citation ledger rules

- No citation is accepted without a verification result recorded here.
- HTTP: record the status code and the URL. A 200 is necessary, not sufficient;
  the claim still has to match the page.
- ISBN: record the Open Library title and the ISBN. Do not infer a title from
  memory.
- Never place secrets, tokens or private URLs in this file.

The operator asked for HTTP/ISBN references on the deductions, not model
memory. This file maps each claim to a source. Code paths are in this repo;
official references are HTTP; books are ISBNs.

## Chat-log database and triage

| Claim | Evidence / citation |
|---|---|
| Sessions, messages, parts, and todos are the chat-log store | `opencode.db` tables `session`, `message`, `part`, `todo`; [OpenCode docs](https://opencode.ai/docs) |
| Parts are read newest-first without a full scan | `select ... from part order by rowid desc limit 400` in `scripts/lineage.mjs`; [SQLite SELECT](https://sqlite.org/lang_select.html) |
| Chat writes are visible while the DB is open read-only | SQLite WAL mode; [SQLite WAL](https://sqlite.org/wal.html) |
| Guard failures/wins are event rows, not issues | `data/observability/guard.log`; `.opencode/plugins/blacklist-guard.js` |
| Gate/advisory state comes from the ledger | `data/observability/observability.db` table `ledger` |
| Triage groups by `source:signature`, closes on a later win, catches blocks, archives monitor/test/stale | `triageNodes()` in `scripts/lineage.mjs` |
| The 7-day window is a review policy, not proof | `RECENT_MS` / `REVIEW_WINDOW` in `scripts/lineage.mjs` |
| Duplicate ledger GUARD rows are excluded | `readLedgerRows()` in `scripts/lineage.mjs` |
| Chat path samples and wins come from the chat DB | `scripts/learn-paths.py`; `data/observability/learned-paths.json` |
| “Blocked by guard”, “Archived (monitor/test)”, “Resolved later”, “Unresolved” are the human labels | `STATUS_LABEL` / `REASON_LABEL` in `web/src/components/Lineage.jsx` |

## Lineage UX

| Claim | Evidence / citation |
|---|---|
| The graph is a force-directed relationship map | [D3 force](https://d3js.org/d3-force); `web/src/components/Lineage.jsx` |
| Layout uses MUI Stack/Gap primitives | [MUI Stack](https://mui.com/material-ui/react-stack/) |
| Dialog/drawer, keyboard focus, and labels follow ARIA practice | [WAI-ARIA Authoring Practices](https://www.w3.org/WAI/ARIA/apg/) |
| Mobile navigation should stay at 3–5 destinations | [Material navigation bar](https://m3.material.io/components/navigation-bar/guidelines) |
| Dashboards should answer “what is blocked / what changed” with drill-down | [NN/g dashboard design](https://www.nngroup.com/articles/dashboard-design/) |
| Browser checks use authenticated Playwright contexts | [Playwright authentication](https://playwright.dev/docs/auth); `scripts/ux-audit.mjs` |
| The legacy `/session?id=` route is not the session UI | `sessionHref()` in `web/src/lib.js` builds `host:4096/server/<b64>/session/<id>`; the Sessions view uses it |
| The mobile nav uses 5 primary items + More | `MOBILE_PRIMARY` in `web/src/App.jsx` |
| The KPI/overview card surfaces unresolved signatures separately from raw events | `web/src/components/Overview.jsx` |

## Host access

| Claim | Evidence / citation |
|---|---|
| The container has no ssh client | `command -v ssh` probe; `scripts/host-access-probe.sh` |
| `/tmp/sshroot` is not persistent | the probe checks `/tmp/sshroot/usr/bin/ssh`; it is wiped on restart |
| A key without a client cannot connect | `~/.config/opencode/container_key` exists but no binary; [OpenSSH manual](https://www.openssh.com/manual.html) |
| The docker socket is absent | `/var/run/docker.sock` probe; the capability matrix in `.opencode/skills/agent-host-ops/SKILL.md` |
| Host/policy actions run on the host | the exact commands printed by `scripts/host-access-probe.sh` |

## Books

- Martin Kleppmann, *Designing Data-Intensive Applications*, ISBN 978-1449373320.
- Edward R. Tufte, *The Visual Display of Quantitative Information*, ISBN 978-0961392147.
- Steve Krug, *Don't Make Me Think, Revisited*, ISBN 978-0321965516.

## How to use this

Run `node scripts/lineage.mjs --triage` for the current reducer output; the
Lineage view's “Method & sources” panel links the official references. If a
claim here changes, update the code path and this file together.
