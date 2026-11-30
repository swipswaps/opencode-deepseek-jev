# Citations

Verified 2026-11-30. Every entry records the exact claim it supports and the
verification result. HTTP checks used `curl -sS -L -o /dev/null -w '%{http_code}'`
and required `200`. ISBN checks used the Open Library books API and recorded the
returned title.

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
