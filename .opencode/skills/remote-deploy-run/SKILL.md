---
name: remote-deploy-run
description: Use when an action targets another reachable host (SSH, same LAN/Tailnet, container, or browser CDP) and the operator says deploy, run it, fix the client, ssh, offload, or proceed autonomously. Encodes RULES #105: probe reachability, stage, execute, save a timestamped log, verify; hand off only for passwords, physical steps, approval, or an unreachable target.
---

# remote-deploy-run

RULES #105: **reachability implies execution.** If the agent can reach the
target, it runs the action itself and reports the log; the operator is the
fallback, not the runner.

## Reachability ladder

1. **Same host** — run it directly; capture stdout/stderr plus exit.
2. **SSH reachable** — `scripts/remote-run.sh --host H --script PATH [-- args]`:
   BatchMode probe, stream the script, run it, save
   `data/observability/remote/<host>-<ts>.log`, print `$ cmd` + `exit=`.
3. **Container** — `docker exec` / `podman exec`; **browser** — `scripts/cdp-tab.mjs`.
4. **Blocked** — unreachable, password/sudo, physical action, or shared/irreversible
   change: name the blocker, then give ONE runnable script with a log path and a
   verification line. Never ask the operator to retype what the agent could run.

## Non-negotiables

- Probe `ssh -o BatchMode=yes -o ConnectTimeout=8` before asking the operator.
- Save a timestamped log and cite its path; show the command and exit code.
- Idempotent staging; overwrite the destination; back up shared config.
- Do not inject keystrokes into another interactive pty (session-local exception:
  the operator runs the reset in that terminal, or opens a new shell).
- Redact secrets; do not print token values.

## Enforcement

- `answer-audit.py --require-deploy` flags "you run …"/"on your client" without an
  ssh/`remote-run.sh` attempt or a stated blocker.
- `response-gate.py` / `response-gate.sh` run it blocking.
- `remote-run.sh --self-test` runs in pre-commit and CI.
