# Security scope

This file states what the repository's blacklist guard (`.opencode/plugins/blacklist-guard.js`) does and does not protect. It exists because an audit read the guard as a security boundary; it is not one. The guard is an inline-command correction and tool-routing layer for the agent's own tool calls. It is not a sandbox and not a reference monitor.

Related evidence: [`docs/HANDOFF-2026-12-12-audit-response.md`](docs/HANDOFF-2026-12-12-audit-response.md), [`docs/SECURITY-AUDIT-2026-11-10.md`](docs/SECURITY-AUDIT-2026-11-10.md), and [`RULES.md`](RULES.md) "Substitutions for the blacklist".

## What the guard is

- **A pre-execution matcher on the agent's command line.** It inspects commands the agent (the model) asks OpenCode to run and returns one of three verdicts: `block` (throw and hand the model a substitute), `fix` (remove an unquoted `2>/dev/null` so error output reaches the tool result), or `warn` (log only). The rules are the table at `.opencode/plugins/blacklist-guard.js:133-181`.
- **A narrow script-body checker.** For a local script the command executes or sources, it reads the file (up to 256 KiB) and blocks only the destructive/opaque set in `BODY_BLOCK` (`.opencode/plugins/blacklist-guard.js:422-425`): `sed`, `rm -rf`, irreversible operations, secret reads, `subprocess.run`, config dumps, and download-pipe-to-shell. Convention rules (`exit N`, `set -e`) and the stderr-redirect family are deliberately **not** enforced on script bodies, because they appear legitimately in long-lived repository scripts (`.opencode/plugins/blacklist-guard.js:411-418`).
- **A correction aid, not prevention.** Matching is quote-aware, so `grep 'sed'` is not blocked. The blocked command is replaced by guidance the model can retry with.
- **`sed` is blocked as routing, not data loss.** The group label "destructive/opaque" is a category, not a claim about every member: `sed` is there because inline edits are opaque and easy to get wrong, and the substitute is python3, then awk, then grep. The guard does not claim `sed` destroys data.

## Policy decisions (2026-12-12)

These are the current choices so a later session does not relitigate them blindly:

- **Inline convention rules stay blocked.** `exit 1`, `set -e`, and `2>/dev/null` are blocked on the command line; script bodies are exempt except for `BODY_BLOCK`. Removing the inline blocks would let opaque one-liners through.
- **`sed` stays blocked** as a routing rule; the header label is clarified above, not removed.
- **Permissions stay catch-all-first.** OpenCode version 1 (V1) uses last-match-wins, so the trailing wildcard must not become the last rule; see the permission caveat under **Known limitations**.
- **The Model Context Protocol (MCP) surface stays read-only.** `repo-tools` exposes only read-only tools; a future server that can execute commands is removed at the MCP layer rather than gated by an unfocused prompt.
- **No four-namespace grammar yet.** The `block`/`fix`/`warn` set plus `BODY_BLOCK` is the current contract; a new grammar is a design option, not adopted.

## What the guard is not

- **Not an operating-system (OS) boundary.** It cannot contain a process that is already running, stop network egress, change file permissions, or defend against hostile input the agent reads. The current isolation boundary is the container this stack runs in; a Landlock or bubblewrap profile is a separate infrastructure project, not part of the guard.
- **Not a reference monitor.** It sees the agent's own tool calls, not every process on the host. It fails open by design (`.opencode/plugins/blacklist-guard.js:32-33`): a bug in the guard must never block a legitimate tool call, so a guard failure is permissive, not protective.
- **Not a guarantee for code it cannot resolve.** A target outside the local filesystem, dynamically generated code, or a tool path that does not trigger the plugin can carry the same constructs. Known paths are listed under **Known limitations**.
- **Not a replacement for the other layers.** `scripts/lint.sh`, `scripts/scan-constraints.py`, and `scripts/source-guard.py` scan the files; `scripts/audit-tool-calls.py` reports commands the agent already ran; the OpenCode `permission` block (`opencode.json:92-132`) gates edit, bash, task, and web access; and Caddy terminates TLS for the served endpoints (`docker/Caddyfile:16,43,61`).

## Fail-open behavior and its consequence

The guard is fail-open on purpose: if the plugin throws, cannot resolve a path, or cannot parse a command, it will fail open and the tool call proceeds. The consequence is that a green guard check proves the guard loaded and fired, **not** that a command was safe or that a hostile input was stopped. Treat every guard verdict as advice from a routing layer.

## Known limitations

- **Batch tool calls can bypass the hook.** The OpenCode batch tool calls `tool.execute()` without `Plugin.trigger()`, so a command issued through it may not reach the guard. Mitigation: do not enable or use the batch tool; keep any MCP surface read-only. The runtime bypass cannot be closed from a plugin.
- **Subagent coverage is unproven here.** The upstream subagent-bypass report was closed after it was not reproduced. The guard-side rule is locked by `scripts/blacklist-guard-self-test.mjs`: a bash call from a child session is still inspected and `sed` is still blocked. Whether the runtime triggers plugin hooks for every subagent tool call remains a runtime property, not a guard property.
- **A pending MCP (`Model Context Protocol`) ask prompt can be invisible** when the OpenCode window is unfocused. The only configured server, `repo-tools`, exposes read-only tools today (`scripts/repo-mcp.mjs:2,5`); keep future servers read-only or remove dangerous tools at the MCP layer with `--exclude-tools`.
- **The OpenCode version 1 (V1) permission merge order** (last matching rule wins) means the catch-all `"*": "allow"` must stay first and the specific `"rm -rf *": "deny"` and `ask` rules after it (`opencode.json:105-126`). Reordering them specific-first would make the trailing wildcard the last match and can soften a deny into an ask. The upstream key-reordering bug ([PR #14070](https://github.com/anomalyco/opencode/pull/14070)) was V1-only; verify the installed V1 version instead of reordering this file.
- **The V1 output limit may be lower than the configured 384,000 tokens.** The version 2 (V2) ceiling inversion was fixed in #59934, but the installed V1 1.18.35 uses the older 32,000-output clamp. Verify effective limits with `opencode models --verbose` before relying on the configured figures.

## Reporting a security issue

Open an issue on the repository and include:

1. The command or input that bypassed the guard, with secrets redacted.
2. The relevant `data/observability/guard.log` lines (the `loaded` and `hook` markers show whether the guard was current and active).
3. `opencode --version` and whether `OPENCODE_BLACKLIST_GUARD` was set to `warn` or `off`.
4. Which layer allowed it (guard, permission, MCP, batch tool, or an OS-level gap), so the fix lands in the right place.

Do not paste keys, `.env` values, or certificate material into an issue.

## Verification

```bash
bash scripts/guard-health.sh            # a pass means loaded and its hook fired
node scripts/blacklist-guard-self-test.mjs   # a pass means the matcher discriminates as documented
bash scripts/maintenance/wifi-prefer.sh --self-test
bash -n scripts/maintenance/wifi-prefer.sh
```

The guard self-test is offline; the response-gate workflow runs it, and the syntax check covers `wifi-prefer.sh`.

## Glossary

- **Agent** — the language model acting through OpenCode; the guard polices its tool calls.
- **Blacklist guard** — the plugin in this repository that blocks, fixes, or warns on selected command patterns.
- **Batch tool** — the OpenCode tool that runs several tool calls in one step; it bypasses the plugin trigger.
- **Caddy** — the reverse proxy that terminates Transport Layer Security (TLS) for the served endpoints.
- **Fail open** — on failure, allow the action instead of denying it.
- **MCP (Model Context Protocol)** — the protocol for external tool servers; `repo-tools` is the only one configured here.
- **Reference monitor** — a component that mediates and enforces every access; the guard is not one.
- **Sandbox** — an operating-system containment boundary (for example, Landlock or bubblewrap); not implemented here.
- **Tool call** — one action the agent asks OpenCode to execute, such as a shell command or a file edit.
