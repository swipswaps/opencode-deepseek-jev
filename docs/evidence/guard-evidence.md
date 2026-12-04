# Guard evidence

Source: `http://127.0.0.1:5099/api/guard (limit=5904)` · generated `2026-12-04T18:44:17+00:00`.

![Blacklist-guard blocks](guard-evidence.svg)

| Blocked pattern | Count |
|---|---:|
| `sed` | 136 |
| `env-read` | 24 |
| `rm -rf` | 24 |
| `env-grep` | 13 |
| `subprocess.run` | 11 |
| `>/dev/null 2>&1` | 10 |
| `pipe-to-interp` | 10 |
| `sensitive-read` | 9 |
| `secret-interpreter-read` | 5 |
| `kill N` | 3 |
| `exit 1` | 2 |
| `&>/dev/null` | 1 |
| `exit 2` | 1 |
| `irreversible` | 1 |
| `set -e` | 1 |

`2>/dev/null` removals (rewritten, not blocked): **276**.

Blocks by week: `{"2026-09-21": 1, "2026-09-28": 13, "2026-10-05": 16, "2026-10-12": 30, "2026-10-19": 20, "2026-10-26": 1, "2026-11-02": 33, "2026-11-09": 38, "2026-11-23": 41, "2026-11-30": 52}`.

This is evidence of a repeated compliance-failure class, not a single bad command.
