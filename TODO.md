# TODO — running log

Living backlog so momentum survives a session boundary. **HANDOFF.md** holds
the durable state; **this file holds the queue.** Update the statuses and the
date each session. Legend: `[x]` done · `[~]` in progress · `[ ]` todo.

Last updated: 2026-12-24

## Done

Completed through 2026-11-27: `docs/todo-archive-2026.md`. Active queue below.

- [x] **SYS-EVI-1 — :5099 `#system` + `#evidence` screenshot review 2026-12-23.**
      OCR review of `logs/ux-closeout/sys-evi-2026-12-23/{system,evidence}.png`
      surfaced and fixed: missing `error-index.json` / `incident-timeline.json`
      (both views silently showed 0 errors) via `rebuild-error-index.sh` + hourly
      `observability-cycle.py` task; missing `ws24-f45-storage.service`
      ("helper unavailable"); `Preferred minimum I/O size` false ERROR; repeated
      `unit-slow-start` flags for one static start; XFCE portal `Requisite`
      dependency failures (`xdg-portal-xfce-fix.sh`); contrast failures on the
      populated clusters (warning `#8a5a00`, success `#146c2e`). Unavailable-state
      alerts added. `test-incident-explorer.py` + `test-system-ux-upgrade.py`
      PASS; inventory/audit desktop+mobile 0 findings; Playwright keyboard clean.
      F45 auto-mount remains operator root step (`f45-storage-helper.py
      --install-automount`).

- [x] **STEWARD-1 — 2026-12-24:** `service-steward.py` observe-only committed; self-test 17/17; mesh-health/node-recover descoped.

- [x] **AUDIT-1 — triage disposition 2026-12-23.** Source:
      `docs/AUDIT-TRIAGE-2026-11-10.md`; handoff `docs/HANDOFF-2026-11-11.md`.
      Re-measured: `secret-scan.sh` clean (0/946; NOTES-SEC-1 closed),
      `preflight.sh` JEV key present/unused (JEV-1 accepted), doc-budget OK
      (DOC-1 closed), security-posture 22/1.
      - **Operator/external:** SSH-CVE-1 (done: OpenSSH 10.6p1 current),
        B43-1 (watch), TUNNEL-1 (#5 watch), SESS-1 (ignored; DB read-only),
        ENV-1 (accepted masked), JEV-1 (deferred), G4/G6/G7, G5
        (queued), SSH-AUDIT-1 (done: pip 26.1.2 + ssh-audit 3.9.0 user install;
        `ssh-audit.sh` now propagates exit codes).
      - **Locally doable (done 2026-12-23):** EVAL-1 (no `eval`/`bash -c`),
        PIN-1 (image digests + Action SHAs), TOOL-1 (catalog refreshed),
        AGENT-1 (destructive bash ask/deny), SFM-1 (`secret-file-mode.py` +
        `fix-secret-modes.sh`; empty root-owned `litellm-db.env` reclaimed
        without sudo, posture 23/0), CH-1 (choices for the audit items;
        `choice-gate` now records a failed auto run as `failed` and retries it).
      - **Fixed/accepted:** SH-1, IB-1, SEC-3, DOC-1, HIST-1, TOOL-2, COST-1,
        UPSTREAM-1, KEY-1 (3 container keys restricted; 4 exact duplicate
        lines removed, one owner@fedora copy kept, backups kept); NOTES-SEC-1
        (deferred), JEV-1 (deferred), chat-DB residual
        (accepted), console token (revoke pending browser), GitGuardian
        (dismiss pending dashboard).

- [x] **RTK-OSS-1 / RTK-DOCKER-1 — 2026-12-23.** Guard-first Apache-2.0
      rtk-oss 1.4.0 integration (`OPENCODE_RTK=on|shadow|off`, fail-open
      validated rewrites, repo-local DBs, telemetry/audit off). Host source
      install, pinned Dockerfile rebuild, container hook and `--verify`
      (managed/`RTK_BIN`/PATH) passed; `web-restart.sh` requires a fresh
      matching guard-loaded marker. Full harness 5/0; tier-1 docs under budget.

- [x] **GUARD-RTK-1 / UNBLOCK-1 / SSH-AUDIT-1-fix — 2026-12-23.** The guard
      unwraps `rtk` like `sudo`/`xargs`, so `rtk sed`/`rtk rm -rf` are blocked and
      `rtk grep` stays allowed (inspect self-tests). `unblock-guide.py` +
      `unblock-recipes.json` measure a dependency/sudo block, offer an
      interactive run/defer/accept choice, run `sudo -v` only in the operator
      terminal, require typed YES, and record state + a DECISION ledger row.
      pip 26.1.2 and ssh-audit 3.9.0 installed for owner; `ssh-audit.sh` uses
      HOST positionally and propagates the tool exit code.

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
