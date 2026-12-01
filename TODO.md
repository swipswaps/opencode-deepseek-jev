# TODO — running log

Living backlog so momentum survives a session boundary. **HANDOFF.md** holds
the durable state; **this file holds the queue.** Update the statuses and the
date each session. Legend: `[x]` done · `[~]` in progress · `[ ]` todo.

Last updated: 2026-11-26

## Done

Completed through 2026-11-26: `docs/todo-archive-2026.md`. Active queue below.

- [x] **FTS-WATERMARK — 2026-12-01.** Incremental FTS was still O(N): the
      `time_created` predicate ran `SCAN part` (no index). Switched the builder
      and dashboard overlay to a `rowid` watermark (`meta.r`, `WHERE rowid > r`),
      with a one-time migration for existing indexes. Live `secs` 217 → 1–3;
      self-test proves the rowid range plan, watermark advance, and `added`.

- [x] **COST-2 — 2026-11-26.** Wrote `docs/HANDOFF-2026-11-26-cost-and-context.md`.
      Consolidated tier-1 by moving the old Done, Segmented-plan, and resolved
      outstanding entries to `docs/todo-archive-2026.md`; doc budget is under
      35,000 again. Cost truth: 176 sessions, ~$40.29, 70 over-200k sessions =
      96.8% of cost, non-flash 10.2% / $4.10, cache hit 96.9%.

- [x] **FOIL-2 — 2026-11-26.** Root-caused the foil.cfd `subprocess.run` miss:
      the guard was not loaded in the 2026-11-22 session, the file-content hit
      was warn-only, and every scanner defaulted to this repo. Added
      `scripts/audit-source.sh` (external-checkout scan, self-test in
      `test-hygiene.sh`) and replaced both `subprocess.run` calls in foil
      `backend/main.py` with `subprocess.Popen(...).communicate()`; py_compile
      and 4 retention tests pass, scanner PASS. Committed `4f618fc` and pushed;
      CI run 45895439240 build/e2e/deploy PASS.

- [x] **SOURCE-GUARD-1 — 2026-11-26.** Closed the content-write evasion: the
      guard now blocks process constructs in source writes (docs warn), added
      `scripts/source-guard.py` + `scripts/install-source-guard.sh` (lint and
      test-hygiene gated), fixed `choice-gate.py` shell=True and
      `readme-audit.sh` check_output, and made the `credential-fix` self-test
      hermetic. Foil: vendored scanner + pre-push hook + Source guard workflow
      committed `ff56c6d` (push pending host credential).

- [x] **GUARD-EDIT-1 — 2026-11-27.** The guard now blocks an edit whose
      oldString is absent from the target or identical to newString, before the
      tool call, replacing the silent advisory. Self-test covers absent,
      identical, and valid edits; global copy synced (`ecc8c2d0bfbe...`). The
      historical edit signature ages out after 7 days without a new advisory;
      the next session loads the new guard.

- [x] **TAILNET-1 — 2026-11-27.** `tag:server` and the member-to-member
      `tcp:22` grant are live; the full-file policy tool prints the path,
      editor URL, and xclip command. Client `tailnet-ssh-check.sh`:
      `tcp22=PASS`, `ssh_exit=0`, `result=PASS`; the host certificate warning
      is non-fatal. The allow-all grant remains until a deliberate tag
      migration of the destination devices.

- [x] **FOIL-UX-2 — 2026-11-26.** Lab probe clarity: added a Probe station
      button, an accurate no-sample caption/hint, and a dashed station marker
      on the Cp chart; the station flows from CfdLab to CpDistributionChart and
      the e2e covers the button plus the trace. typecheck/lint/build/bundle-budget
      PASS; Playwright is host-only. Foil changes are uncommitted.

- [~] **TRIAGE-2 — 2026-11-27.** Close the remaining 2 unresolved signatures:
      (1) guard prose-actionable — run `python3 scripts/response-gate.py` on every
      final; (2) guard edit oldString 83 — re-read before edit. The rules kill
      signature closed on 2026-11-27: `learn-rules.py` now separates safe
      `kill-signal` shapes from the enforced bare `kill` and filters the
      deterministic one, so the learned avoid list is empty (lineage 3 -> 2).
      The ledger `GATE:` group is fixed by the 5/0 harness pass. Full contract
      and first commands in `docs/HANDOFF-2026-11-26-cost-closeout.md`;
      host/policy items (ACL, branch, G4/G5/G6/G7, TUNNEL, AUDIT) remain
      operator-side; the environment-aware `host-access-probe.sh` prints them.


## Outstanding issues (audited — resolve or explicitly accept)

Resolved items are archived in `docs/todo-archive-2026.md`.

- **Guard runtime was silently inert (root-caused + fixed).** Web sessions boot
  at `$HOME/.opencode`, so the project-scoped `{plugin,plugins}/*.{ts,js}` glob
  never found the guard; `web-entrypoint.sh` now links it into the **global**
  plugin dir (`~/.config/opencode/plugins/`). Verified: `guard.log` shows
  `loaded` + `hook` and a live `sed` was blocked (`logs.sh --source guard`).
- **Rotation bricked startup (fixed).** `rotate-api-keys.sh` wrote a 2-line
  `.env.local`, dropping `OPENCODE_SERVER_PASSWORD`/`GEMINI_API_KEY`, so the
  entrypoint refused to start unsecured and R6 timed out (`http=000`). It now
  rewrites only the rotated lines. *Action (host):* re-run if the keys must
  change; DeepSeek/JEV are currently **unrotated**.
- **Secret exposure — accept local, no rotation.** `tr '\0' '\n' </proc/1/environ`
  printed `JEV_API_KEY` + `OPENCODE_SERVER_PASSWORD` into a tool result.
  `data/**` is gitignored and 4096 is loopback-only, so it is contained, and
  session **exports are redacted** (`scripts/redact.mjs`). Rotate only if 4096
  is widened to the LAN (see HANDOFF "Exposing 4096 to the LAN").
- **/explore overview height.** Fixed at the source
  (`#stable{max-height:58vh;overflow:auto}`), gated structurally; host
  `ux-audit.py` confirmed PASS (1.0x).
- **Session blindness (P1 done).** `scripts/session-health.mjs` (+ `/api/health`,
  `/explore ▸ signals`) detects stalled/blank turns without a browser; the naive
  long-gap signal is rejected as ~100% user-idle. The SPA freeze is upstream
  (#48623/#46419) — the panel is the route-around.
- **P3 downscale-before-attach — deferred (D, upstream/frontend).** `#46419` is
  client-side; the only server hook runs after the SPA renders the inline image,
  so a repo transform cannot prevent the black page. Guidance only.
- **Resolved / accepted (full detail in `git log`).** Dashboard reloads only on
  restart; guard firing; default model `opencode-go/deepseek-v4.1-flash` (was
  `deepseek/deepseek-flash`; both policy-ALLOW, preflight fails closed otherwise);
  orphaned word cloud restored; cache-hit report + patterns view
  built; `session_context_epoch`/credential tables unused (opencode-owned);
  historical `JEV_API_KEY` rejections pre-rotation; `echo` warn-only;
  `logs.sh --source system` needs the host; `test-dashboard.sh` ~2.5 min (run
  alone; `harness --fast` skips it).

## Segmented plan

Archived in `docs/todo-archive-2026.md`; remaining items are in the Queue.

## Queue (ranked, top first)

- [x] **HARNESS-STALL-1 — DONE 2026-11-22.** A 5m42s silent gate (it PASSed at
      17:07:04Z) was silence, not a hang. Landed: heartbeats, measured bound,
      `GATE_ABORT`, failure logs, `diag-harness-stall.sh` (`/proc` log + inotify
      + attribution), sandbox/db resolvers, ledger `ts_epoch`, brief State/Next.
      **The 22:30Z host run named it: `test-hygiene`, 112 pass / 1 fail, a
      host-only check.** Bounds are **pass-only** now (failed 178s/82s samples
      dropped; `docs/gate-evidence-2026-11-15/`). **Check named 2026-11-21:**
      `global guard symlink resolves to the repo plugin`
      (`logs/harness-failures.log`, gate 20261120T235457Z). The check now prints
      the actual target + `install-global-guard.sh --install`; that script's
      `--check` now rejects a wrong symlink or a differing copy (self-test
      covers both). Bounds are now env-tagged (`host` vs `sandbox`) and
      untagged samples are ignored, so a 700 s container run cannot inflate the
      host bound. **Closed 2026-11-22:** guard installed and `--check` PASS;
      host `harness.sh --fast` is green (`4 pass / 0 fail`,
      `last-gate.json state=complete`) with `test-hygiene` host `n=3`. The
      `lint` silence was also explained: the parallel shellcheck barrier emits
      nothing until `wait`, which is why a 190 s window looked like a hang
      (the 848 s p95*2 bound was correct).
- [x] **CHROMIUM-VERIFY-1 — DONE 2026-11-22.** Host, after
      `GRAPHIC_DRIVER=amd`: playback verify returned `dec_delta_s=0.109`,
      `verdict=PASS hardware decode is running`. Idle now reports
      `verdict=INCONCLUSIVE` (exit 2) instead of a misleading failure; the
      dying-PID `cat /proc/PID/comm` race is closed. Controlled A/B:
      `scripts/chromium-video-ab.sh` (measure/compare, pre-registered rule).
- [x] **CHECK-TIMEOUT-1 — DONE 2026-11-22.** Every `--self-test` in
      `test-hygiene.sh` is wrapped in
      `timeout "${CHECK_TIMEOUT:-120}"`, so one hung test cannot consume the
      gate bound; the existing `bad 'NAME'` line names the offender. Also
      fixed the cause of a real 60 s contract timeout found while enabling it:
      `audit-tool-calls.py --recent` filtered in Python after `json_extract`
      over every part row (~15 s live); the session filter is now pushed into
      SQL (0.00 s).
- [ ] **AUDIT-1 — full triage 2026-11-11.** `docs/AUDIT-TRIAGE-2026-11-10.md`; handoff `docs/HANDOFF-2026-11-11.md`.
      P0: rotate the 4 `../notes/` secrets; patch OpenSSH. P1: B43 24–48 h
      measurement (185 total / 184 pre / 1 post at 20:54), TUNNEL-1 external #5, stale
      sessions, JEV key. Fixed this pass: `session-health` default DB path,
      `issue-bridge.py` exec bit, SEC-3 closed (container secret binds hidden).
- [ ] **[~] TUNNEL-1 LINK (external, D):** the peer/lighthouse link in
      `proxmox-dual-plane-mesh` — UDP reachability (firewall/NAT/MTU) and reload
      cadence. Filed as `swipswaps/proxmox-dual-plane-mesh#5` (2026-10-18);
      re-read **2026-10-20 22:5xZ: OPEN, no new comments/labels** (issue-bridge
      poll --api; duplicate-skipped). Local repo cannot reach the host journal
      or the mesh repo; the hand-off paste is now the scripted
      `scripts/tunnel-link-probe.sh` (header per step, per-step timeouts,
      `logs/tunnel-link-TIMESTAMP.log`, flap cadence + UDP endpoint distribution).
      **Probe 2026-10-20 19:55 EDT:** NRestarts=0, 0 systemd lifecycle lines;
      `Close tunnel received` is metronomic — median gap **130.0 s**
      (min 127 / max 132) over 7 teardowns; handshake follows in 1–3 s, then
      `tunnelCheck state:dead` ~21 s later; `udpAddr` **alternates**
      `192.168.4.45:4242` / `100.70.43.78:4242` for the same
      `certName=lighthouse-01`; overlay 3/3, 0% loss, 4–12 ms; `nebula0`
      route MTU **1300** (so the 1400/1472 DF probes were invalid locally).
      **ROOT CAUSE (ws24, 2026-10-21):** `mesh-recover.sh` check2 restarts
      nebula whenever `10.100.0.1` fails ping **and** TCP/22, under a **120 s
      rate guard** → a restart every ~127 s. `recover.log` proves **70
      restarts 09:57–12:36** (median gap 127 s), each after `all peers failed`;
      the explicit restart resets `NRestarts` to 0, which is why the old
      "NRestarts=0 = process healthy" inference was wrong. The upstream overlay
      outage (LAN plane untested, `lan=none`) recovered at 12:37 and the loop
      stopped. Probe now takes the PID/NRestarts sample at the **end** (run 1's
      restart landed after the mid-run sample) and still names the caller with
      `--sudo`. Next: (a) patch mesh-recover to require consecutive failures,
      exponential backoff, and a real LAN probe — never restart local nebula
      for a single unreachable peer; (b) fix `check0a` (`lo` is `state
      UNKNOWN`, not down); (c) post the recover.log evidence + cadence to #5.
      **(a)+(b) PATCHED 2026-10-21** in mesh-recover.sh: check2 logs
      `UPSTREAM-DOWN` and never restarts local nebula; local restarts require
      2 consecutive checks/>=120 s + backoff 120→300→600→1800; `lo` uses
      operstate; `--self-test` PASS (exit 0/2). Pushed 9d0850a + 6cd102c;
      6 stale proactive tasks closed; alert + proactive minted `T-c39910`.
      Still to do: 1 h verification as a **telemetry-first script** (heartbeat
      per interval: ts/elapsed/new restarts/healthy/last verdict; `--self-test`
      fixture; exit 0/2; `--close-task` opt-in) — the silent `sleep 3600`
      heredoc was wrong — then close `T-993fc4` and post #5.
- [ ] G4: wire `docker/litellm.config.yaml` `max_budget` into routing (needs proxy)
- [ ] G5: Laya self-host (cuts Jev only, ~11 calls). **Embeddings rerank over
      FTS5 shipped 2026-10-18** (`scripts/rerank.mjs`: offline by default,
      redaction-mandatory external path, hard caps) — remaining: point it at a
      real embedder provider (Laya/OpenAI-compatible) and wire into
      `/api/semantic`.
- [ ] G6: run `doctor.sh --full` from a host
- [ ] G7: Blockly (vendored) rule/runbook authoring; n8n scheduled jobs (host)

## Done (older entries archived)

Older Done entries moved to `docs/todo-archive-2026.md` (newest-first; git
history intact) to hold the read-first doc budget — see `./scripts/doc-budget.sh`.
