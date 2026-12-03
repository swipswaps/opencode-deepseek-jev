---
name: answer-audit
description: Use on explanatory, triage, audit, or recommendation answers. Enforces measure-before-assert, source citation, what-will-fail, plain language, and a verification line.
---

# answer-audit

1. Re-measure and timestamp; label burst vs now.
2. Audit the prior answer (wrong/omitted/stale).
3. Cite a URL for outside claims.
4. Say what will fail.
5. Plain language first; expand acronyms (#96).
6. Every action has a command + verification (#89).
7. Separate transport failure from a wrong answer (#102).

`python3 scripts/answer-audit.py --text DRAFT --strict` checks a draft.
