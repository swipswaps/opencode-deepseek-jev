# OpenCode + DeepSeek V4.1 Flash + Jev

**What this is.** A self-hosted AI coding workspace. OpenCode (the agent UI)
runs in Docker, calls DeepSeek for generation, and sends risky tool calls
through a local guard. A separate RAG repo provides local document retrieval.
The control host is `ws24` (`10.100.0.24` mesh; LAN `192.168.4.21`/`.27`).
The Nebula mesh also carries `Lighthouse` (`10.100.0.1`) and `Darkhouse`
(`10.100.0.25`); there is no cloud control plane.

**Glossary — JEF.** JEF (Jev Engineering Framework) is the short name for this
repository and harness at `/workspace`, which holds the guard, gates, skills,
handoff documents, and scripts for the OpenCode + DeepSeek + Jev stack. The
README title names the stack; this line supplies the expansion that
[RULES #96](RULES.md) requires on first use.

## Where we are — 2027-01-01 (stall self-heal + bounded dashboard reads)

> **Canonical starting point for this round.** The web stack now detects and
> repairs its own stalls without manual PID hunting: bounded database
> rollups keep the single-threaded dashboard responsive, an orphan reaper
> removes stray scratch servers, and the watchdog restarts a wedged dashboard
> through its supervisor with TERM->KILL escalation.

### Stall detection and self-heal (reusable)

- **`scripts/web-health.sh`** is the reusable stall detector and self-healer
  (scheduled by `opencode-web-health.timer`, safe to run from a terminal):
  - **Detect:** probes `:4096` and `:5099` on loopback and every present
    Nebula/Tailscale/LAN address with a bounded timeout; a live process whose
    event loop is blocked by a slow query answers `000` and counts as DOWN.
    A persisting failure needs the consecutive-failure threshold plus a
    cooldown before action, so a restart window cannot cause a restart loop.
  - **Reap orphans:** a `dashboard.mjs` reparented to PID 1 on a non-service
    port (for example a scratch server left by an interrupted test gate) is
    terminated and, if unresponsive, SIGKILLed. This prevents a stray scan of
    the 3.7 GB store from starving both UIs.
  - **Heal dashboard-only stalls:** kills the wedged dashboard child inside
    `opencode-deepseek-web` (TERM, then KILL), then waits for the entrypoint
    supervisor to restart exactly one instance; a detached fallback starts
    only if the supervisor stays down. It never races the supervisor into an
    `EADDRINUSE` loop and never restarts the whole container just to fix
    `:5099`.
  - **Heal full outages:** delegates to the checkpointed, ledger-logged
    `scripts/recover-4096.sh --recover` (single bounded restart + re-probe),
    preserving logs under `logs/` and writing `RECOVERY` rows to the ledger.
- **Bounded reads keep the dashboard fast on the live store:**
  - `scripts/query-lib.mjs` search/patterns/signals/words read only the newest
    parts of the recent sessions (rowid append order via `part_session_idx`),
    parsing JSON once instead of repeated `json_extract` full scans; `/api/search`
    measures ~3 s and `/api/patterns` ~1.5 s on the 3.7 GB store instead of
    timing out the request.
  - `scripts/session-health.mjs` bounds S0/S1 to the newest 200 parts per
    recent session, so `/api/health` and `session-guard.sh --handoff` finish
    in seconds instead of hanging >90 s; `--self-test` covers the detector.
- **Scratch-server hygiene:** `scripts/test-dashboard.sh` traps EXIT/INT/TERM
  and terminates its test server on port `5196`; `scripts/certs-verify.sh`
  retries a transient `:5099` `000` across the hourly supervisor restart gap.

### How to use

```bash
./scripts/web-health.sh --self-test   # offline detector/self-heal contracts
./scripts/web-health.sh              # probe + reap + heal now (quiet on OK)
./scripts/web-health.sh --quiet
./scripts/recover-4096.sh --self-test
./scripts/recover-4096.sh --recover --json --no-log
node --experimental-sqlite scripts/session-health.mjs --self-test
bash scripts/certs-verify.sh
systemctl --user list-timers opencode-web-health.timer --no-pager
```

### Verification (2027-01-01)

- `scripts/web-health.sh --self-test`: PASS (threshold + cooldown + clear +
  dashboard-only + 401-healthy + orphan-reap).
- `scripts/recover-4096.sh --self-test`: PASS (11 checks).
- `node --experimental-sqlite scripts/session-health.mjs --self-test`: PASS.
- `bash scripts/certs-verify.sh`: `ALL CHECKS PASSED`.
- Live `/api/search` ~3.0 s, `/api/patterns` ~1.5 s, `/api/signals` ~0.6 s,
  `/api/words` ~2.2 s on the 3.7 GB `opencode.db`; `/api/health` ~6 s total
  including `budgetRisks`.

## Where we are — 2026-12-27 (three-node network self-heal, audit-rules fix, scheduled traces)

> **Canonical starting point for this round.** Older dated sections remain
> history. Evidence: `logs/network-selfheal-20261227/`, `logs/ux/`,
> `logs/ux-closeout/network-app-20261227/`, `data/observability/ux.db`,
> `data/observability/observability.db` (ledger), and
> `docs/HANDOFF-2026-12-27-network-selfheal.md`.

### Where we are

- `ws24`: both radios gateway-reachable; root `device-manager-recover.timer`
  active (installed copy older than repo). Gateway-path probe code and
  35-check self-test are ready; live rollout is blocked only by local sudo
  password authentication (`unblock-guide.py --guide ws24-device-manager-deploy`).
- `Lighthouse`: `node-net-watchdog.timer` active, legacy
  `device-manager-recover.timer` inactive/disabled. `audit-rules.service`
  duplicate-watch failure is fixed and reloaded (`Result=success`); `tor.service`
  config typo (`Log notice sysout`) is fixed with backup and tor is active/enabled;
  `fix-wifi.service` reset/start succeeded; `accounts-daemon` stays disabled;
  `systemctl --failed` reports 0 units. Known `b43` transmit-retry residual
  remains hardware/wired work.
- `Darkhouse`: healthy; updated `node-net-watchdog.py` installed and active
  (hash matches repo); backup created before install.
- Dashboard verification is reconciled: `test-dashboard.sh` 173/0,
  `test-hygiene.sh` 155/0, `lint.sh` 579/0, `test-patterns.sh` 6/0,
  Playwright `--route network` 4/0.
- Scheduled interaction trace is installed: user timer
  `opencode-ux-trace.timer` runs hourly, first run **PASS** (6 pages, 22 pass,
  0 fail, 23 warn), writes `data/observability/ux.db`,
  `logs/ux/report.md`, and `TRACE` rows in `observability.db`.

### How we got here

1. **Three-node self-heal hardening (commit `bbb6039`).** `node-net-watchdog.py`
   and `node-net-fleet.py` made legacy-timer takeover fail closed, fixed the
   Lighthouse dual-watchdog `quiesce_failed` loop, hardened ws24 45 s connect /
   cooldown / overlap-lock recovery, and fixed the dashboard RUM 502 by raising
   Node keep-alive/header/request timeouts.
2. **Lighthouse audit-rules clue from the chat logs.** `audit-rules.service`
   exited 1 on a duplicate `-w /usr/share/icons/ -p wa -k gtk-icon-watch` in
   both `audit.rules` and `gtk-icon.rules`; the kernel returns `-EEXIST` and
   userspace prints `Rule exists`. New `audit-rules-dedupe.py` backs up and
   removes the later duplicate in augenrules order without loading the kernel;
   applied on Lighthouse with backup, recheck `duplicates=0`, then
   `audit-rules.service` reloaded to `Result=success`.
3. **Closed the ws24 attached-without-path blind spot (code).** Added a bounded
   primary-role default-route + `ping -I iface` gateway probe with two-cycle
   hysteresis and `path_probe` events; ws24 rollout awaits interactive sudo.
   `device-manager-install.sh` and `node-net-watchdog.py` now back up the old
   installed script before replacing it.
4. **Reconciled the dashboard tests.** Stopped the stale foil Chrome GPU load,
   then a fresh Playwright trace showed `#network-section-timeline-header` is
   present but rendered after `/api/network` returns; fixed the test to wait for
   it instead of asserting immediately.
5. **Added reusable schedule + interactive sudo surfaces.** `ux-trace.py` now
   supports HTTPS Basic auth, `--insecure`, and `--ledger`; new
   `scripts/ux-trace-install.sh` plus `systemd/opencode-ux-trace.{service,timer}`
   schedule hourly traces into `ux.db` + ledger. New `unblock-guide.py`
   recipes (`ws24-device-manager-deploy`, `darkhouse-watchdog-install`) make the
   sudo gates explicit, interactive, verified, and ledger-recorded; both were
   completed interactively on 2026-12-27 (`unblock.json` status `done`).
6. **Repaired Lighthouse failed units with reusable code.** Extended
   `scripts/node-fix.sh --only units` to back up and fix the torrc log-level
   typo, verify/start/enable tor, start fix-wifi, clear failed legacy units,
   and keep accounts-daemon disabled with a self-test. Applied the same repair
   on Lighthouse: `systemctl --failed` is now 0 units; `tor` active/enabled;
   `fix-wifi` `Result=success`; `accounts-daemon` inactive/disabled.

### Current fleet state (measured 2026-12-27 13:15 EST)

| Node | Mode | Overall | Notes |
|---|---|---|---|
| `ws24` `10.100.0.24` | shared observer + root `device-manager-recover.timer` | healthy | both radios gateway-reachable; probe rollout waits interactive sudo |
| `Lighthouse` `10.100.0.1` | root `node-net-watchdog.timer` | degraded | `b43` retry risk; audit-rules fixed and service success |
| `Darkhouse` `10.100.0.25` | root `node-net-watchdog.timer` | healthy | updated watchdog staged in `/tmp`; rollout waits interactive sudo |

### How to use

```bash
# self-tests and fleet truth
python3 scripts/maintenance/device-manager.py --self-test
python3 scripts/maintenance/audit-rules-dedupe.py --self-test
python3 scripts/maintenance/node-net-watchdog.py --self-test
python3 scripts/maintenance/node-net-fleet.py --once

# pending human decisions and interactive sudo rollout (run in your terminal)
./scripts/choice-gate.py
./scripts/unblock-guide.py --list
./scripts/unblock-guide.py --guide ws24-device-manager-deploy
./scripts/unblock-guide.py --guide darkhouse-watchdog-install

# Lighthouse failed-unit repair (run on Lighthouse or via remote-run.sh; dry-run by default)
bash scripts/node-fix.sh --only units
bash scripts/node-fix.sh --only units --apply

# scheduled trace (timer installed; --run-now forces one trace)
bash scripts/ux-trace-install.sh --run-now
systemctl --user list-timers opencode-ux-trace.timer --no-pager
sqlite3 data/observability/ux.db "select ts,page,result,clicks,hotspots from ux_run order by id desc limit 10"
python3 scripts/ledger.py show --type TRACE --tail 10

# dashboard/browser verification
GATES_RUN_BY_PARENT=1 bash scripts/test-dashboard.sh
OPENCODE_SERVER_PASSWORD="$(docker exec opencode-deepseek-web sh -c 'printf %s "$OPENCODE_SERVER_PASSWORD"')" ./scripts/browser-python.sh scripts/test-app-playwright.py --route network --shots logs/ux-closeout/network-app-20261227
```

**Residual:** Lighthouse `b43` high transmit retry remains hardware/wired
remediation; the operator selected `lighthouse-b43-residual=monitor` on
2026-12-27 (revisit if retry ratio or path health worsens). ws24 gateway-probe
deploy and Darkhouse watchdog rollout were completed interactively via
`unblock-guide.py` on 2026-12-27; keep `device-manager-recover.timer` as the
single root recovery owner on ws24.

## Where we are — 2026-12-24 (linked Evidence workspace, committed and restarted)

> **Canonical starting point.** Latest durable handoff:
> [`docs/HANDOFF-2026-12-24-closeout.md`](docs/HANDOFF-2026-12-24-closeout.md).
> This section supersedes the 2026-12-22 snapshot below for current status;
> older dated sections remain as history.

### How we got here

1. **Build the evidence stores (2026-12-18 to 2026-12-23).** The System and
   Incident Evidence views were rebuilt on a DuckDB-WASM Extract, Transform,
   Load (ETL) index (`data/observability/error-index.json`,
   `data/observability/incident-timeline.json`) plus the Fedora 45 (F45)
   storage helper. Explicit unavailable states replaced misleading zero
   counts, and the close-out was recorded in commit `717e091`.
2. **Close the browser gap (2026-12-24).** Real Google Chrome was installed
   user-locally (Chrome for Testing 159.0.8154.112; the command is
   `google-chrome`, not `chrome`) and the Playwright audit gained
   `--channel`, `--executable-path`, and `--headed` (`scripts/audit-app-ux.py`).
3. **Make Evidence interactive (2026-12-24).** Plan 0 + Plan A shipped:
   origin gzip/Brotli + strong ETag/304 (`scripts/dashboard-http.mjs`),
   URL-restorable Evidence filters, a focus+context timeline brush with
   shared crosshair and data-table fallback, graph pan/zoom with layer
   toggles and cross-highlight, a virtualised TanStack Table/Virtual cluster
   grid (17 DOM rows for about 708 clusters), and the compact System
   `/api/signals` card replacing the duplicate 1 MB index fetch. The reusable
   gate is `scripts/commit-ready.sh`.
4. **Harden and ship (2026-12-24).** The Vite development-server advisory
   (GHSA-p4f5-76q4-ffq7) was fixed with the minimum patched release 8.3.7
   (8.4.6 also audited clean but inflated the entry chunk; 8.3.7 preserves
   chunking). Commits `cf986a3` and `8635a60` were pushed to
   `origin/feat/rtk-oss`, and `./scripts/web-restart.sh` verified the served
   revision and conditional-GET transport below.

### Where we are

- Branch `feat/rtk-oss` at `8635a60`, pushed; working tree clean at the time
  of writing. The live dashboard serves this checkout (`served == HEAD`,
  `stale=false`).
- Incident Evidence is a linked workspace: brush a time window or click an
  incident to filter clusters by overlap; click a graph node to filter by
  entity; click a cluster row to highlight its entities in the graph and open
  its verified/proposed runbooks with copy-steps and deep-link actions.
- Transport is compressed and cacheable: `/api/incidents` measured
  1,003,146 bytes identity, 97,284 bytes gzip, 46,726 bytes Brotli at restart
  verification, with a strong ETag and `304` on `If-None-Match`. Cluster and
  occurrence counts drift by a few on each hourly ETL rebuild; treat them as
  bounds, not exact constants.
- The blacklist guard reports PASS after restart (`scripts/guard-health.sh`).

### How to use

Open the app at `https://127.0.0.1:5099/app/` (authenticated). Useful views:
`#overview` (cost/RUM glance), `#system` (host services, F45 mount controls,
top error signatures), `#evidence` (linked incident workspace), `#activity`,
`#sessions`, `#lineage`, and `#network`. Evidence state is in the URL hash
after the view name, so a copied link restores range, entity, cluster,
search, severity, noise, sort, and direction.

Verify, build, audit, and print the suggested commit (never stages or
pushes) with the reusable gate:

```bash
./scripts/commit-ready.sh --verify --with-ux
./scripts/commit-ready.sh --suggest --message "feat(ux): link Evidence views, virtualise clusters, compress dashboard JSON"
```

Restart the dashboard after committing or changing server code. This ends
active sessions, then run the bounded live probe (it reads the credential
from the container environment and never prints it):

```bash
./scripts/web-restart.sh
docker exec opencode-deepseek-web python3 /workspace/scripts/dashboard-api-probe.py
bash scripts/app-ux-audit.sh --executable-path "$HOME/.local/bin/google-chrome" --views system,evidence --shots logs/ux-closeout/check
```

Commit and push only on explicit instruction, with the pre-commit hooks
installed (`bash scripts/secret-leak-response.sh --install`). Rollback of a
pushed unit is a `git revert` of its commit followed by a push, on request.

## Where we are — 2026-12-22 (Network hero)

> **Canonical starting point.** Latest durable handoff:
> [`docs/HANDOFF-2026-12-22-autonomy-priv-agent.md`](docs/HANDOFF-2026-12-22-autonomy-priv-agent.md).

### How we got here

The Network tab grew in four measured steps, each closing a failure the
previous step exposed:

1. **Observe** (`observability-extras.py`): the 30 s collector summarizes
   backchannel runs, host radio evidence, per-node resources, storage
   placement, and the request agent into
   `data/observability/backchannel.json`.
2. **Recover** (`wifi-backchannel.py` → `backchannel-failover.py`): the spare
   radio can carry an isolated encrypted link while the primary is repaired;
   the failover ladder plans and applies recovery, and
   `backchannel-e2e.py --failover-proof` proves it by disconnecting the
   primary and confirming the gateway probe recovers.
3. **Elevate without a password** (`priv-agent.py` + `priv-request.py`):
   privileged steps became allowlisted JSON requests to a root-owned systemd
   path unit, with strict argument validators, a rate limit, and a ledger row
   per action.
4. **Diagnose and control** (this unit): the collector now exports per-radio
   hardware, driver, error, message, DHCP/gateway, and recovery-ledger
   evidence, and the Network page leads with a hero that explains the
   symptoms and offers only allowlisted, ledgered, reversible actions.

### Where we are

The Network view at `:5099/app/#network` is diagram-first: the connection map
is the hero, and the link-diagnosis, symptom, and control evidence is folded
into it. Real browser capture of the running dashboard (Playwright Chromium,
1280 px):

![Network diagram hero - per-node issue badges, a recovery/controls node, granular link diagnosis in the focus panel, and the grouped blockers list](docs/evidence/network-diagram-2026-12-22-desktop.webp)

The detailed diagnosis and allowlisted control panel below the diagram:

![Link diagnosis and allowlisted controls](docs/evidence/network-hero-2026-12-22-desktop.webp)

What the view shows:

- **Diagram hero:** host → radios → access point → gateway → mesh, plus a
  `ws24-priv-agent` recovery node. Every node carries an issue-count badge;
  the Focus panel exposes driver, firmware, USB id/authorization, DHCP
  address, gateway and route metric, retry ratio, transmit/receive errors and
  drops, NetworkManager state, the node's issue list, and an Open controls
  button.
- **Link diagnosis panel:** verdict and counts (blockers, bottlenecks,
  snapshot age, agent state, failover-proof state) and tiles for primary
  link, radios up, recovery, and pressure/messages.
- **Per-radio symptoms:** each as a colored chip with its level named
  (`blocker`, `bottleneck`, `warning`, `info`).
- **Radio messages:** grouped kernel and supplicant warnings per node.
- **Recovery ledger:** the last agent actions with exit code and duration.
- **Controls:** one allowlisted action (`noop`, backchannel status, failover
  probe, reconnect/disconnect radio, backchannel cleanup, failover ladder)
  with typed confirmation. The dashboard writes a mode-0600 request; a user
  path unit forwards it to `ws24-priv-agent`; the result returns to the hero.

Measured evidence (2026-12-22):

- Harness: 5 gates passed, 0 failed (`lint` 560/0, `test-hygiene` 141/0,
  `test-patterns`, `check-placeholders`, `test-dashboard`).
- Browser: `test-app-playwright.py --route network` PASS on desktop and
  mobile, 0 px overflow.
- Control path: a `noop` request returned HTTP 200, ran through the user path
  unit and the root agent in 0.9 s, and produced a ledger row plus an `rc=0`
  result.
- Install the host applier once with `./scripts/network-request-install.sh`
  (no sudo); remove it with `--uninstall`.

### UX/accessibility audit — 2026-12-22

`scripts/audit-app-ux.py` now covers all 12 `/app` views at 1280×900 and
390×844 (24 checks): headings, accessible names, first-Tab focus visibility,
tap targets (inline prose links use the WCAG 2.5.8 exception), text contrast
(WCAG AA 4.5:1 normal / 3:1 large), active-nav state, landmarks, and
console/page errors. Result: **0 findings**. The pass fixed light-theme
secondary text (`#0969da`) and moved the n8n status chips onto the MUI theme
palette instead of hardcoded dark-theme colors; the audit waits for data and
transitions to settle and treats the expected `/api/f45/status` 503 and
unauthenticated `/n8n/rest/` 401 login as handled states. The live audit also
covers all 12 views with bundled-Chromium fallback: **24/24 checks, 0
findings, 0 console errors, 0 horizontal overflow**.

Native surfaces now use the same read-only evidence loop:
`scripts/ax-snapshot.py` walks the Assistive Technology Service Provider
Interface (AT-SPI) tree and prints roles, names, bounds, states, and available
actions without synthesizing input; text-bearing roles are reduced to a length
and SHA-256 prefix. Try `bash scripts/ux.sh ax --list-apps`, then
`bash scripts/ux.sh ax --app xfce4-terminal --max-depth 3`.

The per-component web inventory is
`bash scripts/app-ux-audit.sh --inventory` (credential read from
the running container, never printed; it audits all 12 app views by
default, or a comma list via `--view a,b`). The 2026-12-23 Network pass found and
fixed 44 px touch targets on the allowlisted-action select, toolbar buttons,
and RustDesk copy buttons; it now reports 0 findings at both 1280×900 and
390×844, and the view-level Playwright audit also remains 0 findings. The
`--keyboard` probe adds 64 focus stops on desktop and 56 on mobile, all
`:focus-visible`, with no positive `tabindex` or focus cycle: 0 findings.
The full 12-view inventory (desktop and mobile) also reports 0 findings;
MUI chips, SVG child nodes, checkbox/radio/switch widgets, and inline prose
links are exempt from the tap-target rule.

Fresh Playwright screenshots from the audited build:

![Overview after contrast fix: KPI values, project pulse, and RUM routes](docs/evidence/ux-overview-2026-12-22-desktop.webp)

![Network on mobile at 390 px: diagram-first hero and controls](docs/evidence/ux-network-2026-12-22-mobile.webp)

![System & applications: searchable log errors and automated recovery status](docs/evidence/ux-system-2026-12-22-desktop.webp)

![Incident evidence: recovery flags, stored methods, and evidence graph](docs/evidence/ux-evidence-2026-12-22-desktop.webp)

![n8n automation: theme-aware status chips with WCAG AA contrast](docs/evidence/ux-n8n-2026-12-22-desktop.webp)

### Radio best-practices database — 2026-12-22

`scripts/radio-best-practices.py` stores cited Wi-Fi/RF practices, measured
lessons (including the rejected b43 H1 coexistence experiment), rules, read-only
fix plans, and before/after deltas in a separate
`data/observability/radio-best-practices.db`. Baseline evaluation of nine
current observations found three high, two medium, and one info finding:
Lighthouse b43 beacon loss/retry degradation, beacon loss on the Lighthouse
zd1211rw link, stale backchannel guidance, and legacy-driver risk. See
[`docs/RADIO-BEST-PRACTICES.md`](docs/RADIO-BEST-PRACTICES.md) for usage,
schema, rules, and the no-auto-apply fix policy.

### Choices guide — 2026-12-22

`scripts/choices-guide.py` provides a reusable full-disclosure terminal
walkthrough over all pending choices in `scripts/choices.json`: Lighthouse
accounts-daemon, Darkhouse fullscreen, Fedora 43 worktrees, GitGuardian
closure, backchannel live e2e, and the other operator decisions. It prints the
recommendation, every option, risks, exact commands, preconditions, blocked
reasons, and verification, but **never runs action or verify commands**; it
only probes read-only preconditions and persists answers/progress/manual
verification exit codes in `data/observability/choices-guide.json`, plus the
manual `choice-gate.py --apply` sync command. See
[`docs/CHOICES-GUIDE.md`](docs/CHOICES-GUIDE.md).

### RTK OSS command filtering — 2026-12-22

The Apache-2.0 `rtk-oss` 1.4.0 rewrite layer is wired **behind** the existing
blacklist guard rather than replacing it. The guard inspects and blocks the
original command first; only commands that pass reach `rtk hook opencode`.
Rewrites are applied only when they are a pure `rtk ` insertion at shell
segment starts with an allowlisted base command (`git`, `ls`, `rg`, `grep`,
`cargo`, `pytest`, `go`, and peers). Renames, dropped/changed options,
redirections, command substitution, malformed JSON, timeouts, and runner errors
all **fail open** and never rewrite.

| setting | behaviour |
|---------|-----------|
| `OPENCODE_RTK=on` (default) | validate and apply rewrites only in marked repo/container sessions |
| `OPENCODE_RTK=shadow` | log valid rewrites without mutating the command |
| `OPENCODE_RTK=off` | disable the RTK bridge |

Scope is limited to roots containing `opencode.json` + `docker/Dockerfile`, so
the global guard copy does not touch unrelated host projects. The `shell.env`
hook pins `RTK_DB_PATH` and `RTK_RECALL_DB` under the repository's
`data/observability/rtk/` (ignored by git), points `RTK_TEE_DIR` there, and sets
`RTK_TELEMETRY_DISABLED=1`, `RTK_HOOK_AUDIT=0`, `RTK_NO_TOML=1`, and
`RTK_PRO_HINT=0`. Built-in defaults keep recall bounded (200 entries, 30-day
retention, 10 MiB max entry) and tracking at the default 90-day history. Do
**not** run `rtk init -g`; the repository guard is the integration point, and
the BUSL-1.1 `engine` crate is excluded by `--no-default-features`.

**Host CPU caveat:** the official v1.4.0 x86_64 musl binary requires AVX2 and
dies with `SIGILL` (exit 132) on this host's AMD A6-5200 APU. Build from pinned
source with baseline x86-64 codegen instead:

```bash
./scripts/install-rtk.sh --check
./scripts/install-rtk.sh --apply --from-source   # pinned rust:1.91-bookworm
./scripts/install-rtk.sh --verify
```

`docker/Dockerfile` repeats that pinned source build in a builder stage, so
container images do not ship the AVX2-only artifact. The host copy is installed
at `~/.local/bin/rtk`; `--uninstall` removes only the managed binary/license.
`--verify` accepts the managed path, explicit `RTK_BIN`, or a working binary on
`PATH` (the container's `/usr/local/bin/rtk`), and requires `rtk --version` plus
`rtk hook opencode --help` to pass.

**Telemetry caveat:** `./scripts/rtk-gain.sh` runs `rtk gain` on the
repo-local databases, and `./scripts/cost.sh` exposes the same summary as a
clearly labeled **T5 estimate**. RTK computes `bytes / 4` as estimated tokens
from bash output, not provider-billed tokens or USD; T1/T4 remain authoritative
for DeepSeek spend. Guard telemetry records only verdict/reason metadata for
RTK (never command text).

### RTK guard hardening and blocked-action guide — 2026-12-23

The guard now unwraps `rtk` before matching, the same way it unwraps `sudo` and
`xargs`. `rtk sed` and `rtk rm -rf` are blocked; `rtk grep sed x` stays allowed.
The earlier test only proved RTK's rewrite validator rejected `rtk sed`, not
that a typed `rtk sed` reached the guard's blocked-command rule; inspect-level
cases now cover that gap.

`scripts/unblock-guide.py` turns a blocked host action into a measured choice.
Recipes in `scripts/unblock-recipes.json` declare read-only checks (command,
module, path, `sudo -n`, terminal), exact argv commands, and verification.
`--guide ID` runs only in a terminal: it can authenticate sudo with `sudo -v`
(the password never reaches the agent), requires a typed `YES`, and writes
run/defer/accept to `data/observability/unblock.json` plus a DECISION ledger
row. `--list`, `--check ID`, and `--plan ID` are noninteractive. A passing
check only means the prerequisite is present; the guide still lists the
action's options, and the action verifies its own result.

Measured 2026-12-23: pip 26.1.2 and ssh-audit 3.9.0 are installed for owner, and
`ssh-audit.sh` now passes HOST positionally (not the `-T` targets-file option)
and propagates the tool exit code. OpenSSH 10.6p1 was already current, so the
approved upgrade returned "Nothing to do". Harness `--fast`: 4/0; lint 570/0;
hygiene 147/0; guard self-test PASS. The `authorized_keys` recipe now audits
first: the 2026-12-23 run found 12 unrestricted lines, so the single-line mode
correctly refused. `--tighten-comment opencode-container --yes` restricts only
the container keys; `--tighten-all --yes` is the broad option that also disables
pty/forwarding for personal keys. Both back up and restore on any verification
failure. The targeted run restricted the three `opencode-container` keys and
kept the backup; personal keys and the five duplicate `owner@fedora` lines were
left alone. The separate dedupe recipe audits exact duplicates, removes them
only after a typed YES, keeps the first copy, preserves restricted lines, and
verifies the key set is unchanged; the 2026-12-23 run removed 4 exact duplicate
lines (5 `owner@fedora` copies to 1) and kept the backup. The guard-first
ordering and repo-local RTK telemetry are unchanged.

## Earlier state — 2026-12-21 (Fedora 45 internal SSD)

> **Canonical starting point.** Latest durable handoff:
> [`docs/HANDOFF-2026-12-21-f45-operational.md`](docs/HANDOFF-2026-12-21-f45-operational.md).
> Detailed boot-recovery history:
> [`docs/HANDOFF-2026-12-20-f45-boot-recovery.md`](docs/HANDOFF-2026-12-20-f45-boot-recovery.md).
> Sections below 2026-12-21 are retained as historical detail.

### System map

- **ws24 control host:** `10.100.0.24` on the Nebula mesh, `100.119.125.16`
  on Tailscale, LAN `192.168.4.21` (DHCP). Fedora 45 Xfce, kernel
  `7.3.8-300.fc45.x86_64`, static hostname `ws24`. It boots from internal Serial ATA (SATA)
  solid-state drive (SSD) `/dev/sda3` (`root00`/`home00`/`@opencode`); `/boot`
  is `/dev/sda2`, Extensible Firmware Interface (EFI) System Partition (ESP)
  `/dev/sda1`. The Fedora 43 Universal Serial Bus (USB) disk `/dev/sdb3` is
  **disconnected** and retained as the recovery source; reconnect it only while
  powered off.
- **Fleet:** `Lighthouse` `10.100.0.1` (Fedora 43 KDE, mesh lighthouse),
  `Darkhouse` `10.100.0.25` (Fedora 45 Xfce), `Laptop-new2` `10.100.0.26`
  planned/offline.
- **Data locations:** repository at
  `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo`; OpenCode
  database `/mnt/nvme/opencode-data/opencode.db` (linked through
  `data/opencode`); n8n data `/mnt/nvme/n8n-data`; observability data
  `/mnt/nvme/observability-data`; logs `/mnt/nvme/ws24-logs`; self-heal state
  `/mnt/nvme/syswatch`; DockerRootDir `/var/lib/docker`. Minimal migrated data:
  `Documents/058b61d871e126f2/repo` (0.86 GiB), `Documents/c014e170dbcae936`
  (0.90 GiB), `Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839` (2.34 GiB,
  including `foil-cfd-site`) — about 4.1 GiB total.
- **Active services:** `NetworkManager`, `docker`, `containerd`, `firewalld`,
  `sshd`, `earlyoom`, `nebula`, `tailscaled`, `rustdesk`,
  `system-autoheal.timer`, `device-manager-recover.timer`, and root
  `ws24-kernel-capture.service`. User units: `ws24-autorecover.timer`,
  `ws24-kernel-capture.service`, `opencode-web.service`, `net-live.service`,
  `n8n-metrics.service`, `n8n-editor-proxy.service`, `observability-cycle.timer`,
  `observability-extras.timer`, `recovery-panel.timer`, `host-autoheal.timer`,
  `opencode-web-health.timer`, `opencode-tui-watchdog.timer`. Failed system and
  user unit lists are empty; `Linger=yes`.
- **Web and APIs:** dashboard at `https://10.100.0.24:5099/` (also
  `https://192.168.4.21:5099/` and `https://100.119.125.16:5099/`); auth
  password lives in `.env.local` and is never printed. n8n `127.0.0.1:5678`,
  Prometheus `127.0.0.1:19090`, Grafana `127.0.0.1:3001`; n8n editor proxy
  `172.28.0.1:5679`. Local Certificate Authority (CA) trusted on ws24/Lighthouse/Darkhouse; strict
  `curl` to `https://10.100.0.24:5099/api/health` returns `401 verify=0`.
  Reverse SSH from Lighthouse and Darkhouse to ws24 returns `ws24`.
- **Fleet audit:** `python3 scripts/maintenance/fleet-baseline.py --audit`
  reports `ws24`, `Lighthouse`, and `Darkhouse` all online with
  `findings=none`; `errors=0`. Baseline captured `2026-12-21T14:30:19-05:00`.
- **Backchannel (encrypted spare-radio link), on demand only:** the 3-node
  armed run on 2026-12-21 18:25 Eastern Standard Time (EST) passed with
  Darkhouse as host (`wlp0s18u1u1`, rt73usb) and ws24 (`wlp0s16f0u2`,
  rtl8xxxu) plus Lighthouse (`wlp0s20u2`) as static clients. WPA2 access-point
  activation fails on the rt73usb hardware, so the link is an isolated no-NAT
  open AP with AES-256-CBC + HMAC-SHA256 application encryption, and the host
  server accepts only tcp/8787 from the two peer addresses. Interface names are
  hardware-dependent and changed twice on 2026-12-21; `wifi-backchannel.py
  --spare-iface` resolves them, and the run skips before arming when a node has
  no spare radio.
- **Decision surface:** `./scripts/choice-gate.py --emit` prints the resolved
  command line plus a verify command for each pending choice
  (`--emit ID=OPTION` for one; `--apply ID=OPTION` records it). An option may
  carry a read-only `precondition` (a failing guard prints BLOCKED) and a
  `verify`. Ten choices are pending, covering the residuals below.
- **Known residuals:** GitGuardian historical false positive (incident
  `43442536`, PR #8; `gate`, `lint`, and `static` pass); optional units
  `rustdesk-hbbs.service`, `rustdesk-hbbr.service`, `yggdrasil.service` skipped
  on ws24; Lighthouse `accounts-daemon.service` disabled after repeated Network Security Services (NSS)/utmp
  timeout crashes (not a core service); Darkhouse fullscreen warning recurs when
  a video is put fullscreen; two omitted Fedora 43 worktrees
  (`Documents/98ea97de-ba0a-4f10-bc3e-d8ef5372b007/repo` and
  `Documents/d565411ff353dd7f/repo/proxmox-dual-plane-mesh`) remain on the
  disconnected rollback disk. `asciinema` is absent, so there is no `.cast`
  recording or asciinema index row; the e2e's own log, failed and passing runs
  alike, is `data/observability/backchannel-e2e.log`.

### How we got here

1. **Nov–Dec 2026:** built the Nebula mesh, RustDesk remote access, dashboard,
   observability, guard/gates, and foil.cfd project work. The chat database
   holds 211 sessions / 34,811 messages / 141,991 parts (measured 2026-12-21
   20:14 UTC); foil.cfd has nine titled sessions from 2026-11-15 through
   2026-12-07 (America/New_York).
2. **2026-12-18/19:** added USB-root recovery, kernel console capture, DuckDB
   error evidence, fleet baseline, and the auto-recovery ledger.
3. **2026-12-20:** booted Fedora 45 from the internal SSD; restored node parity
   (`sshd`, `earlyoom`, `nebula`, `tailscaled`, `rustdesk`, SSH host keys, root
   capture), n8n/observability, web UI build, firewall zones, CA trust, and
   self-heal layers; ran deep migration preflight/review; copied the minimal
   needed data set; recaptured the baseline; updated docs.
4. **2026-12-21:** verified a Fedora 45-only reboot with the Fedora 43 disk
   disconnected; set static hostname `ws24`; cleared recurring peer fullscreen
   warnings; recaptured the baseline; fixed PR `lint` and `gate` failures.
   `foil-cfd-site` is present and clean at `origin/main` commit `6ccbc5b`.
5. **2026-12-21 (later):** made the backchannel end-to-end script
   hardware-aware (`--spare-iface`, per-node interface resolution, early SKIP
   before arming), ran the 3-node armed hold to a pass, upgraded
   `choice-gate.py` with `--emit`/preconditions/verify, and brought the
   dashboard gate to 168 pass / 0 fail (`lint.sh` 555 pass).

### How to use — end to end

Run commands from the repository root:

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
```

0. **From a fresh clone (new machine):**

```bash
git clone https://github.com/swipswaps/opencode-deepseek-jev.git
cd opencode-deepseek-jev
npm ci                      # root deps for the OCR self-test (tesseract.js, pngjs)
( cd web && npm ci && npm run build )
[ -e data/opencode ] || ln -s ~/.local/share/opencode data/opencode  # chat store; on ws24 -> /mnt/nvme/opencode-data
# create .env.local (mode 0600) with OPENCODE_SERVER_PASSWORD; never commit or print it
./scripts/preflight.sh      # a STOP line is fail-closed: fix the named cause first
./scripts/harness.sh --fast # gates + telemetry + cost + TODO summary
```

1. **Open the dashboard.** Browse `https://10.100.0.24:5099/`; obtain the
   password from `.env.local` without printing it. If a browser reports an
   untrusted certificate, run `./docker/certs-trust.sh` (local CA import) and
   restart Caddy with `docker compose -f docker/docker-compose.yml restart caddy`.
2. **Check the whole system (read-only):**

```bash
python3 scripts/maintenance/fleet-baseline.py --audit
python3 scripts/maintenance/issue-autorecover.py --status
python3 scripts/maintenance/host-autoheal.py --status
python3 scripts/maintenance/system-autoheal.py --status
bash scripts/web-health.sh
python3 scripts/maintenance/n8n-observability.py --status
systemctl --failed
systemctl --user --failed
```

3. **Daily operations:**
   - Web rebuild/restart: `cd web && npm ci && npm run build`, then
     `systemctl --user restart opencode-web.service`; or
     `docker compose -f docker/docker-compose.yml restart caddy`.
   - n8n/observability: `python3 scripts/maintenance/n8n-observability.py --up`
     or `--status`; loopback only, never publish `5678`/`19090`/`3001`.
   - Self-heal: `sudo python3 scripts/maintenance/selfheal-install.py --apply`;
     `python3 scripts/maintenance/selfheal-peer-access.py --plan`;
     `python3 scripts/maintenance/x11-unfullscreen.py --display :0 --plan`
     (add `--apply` to clear a fullscreen window).
   - Mesh/firewall/trust: `sudo python3 scripts/maintenance/mesh-firewall.py --plan`
     then `--apply`; `./docker/certs-init.sh`; `./docker/certs-trust.sh`;
     `python3 scripts/maintenance/trust-ws24-ca-remote.py --plan` then `--apply`.
   - Fleet observation/remote action:
     `python3 scripts/maintenance/fleet-baseline.py --capture|--audit|--show`;
     `scripts/remote-run.sh --host 10.100.0.25 --script scripts/maintenance/x11-unfullscreen.py -- --display :0 --plan`.
   - Recovery from the disconnected Fedora 43 disk: reconnect it only while
     powered off; then run read-only
     `sudo python3 scripts/maintenance/f45-migration-preflight.py --apply --deep --budget-gib 140`
     or `sudo python3 scripts/maintenance/f45-migration-review.py --apply --deep`;
     use `f45-migration-apply.py --plan`/`--apply` for the reviewed minimal
     manifest and `--fix-ownership` if needed. Never write to `/dev/sdb3`.
   - Backchannel (on demand; needs a spare USB Wi-Fi radio on ws24 and
     Lighthouse): `python3 scripts/maintenance/wifi-backchannel.py
     --plan|--status|--spare-iface`; `python3 scripts/maintenance/backchannel-e2e.py
     --arm --hold-seconds 120` asks one hidden sudo password and always cleans up;
     `--print-iface` resolves the client radio without touching the radio;
     `backchannel-failover.py --plan|--apply` joins the backchannel when the
     primary path is lost and runs a bounded recovery ladder (exit 3 keeps it).
   - Decisions: `./scripts/choice-gate.py --emit` for the resolved command line
     of each pending choice, `--apply ID=OPTION` to record or run one.
4. **Before declaring work complete:** run `bash scripts/lint.sh`,
   `python3 scripts/handoff-validate.py --check`,
   `python3 scripts/acronym-lint.py <file>`,
   `python3 scripts/answer-audit.py --text <file> --strict --require-telemetry`,
   and `./scripts/secret-scan.sh --paths <file> --quiet`.

### Troubleshooting chart

| Symptom | Check | Fix | Verify |
|---|---|---|---|
| Dashboard says "not secure" or certificate error | `openssl s_client -connect 10.100.0.24:5099 -verify_ip 10.100.0.24 -CAfile docker/certs/ca.crt` | `./docker/certs-trust.sh`; `./docker/certs-init.sh`; restart Caddy | `curl --cacert docker/certs/ca.crt https://10.100.0.24:5099/api/health` -> `401 verify=0` |
| Web page says "Material UI (MUI) app not built" | `ls -l web/dist/index.html` | `cd web && npm ci && npm run build` | `bash scripts/web-health.sh` shows OK |
| Web 502 or port missing | `bash scripts/web-health.sh`; `docker ps` | `systemctl --user restart opencode-web.service` or `./scripts/web.sh` | `ss -ltn` shows `443`, `4096`, `5099` |
| `10.100.0.24` missing | `systemctl is-active nebula`; `ip -4 -brief addr show nebula0`; `/etc/nebula/config.yml`; drop-in `/etc/systemd/system/nebula.service.d/10-config-file.conf` | `sudo systemctl restart nebula`; `sudo python3 scripts/maintenance/f45-node-parity.py --apply` | `ping -c3 10.100.0.1` succeeds; `nebula0` has `10.100.0.24/24` |
| Lighthouse/Darkhouse unreachable | `ssh owner@10.100.0.1 hostname`; `tailscale status`; `fleet-baseline.py --audit` | Check `nebula`/`tailscaled`/`sshd`/peer CA trust; run `trust-ws24-ca-remote.py --apply` | `fleet-baseline.py --audit` reports `errors=0` |
| RustDesk port `21120` missing | `ss -ltn | grep ':21120 '`; `systemctl is-active rustdesk` | `python3 scripts/maintenance/rustdesk-mesh.py --apply --also-root --port 21120 --mesh-cidr 10.100.0.0/24`; restart `rustdesk` | listener on `*:21120` |
| Taskbar hidden by a fullscreen video | `x11-unfullscreen.py --display :0 --plan` | `x11-unfullscreen.py --display :0 --apply` (or exit fullscreen on the peer) | `fleet-baseline.py --audit` shows `taskbar=visible` |
| Panel hash drift after reboot | `fleet-baseline.py --audit`; compare `panel_geometry_or_plugin_drift` | `python3 scripts/maintenance/fleet-baseline.py --capture` | audit `findings=none` |
| `live.json` stale / autoheal circuit open | `python3 scripts/maintenance/host-autoheal.py --status` | `python3 scripts/maintenance/net-live.py --install-service` | checks show `live.json fresh`, `net-live.service active` |
| `device-manager-recover.service` failed | `systemctl status device-manager-recover.service --no-pager -l` | Disable the absent adapter in `/mnt/nvme/syswatch/syswatch.db` via `device-manager.py --db /mnt/nvme/syswatch/syswatch.db set 00:6d:0e:02:7e:46 enabled=0`; `sudo systemctl reset-failed device-manager-recover.service` | timer active; `systemctl --failed` empty |
| Hostname changes after reboot | `hostnamectl --static`; `hostname` | `hostnamectl set-hostname ws24` | `ssh owner@10.100.0.1 'ssh -o BatchMode=yes owner@10.100.0.24 hostname'` -> `ws24` |
| n8n/Grafana not responding | `python3 scripts/maintenance/n8n-observability.py --status`; `docker ps` | `python3 scripts/maintenance/n8n-observability.py --up` | loopback `5678`, `19090`, `3001` healthy |
| Fedora 43 disk not visible / recovery needed | `lsblk`; `findmnt /dev/sdb3` | Power off; reconnect `/dev/sdb`; use read-only `f45-migration-preflight.py`/`f45-migration-review.py`/`f45-migration-apply.py` | report under `/mnt/nvme/ws24-logs/`; mounts `ro` |
| PR check fails | `gh pr checks 8`; inspect failed job | Fix lint/gate in code/docs; for GitGuardian incident `43442536` dismiss false positive in dashboard or get explicit history-rewrite approval | `gate`, `lint`, `static` pass |
| Failed system unit | `systemctl --failed`; `journalctl -u accounts-daemon.service -n 50` | Fix/reset the unit; Lighthouse `accounts-daemon` stays disabled after its NSS/utmp timeout | failed list empty |
| Backchannel prints `RESULT=SKIP blocked=no spare Wi-Fi interface` | `wifi-backchannel.py --spare-iface` on ws24 and Lighthouse | Connect a USB Wi-Fi adapter (or pass `--ws24-iface`/`--lighthouse-iface`) | `backchannel-e2e.py --print-iface` prints the iface |
| Backchannel join says `interface not found: [backchannel] wlp…` | `backchannel-e2e.py --print-iface` | A stale script parsed the prefixed log line; `--spare-iface` now prints the bare name and the e2e validates `/sys/class/net/<if>/wireless` | join rc=0 |
| `AP security=rsn failed … 802.1X supplicant` | `journalctl -u NetworkManager -n 50` | Expected on rt73usb; the run continues on the isolated open link with AES-CBC/HMAC encryption | log shows `link_security open-…` and the run continues |
| `asciinema unavailable` | `command -v asciinema` | Install asciinema, or run the e2e directly and tee its output | a row appears in `data/observability/asciinema/index.jsonl` |
| `strptime … %d must be preceded by …` | `python3 --version` | Fixed: `tunnel-link-probe.sh` now parses `%Y %b %d %H:%M:%S` | `bash scripts/tunnel-link-probe.sh --self-test` PASS |
| OCR self-test fails / `Cannot find module 'tesseract.js'` | `ls node_modules/tesseract.js` | `npm ci` at the repository root | `node scripts/ocr-tesseractjs.mjs --self-test` rc=0 |
| `web-build-restart.sh` ends `/app/ 400 FAIL` | `curl -sk -u "$OPENCODE_SERVER_USERNAME:…" https://127.0.0.1:5099/app/` | Expected: the script verifies over plain HTTP without auth while `:5099` is HTTPS + Basic auth; verify manually | `/api/rev` shows served == HEAD |
| `app bundle stale` right after a web build | `grep -l 'pending host apply' web/dist/assets/*.js` | Expected fixed: the check now scans every served chunk, not only `index-*.js` | `test-dashboard.sh` PASS |

## Historical state — 2026-12-18 and earlier


> **New here?** Use [Current state — How to use](#how-to-use) below for the canonical read-only start path, bounded backchannel procedure, and n8n monitoring guide. Older "How to use" sections are historical snapshots.

### How we got here

- Started with the three-node Nebula mesh (`ws24` `10.100.0.24`, `Lighthouse`
  `10.100.0.1`, `Darkhouse` `10.100.0.25`), RustDesk remote desktops, dashboard
  topology, onboarding, and per-node root/user watchdogs. That history remains
  in the "Earlier state — 2026-12-16" section below.
- Hardened the control/transport plane: Nebula fixed listen port `4242`, IPv4
  allow lists, `mesh`/`home`/`tailnet` firewalld zones, Docker `DOCKER-USER`
  policy, endpoint/fallback-IP repair, SSH hardening tooling, and a fleet
  apply script (`scripts/harden-mesh-fleet.py`,
  `scripts/maintenance/apply-mesh-hardening.py`).
- Added database operations and recovery: `scripts/db-ops.py`,
  `scripts/sql/control_plane_v1.sql`, `scripts/db-maintenance.sh`, weekly
  backup/retention timer, SQLite integrity/recovery, and temporary PostgreSQL
  schema/backup validation. Recovered `lifecycle.db`; backed up the ~2 GiB
  OpenCode database with progress/atomic files. Live PostgreSQL control-plane
  provisioning still needs a role/DSN.
- Added desktop/TUI evidence tools: `desktop-forensics.py` (60s SQLite snapshots
  of windows/processes/TTYs/cursor), `opencode-tui-watchdog.py` (evidence-based
  loop detection: R/D + CPU + zero I/O, threshold/cooldown), and
  `recover-opencode-tui.py` (PID-specific recovery). Recorded the earlier
  crosshair lockup root cause: Bash executed Python `import ...` lines and
  invoked ImageMagick `/usr/bin/import`; polyglot `exec python3` headers now
  prevent recurrence.
- Replaced "NetworkManager says connected" assumptions with per-node **network
  truth**:
  - `scripts/maintenance/node-net-watchdog.py` probes per-radio state, driver,
    IP/default route, gateway ping, station retry/beacon telemetry, and MTU.
  - `attached_no_path` (NM connected but gateway unreachable) is treated as
    disconnected; recovery does a scripted manual click (`nmcli connection down`
    → `nmcli connection --wait 8 up`), with hysteresis, circuit breaker,
    duplicate-profile quiesce, and structured `node-network-events.jsonl`.
  - `node-net-fleet.py` deploys/collects all nodes into `node-networks.json`;
    `recovery-status.sh` + `dashboard.mjs` surface node truth, Eero, MTU, soak
    alerts, and the recovery panel. `:4096/recovery` redirects to `:5099/recovery`.
- Investigated Lighthouse's recurring Wi-Fi loss: BCM4331 `b43` shows high
  transmit retries (~50–67%) and intermittent gateway loss while NM still says
  connected. Vendor `wl` migration was hot-tested with automatic rollback:
  module loads but scan fails with kernel `Scan_results error (-22)`; rolled
  back to b43. A reversible b43 channel-pin/`btcoex=0 qos=1 nohwcrypt=1` trial
  improved retry only ~2.3% and was rolled back. Hardware/wired remediation is
  the remaining fix; vendor wl is not retried.
- Added read-only RF/MTU evidence:
  - `eero-net-audit.py` + `eero-contention-analyze.py` use the existing Eero
    session read-only; Eero API 8.0.6 has **no channel or MTU writer**. 24h
    2.4 GHz series: ~14.7% avg, 54% max, only 1 sample ≥40%; correlation vs
    Lighthouse b43 retry ≈ −0.03 → `monitor_read_only`, no Eero writes.
  - `wan-mtu-audit.py` DF-probes gateway/WAN per node; all three nodes are
    1500/1500. Eero's `144caec` SSID is a virtual/backhaul/adjacent BSSID (WPA3,
    same Eero base as hidden `.09`), guest disabled in API, not a usable mesh.
- Added on-demand peer experiments with recorded rollback:
  - `mesh-direct-link.py` + `validate-direct-link.py`: Darkhouse `rt73usb` open
    AP + ws24 USB static join at `10.42.77.124/24` passed ping/TCP22; WPA2/WPA1
    AP failed on rt73usb/wl (wpa_supplicant), so link falls back to isolated
    open mode with **AES-256-CBC+HMAC-SHA256** application payloads.
  - `mesh-fallback.py` + `activate-fallback-e2e.py` orchestrated host/client
    fallback with simulated primary failure, static join/leave, expiry timer,
    watchdog pause/resume, and cleanup; `D_E2E_PASS` recorded.
  - Because a continuous open AP with shared/NAT is imprudent, fallback was
    deactivated everywhere (`deactivate-fallback-all.py` recorded PASS) and
    remains **disabled by default** with a security plan
    (`fallback-security-plan.json`).
- Built an encrypted **spare-radio backchannel** for status/guidance:
  - `wifi-backchannel.py` + `backchannel-e2e.py`: Darkhouse `wlp0s18u1u1`
    (`rt73usb`) hosts isolated no-NAT `10.42.78.1/24` while `wlp5s0` (`wl`)
    stays primary uplink; ws24 USB → `10.42.78.124/24`, Lighthouse zd →
    `10.42.78.101/24`; static `never-default=true`.
  - WPA2 AP is attempted first; rt73usb/wl reject it, so explicit
    `--allow-open-link` isolated fallback uses OpenSSL **AES-256-CBC +
    HMAC-SHA256** authenticated envelopes for all status/guidance (no Python
    `cryptography` dependency; OpenSSL CLI works on every node). Guidance covers
    `recover_primary`, `monitor_rf_risk`, `standby`.
  - Hardened for bounded live use now: server binds only `10.42.78.1:8787`,
    allows only peers `10.42.78.101`/`10.42.78.124`, creates a firewalld
    `backchannel` zone allowing only `tcp/8787` when firewalld is active and
    clears old ports on cleanup, authenticates timestamped envelopes and rejects
    replays, requires explicit `--arm` + `--hold-seconds N` (max 3600s) to keep
    the channel up, supports `--rotate-keys` (archives old keys, writes new
    0600), and always cleans up on timeout/Ctrl-C.
  - Peer bus/request signals: every guidance response now includes compact
    peer summaries and stale-peer alerts (`peer_missing_alert` after 120s);
    clients can submit encrypted allowlisted recovery requests
    (`--request-action node_net_watchdog_once|mesh_soak_report|recovery_status|backchannel_plan`)
    queued to `requests.jsonl` for operator review — never executed
    automatically. Hold-sync failures retry once with error detail logged;
    Darkhouse preflight uses separate `sudo` `nmcli` calls.
  - Added `scripts/maintenance/llm-operator.py`, a persistent allowlisted
    Unix-socket console the LLM can drive across tool calls (`--serve` /
    `--start` / `--send status|soak|recovery|eero|eero-analysis|mtu|
    backchannel-plan|selftest-node|selftest-backchannel|selftest-soak|
    tail-e2e|history N|ping|help|shutdown` / `--stop`), with bounded output
    logged to `data/observability/llm-operator.db`; no arbitrary shell or
    arguments accepted. A foreground `--serve` was also interacted with live
    (ping/status/help/history) and shut down rc=0.
  - Single hidden sudo password prompt + `sudo -S` + stale server/profile cleanup
    + preflight/postflight `--cleanup` (including `cleanup_firewalld()` clearing
    backchannel ports); latest recorded armed 600s hold
    `20261218T122419Z-wifi-backchannel-use.cast/.txt` passed (`rc=0`, 775s total,
    19/19 hold syncs, cleanup failures 0; `BACKCHANNEL_E2E_PASS`, all primaries
    restored, no backchannel profiles/processes).
- Added continuous soak/alerting and terminal evidence:
  - `mesh-soak-report.py` rolls up node events/retries/incidents/recovery latency,
    MTU, and Eero snapshots; alerts require sustained b43 retry ≥0.60 across 3
    consecutive samples or Eero ≥3 non-overlapping 24h samples ≥40% (or avg
    ≥40%); current Eero rolling-snapshot false-positive was fixed.
  - `run-recorded-operator.py` wraps operator commands in asciinema 3.0.0,
    stores `.cast` (timestamped timing/events) + `.txt` (plain text) under
    `data/observability/asciinema/`, and appends `index.jsonl` with the real
    child exit code. Use this for any privileged operator test.
- Added **resource-contention monitoring** alongside connectivity:
  - `observability-extras.py` samples local `/proc` (load1, PSI IO `full
    avg10`, memory, swap, D-state, CPU count) and 24h local `syswatch.db` peaks,
    plus current `/proc` on Darkhouse and Lighthouse over the existing SSH
    calls — no new daemon and no writes.
  - It evaluates documented thresholds (IO full ≥30%, load ≥2/CPU, available
    memory <15%, swap used ≥50%, D-state ≥5), writes `resources` /
    `resource_issues` in `backchannel.json` and `host_resources` in
    `n8n.json`, and surfaces flags in `/app/#network` and `/app/#n8n`.
  - Audit finding: **ws24 resource contention** — 24h peaks IO full 65.2% (avg
    10.0%), load1 19.77 on 4 CPUs (4.94/CPU), available memory min 0.83 GB
    (11.6%), swap max 3.79 GB (52.7%), D-state max 19, and 9 `io-stall` events;
    Darkhouse/Lighthouse current samples were normal. Flags are diagnostic, not
    automatic remediation.

### Where we are

- **Nodes:** latest `node-networks.json` (2026-12-18) reports ws24, Lighthouse,
  and Darkhouse all `healthy` on their primary paths; **Lighthouse** still has
  historical `b43` RF risk and the last recorded backchannel guidance (stale) is
  `monitor_rf_risk`/`degraded` — monitor, do not retry vendor `wl`. All
  WAN/gateway MTUs 1500; RustDesk 1.5.5 port 21120; Nebula control links up.
  Latest soak snapshot: 1,408 samples / 84,147s (~1,402 min), 57 incidents,
  56 successful recoveries / 18 failed (failures are historical
  test/duplicate-profile quiesce attempts), 0 active alerts; Eero 2.4 GHz avg
  15% / max 18%, `action=none`.
- **Current flagged issues (2026-12-18 audit):**
  - **ws24 resource contention (critical flags):** IO full pressure 24h peak
    65.2% (avg 10.0%, current ~3–10%), load1 19.77 on 4 CPUs (4.94/CPU peak),
    available memory min 0.83 GB (11.6%), swap used max 3.79 GB (52.7%),
    D-state max 19, 9 `io-stall` events in 24h. Current swap remains ~3.8 GB and
    current load 3–9; investigate with `scripts/pressure-watch.sh` (twice, ~60s
    apart), `io-stall` events/D-state (`sqlite3`, `python3`, `journalctl`,
    `kworker` seen historically), and top CPU/memory holders. This can delay
    backchannel sync/SSH collection, recovery timers, and n8n SQLite snapshots.
    Do not kill processes automatically from the monitor.
  - **Backchannel connectivity/RF:** on-demand AP is **idle** (`mode managed`);
    latest recorded run `20261218T122419Z` passed 19/19 syncs with cleanup
    failures 0. Peer summaries/node guidance are from 07:36 and are now marked
    `(stale)`; this is not a live heartbeat. Lighthouse b43 remains the known RF
    risk; Eero has no sustained contention alert and stays read-only/monitor-only.
  - **n8n:** running via loopback-only `n8n-metrics.service`
    (`N8N_METRICS=true`, `N8N_PATH=/n8n/`, `127.0.0.1:5678`); health/readiness/
    metrics 200 and UI shows `editor listening (loopback)`. DB is symlinked to
    `/mnt/nvme/n8n-data/database.sqlite` (backup `~/.n8n/database.sqlite.pre-nvme-20261218T145645Z`);
    workflows 15/10 active; default n8n retention pruned old 2025 execution rows.
    Internal Prometheus/Grafana (14 official dashboards + alert rules) run
    loopback-only; the approved `@nonagenticai/n8n-nodes-observability@0.2.3`
    add-on is installed and `/app/#n8n-editor` opens the editor through the
    authenticated bridge. Active workflow `IQAW6WPIPXmp6yA8` (Network page
    watch) runs every 5 min against `backchannel.json` and writes
    `data/observability/backchannel-n8n-report.md`; template at
    `docker/n8n-observability/workflows/network-page-watch.json`.
- **Fallback/backchannel:** all fallback timers are **inactive/disabled**; no
  `mesh-direct-*` or `wifi-backchannel-*` profiles/processes/open AP remain.
  Backchannel is validated on-demand only; WPA2/WPA3 AP hardware is still needed
  for link-layer encryption (currently app-layer AES-CBC+HMAC over isolated
  no-NAT open link). `fallback-security-plan.json` and
  `fallback-hardware-eval.json` record options and rejections.
- **Background peer network capabilities now:** encrypted node status/guidance,
  peer summaries and stale-peer alerts, allowlisted recovery request queue,
  bounded armed sessions with key rotation/cleanup, local evidence relay, and
  LLM-checkable operator daemon. **Deferred:** per-node keys/replay DB,
  automatic command execution with signed approvals, dynamic host election,
  full IP mesh/WireGuard overlay, continuous open AP (rejected until secure
  WPA2/WPA3 hardware exists).
- **Visualizations + n8n + resource monitoring:** `observability-extras.py`
  refreshes read-only `data/observability/backchannel.json` and `n8n.json` every
  30s. The collector writes the n8n snapshot first, fetches Lighthouse and
  Darkhouse concurrently with bounded timeouts, exposes `collection_ms` (latest
  full collection ~1.3–1.5s), aggregates n8n execution stats in SQL, excludes
  soft-deleted rows, and no longer loads workflow `nodes` JSON into Python
  (SQLite `json_array_length` only). `/app/#network` includes the **Encrypted
  spare-radio backchannel** panel with on-demand/AP-idle/AP-active state,
  snapshot age, latest PASS/FAIL + hold sync bar, peer/node staleness, host RF
  from `iw dev wlp0s18u1u1 info/station dump` with counter deltas, **resource
  contention flags** (IO/load/memory/swap/D-state + 24h local peaks), queued
  requests, provenance, and top **Backchannel PASS/FAIL** jump button. The
  **`/app/#n8n` tab** shows version, DB size/modified time, snapshot age,
  stopped/listening state, health/readiness chips when listening, execution
  health/statuses including `other`, success rate, workflows with per-workflow
  success percentage/error highlighting, recent executions, historical notice,
  and a ws24 host-resource warning. No n8n credentials/node parameters/secrets
  are exposed. Backend routes `/api/backchannel` and `/api/n8n` serve the
  snapshots. Playwright (Chromium + real Google Chrome) verified both pages at
  desktop 1440x1000 and mobile 390x844 with zero page errors, zero non-abort
  failed requests, and no horizontal overflow; n8n mobile table scrolls at 680px
  with a swipe hint. Reusable check: `scripts/test-backchannel-n8n.py`.
- **Timers:** `node-net-watchdog.timer` active on all three nodes; ws24 user
  timers include `observability-cycle.timer` (sequential coordinator for
  topology-collect, node-net-fleet, mesh-soak-report, desktop-forensics,
  lifecycle-watch with phase offsets, `OnUnitInactiveSec=15s`, jitter, idle IO),
  plus `observability-extras`, `eero-net-audit`, `wan-mtu-audit`, `host-autoheal`,
  `opencode-tui-watchdog`, `recovery-panel`, `wifi-reconcile`, and
  `db-maintenance` timers; plus loopback `n8n-metrics.service` and
  `n8n-observability` Docker stack. `timer-stagger.py --apply` added
  jitter/idle-I/O to 22 installed user timer/service files; root
  `node-net-watchdog`/`peer-health`/`system-autoheal` renderers were patched for
  jitter but live root units still need operator sudo. Earlier legacy timers
  for the five coordinated tasks are disabled; old wifi-monitor/device-manager
  units and dispatcher hook remain disabled with backups.
- **Secrets:** app/Wi-Fi keys and Eero cookie live only outside the repo
  (`~/.config/wifi-backchannel.{key,psk}`, `~/.config/mesh-direct-link.psk`,
  `~/.local/share/eero-cookies`, mode 0600); never printed/logged/committed.
  `data/observability/` is gitignored (DBs, reports, asciinema recordings).
- **Residuals:** Lighthouse b43 needs hardware/wired remediation (see
  `lighthouse-hardware-remediation-plan.json`); Eero `144caec` not usable;
  Eero diagnostics remain manual/no writes; PostgreSQL live DSN/role still
  unprovisioned; open backchannel link is temporary on-demand only.

### Triage, implementation, and findings — 2026-12-18 (this round)

#### 1. ws24 resource-contention triage (`pressure-watch`, read-only)

Two baseline runs ~63s apart (`logs/pressure-20261218T164305Z.log` and
`164408Z`) plus earlier burst captures (`163026Z`, `163738Z`) were compared with
`/proc/pressure/*`, `/proc/loadavg`, memory/swap, D-state waiters, top CPU/mem
holders, `/proc/<pid>/io`, and systemd timer schedules. No process was killed by
the monitor.

- **Observed:** periodic PSI IO `some avg10` bursts up to **87%**, CPU `some`
  16–36%, memory pressure episodes (memory `some` up to 45.7%, available down to
  **0.92 GB**), swap ~3.5–4.2 GB used, and D-state storms containing `python3`,
  `sqlite3`, `journalctl`, `nmcli`, `btrfs-transaction`, and `btrfs` extent
  reads. A 75s post-jitter sample still showed a sustained IO burst (IO `some`
  avg10 up to 87%) with `sqlite3 lifecycle.db` waiting ~39s and
  `desktop-forensics --snapshot` waiting ~34s.
- **Storage finding:** `data/observability` is on `/home` btrfs `/dev/sdb3`
  (`btrfs rw,compress=zstd:1`), while `data/opencode` already resolves to
  `/mnt/nvme/opencode-data`. On the slow `/home` device sit
  `desktop-forensics.db` (~133 MB, 2,487 snapshots) and `lifecycle.db` (~50 MB,
  151,941 unit rows + 237,045 timer rows + 77,377 container rows) with **no
  indexes**, so lifecycle queries do full scans and compete with other writers.
- **Timer finding:** many user/root timers shared identical `OnBootSec`/
  `OnUnitActiveSec` cadences and fired together (e.g. timer-list last runs at
  `11:33:34`/`11:34:05` across desktop-forensics, mesh-soak-report,
  lifecycle-watch, topology-collect, node-net-fleet, observability-extras,
  host-autoheal, recovery-panel, opencode-tui-watchdog). This created
  thundering-herd D-state bursts on top of the slow-disk baseline.
- **Other load:** long-lived `opencode` (`~34%` CPU, `~2.4 GB` RSS), dashboard
  `node` process large reads/writes, and the 1s `net-live` sampler contribute
  to the sustained floor. New internal `n8n`/Grafana/Prometheus services add a
  small but real memory/CPU cost; monitor them in the same resource view.
- **Implemented mitigation:** `scripts/maintenance/timer-stagger.py --apply`
  updated 22 installed user timer/service units: added `RandomizedDelaySec`
  (4–30s by cadence) and `IOSchedulingClass=idle`/`Nice=10` for heavy
  samplers (`desktop-forensics`, `topology-collect`, `mesh-soak-report`,
  `node-net-fleet`, `observability-extras`, `wifi-reconcile`, `eero-net-audit`,
  `wan-mtu-audit`). Timer next-run epochs are now spread rather than aligned.
  The same values were patched into the repo installers for persistence.
- **Follow-through chosen by operator:** hot-SQLite migration via symlink,
  both timer strategies (offsets/inactive cadence/jitter + consolidation),
  SQLite code fixes + community n8n node evaluation, and read-only
  drilldowns/alerts. Results are in section 4 below. Root/system timer jitter
  still requires operator sudo where `sudo -n` is unavailable.

#### 2. n8n metrics + internal Prometheus/Grafana (implemented)

- `scripts/maintenance/n8n-observability.py --up` installs/enables the
  `n8n-metrics.service` user unit with `N8N_METRICS=true`,
  `N8N_LISTEN_ADDRESS=127.0.0.1`, `N8N_HOST=127.0.0.1`, `N8N_PORT=5678`; starts
  n8n loopback-only; starts `docker/docker-compose.n8n-observability.yml` with
  Prometheus (`127.0.0.1:19090`) and Grafana (`127.0.0.1:3001`, anonymous
  Viewer); waits for health/readiness/metrics, Prometheus target `n8n=UP`,
  Grafana DB ok, and loopback-only listener checks.
- Verified live: `/healthz`, `/healthz/readiness`, and `/metrics` return 200;
  Prometheus query `up{job="n8n"} == 1`; Grafana datasource proxy returns the
  same UP series; 14 official dashboards are provisioned from
  `n8n-io/n8n-observability` commit `9c70d438a83f040a8cd3a48213d4e0f9f950bc23`
  (MIT) under `docker/n8n-observability/grafana/dashboards/`. All three
  listeners are bound to `127.0.0.1` (verified with `ss`).
- **Version caveat:** n8n 1.95.3 exposes 34 `n8n_*` metric names (Node process/
  event-loop/heap, active workflow count, etc.); newer dashboard panels for
  DB pool, webhook/form histograms, workflow info, durable scheduler, system
  tasks, queue/Redis/K8s need newer n8n or exporters and will be empty until a
  deliberate upgrade. `/metrics` must remain internal and off untrusted
  networks; use an SSH tunnel for remote Grafana/Prometheus access.

#### 3. Backchannel link/transport hardening (implemented, self-tested)

- **Layer-2 isolation:** NetworkManager supports `802-11-wireless.ap-isolation`
  since 1.28 (host versions 1.54.3/1.58.1). `wifi-backchannel.py` AP profiles
  now emit `ap-isolation=1`; `nmcli --offline` rendered the exact keyfile
  property, and `start_host` verifies/logs the live property after AP start.
  The AP interface is not bridged; no bridge-port/VLAN is present. If it is
  ever bridged, apply bridge-port isolation/VLANs as well.
- **Forward-secret transport:** optional `--tls-ca`, `--tls-cert`, `--tls-key`
  (and client `--tls-server-name`) wraps the existing authenticated envelope
  in **TLS 1.3 mutual-certificate** transport: both sides require a client
  certificate and CA verification, keys must be mode 0600, and server/client
  handshakes are tested in `wifi-backchannel.py --self-test`. A full local
  server+client encrypted request/guidance exchange over TLS 1.3 also passed
  (`standby`, `TLSv1.3`). The AES-CBC+HMAC envelope remains as defense in depth.
  Certificates need a server SAN matching the server address (e.g.
  `IP:10.42.78.1`) and client EKU `clientAuth`.
- **Live radio verification not rerun:** interactive sudo on ws24/Darkhouse is
  unavailable to this agent; the existing recorded PASS remains evidence for
  the on-demand link, and the new AP-isolation/TLS code is self-tested and
  keyfile-verified. Run a recorded bounded e2e with operator credentials to
  validate the live AP property; do not leave an open AP running.

#### 4. User-selected follow-through (implemented)

- **Hot SQLite migration to `/dev/sda3` (`/mnt/nvme`):** added
  `scripts/maintenance/migrate-observability-storage.py` (`--plan/--apply/--self-test`).
  `--apply` stopped only the affected writers, checkpointed WAL, used SQLite
  backup + `PRAGMA integrity_check`, created `/mnt/nvme/observability-data`,
  moved `lifecycle.db` and `desktop-forensics.db` there, replaced repo paths
  with symlinks, and restarted the timers. Backup originals remain as
  `data/observability/*.pre-nvme-20261218T130606Z*`. Verified WAL/SHM sidecars
  now live on `/mnt/nvme` (`/dev/sda3`, btrfs), reads through symlinks work, and
  the web/dashboard container was **not** restarted (dashboard-read DBs remain
  untouched on repo path). Storage snapshots now appear in `backchannel.json`
  and the Network panel.
- **SQLite read/write code improvements:**
  - `scripts/lifecycle-watch.sh`: added a single `dbq` helper with
    `busy_timeout=5000` + `synchronous=NORMAL`, indexes on
    `units(unit, ts)`, `units(ts)`, `containers(name, ts)`,
    `timers(unit, ts)`, `flags(kind, resource, ts)`, and `PRAGMA optimize`.
    First run created the indexes; repeated full scans are avoided.
  - `scripts/maintenance/desktop-forensics.py`: added `PRAGMA synchronous=NORMAL`,
    `PRAGMA journal_size_limit=67108864`, and `PRAGMA wal_autocheckpoint=1000`
    while retaining WAL/busy_timeout and snapshot retention.
  - `observability-extras.py` reports `storage` file placement/mount/source/size
    and raises a warning if hot DBs fall back to `/home`; the UI shows
    `Observability storage placement (read-only)` with a `hot DBs on /mnt/nvme`
    chip. This is read-only (no dashboard action buttons).
- **Both timer strategies implemented:**
  - `scripts/maintenance/observability-cycle.py` + `observability-cycle.timer`
    now coordinate the five heavy periodic tasks sequentially with fixed phase
    offsets, `OnUnitInactiveSec=15s` (instead of stacking `OnUnitActiveSec`),
    `RandomizedDelaySec=3s`, and `IOSchedulingClass=idle`/`Nice=10`:
    topology-collect (15s offset 0), node-net-fleet (30s offset 15),
    mesh-soak-report (60s offset 30), desktop-forensics (60s offset 0),
    lifecycle-watch (60s offset 45). The separate legacy timers for those five
    were disabled; `observability-extras.timer` and safety/recovery timers
    remain independent. First coordinator checks showed fast sequential runs
    (topology ~1.7s, desktop-forensics ~1.25s, node-net-fleet ~2.85s).
  - `timer-stagger.py` remains for the remaining user timers; root/system
    renderers were patched but live root timers still need operator sudo.
  - Periodic samples (window snapshots, container states, soak rollups) do not
    map cleanly to event-only triggers; consolidation + phase offsets +
    inactive cadence avoids overlap without changing data semantics.
- **Read-only drilldowns + alerts:** Prometheus now loads
  `docker/n8n-observability/alerts.yml` with `N8nMetricsTargetDown` (2m),
  `N8nMetricsAbsent` (5m), and `N8nEventLoopLagHigh` (>0.5s for 5m); verified
  via `/api/v1/rules` with health `ok`. 14 official n8n dashboards remain
  provisioned in loopback Grafana; `:5099` adds storage placement visibility and
  keeps manual/runbook-only recovery. Remote drilldown uses SSH tunnels to
  loopback Grafana/Prometheus. Alert rules are visible at
  `http://127.0.0.1:19090/alerts` / `/api/v1/rules`; no notification receiver
  (Alertmanager/Slack) is configured yet, so this is read-only alert state only.
- **n8n community add-on evaluation (not installed):** evaluated
  [`@nonagenticai/n8n-nodes-observability`](https://github.com/nonagenticai/n8n-nodes-observability)
  (Prometheus/Loki/Grafana query + metric push; community package; needs
  install/restart/credentials and compatibility review with n8n 1.95.3) and
  [`n8n-nodes-local-hardware-monitor`](https://github.com/DanEvenSegler/n8n-nodes-local-hardware-monitor)
  (local CPU/memory/disk/service/Docker trigger nodes; would add polling load to
  this constrained host and risks self-triggering loops). Verified partner/cloud
  nodes (Checkmk, Gatus, Pulsetic, Uptime, etc.) require external services or
  accounts. Decision: keep built-in n8n metrics + official dashboards +
  Prometheus alert rules; revisit the observability community node after a
  deliberate n8n upgrade and trust/version review if workflow-driven alert
  enrichment is needed. No third-party plugin was installed.
- **Residual contention:** `observability.db`, `code.db`, `ux.db`, and
  `~/.n8n/database.sqlite` still reside on `/home`; long-lived `opencode`
  (~36% CPU, ~2 GB RSS), dashboard node reads, and daily workload remain. A
  pressure-watch sample after migration/coordinator still showed IO/CPU bursts
  (IO `some avg10` ~50% at 18:17Z), so moving the n8n DB to `/mnt/nvme` with a
  controlled n8n stop/symlink/restart, and planning a dashboard-container mount
  for remaining observability DBs, are the next storage options. Do not
  auto-kill processes from the monitor.

#### 5. User-selected follow-through — n8n editor, plugin, desktop icon, System view

- **n8n inside the app:** `scripts/maintenance/n8n-editor-proxy.py` and
  `n8n-editor-proxy.service` add a host-side bridge on Docker gateway
  `172.28.0.1:5679`; only Caddy's compose-network IPs (`172.28.0.2`/`.3`,
  since Docker may reassign `.2` vs `.3` when containers are recreated) may
  connect. The bridge requires
  the dashboard HTTP Basic auth, strips that Basic header, and relays HTTP +
  WebSocket to loopback n8n. `n8n-metrics.service` sets `N8N_PATH=/n8n/`; Caddy
  maps `/n8n/*` (path stripped) and `/rest/*` to the bridge; `/app/#n8n-editor`
  embeds `/n8n/` in an iframe with **Open in new tab**. n8n's existing
  `global:owner` login remains; direct `127.0.0.1:5678` and `/metrics` stay
  loopback-only. Playwright verified desktop/mobile iframe/proxy with zero bad
  responses/errors/overflow.
- **n8n add-on installed:** allowlisted `@nonagenticai/n8n-nodes-observability@0.2.3`
  (Apache-2.0, 27 files, no install scripts) installed with `--ignore-scripts`;
  metadata backup `~/.n8n/nodes/package.json.bak-20261218T145304Z`. It adds the
  **Observability Node APIs** node for Prometheus/Loki/Grafana queries and
  metric/log push/Pushgateway/metering; configure credentials in the editor
  (none in repo/collector). `n8n-plugins.py --status|--install observability`
  manages the allowlist; n8n restarted healthy.
- **n8n DB on `/dev/sda3`:** `migrate-observability-storage.py --plan-n8n/--apply-n8n`
  moved `~/.n8n/database.sqlite` to `/mnt/nvme/n8n-data/database.sqlite` via
  SQLite backup + integrity check, symlink, and service restart; backup
  `~/.n8n/database.sqlite.pre-nvme-20261218T145645Z`. WAL/SHM are on NVMe.
  Starting n8n applied default retention and pruned the old 2025 execution rows
  (workflows 15/10 active; current executions come from the Network page watch
  workflow).
- **Network page watch workflow:** active workflow `IQAW6WPIPXmp6yA8`
  (“Network page watch — backchannel & resource flags”) runs every 5 minutes,
  reads `data/observability/backchannel.json`, evaluates the same resource/
  storage/stale-peer flags as `/app/#network`, writes
  `data/observability/backchannel-n8n-report.md`, and routes to Alert/Healthy
  branches. Manual execution `80` succeeded. Template:
  `docker/n8n-observability/workflows/network-page-watch.json`.
- **NetworkManager taskbar icon repaired:** `network-manager-applet-1.36.0` was
  installed with valid autostart, but `nm-applet` was absent and `host-autoheal`
  had an open circuit after repeated failed starts; `.xsession-errors` showed a
  prior `nm-applet` GLib critical and systray plugin restart. Backed up
  `/mnt/nvme/syswatch/autoheal.json` to `.bak-20261218T195220Z`, cleared the
  `nm-applet` circuit/history entry, and started `/usr/bin/nm-applet` with the
  active XFCE session environment (`DISPLAY=:0`,
  `XAUTHORITY=/run/lightdm/owner/xauthority`,
  `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`,
  `XDG_RUNTIME_DIR=/run/user/1000`). Process is stable, `host-autoheal` reports
  `nm-applet running ok`, and the System tab shows it healthy; no panel restart
  was needed. Recurrence check: `host-autoheal.py --status` and `.xsession-errors`.
- **Read-only `/app/#system` view:** collector writes `system.json` every 30s and
  `/api/system` serves it. Shows apps/processes (nm-applet, XFCE, OpenCode),
  system/user services/timers, Docker containers, ws24 resources/storage, and
  deduplicated recent journal warnings/errors + lifecycle/autoheal/resource/
  storage state issues (secrets redacted), plus **USB root-disk driver/quirk
  and `wl` blacklist state**; links to Network and n8n Editor, with
  a loopback SSH-tunnel note for Grafana/Prometheus. No actions/auto-kill. Latest
  live sample: 4 apps (all healthy), 14 services, 8 containers, 27 deduped events
  (5 errors/22 warnings); nm-applet running/ok.
- **Verification:** executor self-tests, updated Playwright Network/n8n/System/
  n8n-Editor desktop+mobile, `readme-audit`, and service/loopback checks pass.

### Crash incident — 2026-12-18 19:11/19:20 (kernel panic, sdb/sdc)

**Root cause identified:** ws24's root and `/home` filesystems are on the
external 1 TB USB HDD `/dev/sdb3` (Seagate ST1000LM035 behind a JMicron JMS578
bridge, USB ID **`152d:0578`**). The kernel is binding the **`uas`** driver
(`lsusb -t`: `Driver=uas`), while the boot quirk in `/proc/cmdline`,
`/etc/default/grub`, and `/etc/modprobe.d/99-jms583.conf` covers only the wrong
ID **`152d:0583`**. Under load, JMS578/UAS resets can drop/re-enumerate the root
disk (`sdb` errors followed by `sdc` registration while old `sdb` remains),
which loses `/`/`/home` and causes the observed kernel panic. The panic text was
not persisted because the journal and root FS are on that same failing USB
disk; `/sys/fs/pstore` was empty.

**What was happening before the crash:** the 19:12–19:20 boot (`-1`) showed a
boot-time **I/O storm** on the root/home USB HDD: PSI `io_full` 40–88%,
D-state 10–31, load1 10–21, while available RAM stayed 5–6.7 GB (swap 0) — not
a memory/OOM event. n8n was starting 10 active workflows and Docker/Postgres
recovery was running when the journal stopped at 19:20:10 (last syswatch
19:20:41); current boot starts 19:23:35. The earlier 16:00 crash was a separate
memory/zram thrash incident. The 17:49–19:11 boot was calm at its last samples
(load1 ~9, available RAM ~2.3 GB, IO ~2–7%) and stopped at 19:11:11 before the
19:12:58 unclean boot.

**Also found (secondary):** the unused proprietary Broadcom `wl` module loads
on every boot (`refcount 0`), taints the kernel and logs an unpatched-return-
thunk/security-mitigations warning. ws24 has only Realtek wireless hardware, so
it should be blacklisted.

**Staged fix (requires operator sudo + reboot; never unbind the live root
disk):**

```bash
python3 scripts/maintenance/usb-uas-guard.py --plan
sudo python3 scripts/maintenance/usb-uas-guard.py --apply
# reboot, then verify:
grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline   # expect 152d:0578:u,152d:0583:u
lsusb -t     # expect Mass Storage Driver=usb-storage at 5000M, not Driver=uas
lsusb | grep -i '152d:0578'                        # JMicron JMS578 still attached
lsmod | grep -E '^wl |^radeon '                    # expect neither wl nor radeon loaded
grep -o 'modprobe.blacklist=[^ ]*' /proc/cmdline   # expect modprobe.blacklist=radeon,wl
```

Note: the `uas` module can remain loaded with refcount 0 even when the disk is
correctly bound to `usb-storage`; verify the binding with `lsusb -t`, not module
absence.

The script backs up `/etc/default/grub` and updates all grubby kernel entries
plus `/etc/modprobe.d/99-jms578-uas.conf`, and blacklists `wl`. The System tab
now flags both risks (`USB root disk 152d:0578 via uas · quirk missing` and
`wl loaded`); staged status is read-only evidence until the reboot. Structural
long-term option: move root/home off the USB HDD onto the internal SATA SSD
`/dev/sda` (currently `/mnt/nvme`/Postgres).

**Post-crash access-plane note:** on this unclean boot Docker reported the old
Caddy container as `running` with no containerd task and empty
`NetworkSettings.Ports` (so `:5099` refused connections even though `docker ps`
showed the port mapping). Removing/recreating `opencode-caddy` and recreating
`opencode-deepseek-web` restored `:5099`/`:4096`. The recreated Caddy received
compose IP `172.28.0.3` while the bridge allowlist had only `.2`, causing
transient `/n8n/` 502s; `n8n-editor-proxy.py` now allows Caddy `.2` and `.3`
and `/n8n/` returns 200. System/Network Playwright then passed. If Caddy/Docker
staleness recurs after an unclean shutdown, restart Docker or
recreate the caddy/web containers before assuming the dashboard app is broken.

### Reboot regression — 2026-12-18 20:55–21:12 (two failed reboots)

**Trigger:** `sudo python3 scripts/maintenance/usb-uas-guard.py --apply` ran at
20:54:57, then a clean shutdown/reboot at 20:55:55 (journal stopped 20:56:01).

**What the logs prove:**

- **Attempt 1 (20:56–20:59):** no kernel/journal entries exist between the
  clean shutdown end at 20:56:01 and kernel start at 20:59:11 (3m10 gap); the
  machine did not write a boot ID or UTMP entry for that interval.
- **Attempt 2 (20:59:11–20:59:45):** kernel and initrd reached early userspace
  (`sdb` root mounted, `UAS is ignored … using usb-storage instead`, `/mnt/nvme`
  mounted, `journal-flush` done), then logs stop abruptly at **20:59:45.526**
  with no shutdown, no panic record, no unit failure, and no pstore (empty);
  next boot starts 21:04:23. `clocksource: Watchdog remote CPU 3 read timed
  out` appeared once at 20:59:12 in this boot only. The final cause of the
  34s cutoff is not provable from persisted logs (hard hang vs watchdog/hardware
  reset vs forced power cycle).
- **Boot 3 (21:04:23, current):** succeeds, but takes **8m05s to graphical**
  (`systemd-analyze`: `docker.service` 4m25 due a `containerd` start timeout +
  stale sandbox cleanup, `opencode-boot-recover` 1m05, USB block-device units
  42.8s). Not a panic; very slow boot on the USB root HDD after unclean shutdown.

**Confirmed regression in our guard script:** `ADD_ARGS` used
`modprobe.blacklist=wl`, while `render_grub()` wrote `radeon,wl`. Grubby's
`--update-kernel=ALL` removed `modprobe.blacklist=radeon` and applied only
`modprobe.blacklist=wl`; current `/proc/cmdline` and `/etc/default/grub` lack
`radeon`, and current `lsmod` shows `radeon` loaded alongside `amdgpu` (boot 0
kernel log: `[drm] radeon kernel modesetting enabled.`). This GPU-driver probe
race is the strongest software suspect for the early-boot freeze on attempt 2
(boot -1 stops just before GPU initialization; boot 3 happens to survive it).
It is **not** the UAS fix: the quirk worked (`Driver=usb-storage`, no sdb/sdc
errors), and `wl` stayed unloaded.

**Fixed in repo:** `usb-uas-guard.py` now uses
`modprobe.blacklist=radeon,wl` in `ADD_ARGS`, removes stale
`modprobe.blacklist=wl`/`radeon` entries, and its `--self-test` guards both.
The collector/System tab now also warns when `radeon` is loaded without the
blacklist.

**Operator repair (requires sudo + reboot):**

```bash
python3 scripts/maintenance/usb-uas-guard.py --plan
sudo python3 scripts/maintenance/usb-uas-guard.py --apply
# after reboot verify:
grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline   # 152d:0578:u,152d:0583:u
grep -o 'modprobe.blacklist=[^ ]*' /proc/cmdline   # modprobe.blacklist=radeon,wl
lsusb -t | grep 'Mass Storage'                     # Driver=usb-storage
lsmod | grep -E '^wl |^radeon '                    # no output
```

**Secondary contributors to slow/failed-looking boots:** root/home and Docker
data remain on the external USB HDD; after an unclean shutdown `containerd`
timed out once and Docker took 4m25 to load/clean stale containers (boot 3).
A clean boot can still take minutes until root/home is moved to the internal
SATA SSD `/dev/sda3` (currently `/mnt/nvme`). `nmb.service` (Samba) also fails
after 45s but is unrelated to boot completion. If the pre-kernel 3m10 black
gap or the early-boot hard cutoff recurs after the radeon blacklist is restored,
capture a console photo/serial log and check whether the hardware watchdog
(`sp5100_tco`, 60s heartbeat) or the JMS578/USB root is resetting.

### Off-root boot evidence capture — implemented 2026-12-18

The root/home disk is also the journal disk, so when `/dev/sdb3`/Btrfs fails,
journald cannot persist the errors. `scripts/maintenance/kernel-console-capture.py`
now tails the current boot's kernel journal and writes off-root evidence to the
internal NVMe SSD:

- `/mnt/nvme/ws24-logs/kernel-console.log` — every kernel line (8 MB × 5 roll);
- `/mnt/nvme/ws24-logs/kernel-capture-errors.log` — filtered Btrfs/sdb/sdc/USB
  reset/panic/OOM/watchdog lines, each line flushed and `fsync`ed (8 MB × 5).
- The unprivileged user service writes separate `kernel-console-user.log` and
  `kernel-capture-errors-user.log` files when the canonical log is root-owned or
  no root capture service is installed.

The user service `ws24-kernel-capture.service` is installed, enabled and active
(it starts with `user@1000` because `Linger=yes`); it seeds the current boot's
last 10,000 kernel lines on start and follows new lines. Auto-recovery restarts
xfce4-panel with the live `SESSION_MANAGER`/display environment, and screen-size
detection reads `_NET_DESKTOP_GEOMETRY` via `xprop` so a 1600px panel is not
misclassified as missing. Status:
`python3 scripts/maintenance/kernel-console-capture.py --status`. The System
tab reads the newest `boot_capture` file and shows capture bytes/time, EFI pstore state, and
captured critical lines. One root command installs early boot coverage and does
the snapshot/GRUB cleanup below:

```bash
sudo python3 scripts/maintenance/boot-housekeeping.py --apply
# read-only preview (optional): python3 scripts/maintenance/boot-housekeeping.py --plan
```

`efi_pstore` remains disabled by design (`pstore_disable=Y`,
`CONFIG_EFI_VARS_PSTORE_DEFAULT_DISABLE=y`); enabling it needs a firmware test
and kernel argument, so the NVMe capture is the reliable path.

### Fedora 45 internal SSD access — hybrid read-only mounts + dashboard controls

Chosen after reviewing options (dashboard helper, auto-mount, hybrid, script
only): **hybrid**. Persistent read-only `/etc/fstab` entries give zero-prompt
Dolphin visibility at boot (`Fedora45-Root`, `Fedora45-Home`), while the
System tab card in `/app/#system` shows live mount state and offers
root-password-protected Mount/Unmount controls. No Cockpit or extra web admin
daemon is installed.

Design references: Cockpit's unprivileged-web/narrow-privilege boundary
(https://cockpit-project.org/blog/is-cockpit-secure.html), sudo stdin password
semantics and argv/history warnings
(https://www.baeldung.com/linux/sudo-non-interactive-mode), systemd.mount
fstab/unit guidance
(https://www.freedesktop.org/software/systemd/man/latest/systemd.mount.html),
and Btrfs `subvol=`/mount hardening options
(https://btrfs.readthedocs.io/en/latest/ch-mount-options.html).

Implementation:

- `scripts/maintenance/f45-storage-helper.py` — unprivileged owner user service
  `ws24-f45-storage.service` bound to `172.28.0.1:5680`, source allowlist +
  dashboard Basic auth + same-origin CSRF gate + failed-auth rate limit, fixed
  targets only (`root00` → `/mnt/f45-root`, `home00` → `/mnt/f45-home`),
  `ro,nosuid,nodev,noexec,noatime`. Root password travels only in the POST body
  to the helper, then via stdin to `sudo -S -p '' -k --` (never argv/env/URL/
  logs/storage); actions audit without passwords to
  `/mnt/nvme/ws24-logs/f45-storage-audit.log`.
- `--install-automount` (one root command) backs up `/etc/fstab`, adds
  idempotent `UUID=b481…` lines with `x-gvfs-show,x-gvfs-name=Fedora45-Root/Home`
  and `nofail`, runs `systemctl daemon-reload`, starts the generated mount
  units, writes/enables `ws24-f45-readonly.service`, and verifies per-mount
  read-only state. Btrfs applies mount options to the first subvolume mount
  (`/mnt/nvme` is already rw), so sibling `ro` fstab options alone are ignored;
  the boot oneshot and root actions enforce `mount -o remount,bind,ro,nosuid,
  nodev,noexec` on the two target mountpoints. It refuses conflicting existing
  fstab entries.
- `/app/#system` has **Fedora 45 internal SSD (sda3)**: status chips, paths,
  auto-mount count, Mount/Unmount buttons, and a password `type=password`
  dialog. Passwords are cleared on close/success and never rendered in the DOM
  outside the dialog.
- Playwright: `scripts/test-f45-mount-ui.py` verifies desktop+mobile card,
  modal, Cancel, empty-submit disabled, mocked wrong-password error keeping the
  dialog open, mocked success closing dialog and updating mounted/read-only
  state, and no page overflow. Real helper status and real dashboard-proxy
  wrong-password 403 were also verified.

The first `--install-automount` run added the fstab entries and mounted both
subvolumes rw; the read-only boot service then bind-remounted both to ro, but
our verification parser read Btrfs *superblock* options (`rw`) instead of the
mountinfo *per-mount* options (`ro,nosuid,nodev,noexec,noatime`), so it
reported a false failure. The mounts are now verified read-only
(`findmnt`: `ro,nosuid,nodev,noexec,noatime`; `/mnt/nvme` stays rw). The parser
is fixed to read per-mount options; rerun the idempotent command once to clear
the failed oneshot state and confirm PASS:

```bash
sudo python3 scripts/maintenance/f45-storage-helper.py --install-automount
```

The helper user service and dashboard controls are installed/active; no
Cockpit is installed or running.

### Fleet taskbar/desktop baseline — 2026-12-19 19:58

**ws24 taskbar “disappearance” root cause:** the taskbar was never removed
or crashed. `xfce4-panel` PID 8145 was running and top panel window
`0x00e00003` was a viewable `1280x27` dock at `0,0` with
`_NET_WM_STRUT_PARTIAL` reserving the 27px workarea. The active
`xfce4-terminal` window `0x03400003` had `_NET_WM_STATE_FULLSCREEN` and
geometry `1280x720` at `0,0`, covering the panel. `xfce4-panel.xml` hash
`dd9d75f860ea` and its top-panel plugin list were intact; the second config
panel is a 1%-wide autohide panel whose windows sit off-screen by config.
Fix applied live: `wmctrl -i -r 0x03400003 -b remove,fullscreen`; the terminal
returned to `817x551` at `10,85`, panel `0x00e00003` is visible/above in the
stack, and audit reports zero findings for ws24. Screenshot:
`/tmp/opencode/ws24-desktop-after-fix.png`.

**Baseline all nodes:** `scripts/maintenance/fleet-baseline.py` captures each
node locally (ws24) and over SSH (`owner@mesh_ip`, BatchMode, 7s connect) for
Lighthouse `10.100.0.1`, Darkhouse `10.100.0.25`, and records planned
Laptop-new2 `10.100.0.26` as offline/reserved. Stored at
`/mnt/nvme/syswatch/fleet-baseline.json` plus repo copy
`data/observability/fleet-baseline.json`.

Each baseline records: hostname/user/OS/kernel/arch/CPUs/memory/Uptime;
desktop session/display/screen; XFCE panel XML sha256 + panels/geometry/
plugin-IDs/types; primary top-panel geometry/strut; package versions
(`xfce4-panel`, `xfwm4`, `xfce4-session`, `xfce4-terminal`,
`network-manager-applet`, `xfce4-power-manager`); autostart entries; core
services; failed units; network addresses/default route; root filesystem.
Remote collection uses `wmctrl` where present and falls back to
`xprop` + `libX11` ctypes geometry for Darkhouse (no wmctrl/xwininfo installed).

Commands:

```bash
python3 scripts/maintenance/fleet-baseline.py --capture   # establish/snapshot baseline
python3 scripts/maintenance/fleet-baseline.py --audit     # compare live vs baseline; writes audit JSON
python3 scripts/maintenance/fleet-baseline.py --show      # compact baseline table
python3 scripts/maintenance/fleet-baseline.py --self-test
```

Audit results (2026-12-19 19:58): ws24 visible — no findings; Lighthouse
visible — no findings (Fedora 43 KDE base, XFCE session, panel hash
`886585963a93`); Darkhouse visible=False with `hidden_by_fullscreen` warning
(active Firefox fullscreen browser/Tubi; panel process exists, not missing);
Laptop-new2 planned. Errors=0; audit saved at
`/mnt/nvme/syswatch/fleet-baseline-audit.json` and repo copy
`data/observability/fleet-baseline-audit.json`. The baseline distinguishes
`panel_process_missing` / `panel_window_missing` from
`hidden_by_fullscreen` and flags panel config/plugin/package/autostart/
service drift. Re-run `--capture` only after intentional configuration or
package changes.

### Post-reboot verification — 2026-12-20 08:41–09:11

Controlled reboot at 08:39–08:41 succeeded with all persisted fixes active:

- **Boot/kernel/storage:** `/proc/cmdline` has `usb-storage.quirks=152d:0578:u,152d:0583:u` and `modprobe.blacklist=radeon,wl`; JMS578 reports `UAS is ignored ... using usb-storage`, `Quirks match for vid 152d pid 0578`, `usb-storage` driver, only normal sdb/Btrfs mount lines (no sdb/sdc errors); `/mnt/f45-root` and `/mnt/f45-home` mounted `ro,nosuid,nodev,noexec,noatime`; root capture log on NVMe updated (4.0 MB).
- **Services/order:** `firewalld`, `containerd`, `docker` active; **system failed units 0**; `opencode-boot-recover.service` now **finished successfully** at 08:47; user failed units **0**. No ordering-cycle error. Caddy/web containers healthy; `:5099/:4096` return expected 401; last-5m Caddy 502/DNS timeouts **0** (6 errors occurred only during 08:43–08:47 startup before web was ready).
- **Automation v3:** auto-recover regression fixed: taskbar panel restart now waits 3s before re-probe (so late-mapped xfce4-panel is not marked failed); RustDesk Flatpak wrapper rule resets stale failed state when RustDesk already runs; `rule_version=3` migration reset false recurring state. Ledger: **16 methods, 5 auto-safe, 14 verified**; active issues 0; recurring 0; timer active every 60s.
- **Fleet baseline audit:** ws24, Lighthouse, Darkhouse all **taskbar visible, findings none**; Laptop-new2 planned/offline; errors 0. Darkhouse fullscreen warning cleared.
- **Fresh telemetry (09:11):** System errors 0, warnings 15 (historical 24h peaks + slow-start evidence); current resource flags none: load 6.55/4=1.64 per CPU, IO 26.1%, D-state 2, swap 3.16 GB (42%), available RAM 2.86 GB. n8n 15 workflows/10 active, executions 369 (367 ok/2 err).
- Playwright System and Incident Evidence desktop/mobile remain PASS; solution index rebuilt to 707 actionable clusters / 32 solutions / 7,084 occurrences.

Residual: root/home still on the USB HDD (structural latency/panic risk; migration planning is the next major option); historical warnings remain until their 24h window ages out.

### System page issue resolution — 2026-12-19 20:50–21:02

Resolved the live System-page errors and the automation regression:

- **Auto-recovery false positive fixed:** `docker top` timeout/daemon errors
  (rc=124/broken pipe) had been misclassified as stale containers, causing the
  30s recovery timer to delete healthy Caddy/web and trigger 502s. v2 probe
  classification only treats a definitive daemon message (`no containerd Task
  set`/`not running`) as stale; timeouts/unknown errors are inconclusive. Added
  `rule_version=2`/meta migration; old v1 actions are retained in history but
  ignored for cooldown/recurrence, and affected issue state reset. Timer is now
  60s (`ws24-autorecover.timer`); latest run active issues 0, recurring 0,
  errors 0. Docker ps timeout raised to 12s, top probe to 8s.
- **Caddy 502 under load fixed:** all three `reverse_proxy opencode-web:*`
  blocks now set `transport http { dial_timeout 15s }`; `caddy validate` passes
  and reload applied. Root cause was `dial tcp: lookup opencode-web: i/o timeout`
  (3s DNS timeout while host load peaked), not the web container: direct
  `opencode-deepseek-web` was healthy and Caddy→web returned 401. Endpoints
  `:443/:4096/:5099` now return expected 401 unauthenticated; Caddy recent 502
  count 0.
- **Stale lifecycle errors cleared:** `_lifecycle_events` only surfaces
  `container-unhealthy` flags if that container is present and still unhealthy;
  removed `litellm-db` and now-healthy `opencode-deepseek-web` errors vanish.
- **Historical vs current resources:** current state drives critical severity;
  24h peaks/mins that have recovered are labeled `*_peak/*_max/*_min` warnings
  with “not current” text. Current remaining warning is swap 58.5%; current IO
  ~13.5%, D-state 0, historical peaks retained as warnings.
- **Journal noise filtered:** kauditd suppressed counts, logind session-ID
  repeats, filter_IN/martian/header noise and clipboard_daemon restart spam are
  not counted as System errors/warnings.
- `rustdesk.service` failed state reset (user failed units now 0). `firewalld`
  remains inactive this boot (root start needed; ordering drop-in already fixed
  for next boot). `opencode-boot-recover.service` remains the lone failed
  system unit from boot (root/maintenance recovery, pre-existing).

Current `/api/system`: **errors 0, warnings 13** (all historical/noisy/slow-start
warnings), apps/services/containers healthy; remediation active/recurring 0;
Playwright system + evidence desktop/mobile remain PASS.

### Automated recovery, solution-method ledger & recurring flags (2026-12-19 20:25)

`scripts/maintenance/issue-autorecover.py` now runs as the owner user timer
`ws24-autorecover.timer` (every 30s; `ws24-autorecover.service` oneshot,
`Nice=10`), with no root/sudo. It detects and acts on:

| Issue code | Auto-safe action | Handler |
|---|---|---|
| `taskbar_hidden_by_fullscreen` | `wmctrl -i -r <id> -b remove,fullscreen` then re-verify panel visible | bounded, cooldown 60s, max 3/h |
| `taskbar_panel_missing` | `xfce-tray-dedupe.py --restart-panel` then verify | 60s, 3/h |
| `stale_runtime_containers` | remove only stale `opencode-caddy`/`opencode-deepseek-web` (no containerd Task), then `systemctl --user restart --no-block opencode-web.service` | 120s, 3/h |
| `opencode_web_down` | when ports 4096/5099 both closed and no stale issue, restart `opencode-web.service --no-block` | 180s, 2/h |
| `f45_mounts_writable` | **flag operator/root**; stores method; never auto-sudo | solution `f45-readonly` |
| `docker_order_dropin_present` | **flag operator/root**; stores method; never auto-sudo | solution `docker-order-cycle` |

**Persistence:** SQLite `/mnt/nvme/syswatch/remediation.db` holds
`solution_methods` (all knowledge methods: 15 stored, 4 auto-safe, 13 verified),
`remediation_actions` (every attempt, target, result, evidence, recurring flag),
and `issue_state` (active/activations/last result/cooldown/recurring). Append
log `/mnt/nvme/ws24-logs/remediation-actions.jsonl`; dashboard snapshot
`data/observability/remediation.json` + `/mnt/nvme/syswatch/remediation.json`
served by `/api/remediation`.

**Recurring rule:** flag `recurring` when an issue reactivates (>=2
activations) or auto-recovery has been attempted >=2 times in 24h; auto actions
pause after `max_per_hour`, with reason stored in DB/UI. Opposing user intent
(fullscreen repeatedly) therefore degrades to a repeating flag instead of a
fight loop.

**Live proof:** first run detected both `opencode-caddy` and
`opencode-deepseek-web` stale (Docker Running, `docker top` failed), removed
them and requested web restart; next cycle detected 4096/5099 down and
restarted `opencode-web.service`; endpoints returned. Action log has two `ok`
records (20:25:56, 20:26:29), both issues then `resolved`; current timer active,
active issues 0, recurring issues 0; endpoints listening/auth 401 expected.

**UI:** `RemediationPanel.jsx` is mounted at the top of `/app/#system` and
`/app/#evidence`: method/auto-safe/active/recurring chips, active issue rows
with solution id/action/target/result/evidence, recurring flags, recent
actions, expandable stored solution methods, DB/log paths and links. Playwright
system + incident desktop/mobile tests PASS (panels + existing UX checks).
Solution corpus rebuilt: 31 solutions, 711 clusters, 7,171 occurrences, 957
timeline buckets.

### System UX critical assay & upgrade (2026-12-19 18:55–19:15)

Critical findings from the live Playwright audit of `/app/#system` (1440×1000 /
390×844): the DuckDB error/solution index was only reachable from
`/app/#evidence`, not System; 22 text nodes rendered at 9 px; 58 heuristic
contrast pairs failed (warning 2.37:1, success 2.54:1, error 3.15:1, primary
links ~3.17:1); 9 desktop controls were 31 px tall; the three-column grid
stretched `Applications & processes` to 782 px for 191 characters; and 2,722
characters of recent events sat below the fold. There was also no search/filter
on System itself.

Upgrade implemented:

- Added `DuckDbErrorSearch.jsx` at the top of `/app/#system` (before Boot
  integrity): DuckDB provenance chips, search input, top matched error clusters,
  proposed/verified solution cards with copyable steps, and a direct link to
  the full Incident Evidence graph/timeline. Searching `duckdns` now shows
  `duckdns@mesh-lh01.service` failures and the proposed DuckDNS recovery;
  `flush-btrfs` shows the verified memory/IO runbook.
- Raised tiny System labels from 9 px to 11 px; darkened/lightened dark-theme
  error/warning/success/primary colors to accessible values; set desktop small
  button minimum height to 40 px (44 px on mobile); made both desktop grids
  align to start so cards no longer stretch to the tallest sibling.
- Added the DuckDNS knowledge solution + `duckdns` entity mapping and rebuilt
  the DuckDB index (726 actionable clusters, 26 solutions, updated 954-bucket
  timeline).
- Post-upgrade audit: 0 tiny-text nodes (was 22), 0 desktop small targets
  (was 9), contrast heuristic findings 0 (was 58; after dark/light primary and skip-link adjustment), `Applications & processes`
  card 276 px (was 782), search panel 536 px desktop / 926 px mobile at the top
  of System, zero console/request errors and no horizontal overflow. Page height
  grew to 2786 px desktop / 5604 px mobile because the search panel adds useful
  content; the remaining tradeoff is mobile length, and the System→full-evidence
  link keeps deep exploration optional.
- Playwright: `scripts/test-system-ux-upgrade.py` desktop+mobile PASS (search
  panel before Boot integrity, `duckdns` cluster+solution, `flush-btrfs`
  verified fix, evidence link, no overflow/errors); existing F45 and Incident
  Explorer tests remain part of the suite.

### Error intelligence & Incident Evidence — DuckDB + D3 (2026-12-19)

`/app/#evidence` now combines (1) an offline DuckDB-WASM error/solution index
and (2) a D3 Incident Evidence Explorer. Native DuckDB Python wheels (0.10–2.0)
SIGILL on this older CPU (no required SIMD), so the local analytical engine is
DuckDB-WASM 1.5.4 installed at `/mnt/nvme/ws24-tools/duckdb-wasm` (143 MB);
it is used only by the offline ETL/CLI, never in the request path.

- `python3 scripts/maintenance/collect-error-evidence.py --build` gathers
  solutions.json patterns, `system.json` events, `syswatch.db` events (3,025),
  `lifecycle.db` flags (3,647), kernel capture logs, and journal warnings for
  current/previous boot; normalizes/redacts/fingerprints them, and builds a
  15-min swimlane timeline from 39,985 syswatch samples plus config markers
  inferred from `/mnt/nvme/ws24-logs` backups.
- `node scripts/maintenance/duckdb-error-index.mjs --build` uses DuckDB SQL for
  cluster counts, Jaro-Winkler similar-error pairs, and solution similarity over
  `scripts/maintenance/incident-knowledge.json` (15 entities, 16 edges, 9
  curated solutions, 5 incidents) plus 16 legacy `solutions.json` patterns.
  Current index: 1,413 raw records / 7,025 occurrences → 729 clusters (725
  actionable, 4 noise), 25 solutions, 4,000 similar pairs; output
  `data/observability/error-index.json` (~840 KB) and
  `data/observability/incident-timeline.json` (~184 KB, 950 buckets).
- `node scripts/maintenance/duckdb-error-index.mjs --search "btrfs sdb"` runs an
  ad-hoc DuckDB similarity search (startup ~7s WASM; use the precomputed UI for
  interactive latency).
- `/api/incidents` + `/api/incident-timeline` are read-only endpoints (global
  dashboard Basic auth). `web/src/components/IncidentExplorer.jsx` renders:
  layered hardware→kernel→settings→runtime→symptoms graph (solid explicit /
  dashed inferred edges, click filters clusters), synchronized stall/blocker/
  config-change timeline with 24h/48h/7d/all windows, incident/config chips,
  searchable error-signature clusters (with noise toggle), similar signatures,
  and ranked solutions marked `verified runbook` vs `proposed` with copyable
  steps and provenance. Nothing is auto-executed from the UI.
- Verified with `scripts/test-incident-explorer.py`: desktop 1440×1000 and mobile
  390×844 PASS (graph nodes/edges, timeline paths/axis, node selection, incident
  detail, search filter, verified solution, range control, no overflow, zero
  console/request errors). Screenshots:
  `/tmp/opencode/incident-evidence-desktop.png` and `-mobile.png`.

### Snapshot & GRUB audit — 2026-12-18

Current `/.snapshots` inventory: **27 root snapshots**. Recent timeline
snapshots are current (IDs `11230`→`12334`, 2026-11-01 through 2026-12-18
20:00; latest ~2h43 old at 22:43). Nine legacy/custom snapshots are stale from
2025-06-09 through 2025-09-03: IDs `1, 4, 6, 7, 16, 210, 372, 396, 1469`
(`1469` has no `info.xml` — orphan metadata). `home` also has a snapper config
but is root-only to inspect.

`snapper-cleanup.timer` is active and succeeding hourly; it cleans timeline,
number and empty-pre-post snapshots. The 2025 legacy snapshots are **not**
tagged `cleanup=timeline`, so cleanup intentionally leaves them alone. GRUB
snapshot entries come from `grub-btrfs` (installed old fc38 build) with default
`GRUB_BTRFS_LIMIT=50`, so all 27 are listed; `grub-btrfsd.service` is disabled
and `grub-btrfs.path` is inactive, so the menu is not automatically refreshed
after cleanup. `/boot/grub2` was last touched 22:03, so the list is current as
of the last generation, not live-maintained.

Housekeeping is automated by `scripts/maintenance/boot-housekeeping.py`
(`--plan` read-only, `--apply` root). It:

1. installs/enables the root `ws24-kernel-capture.service`;
2. if the Btrfs default subvolume is a snapshot, resets default to the current
   root subvolume from `/proc/self/mountinfo` (snapshot `372` is the current
   default, which is why it could not be deleted while default);
3. backs up snapshot metadata to `/mnt/nvme/ws24-logs/` and deletes snapshots
   older than 180 days (`1, 4, 6, 7, 16, 210, 372, 396, 1469`; first run removed
   all except default `372`; the orphan falls back to `btrfs subvolume delete`);
4. sets `GRUB_BTRFS_LIMIT="10"` in `/etc/default/grub-btrfs/config` with backup;
5. kills stale `10_linux`/`grub2-probe` helpers left by a timed-out probe, runs
   `grub2-mkconfig` into a temporary file with a process-group timeout (600s),
   and atomically replaces `grub.cfg` only on success (old `grub.cfg` remains
   intact on timeout; `grub2-mkconfig` itself only installs `.new` after syntax
   check);
6. enables/starts `grub-btrfsd.service` so future snapshot changes refresh the
   boot menu.

Completed on the second run (23:37): Btrfs default subvolume was reset from
snapshot `372` to the current root subvol `257`, `372` was deleted, and
`grub2-mkconfig` completed using a temporary file (10 snapshots listed;
`grub.cfg` backed up first). Verified afterward: **17 timeline snapshots**
remain, `grub-btrfsd.service` is active and automatically recreated the GRUB
submenu after the 00:00 snapshot and 00:09 cleanup, `/etc/default/grub-btrfs/config`
has `GRUB_BTRFS_LIMIT="10"`, and root `ws24-kernel-capture.service` is active
with a 4.6 MB off-root kernel log and zero critical entries. The earlier
`snapper`/`grub2-probe` hangs are gone; the one remaining failed system unit is
the pre-existing `opencode-boot-recover.service` (slow Docker on the USB root
disk), unrelated to snapshot/GRUB housekeeping.

The hourly `snapper-cleanup.timer` remains the retention engine for tagged
timeline snapshots; legacy untagged snapshots are the only ones removed by the
script. No manual `snapper delete` loop or kernel-file deletion is required.
Three kernels are installed (`7.1.8`, `7.2.4`, `7.3.4`); all remain bootable
fallbacks. Booting a 2025 snapshot with the current `/boot` kernel is not a
dependable rollback target; keep a recent tested timeline snapshot instead.

### Crash incident — 2026-12-18 16:00 ws24 hard freeze

**What the logs/databases prove**

- Last persisted journal entry: **15:59:01**; last `syswatch.db` sample: **16:00:34**; current boot: **16:15:41** (~15m gap). Current boot journal reports both `system.journal` and `user-1000.journal` **corrupted or uncleanly shut down**; `/dev/sdb2` fsck reports **Dirty bit is set / not properly unmounted**; `/sys/fs/pstore` is empty (`efi_pstore` skipped). No clean shutdown record exists.
- **No kernel panic, OOM-kill, soft/hard lockup, thermal/MCE, or crash-time coredump was recorded** in persisted previous-boot journals. Kernel log ends at 15:58:54, so a late kernel/IO hang would not be retained.
- **Precursor = severe memory/zram + CPU/IO thrash:** `load1` ~9.9 → **34.25** on 4 CPUs; PSI `io_full` **50–75%**; D-state **10–18**; `kswapd0` 14%; zram swap (`zram0`, lzo-rle, 7.2G) used **5.5 → 6.85 GB**; available RAM **0.74–1.2 GB**. Heavy processes: `opencode` **172–210% CPU**, Firefox **110%** + D-state child, `tailscaled` **96%**, Playwright/Chromium **D-state at 15:53–15:54**, `n8n`, `journald`, `containerd`, `btrfs-endio` workers. Earlyoom (`-m 4 -M 409600`) never crossed thresholds.
- **Not cause:** USB disconnects at 15:37/15:38 were keyboard/mouse on `usb2` (SMR HDD `sdb` is on `usb6-2`/JMicron); btrfs device errors are 0; Xorg logged only input lag; peer/LAN probes failed at 15:57 while `wlp5s0` remained associated. **Conclusion:** ws24 hard-froze/was forcibly reset under memory/zram/IO saturation; exact final trigger (kernel/IO stall vs power/hardware reset) is not provable from persisted logs (pstore empty, journal stopped).
- **Current state:** NetworkManager icon restored (22×22 tray window at top bar +1177+2; nm-applet active); services active; current snapshot RAM available ~2GB, zram swap ~3.1GB used, IO full ~1%, load ~5.

**Safeguards implemented**

- `scripts/maintenance/resource-gate.py`: preflight gate (blocks at available RAM <12%, zram swap used ≥70%, load/CPU ≥3.0, PSI IO full ≥50%) plus `systemd-run --user --scope` cgroup limits (`MemoryHigh/MemoryMax`, `CPUQuota=200%`, `IOWeight=100`); writes `data/observability/resource-gate.json`. Final Playwright run verified under 2GB max/1.5GB high scope.
- `observability-cycle.py`: pressure backoff skips optional heavy samplers (`mesh-soak-report`, `desktop-forensics`, `lifecycle-watch`) at the same thresholds while keeping core topology/fleet collection.
- Cgroup limits: `n8n-metrics.service` 640M high/1G max; `n8n-editor-proxy.service` 128M/256M; Grafana 512M; Prometheus 384M (verified applied).
- Disabled failing KDE-only `kde-memory-manager.service` restart loop (desktop is XFCE; failing/restarting every ~30s).
- System tab now shows **Boot integrity & previous boot**, USB root-disk UAS/wl audit, top memory processes, last resource-gate decision, and cycle pressure-backoff; read-only.
- **Applied root action (operator ran `sudo python3 scripts/maintenance/memory-guard.py --apply` at 18:00 EDT):** backed up `/etc/default/earlyoom` to `/etc/default/earlyoom.bak-20261218T230030Z`, set `-m 8 -M 1048576`, prefers Firefox/Chrome/Chromium/headless_shell/Web Content, and protects opencode/XFCE/nm-applet/system services. Verified `earlyoom` active (PID `269448`, `NRestarts=0`) with the new ExecStart/args; `memory-guard.py --plan` now shows the applied policy.

### How to use

### How to use

Run these from the repo root on ws24 unless a step is marked as a node/client.
Open the dashboard at `https://10.100.0.24:5099/app/` (Basic auth `opencode`;
the password is in `.env.local` — never print or commit it). The two read-only
views for this work are:

- `https://10.100.0.24:5099/app/#network` — fleet truth, recovery state, and the
  **Encrypted spare-radio backchannel** panel.
- `https://10.100.0.24:5099/app/#n8n` — the actual local n8n database snapshot
  (workflows, execution health, recent runs, stopped/historical state).

Keep normal operation **read-only first**. A green badge is evidence from a
recorded snapshot, not permission to leave a spare-radio link or n8n public.

#### 0. Quick path (read-only, ~5 minutes)

```bash
# 1) Refresh read-only snapshots, timer schedule, and n8n metrics stack status
python3 scripts/maintenance/observability-extras.py --self-test
python3 scripts/maintenance/observability-extras.py --once
systemctl --user is-active observability-extras.timer
python3 scripts/maintenance/timer-stagger.py --plan
python3 scripts/maintenance/observability-cycle.py --status
python3 scripts/maintenance/migrate-observability-storage.py --plan
python3 scripts/maintenance/n8n-observability.py --self-test
python3 scripts/maintenance/n8n-observability.py --status
python3 scripts/maintenance/n8n-editor-proxy.py --self-test
python3 scripts/maintenance/n8n-plugins.py --status
python3 scripts/maintenance/resource-gate.py --self-test
python3 scripts/maintenance/resource-gate.py --check
python3 scripts/maintenance/memory-guard.py --self-test
python3 scripts/maintenance/memory-guard.py --plan
python3 scripts/maintenance/usb-uas-guard.py --self-test
python3 scripts/maintenance/usb-uas-guard.py --plan

# 2) Prove browser views under resource-gate cgroup limits (no secrets printed)
set -a; . ./.env.local; set +a
python3 scripts/maintenance/resource-gate.py --run -- /home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py --self-test
python3 scripts/maintenance/resource-gate.py --run -- /home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py

# 3) Open the human views (password from .env.local; never print it)
# https://10.100.0.24:5099/app/#network    -> Encrypted spare-radio backchannel
# https://10.100.0.24:5099/app/#n8n        -> n8n snapshot (read-only)
# https://10.100.0.24:5099/app/#n8n-editor -> n8n editor iframe (same-origin)
# https://10.100.0.24:5099/app/#system     -> applications/services/resources/events
# https://10.100.0.24:5099/n8n/            -> authenticated n8n editor route
```

Expected: collector `result: PASS` / writes `n8n.json`, `backchannel.json`,
and `system.json`; timer/stagger/cycle active; migration plans `already_migrated`;
n8n metrics stack loopback checks `true`; editor proxy active; `n8n-plugins.py`
shows observability `0.2.3`; Playwright `result: PASS`; Network shows the
resource/storage chips; n8n shows `editor listening (loopback)`; System shows
apps/services/containers/resources/events and Boot integrity & previous boot;
n8n Editor embeds `/n8n/` with an Open-new-tab button. Heavy jobs run via
`resource-gate.py` cgroup limits; the applied earlyoom policy (`-m 8 -M
1048576`) is active. Use detailed sections when something is not green.

#### 1. Start/verify the dashboard and 30s snapshots

```bash
./scripts/web.sh
python3 scripts/maintenance/observability-extras.py --self-test
python3 scripts/maintenance/observability-extras.py --once
systemctl --user is-active observability-extras.timer
# First install/reinstall the user timer if inactive:
# python3 scripts/maintenance/observability-extras.py --install-user-timer
```

`observability-extras.py` is read-only: it writes `data/observability/n8n.json`
and `data/observability/backchannel.json` atomically every 30 seconds and has
no write access to n8n or the backchannel radios. The dashboard fetches them
through `/api/n8n` and `/api/backchannel`. If either page looks empty, run
`--once` above and reload; if the timer is inactive, reinstall it.
The collector writes the n8n snapshot before querying remote hosts, fetches
Lighthouse and Darkhouse concurrently (one batched SSH read for Darkhouse) with
bounded timeouts, and includes `collection_ms`, `listen_scope` (loopback/all)
plus per-node collection status in `backchannel.json`/`n8n.json`. It also reads local `/proc` and 24h `syswatch.db` peaks,
and adds current `/proc` load/IO/memory/swap/D-state from Darkhouse and
Lighthouse over those same SSH calls; results go to `resources` /
`resource_issues` in `backchannel.json` and `host_resources` in `n8n.json`.
Partial SSH failures appear as a warning in the panel and do not silently
masquerade as live data. It records the snapshot timestamp; the UI warns after
120 seconds without a refresh. An inactive timer or stale `snapshot ...` label
means the page is historical evidence, not live telemetry.

If the dashboard page itself is down, restore it with `./scripts/web.sh`; if the
web bundle was changed, run `npm --prefix web run build` and restart the
dashboard. Never print `.env.local` or commit it.

#### 2. Daily read-only fleet and backchannel checks (always safe)

```bash
python3 scripts/maintenance/node-net-fleet.py --once       # node truth + alerts
python3 scripts/maintenance/mesh-soak-report.py --once     # trends + sustained alerts
python3 scripts/maintenance/eero-net-audit.py --once       # read-only Eero series
python3 scripts/maintenance/eero-contention-analyze.py --once
python3 scripts/maintenance/wan-mtu-audit.py --once
bash scripts/recovery-status.sh --write                    # recovery.json for /recovery
bash scripts/pressure-watch.sh                              # observe-only PSI/load/D-state snapshot; run twice ~60s apart
python3 scripts/maintenance/timer-stagger.py --plan          # check timer jitter/idle-IO config
python3 scripts/maintenance/observability-cycle.py --status  # sequential coordinator state
python3 scripts/maintenance/migrate-observability-storage.py --plan  # symlink/NVMe check
python3 scripts/maintenance/n8n-observability.py --status    # loopback n8n/Prometheus/Grafana
python3 scripts/maintenance/n8n-editor-proxy.py --self-test  # authenticated /n8n/ bridge
python3 scripts/maintenance/n8n-plugins.py --status          # installed community nodes
python3 scripts/maintenance/migrate-observability-storage.py --plan-n8n  # n8n DB symlink
python3 scripts/maintenance/resource-gate.py --check          # heavy-job preflight (RAM/zram/load/IO)
python3 scripts/maintenance/memory-guard.py --plan           # applied earlyoom policy / drift check
python3 scripts/maintenance/usb-uas-guard.py --plan          # USB UAS quirk + wl blacklist check

python3 scripts/maintenance/wifi-backchannel.py --plan     # what the link is
python3 scripts/maintenance/wifi-backchannel.py --status   # profiles/processes/state
python3 scripts/maintenance/node-net-watchdog.py --self-test
python3 scripts/maintenance/mesh-fallback.py --self-test
python3 scripts/maintenance/eero-contention-analyze.py --self-test
```

Read the results in this order:

1. **Fleet/node truth** — `node-net-fleet.py --once` reports per-radio driver,
   interface, IP/default route, gateway ping, b43 retry/beacon telemetry, MTU,
   and alerts. A NetworkManager profile marked connected without a live path is
   `attached_no_path`, not healthy.
2. **Sustained alerts** — `mesh-soak-report.py --once` requires sustained
   evidence (not one sample): Lighthouse b43 retry ≥0.60 across 3 consecutive
   samples, or Eero ≥3 non-overlapping 24h samples ≥40% / average ≥40%. Eero is
   **monitor-only**; its API has no channel/MTU writer.
3. **Backchannel recorded run** — check `latest_run` and `last_pass`:
   `start_ts`/`end_ts`, `duration_s`, `hold_seconds`, `hold_sync_ok/fail`,
   `cleanup_failures`, `host_started`/`ws24_joined`/`lighthouse_joined`, and the
   latest asciinema `.cast`/`.txt`. The current latest clean run is
   `20261218T122419Z` (`rc=0`, 775s total, 600s hold, 19/19 syncs, cleanup 0).
4. **Freshness and active state** — `backchannel.json` and `n8n.json` have a
   `ts` field. A stale file or an inactive collector timer means the panel is
   historical; refresh with `--once` before trusting it. `latest PASS` is the
   last **recorded armed run**, not a permanently running AP. The backchannel is
   active now only when the host RF row reports `mode AP` / `AP active` (and
   stations appear); `mode managed` / `AP idle` normally means the on-demand link
   is off. A recorded PASS can be hours old while the link is idle. Peer entries
   and node guidance whose timestamp is older than 120 seconds are marked
   `(stale)` after collection; do not treat an old peer bus line or green
   `overall` chip as a live heartbeat. `collection` records Lighthouse and
   Darkhouse SSH status; a failed collection shows a warning.
5. **Resource contention (beyond connectivity)** — inspect `backchannel.json` →
   `resources`/`resource_issues` (and the Network/n8n alert), not just gateway
   state. Local ws24 includes 24h syswatch peaks; Darkhouse/Lighthouse show
   current `/proc` only. High IO/load/memory pressure can delay backchannel
   syncs, SSH collection, recovery timers, and n8n SQLite reads even while the
   network path is healthy. Use `scripts/pressure-watch.sh` twice ~60s apart and
   inspect `io-stall` events/D-state; the monitor flags, it does not kill.

#### 3. Read and monitor the backchannel correctly

The Network panel is **read-only evidence plus live RF counters**, not a
control switch. Monitoring has two layers:

- **Control plane (continuous, read-only):** node network watchdogs, fleet
  snapshots, soak reports, Eero/MTU audits, and the 30s collector. These detect
  gateway loss, `attached_no_path`, sustained Lighthouse b43 retry risk, and
  stale snapshots.
- **Spare-radio data plane (bounded, on demand):** the e2e script arms Darkhouse
  as an isolated no-NAT AP, joins ws24 + Lighthouse, exchanges encrypted
  status/guidance, and always cleans up. While armed, the panel shows host `iw`
  station counters and the host log tail; after cleanup it keeps the recorded
  run as history. Nothing continuously broadcasts an open AP.

While a bounded test is armed, `https://10.100.0.24:5099/app/#network` shows:

- **Transport chips** — static no-NAT subnet `10.42.78.0/24`, host
  `10.42.78.1:8787`, peer allowlist `10.42.78.101` / `10.42.78.124`, channel 6,
  and `open-isolated-aes-cbc-hmac` link/application security.
- **Latest run** — PASS/FAIL, hold-sync ok/fail bar, run timestamps/duration, and
  join flags. A FAIL shows the cleanup-failure count and the last passing run;
  treat cleanup failures as an incident, not a cosmetic warning.
- **Node cards** — Darkhouse is the AP host (`host role`); ws24 and Lighthouse
  show their encrypted guidance action (`standby`, `monitor_rf_risk`,
  `recover_primary`), overall health, peer count, stale peers, and last sync
  (marked `(stale)` when older than 120 seconds). A green `overall` chip is the
  last recorded guidance, not a continuous live heartbeat.
- **Host RF row** — read-only `iw dev wlp0s18u1u1 info/station dump`. Outside
  AP mode it shows `mode managed` (no backchannel running); while the AP is
  active it shows the active-AP state, per-station signal/avg, tx/rx bitrate and
  packet/byte counters, cumulative retries/failed, deltas since the previous
  collector sample, inactive time, and connected time. The deltas matter more than
  raw totals: `tx retries` and `tx failed` are cumulative. Compare two readings
  10–30 seconds apart and look for growth; do not tune a radio from one sample.
- **Top jump button** — the page header’s **Backchannel PASS/FAIL** button jumps
  to the panel; it is a convenience link, not a live status indicator.
- **Resource contention (beyond connectivity)** — the panel shows per-node
  `resources` with current load/CPU, IO full, memory available, swap used,
  D-state, and local 24h peaks (`syswatch.db`), plus flags when thresholds are
  crossed: IO full ≥30% (critical ≥60%), load1 ≥2/CPU (critical ≥4), memory
  available <15% (critical <8%), swap used ≥50% (critical ≥85%), D-state ≥5
  (critical ≥10). These are diagnostic flags; a healthy gateway/AP does not
  mean the host is not saturated. Current audit flags are all on ws24 (IO peak
  65.2%, load peak 19.77, memory min 0.83 GB, swap 52.7%, D-state 19); Darkhouse
  and Lighthouse current samples are clean. See the resource-contention
  subsection below for the PSI rationale and investigation steps.
- **Peer bus / requests** — peer summaries and stale-peer alerts from guidance;
  queued allowlisted recovery requests (count shown even when zero) are for
  **operator review and are never auto-executed**.
- **Provenance** — read-only files under `data/observability/`; the n8n link
  goes to the separate read-only n8n tab.

For live RF evidence during an armed hold, run these read-only checks from the
controller (they do not change radio state):

```bash
ssh owner@10.100.0.25 'iw dev wlp0s18u1u1 station dump'
ssh owner@10.100.0.25 'tail -n 40 /var/log/wifi-backchannel.log'
```

In `iw station dump`, watch `signal`/`signal avg`, `tx bitrate`, `tx packets`,
`tx retries`, `tx failed`, `inactive time`, `beacon loss`, and `connected time`
as **deltas over two samples**, not a single reading. The Linux wireless project
documents `iw dev <iface> station dump` for station statistics
(<https://wireless.docs.kernel.org/en/latest/en/users/documentation/iw.html>);
the OpenWrt forum discussion explains `signal` vs `signal avg`, per-chain values,
and why cumulative counters must be sampled over time
(<https://forum.openwrt.org/t/iw-dev-station-dump-interpretation/31890>); a
second OpenWrt thread shows the retry/failure counter fields in practice
(<https://forum.openwrt.org/t/wifi-statistic-where-i-can-see-how-many-packets-got-retransmitted-retransmission/143248>).
Use signal average, negotiated MCS/bitrate, inactive time, and counter deltas
together; signal alone can look good while noise/retries are high. These checks
supplement, not replace, the node watchdog’s retry/beacon and gateway probes.

**Resource contention is a separate failure domain.** Linux Pressure Stall
Information (PSI) measures the share of wall time tasks are stalled; `full` is
the time all non-idle tasks are stalled (thrashing), while `some` is an early
latency signal (<https://docs.kernel.org/accounting/psi.html>; Kubernetes’
PSI guide notes `full` is the severe shortage signal:
<https://kubernetes.io/docs/reference/instrumentation/understand-psi-metrics/>).
The Prometheus `node_exporter` pressure collector exports `full` stall counters
(<https://github.com/prometheus/node_exporter/blob/master/collector/pressure_linux.go>),
and its node mixin/community rules use load-per-CPU and memory-available
thresholds (<https://github.com/prometheus/node_exporter/blob/master/docs/node-mixin/rules/rules.libsonnet>,
<https://github.com/samber/awesome-prometheus-alerts/blob/master/dist/rules/host-and-hardware/node-exporter.yml>).
This collector samples `io_full avg10`, load1/CPU, `MemAvailable/MemTotal`,
swap used/total, and D-state count; the flags above are a starting point, not a
replacement for a baseline. The monitor only reads and flags — investigate
before acting, and never auto-kill processes or reset radios from this loop.
**Storage/contention follow-through (2026-12-18):** the hot host-written DBs
(`lifecycle.db`, `desktop-forensics.db`) were migrated to
`/mnt/nvme/observability-data` via SQLite backup + integrity check and symlinked
from `data/observability`; WAL/SHM now live on `/dev/sda3` (`/mnt/nvme`) with
backups `*.pre-nvme-20261218T130606Z*`. Dashboard-read DBs/JSON and
`~/.n8n/database.sqlite` remain on `/home`; `observability-extras.py` exposes
`storage` and flags if hot DBs fall back. `lifecycle-watch` indexes and
`desktop-forensics` pragmas reduce read/write amplification. The five heavy
pollers run sequentially via `observability-cycle.timer` with phase offsets,
`OnUnitInactiveSec=15s`, jitter, and idle IO. Residual contention still comes
from `opencode`, dashboard/n8n/I/O on `/home`; check `logs/pressure-*.log`,
`ls -l data/observability/*.db`, and `observability-cycle.py --status` before
arming a heavy session.

Security and operating limits (why the link is bounded and isolated):

- The current 2.4 GHz AP hardware rejects WPA2/WPA3, so the explicit fallback is
  an **open, isolated, no-NAT AP** with authenticated, encrypted application
  payloads (AES-256-CBC + HMAC-SHA256). MAC allowlists, SSID hiding, and
  `open` itself are not authentication; the peer allowlist only reduces noise.
- Keep it **on-demand, time-bounded, and single-purpose**: bind only
  `10.42.78.1:8787`, only allow `.124`/`.101`, clear firewalld ports on cleanup,
  no NAT/default route, rotate keys (`--rotate-keys`), never log secret values,
  and always verify cleanup/primaries/watchdog after a run.
- **Layer-2 isolation is a separate control from no-NAT routing.** The current
  NetworkManager AP keyfile uses manual IPv4/`never-default` and the backchannel
  firewalld zone opens only TCP/8787, but it does not set hostapd `ap_isolate`
  or a per-station VLAN. We treat the peer allowlist/firewall as the boundary and
  use only known clients; before treating the AP as untrusted-client-capable,
  verify/configure `ap_isolate=1` (hostapd) and bridge-port isolation/VLANs.
  OpenWrt/GitHub discussions show why AP-layer client isolation alone is weak:
  see the OpenWrt thread on isolation mechanics
  (<https://forum.openwrt.org/t/can-anyone-explain-how-isolate-clients-works/244879>)
  and the OpenWrt WDS isolation issue showing bridge-port isolation is needed
  for complete isolation (<https://github.com/openwrt/openwrt/issues/15728>).
- The current static-key envelope does not give forward secrecy and is not a
  production transport. The upgrade path is a link layer with **WPA3-SAE or
  Wi-Fi Enhanced Open / OWE (RFC 8110) + Protected Management Frames**, or
  WPA3-Enterprise (`EAP-TLS`) with proper AP hardware; OWE still does not
  authenticate against a rogue/evil-twin AP, so keep application authentication
  (or move to WireGuard/Noise or TLS 1.3 with mutual certificates). Wi-Fi
  Alliance’s Enhanced Open overview describes the open-network risks and OWE’s
  limits (<https://www.wi-fi.org/system/files/Wi-Fi_CERTIFIED_Enhanced_Open_Technology_Overview.pdf>);
  its WPA3/Enhanced Open deployment guide covers PMF and STA-isolation practice
  (<https://www.wi-fi.org/system/files/WPA3%20and%20Wi-Fi%20Enhanced%20Open%20Deployment%20Guide%20v1.1.pdf>).
  Rotate keys after any exposure; do not reuse the static app key outside this
  bounded link.

#### 4. Run, rotate, and clean up the armed backchannel

The e2e script asks for one hidden sudo password (ws24 + Darkhouse), starts the
isolated AP, joins both clients, runs encrypted sync/guidance, optionally holds
for N seconds, and always restores primaries/profiles/firewalld/watchdog on
timeout or Ctrl-C. Use the recorded wrapper so evidence is reproducible:

```bash
# Bounded live test with 600s hold (recommended; max is 3600s)
python3 scripts/maintenance/run-recorded-operator.py --name wifi-backchannel-use -- python3 scripts/maintenance/backchannel-e2e.py --arm --hold-seconds 600

# Rotate local app/Wi-Fi keys before the next armed session (files remain 0600)
python3 scripts/maintenance/run-recorded-operator.py --name wifi-backchannel-use -- python3 scripts/maintenance/backchannel-e2e.py --rotate-keys --arm --hold-seconds 600

# Test only (does not arm a hold)
python3 scripts/maintenance/run-recorded-operator.py --name wifi-backchannel -- python3 scripts/maintenance/backchannel-e2e.py

# Backchannel code/keyfile/TLS self-test (no radio or root needed)
python3 scripts/maintenance/wifi-backchannel.py --self-test
```

**AP isolation and TLS 1.3 mTLS:** the AP keyfile now includes
NetworkManager's `ap-isolation=1` (supported since 1.28; verified on host
versions 1.54.3/1.58.1 and rendered by `nmcli --offline`). `start_host` also
queries and logs the live `802-11-wireless.ap-isolation` value after AP start.
The AP is standalone (not bridged); if it is ever bridged, also apply
bridge-port isolation/VLANs. For forward secrecy without WPA3 hardware, pass
`--tls-ca CA --tls-cert CERT --tls-key KEY` to `--start-host`/`--serve` and
`--tls-ca CA --tls-cert CLIENT_CERT --tls-key CLIENT_KEY --tls-server-name
10.42.78.1` to `--client` (keys 0600; server SAN must match the server address;
client EKU `clientAuth`). The existing AES-CBC+HMAC envelope stays inside TLS 1.3
mutual-certificate transport. Live radio e2e was not rerun after this change
because interactive sudo was unavailable; run the recorded bounded command with
operator credentials and verify the logged isolation/TLS evidence.

Expect `BACKCHANNEL_E2E_PASS` and `RESULT=PASS` in the log; inspect
`data/observability/asciinema/index.jsonl` for command/rc/paths. Do not leave an
open AP or profiles running outside a bounded test. If a run fails, first read
the recorded `.txt`/`.cast` and `wifi-backchannel.py --status`; do not retry in a
loop. `--request-action` is only for an armed client and queues one of the
allowlisted actions for manual operator review:

```bash
python3 scripts/maintenance/wifi-backchannel.py --client --node ws24 --server 10.42.78.1 --port 8787 --key-file ~/.config/wifi-backchannel.key --request-action mesh_soak_report
```

Do **not** run `activate-fallback-e2e.py` casually; fallback is disabled by
default. If you must rehearse it, record it and immediately deactivate:

```bash
python3 scripts/maintenance/run-recorded-operator.py --name fallback-e2e -- python3 scripts/maintenance/activate-fallback-e2e.py
python3 scripts/maintenance/run-recorded-operator.py --name fallback-deactivate -- python3 scripts/maintenance/deactivate-fallback-all.py

# Direct-link validation (the secure-only path refuses open/WPA1)
python3 scripts/maintenance/validate-direct-link.py
DIRECT_LINK_SECURE_ONLY=1 python3 scripts/maintenance/validate-direct-link.py
```

#### 5. Operate and monitor n8n read-only (plus internal metrics)

The n8n tab reads the local SQLite metadata database (`/home/owner/.n8n/database.sqlite`,
symlinked to `/mnt/nvme/n8n-data/database.sqlite`) read-only. It shows version,
listening/loopback state, DB size/modified time, snapshot age, workflow
count/state with per-workflow runs/errors/success percentage/error highlighting,
execution totals/status bar (including `other`), recent metadata, host resource
contention, and a loopback note. It **does not expose credentials, workflow node
parameters, emails, or n8n config**; node counts use SQLite JSON length. Current
DB: 15 workflows (10 active), including the active Network page watch workflow
(`IQAW6WPIPXmp6yA8`); ~1.6 MB; old 2025 execution rows were pruned by n8n's
default retention when n8n first started.
`/app/#n8n-editor` (or `https://10.100.0.24:5099/n8n/`) opens the actual editor
through the authenticated bridge and iframe; sign in with the existing n8n
`global:owner` account after dashboard Basic auth. `n8n-editor-proxy.service`
forwards HTTP/WebSocket from Caddy to loopback n8n; `/n8n/*` assets and `/rest/*`
API paths are routed through TLS; direct `tcp/5678`/`/metrics` stay loopback-only.
The allowlisted community node `@nonagenticai/n8n-nodes-observability@0.2.3` is
installed in `~/.n8n/nodes`; use **Observability Node APIs** in the editor and
configure credentials there (never commit secrets). Manage with
`n8n-plugins.py --status` / `--install observability`; metadata backups remain in
`~/.n8n/nodes/package.json.bak-*`. Verified in the operator's Chrome screenshot at `/n8n/`: the normal **n8n Sign in** page (Email/Password) renders through the proxy; sign in with the existing `global:owner` account. The page's update banner advertises n8n 1.121.0; upgrade is intentionally deferred pending plugin/dashboard compatibility review, not auto-applied.

`scripts/maintenance/n8n-observability.py --up` enables and starts the
`n8n-metrics.service` user unit (`N8N_METRICS=true`, `N8N_LISTEN_ADDRESS=127.0.0.1`,
`N8N_HOST=127.0.0.1`, `N8N_PORT=5678`) and the loopback-only Docker stack
`docker/docker-compose.n8n-observability.yml` (Prometheus `127.0.0.1:19090`,
Grafana `127.0.0.1:3001`, 14 official `n8n-io/n8n-observability` dashboards from
commit `9c70d438a83f040a8cd3a48213d4e0f9f950bc23`, MIT license). Verified:
health/readiness/metrics 200, Prometheus `up{job="n8n"} == 1`, Grafana database
ok and datasource proxy working, all listeners loopback-only.

```bash
# Start/verify/stop the loopback metrics + dashboard stack
python3 scripts/maintenance/n8n-observability.py --up
python3 scripts/maintenance/n8n-observability.py --status
python3 scripts/maintenance/n8n-observability.py --down

# Safe read-only checks
stat -c '%a %n' ~/.n8n/config ~/.n8n/database.sqlite
curl -fsS http://127.0.0.1:5678/healthz
curl -fsS http://127.0.0.1:5678/healthz/readiness
curl -fsS http://127.0.0.1:19090/api/v1/targets
curl -fsS http://127.0.0.1:19090/api/v1/rules
curl -fsS http://127.0.0.1:3001/api/health

# Remote Grafana/Prometheus access: tunnel only, never publish these ports
# ssh -L 3001:127.0.0.1:3001 -L 19090:127.0.0.1:19090 owner@10.100.0.24
```

- **Security boundary:** n8n, Prometheus, and Grafana bind loopback only; the
  editor and `/metrics` are not exposed by Caddy/dashboard. Keep them off
  untrusted networks. Grafana uses anonymous Viewer role; use an SSH tunnel for
  remote access.
- **Health vs readiness:** official n8n docs say `/healthz` returns 200 when
  reachable but does not test the DB; `/healthz/readiness` returns 200 only
  when the DB is connected and migrated. The collector probes both and
  `/metrics` only while n8n is listening.
- **Secrets:** keep `~/.n8n/config` and `~/.n8n/database.sqlite` mode `0600`
  and never print config (contains encryption key/tunnel settings). Never add
  n8n API keys/credentials to the collector, dashboards, or compose env.
- **Prometheus metrics / official dashboards:** the local stack is enabled and
  running; `N8N_METRICS=true` is set on the loopback service. Do not expose
  `/metrics` publicly; scrape internally only. n8n 1.95.3 exposes 34 base
  `n8n_*` metric names (process/Node/event-loop/heap, active workflow count,
  etc.); newer dashboard panels (DB pool, webhook/form, workflow info, durable
  scheduler, system tasks, queue/Redis/K8s) require newer n8n or exporters and
  show empty until a deliberate upgrade. Sources:
  <https://docs.n8n.io/deploy/host-n8n/keep-n8n-running/monitor-n8n>,
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/enable-prometheus-metrics>,
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/endpoints>,
  and <https://github.com/n8n-io/n8n-observability>. n8n’s backend observability
  docs warn not to label metrics with workflow/instance IDs (each new value
  creates a time series):
  <https://github.com/n8n-io/n8n/blob/master/docs/backend/observability.md>.
- **Execution data and SQLite growth:** pruning is on by default
  (`EXECUTIONS_DATA_PRUNE=true`, `EXECUTIONS_DATA_MAX_AGE=336h`,
  `EXECUTIONS_DATA_PRUNE_MAX_COUNT=10000`, hard-delete buffer 1h). With SQLite,
  pruning does not return disk space to the OS; n8n recommends
  `DB_SQLITE_VACUUM_ON_STARTUP=true` or an explicit `VACUUM` after pruning, and
  warns VACUUM temporarily needs extra free space. Back up first; never run
  maintenance writes from the read-only collector. Monitor `db_size_bytes` in the
  snapshot before disk pressure. Sources:
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/scaling/manage-execution-data>,
  <https://github.com/n8n-io/n8n/blob/master/docs/backend/persistence.md>
  (`execution_entity` metadata vs `execution_data` payloads), and
  <https://community.n8n.io/t/n8n-database-sqlite-size-optimization/30509>.
- **Outcome-aware monitoring:** a workflow can finish `success` after processing
  zero items, and an Error Trigger cannot fire for a workflow that never started.
  Add workflow assertions, dead-man’s-switch heartbeats, error fingerprints, and
  storage forecasts; keep full payload retention short and separate from
  long-term audit. See the n8n community threads on pruning/audit separation
  (<https://community.n8n.io/t/best-practice-for-keeping-30-days-of-execution-logs-in-a-high-volume-self-hosted-n8n-instance/306082>)
  and outcome-aware observability
  (<https://community.n8n.io/t/observability-across-a-large-multi-tenant-n8n-platform/302867>),
  plus community Prometheus/PostgreSQL dashboards
  <https://github.com/nluecke/grafana-n8n-dashboards>. The current panel is a
  read-only SQLite snapshot plus live loopback metrics; structured alerts must
  use the internal Prometheus/Grafana stack (or future automation).

#### 5b. System & application status (read-only)

`observability-extras.py --once` writes `data/observability/system.json`; open
`https://10.100.0.24:5099/app/#system`. It shows applications/processes
(nm-applet, XFCE panel/session, OpenCode, autoheal circuit), system/user
services/timers, Docker containers, ws24 resources/storage placement, top memory
processes, **Boot integrity & previous boot** (unclean-shutdown markers, last
journal/syswatch sample/gaps, load/IO/swap/D-state), USB root-disk driver/quirk
and `wl` blacklist state, last resource-gate decision, cycle pressure-backoff
state, and deduplicated recent journal warnings/errors plus
lifecycle/autoheal/resource/storage state issues (secrets redacted). Links go only
to Network and n8n Editor; Grafana/Prometheus remain loopback-only via SSH tunnel.
This view is read-only (no action buttons/auto-kill). If nm-applet is absent,
check `host-autoheal.py --status`, `/mnt/nvme/syswatch/autoheal.json`, and
`.xsession-errors`; clear the circuit after a backup and start the applet with
the active XFCE environment. For heavy work use `resource-gate.py --run -- <command>`;
earlyoom tuning was applied by the operator at 18:00 EDT (`memory-guard.py --plan` shows the live policy; rerun `sudo memory-guard.py --apply` only if it drifts).

#### 6. Persistent LLM operator console

```bash
python3 scripts/maintenance/llm-operator.py --start
python3 scripts/maintenance/llm-operator.py --send ping
python3 scripts/maintenance/llm-operator.py --send status
python3 scripts/maintenance/llm-operator.py --send backchannel-plan
python3 scripts/maintenance/llm-operator.py --send history 5
python3 scripts/maintenance/llm-operator.py --stop

# Foreground alternative: serve in terminal A, query --send from terminal B
# python3 scripts/maintenance/llm-operator.py --serve --state-dir /tmp/opencode/live-operator-run
```

The daemon accepts bounded, allowlisted operations only (no arbitrary shell or
arguments) and logs to `data/observability/llm-operator.db`.

#### 7. Watchdog / node maintenance and verification

```bash
# Update/install the per-node network watchdog (root on each node)
sudo python3 scripts/maintenance/node-net-watchdog.py --install-service
# Darkhouse/Lighthouse: copy script then sudo python3 /tmp/node-net-watchdog.py --install-service

# Read-only config/health checks
python3 scripts/maintenance/wifi-backchannel.py --plan
python3 scripts/maintenance/wifi-backchannel.py --status
bash scripts/readme-audit.sh

# Playwright checks from a node (load the dashboard password from .env.local; never echo it)
set -a; . ./.env.local; set +a
/home/owner/.venvs/browser/bin/python scripts/test-network-rustdesk.py --url https://127.0.0.1:5099/app/#network --min-reachable 3
/home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py --self-test
/home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py
# add --screenshots /tmp/opencode for full-page desktop/mobile evidence
```

Operator notes and boundaries:

- `run-recorded-operator.py` wraps privileged commands in asciinema 3.0.0;
  `.cast` carries timestamped event timing/durations, `.txt` is plain text, and
  `data/observability/asciinema/index.jsonl` records command/rc/paths.
- Eero is read-only: no channel/MTU setters exist. Manual maintenance review is
  only indicated when the 24h series reaches ≥3 non-overlapping samples ≥40% or
  average ≥40%; never write undocumented Eero settings that can reboot the mesh.
- Do not use `144caec`; it is an account Eero virtual/backhaul BSSID, not a
  usable mesh SSID. Do not retry Lighthouse vendor `wl` (scan fails with kernel
  −22); keep the b43 profile/config for rollback and use
  `data/observability/lighthouse-hardware-remediation-plan.json` for the
  hardware/wired remediation path.
- Secrets stay outside the repo in mode-0600 files:
  `~/.config/wifi-backchannel.{key,psk}`, `~/.config/mesh-direct-link.psk`,
  `~/.local/share/eero-cookies`; never print, log, or commit them. `data/observability/`
  is gitignored.

#### 8. Troubleshooting quick table

| Symptom | Check | Action |
|---|---|---|
| Panel says `snapshot ...` > 2 min or warning | `systemctl --user is-active observability-extras.timer` | `python3 scripts/maintenance/observability-extras.py --once`; if inactive, `--install-user-timer` |
| Backchannel `latest FAIL` or `cleanup_failures > 0` | `data/observability/asciinema/*.txt`, `wifi-backchannel.py --status` | Read the last run; do **not** retry in a loop. Run recorded `--cleanup`/verify primaries and watchdog |
| Panel warns Darkhouse/Lighthouse collection failed | `collection` in `backchannel.json`; `ssh -o BatchMode=yes owner@10.100.0.25 true` / `.1` | Wait for next 30s sample; check mesh/SSH and `node-net-fleet.py --once`; do not assume RF/guidance is fresh |
| `resource flags N` / critical resource alert | `backchannel.json` → `resources`/`resource_issues`; `bash scripts/pressure-watch.sh` twice ~60s apart | Inspect top CPU/mem, D-state, `io-stall` events and `ps` wait; reduce load/backups/DB work; do not auto-kill from the monitor |
| n8n tab shows host resource contention | `host_resources` in `n8n.json`; `/api/backchannel` resource section | Same contention as ws24; investigate host pressure (`pressure-watch.sh`) before starting heavier jobs |
| n8n tab says `editor stopped` / `unavailable` | `systemctl --user is-active n8n-metrics.service`; `python3 scripts/maintenance/n8n-observability.py --status` | Run `n8n-observability.py --up`; check journalctl for the user service; DB older than 7 days while stopped is labeled historical |
| Prometheus/Grafana unreachable or n8n target down | `n8n-observability.py --status`; `docker ps` | Confirm `n8n-metrics.service` active and `127.0.0.1:5678/metrics` 200; check compose logs; ports must stay loopback-only |
| Timers still cluster / IO bursts | `python3 scripts/maintenance/observability-cycle.py --status`; `timer-stagger.py --plan`; `logs/pressure-*.log`; `ls -l data/observability/*.db` | Check coordinator state, cycle timer, jitter; investigate `/home` btrfs and heavy SQLite writers; do not auto-kill; use migration plan before moving more DBs |
| Storage chip says hot DBs on `/home` | `migrate-observability-storage.py --plan`; `observability-extras.py --once` | Run `migrate-observability-storage.py --apply` in a safe window; it checks integrity, backs up originals, and symlinks hot DBs to `/mnt/nvme/observability-data` |
| Prometheus alert rules missing | `curl -fsS http://127.0.0.1:19090/api/v1/rules`; `docker inspect`/compose config | Recreate loopback Prometheus so `alerts.yml` mounts; rules are read-only alert state, no Alertmanager receiver yet |
| n8n editor iframe/route 401/502/404 | `systemctl --user is-active n8n-metrics.service n8n-editor-proxy.service`; `n8n-observability.py --status` | Check loopback n8n, bridge `172.28.0.1:5679`, Caddy `/n8n/*` + `/rest/*`, Basic auth; n8n startup can take ~30s |
| Community node missing | `python3 scripts/maintenance/n8n-plugins.py --status`; `journalctl --user -u n8n-metrics.service -n 80 --no-pager` | Confirm package in `~/.n8n/nodes/package.json`; restart service; reinstall via allowlisted helper if load error |
| NetworkManager icon absent / autoheal circuit | `ps -eo pid,args | grep '[n]m-applet'`; `host-autoheal.py --status`; `.xsession-errors` | Back up autoheal state, clear `nm-applet` action, start `/usr/bin/nm-applet` with active XFCE `DISPLAY`/`XAUTHORITY`/`DBUS`/`XDG_RUNTIME_DIR`; check System tab |
| System tab unavailable | `observability-extras.py --once`; `systemctl --user is-active observability-extras.timer`; `/api/system` | Refresh collector and check timer; system view is read-only |
| Boot card warns unclean shutdown | `journalctl -b 0 --grep 'uncleanly shut down'`; `journalctl -b -1 --since ...`; `syswatch.db` last sample before `current_boot_start` | Use last sample (load/IO/swap/D-state) and `resource-gate.py`; earlyoom policy is already active (`-m 8 -M 1048576`) |
| Heavy job blocked by resource-gate | `data/observability/resource-gate.json` | Wait for zram/memory/IO/load recovery; cgroup limits apply automatically; do not bypass casually with `--force` |
| Memory pressure / swap near full | `free -m`; `zramctl`; `resource-gate.py --check`; System top-memory list | Stop/pause heavy browsers/agents; optional samplers auto-backoff; verify earlyoom active with `systemctl show earlyoom -p ExecStart -p ActiveState` |
| Backchannel AP isolation/TLS change not yet live-tested | `wifi-backchannel.py --self-test`; recorded e2e log | Run recorded bounded e2e with operator sudo; verify `AP isolation verified` and optional TLS flags; never leave open AP running |
| Root disk errors / sdb-sdc / kernel panic | `lsusb -t` (JMS578 driver), `/proc/cmdline`, `usb-uas-guard.py --plan` | Root/home is on USB `sdb3`; if `Driver=uas`, apply `sudo python3 scripts/maintenance/usb-uas-guard.py --apply`, reboot, verify Driver=usb-storage and quirk; never unbind live root disk |
| `wl` kernel taint/return-thunk warning | `lsmod | grep '^wl'`; `lspci -nnk` shows only Realtek wifi | Blacklist unused `wl` via `usb-uas-guard.py --apply` (adds `modprobe.blacklist=radeon,wl`) + reboot |
| Internal 221G `sda3`/`/mnt/nvme` missing from Thunar | `gio mount -li`; `udisksctl info -b /dev/sda3` (`HintSystem=true`, `HintAuto=false`) | UDisks2 hides internal/fstab system partitions unless `x-gvfs-show`; run `sudo python3 scripts/maintenance/fstab-gvfs-show.py --apply` (backs up fstab, adds `x-gvfs-show,x-gvfs-name=Internal-SSD`, reloads udisks2, verifies). `sda1` EFI is `HintIgnore=true` and `sda2` unmounted internal ext4 is `HintSystem=true`; they stay hidden by design. |
| `radeon` loaded alongside `amdgpu` / early boot freeze | `grep -o 'modprobe.blacklist=[^ ]*' /proc/cmdline`; `lsmod | grep '^radeon '`; System tab warning | Reapply fixed `sudo python3 scripts/maintenance/usb-uas-guard.py --apply` (restores `radeon,wl`) and reboot; verify no `radeon`/`wl` in `lsmod` |
| Host RF says `mode managed` | `ssh owner@10.100.0.25 'iw dev wlp0s18u1u1 info'` | Normal when on-demand link is idle; arm only via recorded bounded e2e |
| Station counters look high | two `iw station dump` reads 10–30s apart | Compare deltas (`tx_retries`, `tx_failed`, `beacon_loss`, `inactive_ms`) and signal avg/MCS; never tune from one sample |
| Peer bus looks green but old | check `last_received`/`(stale)` age in panel or `backchannel.json` | Backchannel is off; peer summaries are last recorded run evidence, not live heartbeats |
| Playwright test fails to read password | `.env.local` `OPENCODE_SERVER_PASSWORD` | `set -a; . ./.env.local; set +a` in the same shell; never echo the value |

#### 9. Monitoring references (researched)

- Linux wireless `iw` docs (station dump/signal/bitrate):
  <https://wireless.docs.kernel.org/en/latest/en/users/documentation/iw.html>
- OpenWrt forum: `iw station dump` interpretation and cumulative counters:
  <https://forum.openwrt.org/t/iw-dev-station-dump-interpretation/31890>
  and <https://forum.openwrt.org/t/wifi-statistic-where-i-can-see-how-many-packets-got-retransmitted-retransmission/143248>
- OpenWrt/GitHub client-isolation caveats:
  <https://forum.openwrt.org/t/can-anyone-explain-how-isolate-clients-works/244879>
  and <https://github.com/openwrt/openwrt/issues/15728>
- n8n official monitoring/health/metrics:
  <https://docs.n8n.io/deploy/host-n8n/keep-n8n-running/monitor-n8n>,
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/enable-prometheus-metrics>
- n8n execution data/SQLite compaction:
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/scaling/manage-execution-data>,
  <https://docs.n8n.io/deploy/host-n8n/configure-n8n/choose-n8ns-database>
- n8n official repo observability/persistence and dashboard code:
  <https://github.com/n8n-io/n8n/blob/master/docs/backend/observability.md>,
  <https://github.com/n8n-io/n8n/blob/master/docs/backend/persistence.md>,
  <https://github.com/n8n-io/n8n-observability>
- Community n8n dashboard patterns:
  <https://github.com/nluecke/grafana-n8n-dashboards>
- Linux Pressure Stall Information (PSI) and resource-contention practice:
  <https://docs.kernel.org/accounting/psi.html>,
  <https://kubernetes.io/docs/reference/instrumentation/understand-psi-metrics/>,
  <https://github.com/prometheus/node_exporter/blob/master/collector/pressure_linux.go>,
  <https://github.com/prometheus/node_exporter/blob/master/docs/node-mixin/rules/rules.libsonnet>,
  <https://github.com/samber/awesome-prometheus-alerts/blob/master/dist/rules/host-and-hardware/node-exporter.yml>
- NetworkManager AP isolation and keyfile property mapping:
  <https://www.networkmanager.dev/docs/api/latest/settings-802-11-wireless.html>,
  <https://www.networkmanager.dev/docs/api/latest/nm-settings-keyfile.html>
- Internal n8n metrics stack and vendored dashboards:
  `docker/n8n-observability/README.md`,
  <https://github.com/n8n-io/n8n-observability> (commit
  `9c70d438a83f040a8cd3a48213d4e0f9f950bc23`), and
  <https://github.com/n8n-io/n8n/tree/master/packages/cli/src/metrics>
- systemd timer/resource-control references:
  <https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html>,
  <https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html>
- SQLite performance/concurrency references:
  <https://sqlite.org/wal.html>,
  <https://sqlite.org/pragma.html#pragma_synchronous>,
  <https://sqlite.org/lang_optimize.html>,
  <https://sqlite.org/backup.html>
- n8n community add-on (installed 0.2.3) and evaluated alternative:
  <https://github.com/nonagenticai/n8n-nodes-observability>,
  <https://github.com/DanEvenSegler/n8n-nodes-local-hardware-monitor>;
  n8n community-node docs: <https://docs.n8n.io/integrations/community-nodes/>
- n8n editor/reverse-proxy path handling and N8N_PATH:
  <https://docs.n8n.io/hosting/configuration/configuration-examples/configuration-methods/>,
  <https://docs.n8n.io/hosting/configuration/environment-variables/deployment/>
- Crash/memory/zram/earlyoom/systemd scope references:
  <https://github.com/rfjakob/earlyoom>,
  <https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html>,
  <https://www.kernel.org/doc/html/latest/admin-guide/mm/zswap.html>

## Earlier state — 2026-12-16 (RustDesk, onboarding, dashboard)


### How we got here

- Replaced hardcoded per-radio Wi-Fi recovery assumptions with SQLite-managed
  device policy (`scripts/maintenance/device-manager.py`) and a rate-limited
  user self-heal timer (`scripts/maintenance/host-autoheal.py`).
- Added measured mesh probing (ICMP with TCP fallback and provisioning
  prompts), an interactive Network connection-map hero, collapsible persistent
  sections, lazy plotting, web-vitals RUM p75 metrics, and flow animation
  controls (default off; measured ~58 vs ~57 FPS in a short local run).
- Fixed dashboard reliability/performance issues: SQLite busy timeout for the
  read-only reader, zstd/gzip API compression, visibility-aware polling,
  stable SVG nodes, RUM/Plot history charts, and responsive/a11y fixes.
- Moved onboarding into this repo clone (`scripts/onboard-client.py` and
  `scripts/maintenance/fedora_mesh.py`): interactive mesh-IP selection,
  self-contained Nebula bundle mint/join, LAN SSH device discovery, remote kit
  transfer, CA trust, package/Wi-Fi/agent setup, persistent `/opt` kit, and
  scripted secure cleanup. No separate mesh repo is required.
- Brought up three mesh nodes: Lighthouse `10.100.0.1`, ws24 `10.100.0.24`,
  and Darkhouse `10.100.0.25` (hostname `fedora`, LAN `192.168.4.28`).
  Darkhouse now has the Broadcom `akmod-wl` driver active, both radios
  connected (`wlp5s0` + USB `wlp0s18u1u1`), and `device-manager` binds each
  radio to its own profile.
- Added a root-level rate-limited watchdog (`scripts/maintenance/system-autoheal.py`)
  for `NetworkManager`, `nebula`, `device-manager-recover.timer`, RustDesk
  services, Tailscale, yggdrasil, and Docker. It allows 3 restarts per 10
  minutes, then a 15-minute circuit-breaker cooldown, and persists state at
  `/mnt/nvme/syswatch/system-autoheal.json` (or `/var/lib/syswatch`).
- Added RustDesk direct-desktop access over Nebula:
  - Verified RustDesk `1.5.5-0.x86_64` RPM from GitHub with external SHA-256
    and RPM header/payload digest checks (RPM 6.1 accepts unsigned packages only
    when both digests verify).
  - Self-hosted `hbbs`/`hbbr` already runs on ws24; client direct access uses
    **port `21120`** because `21118` belongs to the RustDesk server WebSocket.
  - Owner + `/root` configs are synced; mesh whitelist includes
    `10.100.0.0/24`; `stop-service` is cleared; no permanent password is set,
    so `verification-method = use-both-passwords` keeps the one-time password
    available.
  - `scripts/setup-rustdesk-mesh.sh` applies config, enables/restarts service,
    opens firewalld where active, installs the watchdog, and verifies tcp/21120.
  - `scripts/maintenance/rustdesk-rollout.py` rolls the verified update + config
    to all reachable peers; `scripts/maintenance/rustdesk-update.py` checks and
    applies latest stable releases; `scripts/maintenance/rustdesk-mesh.py`
    creates bootstrap configs on fresh nodes.
- Added a public-key bootstrap file
  `scripts/maintenance/rustdesk-bootstrap.json` (RustDesk server public key
  only; no private key/password) and included it with the RustDesk scripts in
  the onboarding kit. New devices get RustDesk, root watchdog, and Playwright
  test tooling automatically from `provision-fedora-client.py`.
- Added multi-node topology enrichment (`scripts/maintenance/topology-collect.py`):
  per-node RustDesk version/service/listener state over SSH plus a TCP-21120
  reachability probe; `/api/network` serves it to the React app.
- Added the **RustDesk remote desktops** panel to `/app/#network`: per-node
  address, reachable/unreachable/not-installed status, version, service, listener,
  and Copy button. Connection-map node tooltips/details also include RustDesk.
- Added `scripts/test-network-rustdesk.py` (Playwright, 3/4 reachable assertion,
  Copy click check, zero console/page errors) and a user-local Playwright
  installer (`scripts/maintenance/install-playwright-node.sh`). Playwright is
  installed user-locally on Darkhouse (`~/.venvs/browser`).
- Fixed XFCE duplicate tray icons after repeated panel edits:
  `scripts/maintenance/xfce-tray-dedupe.py` keeps one `systray` plugin
  (`plugin-26`), removes duplicate `statusnotifier` plugins, and restarts
  `xfce4-panel` with an explicit start fallback so the taskbar is never left
  missing.

### Where we are

- Dashboard: `https://10.100.0.24:5099/app/` (Basic auth `opencode` +
  `.env.local`), including `#network` RustDesk panel. Topology is refreshed by
  the user `topology-collect.timer` every 15 seconds.
- All three mesh nodes run RustDesk **1.5.5**, `rustdesk.service` active and
  enabled, direct listener on `tcp/21120`, `system-autoheal.timer` active, and
  the user agents `net-live.service`, `host-autoheal.timer`, and
  `device-manager-recover.timer` active.
- `Laptop-new2` (`10.100.0.26`) is an offline placeholder in
  `/mnt/nvme/syswatch/topology-peers.json`; it is skipped by the rollout.
- Firewall state differs per node: Lighthouse `mesh` zone allows `21120/tcp`
  and `4242/udp`; Darkhouse uses its default `public` zone with `21120/tcp`;
  ws24 has `firewalld` disabled. RustDesk's whitelist and Nebula restriction
  remain the source filter on ws24. Create a dedicated client `mesh` zone as a
  hardening step; do not expose RustDesk direct ports to the internet.
- Verified Playwright runs from ws24, Lighthouse, and Darkhouse all pass:
  `reachable=3/4`, expected addresses present, Copy click works, `errors=0`.
  Darkhouse has no system Chrome/Node; it uses Playwright's bundled Chromium in
  `/home/owner/.venvs/browser`.
- Security posture: no private keys or credential assignments tracked;
  `.env*`, observability data, keys/certs are ignored; PSK logging is
  redacted; bundle `NODE_NAME`/offer fields are validated before shell/config
  use; SSH targets are validated; bundles/offers/remote temp copies are wiped
  by script unless `--keep-bundle`.
- Residual observations: Nebula logs showed transient IPv6 handshake errors
  and intermittent ws24↔peer tunnel drops during long test runs; rollout retries
  SSH/provisioning once, topology probes wait 2.5s, and the watchdog handles
  dead units. RustDesk has no permanent password set; set one in RustDesk
  Settings → Security for unattended access (do not reuse the OS password).

### How to use

> Historical snapshot — current operating instructions are in [Current state — How to use](#how-to-use).

- **Provision/re-sync all mesh peers** (installs verified RustDesk update,
  owner/root configs, agent scripts, root watchdog, Playwright test tooling,
  and verifies reachability; Darkhouse sudo prompts once):
  ```bash
  python3 scripts/maintenance/rustdesk-rollout.py --apply
  ```
- **Configure this node for RustDesk mesh access** (self-elevates and asks
  `YES`; also installs the watchdog):
  ```bash
  bash scripts/setup-rustdesk-mesh.sh
  ```
- **Check/update RustDesk on the current node:**
  ```bash
  python3 scripts/maintenance/rustdesk-update.py --check
  sudo python3 scripts/maintenance/rustdesk-update.py --apply
  ```
- **Refresh and inspect topology:** `python3 scripts/maintenance/topology-collect.py --once`;
  read `/mnt/nvme/syswatch/topology.json`.
- **Run Playwright from a node** (replace `OPENCODE_SERVER_PASSWORD` with the
  dashboard credential value from `.env.local`; never commit it):
  ```bash
  OPENCODE_SERVER_PASSWORD=... /home/owner/.venvs/browser/bin/python \
    scripts/test-network-rustdesk.py --url https://127.0.0.1:5099/app/#network --min-reachable 3
  ```
  On nodes without Playwright first run
  `bash scripts/maintenance/install-playwright-node.sh`. Lighthouse/ws24 use
  their existing Python/Chrome setup; Darkhouse uses its `~/.venvs/browser`.
- **Fix duplicate XFCE tray icons:** `python3 scripts/maintenance/xfce-tray-dedupe.py --status`
  then `python3 scripts/maintenance/xfce-tray-dedupe.py --apply` (keeps one
  systray plugin and restarts the panel safely).
- **Watchdog check:** `systemctl is-active system-autoheal.timer`;
  `sudo python3 /usr/local/sbin/system-autoheal.py --status`.
- **Onboard a new laptop** (from ws24 or a clone of this repo):
  ```bash
  sudo ./scripts/onboard-client.py
  ```
  Choose **1** to mint and auto-discover/provision, **3** to provision an
  existing bundle, or **2** on the new laptop to join from a copied bundle.
  See [`docs/client-provisioning.md`](docs/client-provisioning.md).
- **Repair an existing client** (Broadcom `wl` driver + persistent kit/agents +
  device-manager, then CA trust if needed):
  ```bash
  sudo ./scripts/onboard-client.py --repair-client --target 10.100.0.25 --ssh-user owner
  sudo ./scripts/onboard-client.py --trust-ca --target 10.100.0.25 --ssh-user owner
  ```
- **Cleanup:** `--cleanup-bundle <path>` or
  `--cleanup-node <name> --mesh-ip <ip> --target <ip>`.
- **Useful checks:** `scripts/audit-app-live.py`, `scripts/audit-app-ux.py`,
  `scripts/test-app-playwright.py`, `scripts/test-network-crossengine.py`,
  `scripts/maintenance/host-autoheal.py --self-test`,
  `scripts/maintenance/net-live.py --self-test`,
  `scripts/test-network-rustdesk.py --self-test`; broader runbook in
  [`docs/ANYWHERE.md`](docs/ANYWHERE.md).

## Guard evidence — 2026-12-04

![Blacklist-guard blocks](docs/evidence/guard-evidence.svg)

Source: the live `:5099/api/guard` endpoint, the same read-only data the `/app`
dashboard shows; `scripts/guard-evidence.py` regenerates this snapshot. The
2026-12-04 run recorded **5,940** guard events, **247** blocks, and **277**
`2>/dev/null` rewrites. The blocks include `sed` **136**, `rm -rf` **24**,
`subprocess.run` **11**, `exit 1` **2**, and `set -e` **1**, across **10 active
weeks** from 2026-09-27 to 2026-12-04; the final week alone has **54**.

This is the evidence behind [RULES #104](RULES.md): the same forbidden shapes
return under context pressure, so the harness enforces a replacement path
instead of accepting another apology. The chart, JSON, and Markdown table are
committed under `docs/evidence/`.

## Terminal guard v6 — 2026-12-12

**Feature.** `scripts/terminal-guard-install.sh` installs a v6 `~/.bashrc` guard.
It self-heals the tty after TUIs and at each prompt **without moving the
cursor**. The v4/v5 guards sent `ESC[r`, `ESC[?6l`, and `ESC[?1049l` before every
prompt; those sequences home the cursor or restore a stale saved cursor
(DECSTBM/DECOM and the alternate screen), so the prompt redrew at the top of the
screen while older output stayed below, and the first character after a newline
could be lost.

v6:

- wraps `ESC[r`/`ESC[?6l` in DECSC/DECRC (`ESC 7`/`ESC 8`) so the cursor is
  preserved;
- leaves the alternate screen alone in the prompt path and exits it only after a
  wrapped TUI (`opencode`, `htop`, `vim`, `less`, `top`, `watch`);
- still disables leaked mouse/focus/bracketed-paste modes and runs `stty sane`.

Install/check (a timestamped backup is written alongside):

    bash scripts/terminal-guard-install.sh
    bash scripts/terminal-guard-install.sh --check   # exit 0 when v6 is present
    bash scripts/terminal-guard-install.sh --uninstall

`scripts/maintenance/check-invariants.sh` now fails on v1–v5 and passes only on
v6.

**Reset procedure when a terminal is already wedged.** The guard cannot repair a
shell that already loaded v4/v5; reload it or start a clean one:

1. In the affected shell run `source ~/.bashrc` (loads v6), then `reset`.
2. If the screen still lies, close the tab and open a new SSH tab
   (`ssh -Y 10.100.0.24`); a new shell loads v6 automatically.
3. For a non-shell/TUI tty, `bash scripts/terminal-reset.sh` clears leaked
   mouse/alt modes and runs `reset`; add `--soft` to emit only the invisible
   resets.
4. Verify with `echo A; echo B; echo C`: each must land on its own line and the
   next prompt must appear **below** `C`.

The 2026-12-12 verification ran v6 in a fresh `xfce4-terminal` window over SSH to
ws24 and observed exactly that ordering. Both ws24 and the client
(`10.100.0.1`) now carry one v6 block.

## State of the system — 2026-11-24

This section is the evidence-first index for the current cycle (2026-11-20 to
2026-11-24). It records what changed, what is proven, and the next step with the
highest expected gain per unit of irreversible risk. The full trail is in the
dated handoffs under `docs/`, especially
[`HANDOFF-2026-11-24-guard-body.md`](docs/HANDOFF-2026-11-24-guard-body.md) and
[`HANDOFF-2026-11-24-foil-next.md`](docs/HANDOFF-2026-11-24-foil-next.md).

### How we got here

- **The guard could not see the program it executed.** The session database
  showed the same signature 67 times: `blacklist-guard blocked this command`,
  and the recorded recovery was a `cd` plus the same shape, so the block taught
  nothing. Root cause: only the command line was inspected, so `bash script.sh`
  carried a banned construct inside the file. Fixed in
  `.opencode/plugins/blacklist-guard.js`: `scriptTargets()` resolves the local
  files a command executes or sources; `inspectScriptBody()` reports the rule
  and line; `liveCode()` blanks comments and quoted strings. The body set is the
  destructive/opaque rules only: `sed`, `rm -rf`, irreversible, secret reads,
  `subprocess.run`, config dump, and download-pipe-to-shell. The scope was
  measured, not assumed: that narrow set returned **0 hits across 257 repo
  scripts** and **1 genuine hit across 39 skill files**, while the wider
  command-line convention rules fired on 145 repo scripts. The check is live:
  the loaded plugin SHA-256 equals the repo and global copies, and a temporary
  script was blocked at its file and line.
- **A `--self-test` that never ran.** `guard-health.sh --self-test` advertised
  four cases and exited 0 without executing them, because `main` skipped the
  call. `scripts/self-test-contract.py` now forbids that class two ways: static
  (a defined `self_test()` must be called in code with a non-empty body) and
  trace (`--trace` requires the named script's entrypoint and an assertion to
  appear under `bash -x`). It is wired into `test-hygiene.sh` and
  `hardening-gate.sh`.
- **Silence was mistaken for a hang.** A 5m42s gate that had already passed was
  investigated as a stall. The harness now emits heartbeats, names the failing
  check, tags latency bounds by environment (`host` versus `sandbox`), and
  `diag-harness-stall.sh` attributes `/proc` and inotify evidence. The named
  offender was a host-only check: the global guard symlink.
  `install-global-guard.sh --check` now rejects a wrong symlink or a differing
  copy.
- **Chromium decode was measured, not assumed.** `scripts/chromium-video-ab.sh`
  pre-registers the decision rule before data collection, and
  `scripts/chromium-video-ab-run.sh` drives A-B-B-A ordered pairs with a
  throwaway profile per sample, so the user's browser is untouched. Host
  evidence:
  `dec_delta_s=0.109`, `verdict=PASS hardware decode is running`. Both
  `GRAPHIC_DRIVER=default` and `GRAPHIC_DRIVER=amd` hardware-decode H.264, so
  the switch is redundant for decode; the remaining question is frame pacing,
  which the both-hardware rule (`compare-pace`) now states falsifiably.
- **foil.cfd moved from a static demo to a verified backend plus tailnet story.**
  Backend route order and analysis were repaired; the OpenFOAM solver was
  enabled (`solver_available=true`, `scripts/test_cfd_tools.sh` PASS=16 FAIL=0);
  stale hashed-chunk recovery landed through a `vite:preloadError` reload;
  component and offline end-to-end (e2e) specs cover every surface; the Private
  Network Access (PNA) preflight now returns
  `Access-Control-Allow-Private-Network`; and the backend is bound to loopback
  plus the Tailscale IPv4 address, with Tailscale Funnel revoked. Tailscale
  Serve and Access Control List (ACL) narrowing remain host and admin work.

### Where we are (verified 2026-11-24)

- This repo (JEF) is at the close-out for the guard-body and self-test contract
  work, with a clean working tree. Gates observed this session:
  `lint` **453 pass / 0 fail**; `test-hygiene` **119 pass / 0 fail / 3 skip**;
  `test-patterns` **6 pass / 0 fail**; `guard-health --check` PASS (loaded
  SHA-256 equals the file and a hook fired after the load); doc budget
  **~34939 of 35000** tier-1 tokens, so the read-first corpus still fits.
- `check-placeholders` is red on historical assistant text only: 18 flags
  across 4 part IDs, all from earlier sessions. The cursor is deliberately not
  advanced, because advancing asserts that a person reviewed the findings.
- foil.cfd is live as a static site on GitHub Pages at its last green deploy;
  the OpenFOAM backend runs on `ws24` as a FastAPI service on `127.0.0.1:8002`
  plus the Tailscale address, not on Pages. The host run on 2026-11-24 built and
  started the same-origin app on the tailnet IP, and health over the fallback
  returned 200 from both `ws24` and the client `100.70.43.78`. The first live
  e2e was flaky: the trace shows health 200 in 101ms while the badge timed out,
  because the 2.5s probe deadline fired during a ~6s first-paint block. The fix
  gives the same-origin probe a 10s deadline and tries the page origin before
  the baked URL. A second run exposed a build-base trap: `npm run build` uses
  the GitHub Pages base and breaks the same-origin app, which must be built with
  `--base=/`. Both fixes are committed and pushed as `2d8ac9e`; the live e2e
  then passed **2 passed, 0 skipped, 0 flaky** with `--retries=0` in 41.2s, and
  the same-origin dist was rebuilt with `--base=/` afterwards. The `2d8ac9e`
  CI/deploy is green (run `45390923942`). The Tailscale identity is resolved:
  the console is signed in as **GitHub `swipswaps`**, and the machines page lists
  `a663c75b9e9b` (100.70.43.78) and `ws24` (100.119.125.16), both
  `swipswaps@github`; the DNS page shows `taile17668.ts.net` with MagicDNS and
  HTTPS Certificates on. Serve/TLS is verified:
  `https://ws24.taile17668.ts.net:8443/api/health` returns **200**, and the
  secure root is the API (`{"detail":"Not Found"}` for `/`). The app still runs
  over HTTP at `http://100.119.125.16:4174/`; the first UX project is to serve
  the app at the secure root, per
  [`docs/HANDOFF-2026-11-24-foil-ux.md`](docs/HANDOFF-2026-11-24-foil-ux.md).
  The host MagicDNS fix used `sudo tailscale up --accept-dns --operator=owner`
  plus a `tailscaled` restart. The Google `ihydrocarbon@gmail.com` account is a
  separate tailnet
  (`tail427659.ts.net`); invite it as a user if both logins are wanted. For
  future machines, use an auth key with a `tag:server` tag in the
  `swipswaps.github` tailnet rather than a user login. Do not split a host
  across both tailnets; re-homing is the fallback and changes the `100.x`
  addresses and the JEF certificate SANs.
- The container has no GitHub credential, so `git push` cannot authenticate
  here, and it has no Docker socket and no Secure Shell (SSH) client.
  `/workspace` and `/audit` are bind mounts of the host JEF and foil trees, so
  reads, edits, and container-side builds act on the host tree; only Playwright
  and push must run on the host.

### Best next steps (ranked by gain per unit of irreversible risk)

Decision rule: the infrastructure path is proven, so the highest user gain is
the UX pass. Start with the one secure origin and honest status copy. The losing
option is more visual polish while the secure root still returns the API 404 and
the primary badge still tells users to run Docker. The full audit and acceptance
criteria are in [`docs/HANDOFF-2026-11-24-foil-ux.md`](docs/HANDOFF-2026-11-24-foil-ux.md).

1. **UX P0 — one secure origin.** Serve the app at
   `https://ws24.taile17668.ts.net:8443/` and keep `/api` on the same origin via
   the loopback app proxy; verify the app HTML and `/api/health` both return 200,
   then re-run the tailnet e2e at the HTTPS URL with `--retries=0`. Exact
   commands and the Serve-target constraint are in the UX handoff.
2. **UX P0 — honest status copy.** Remove `docker compose`, `127.0.0.1`, and
   `OpenFOAM` from the primary badge and controls; use `Live solver ready`,
   `Preview mode`, and `Static demo`, and move self-host instructions behind a
   disclosure. Add a Playwright assertion that the primary UI contains none of
   those strings.
3. **UX P1** — solve progress/elapsed/retry, honest 2D-channel labeling,
   closed-sidebar focus, keyboard probe plus chart summary, first-run guidance.
4. **Infrastructure residuals** — narrow the tailnet ACL, invite the Google
   account, use auth keys with `tag:server` for future machines, make `e2e` a
   hard gate, and dispose of the placeholder cursor.

### Re-run the evidence

```bash
./scripts/guard-health.sh --check
./scripts/blacklist-guard-self-test.mjs
./scripts/test-hygiene.sh
./scripts/test-patterns.sh
./scripts/lint.sh
./scripts/doc-budget.sh
python3 scripts/check-placeholders.py --db --cursor logs/placeholder-cursor
```

## Earlier verified state (2026-11-05)

- The web UI, legacy dashboard `/`, and MUI app `/app/` are live. Canonical
  access: `https://10.100.0.24:5099/app/` (MUI), `https://10.100.0.24:5099`
  (legacy dashboard), or 443 `https://10.100.0.24/app/`. The 443 site redirects
  `/5099` and `/4096` to the real ports. `:4096` is the agent UI behind Basic
  auth (`401` is alive).
- The combined **activity timeline** is live on both UIs: newest first, filters,
  30/all, expand/copy, full command/text, exact duration, start dot, relative
  bar, and a **`time · now`** legend with a red marker. Legacy and MUI headers
  no longer collide.
- TLS is redundant and verified: 443/4096/5099 on loopback, Nebula
  (`10.100.0.24`), LAN (`192.168.4.24`), and Tailscale
  (`100.119.125.16`); SANs cover all of them. The public CA is downloadable at
  `/ca.crt`; the PC was trusted for system, Firefox, and Chromium stores.
- `https-selfheal.sh` checks/repairs SANs, Caddy, ports, CA, CORS/PNA, and the
  dashboard; `trust-ca-client.sh` bootstraps a client CA. Both pass on the host
  and the client check passes on the PC.
- MUI/React `web/` is served at `/app/`; the public Pages app
  <https://swipswaps.github.io/opencode-observability/> probes the live API and
  falls back to real captured screenshots when the private API is unreachable.
- LiteLLM has a private Postgres. The admin UI at `127.0.0.1:4000/ui` accepts
  `admin` + `LITELLM_MASTER_KEY` (HTTP 200); `/v1/models` is 200.
- Provider keys were rotated. The guard allows benign reads and denies
  destructive, exfiltration, and quote/substitution-obfuscated calls.
- Security posture (2026-11-10): `security-posture.sh --offline` reports
  **22 pass / 1 fail**; the one fail is a pre-existing `secret-scan` finding in
  the host `../notes/` artifacts (outside this repo). The staged SEC-3 recreate
  still needs a restart to apply the repo-mounted-secret binds.
- Verified gates (2026-11-10): lint **403/0**, test-hygiene **99/0**,
  test-patterns **6/0**, test-dashboard **158/0**, panels **12/12**,
  inline UI/PWA test PASS, `certs-verify` ALL PASS, `https-selfheal --check`
  ALL PASS, PC strict TLS 200/verify=0 on 5099 + 443 + LAN.

## 2026-11-11 — settings controls + UX pass

**Harness hardening (P0):** independent review, evidence, handoff and guard-health gates — see `docs/HARNESS-HARDENING.md`.

**Settings is now a control surface, not a runbook.** `/settings` (classic) and
`/app/#settings` (MUI) show one redacted provider matrix — config block, env-key
presence (name only), `auth.json` entry, model policy, decision-router state —
and safe **pause/resume** with a typed provider-id confirmation. Every action
writes a `SETTINGS` ledger row and a pending-host-apply badge; the UI also links
each provider's key console and copies the matching rotate command. No secret is
ever rendered, accepted, or posted to the browser.

The container cannot edit `.env.local` (it is masked), so the dashboard writes
desired state and the host applier makes it effective:

```bash
./scripts/settings-apply.sh                 # dry run
./scripts/settings-apply.sh --apply --yes   # comment/restore key, auth logout, recreate, verify
./scripts/settings-apply.sh --self-test
```

Anthropic was hard-paused and verified absent from the container environment.

**Usability and accessibility pass.**

- `/app/#usability` is now a clear evidence summary (automated axes + recent
  guided sessions) with a single **Run the guided test** button to the dedicated
  `/usability` runner, instead of a confusing duplicate runner.
- `/recovery` gained the missing skip-link target, `:focus-visible`, base
  layout, and `pre`/table overflow handling.
- Global `:focus-visible` and `pre{overflow-x:auto}`; React tables now scroll
  horizontally on narrow screens; `prefers-reduced-motion` is honored.
- `a11y-audit.mjs` reports **11/11 on every classic page** (`/`, `/explore`,
  `/graph`, `/usability`, `/models`, `/settings`, `/runbooks`, `/manage`,
  `/docs`, `/recovery`). Lint **419/0**; `cd web && npm run build` succeeds.
- See `open a real browser` for the `/app` surface:
  `./scripts/browser-python.sh scripts/test-app-playwright.py` drives every
  `/app/#<view>` at desktop and mobile widths and checks content, console/page
  errors, overflow, the mobile nav, the Settings confirm guard, and the
  Usability link. Screenshots land in `logs/`.
  **Verified 2026-11-11:** **12/12** (desktop 1280×900 + mobile 390×844) in
  10 s; `.24` posture **23/0**; secret scan clean.
- `scripts/audit-app-ux.py` audits the React DOM (Playwright): h1/heading tree,
  accessible names, focus, tap targets, text contrast, nav state, and console
  errors. Re-verified 2026-12-22: **12/12 views, 0 findings**;
  `audit-app-live.py` **24/24 view checks, 0 findings** (bundled Chromium
  fallback when the Chrome channel is absent).

`web/dist` is a build artifact (gitignored): run `cd web && npm run build` (or
`./scripts/web-build-restart.sh`) after a checkout.

**B43 (client Wi-Fi):** the Bluetooth-off / `btcoex=0` / BSSID-pin
intervention did **not** hold. Rolling 24 h at 11:22 EST: **227 total / 32 pre /
195 post** (17 h post; **127** in the 10:00 hour). H1 rejected; next is a
different 2.4 GHz AP, then a USB Wi-Fi/Ethernet adapter. Evidence:
`docs/BT-COEXISTENCE-2026-11-10.md` §9.

**Guided rotation (Playwright, 2026-11-11).** `scripts/rotate-guided.py` opens
the vendor console in a persistent Chromium profile (log in once), finds the
revoke/create controls, and remembers them in
`data/observability/observability.db` (`rotation_memory` + `rotation_run`). On a
miss it lists the candidate controls for a one-time pick and learns. The new key
is read from the page (clipboard fallback), written atomically to `.env.local`
(0600, backup), and never printed; no screenshot is taken after reveal.
`--action login|revoke|create|rotate`, `--plan`, `--report`, `--reset`,
`--self-test`, `--browser-self-test`, `--reset-login`. Login is verified
(ok/login/rejected); a rejected Google/SSO sign-in is reported, not mistaken
for a keys page.

```bash
# real Chrome over CDP (avoids Google's "browser or app may not be secure")
./scripts/browser-python.sh scripts/rotate-guided.py --provider anthropic --action login --browser chrome-cdp
./scripts/browser-python.sh scripts/rotate-guided.py --provider anthropic --action revoke
```

Recommended for a destructive revoke: `--action open` takes you to the keys
page (login verified), you do the row-level **Actions → Revoke** and **Create
key** in the browser, then `--action capture` reads the copied key and writes
`.env.local` (prefix-validated, clipboard cleared, value never printed). Full
`--action rotate` is best-effort; the row-level revoke menu is brittle, so a
human click is safer.

**In-app key entry (2026-11-11).** One-time host setup:
`./scripts/key-request-install.sh` (systemd user path unit; no sudo). Then:

1. `xdg-open "https://localhost:5099/app/#settings"` — or Overview -> **Provider keys**, or a provider row -> **set key**.
2. Choose the provider, paste the key, type the provider id, click **Queue key**.
3. The host writes `.env.local` (0600 + backup), deletes the request, and restarts `opencode-web`; hard-refresh if the PWA shell is stale.
4. If the provider is paused, resume/clear it first; otherwise `settings-apply` will comment the new key.

The **copy cmd** button only copies the rotate CLI command; **console** opens the vendor page. The key is never displayed or logged.

`--browser chrome-cdp` launches **real Chrome** with a dedicated persistent
profile (no `--enable-automation`), attaches over CDP, and keeps the login
profile across runs; `--browser auto` prefers an existing CDP endpoint, then
real Chrome, then Playwright's bundled Chromium. Google/SSO rejections are
reported, never treated as a keys page.

## 2026-11-10 — network UX + hardening close-out

**The persistent "10.100.0.1 disconnected" popup was real but misdiagnosed.**
Powersave is off on both ends. The client is a BCM4331 on `b43`, **2.4 GHz
only**, and lost 101 Wi-Fi beacons in 6 h; the server is on 5 GHz and stable.
The popup persisted because critical alerts used `notify-send -t 0` (never
expire), the server paged on the first missed probe, and recovery never
withdrew the alert. The Reconnect button also looked live when no client watcher
was consuming it.

New/updated:

- **`scripts/peer-health.sh`** — one evidence-backed verdict. Probes ICMP, SSH,
  TCP `:5099`/`:4096`, and Tailscale; separates **reachability** from **link
  quality**; applies hysteresis; writes `data/observability/peer-health.json`.
  `--explain` states why (e.g. `beacon_loss=101 driver=b43 band=2.4GHz
  powersave=off`), `--json`, `--watch`, `--self-test`.
- **`scripts/wifi-link-forensics.sh`** — cross-host Wi-Fi evidence
  (`--peer`), verdicts (`beacon-loss`, `driver-b43`, `2.4-only`, `path-flap`,
  `dns-commit-failure`), `--fix` to disable/persist powersave.
- **`scripts/hotspot-reconnect.sh`** — bounded TTL, replace-by-id, recovery
  clear (even when silenced), server-side failure hysteresis, and evidence in
  the notification body. `--watch` is terminal-quiet by default (`--verbose`
  for ticks), auto-resolves the session bus and X11 display, and reports a
  broken channel once instead of every tick. On X11 the popup must be raised in
  the **client's** session: `--server --watch --notify-remote owner@100.70.43.78`
  sends it over SSH into the client's own notification daemon (the server's
  daemon would display on the server). Diagnose with `--notify-check`, show a
  live test with `--notify-test`, withdraw a stale popup with `--clear-notify`;
  silence the beep with `--no-bell` or the ticker with `--quiet-terminal`.
  The server probe now treats a successful **SSH** (or Tailscale `pong`) as
  connected before blaming the optional `:5099` dashboard port, so a laptop that
  is running opencode over SSH is not reported as disconnected. Notification
  buttons act: open dashboard, run check (prints state/link/beacon evidence),
  silence 1 h, dismiss (suppressed for `HOTSPOT_DISMISS_SEC`, cleared on
  recovery), reconnect (queues + confirms), and **Fix Wi-Fi (wl)** (opens the
  reversible Apply/Cancel durable-driver confirmation).
- **Bluetooth-coexistence intervention** — `scripts/bluetooth-off.sh` powers
  off the Bluetooth **radio** (`rfkill block bluetooth`) and pins it off with
  `bluetooth-off.service`; `scripts/b43-tune.sh` sets `options b43 btcoex=0`,
  pins `belkin2` to the 2.4 GHz BSSID, sets `band bg` and powersave off, and
  auto-recovers if the live reload loses Wi-Fi. Applied on `.1`: BT
  `Soft blocked: yes`, `btcoex=0`, pinned `24:F3:E3:52:1A:06`, connected.
  `.24` service is already disabled; its radio needs one `sudo rfkill block
  bluetooth` (no passwordless sudo). Rationale, measurement plan (24–48 h
  `BEACON-LOSS` baseline) and rollback: `docs/BT-COEXISTENCE-2026-11-10.md`.
- **Beacon-loss measurement** — `scripts/beacon-watch.sh` counts
  `BEACON-LOSS` per hour and splits at the intervention timestamp
  (`~/.local/state/b43-tune.applied`). Measured 24 h split on `.1`:
  total **185**, pre-intervention **184**, post-intervention **1** (post event
  20:54:42; intervention 18:20). The post rate is far below the clustered pre
  baseline but not zero; keep watching 24–48 h. This avoids counting pre-fix
  history as post-fix evidence.
- **Hardware recognition + b43 A/B** — `scripts/hardware-profiles.json` and
  `wifi-link-forensics.sh --json` now natively recognize the client as
  `14e4:4331` = Broadcom BCM4331, `b43`, 2.4 GHz-only, `known_bad_wl=yes`,
  firmware 666.2, `btcoex=1`/`qos=0`/`nohwcrypt=1`, Bluetooth active.
  `scripts/wifi-ab-benchmark.sh` runs an A/B/A Bluetooth on/off benchmark
  without restarting Wi-Fi (beacon-loss, tx/rx-drop, ping loss/latency,
  bitrate). A 20 s screen was inconclusive (beacon loss 0, ping-loss drift was
  not BT-correlated); run `--duration 300+` or the `btcoex=0` module-param test
  for a real signal. The durable path remains a USB WiFi/Ethernet adapter.
- **Durable Wi-Fi fix** — `scripts/wifi-durable-fix.sh` replaces `b43` with the
  vendor Broadcom `wl` driver (`akmod-wl`/`kmod-wl`), hard-blocks the
  conflicting in-kernel drivers (`install b43 /bin/false`), forces `wl` and
  omits `b43`/`bcma`/`ssb`/`brcmsmac` in the initramfs, adds a `modules-load.d`
  entry for `wl`, rebuilds the initramfs, and arms a boot guard. `--rollback`
  restores `b43`; `--recover-now` stops/disables the guard and restores `b43`
  **without a reboot**. The guard waits `WIFIDF_GUARD_WAIT` (600 s) and requires
  Layer 3 (a gateway ping), not just `wl`+NM state. Because the driver renames
  the interface, the apply sets the NM connection zone
  (`WIFIDF_NM_ZONE=trusted`) and the guard adds the live interface to it. The
  client popup's **Fix Wi-Fi (wl)** button opens an Apply/Cancel confirmation
  and runs it detached. The 2026-11-10 attempt rolled back twice: the first
  `akmods` build took ~6 min (longer than the original 240 s), and the second
  boot still loaded `b43` despite `blacklist b43`. The final hardened attempt
  loaded `wlp2s0`, but `wpa_supplicant` never associated and the interface got
  no IP (the unmaintained Broadcom STA driver cannot scan/associate on this
  BCM4331 + Fedora 43). `--check` now reports `known_bad=yes` and `--apply`
  refuses unless `WIFIDF_FORCE=1`. For this hardware use a **USB WiFi adapter
  with an in-kernel driver** or **USB/Thunderbolt Ethernet**; b43 remains the
  automatic fallback. Live check on `.1`: `driver=b43 rpmfusion=yes
  wl_available=yes known_bad=yes actionable=no`.
- **Activity search** — tries the indexed FTS path (`/api/semantic`, full
  history, limit 50) first and falls back to a bounded legacy LIKE scan (recent
  120 sessions, ≤256 KB parts) only if the index yields nothing; the client
  prefilters the loaded buffer for instant paint. Results are newest-first with
  timestamps, “Show all” expands the real hit set, warm ~0.2–0.9 s. The FTS index
  now rebuilds incrementally; last build (mode/secs/+parts) shows at
  `/api/resources.fts` and in the UI. Details: `scripts/README.txt`. Hard-reload
  once to drop the cached shell.
- **`scripts/install-global-guard.sh`** — the global blacklist-guard link was
  dangling (`/workspace/...` on the host), so the guard silently did not load.
  It now resolves to the checkout and `test-hygiene.sh` gates it.
- **Guard matcher** — separators (`&& sed`, newline), absolute paths,
  `sudo`/`env`/`xargs` prefixes, quoting/backslashes, `rm -fr`,
  `--recursive --force`, pipe-to-interpreter, `source <(curl …)`,
  `opencode debug config`, `base64`/`cp`/`cut` host reads, `set -o errexit`, and
  `subprocess` import forms are covered by regression rows.
- **Security defaults** — dashboard Basic auth (when
  `OPENCODE_SERVER_PASSWORD` is set) + opt-in CORS + a per-response CSP nonce
  (no `unsafe-inline` scripts); the semantic classifier is opt-in and redacts
  secrets before upload; X11 defaults to untrusted; the `auth.json` writer
  forces `0600` and the rotation tool no longer prints key bytes; `harvest.py`
  blocks `file://` and private/loopback/metadata targets by default; the
  container key defaults to OpenSSH `restrict`; Dockge publishes on loopback
  only (the Docker socket is still mounted, so treat Dockge as root-equivalent).
  `security-posture.sh --offline` checks all of these invariants. `secret-scan`
  no longer false-positives on `process.env` / `os.environ` reads.

Rebuild the MUI bundle after editing `web/src` (the built `web/dist` is
gitignored and served from disk):

```bash
( cd web && npm ci && npm run build )
```

Full detail and the unresolved queue:
[`docs/OUTSTANDING-ISSUES-2026-11-10.md`](docs/OUTSTANDING-ISSUES-2026-11-10.md)
and [`docs/SECURITY-AUDIT-2026-11-10.md`](docs/SECURITY-AUDIT-2026-11-10.md).

## Start here (first 10 minutes)

If you are new, read in this order:

1. this README (what exists and how to start it),
2. [`docs/HANDOFF-2026-11-05.md`](docs/HANDOFF-2026-11-05.md) (current handoff),
3. [`HANDOFF.md`](HANDOFF.md) (durable history and PINs),
4. [`RULES.md`](RULES.md) (constraints the scripts enforce),
5. [`TODO.md`](TODO.md) (what is queued),
6. [`scripts/README.txt`](scripts/README.txt) (one entry per tool).

Minimal path:

```bash
cd ~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
# 1. secrets live in .env.local (mode 0600); never print them
#    required: DEEPSEEK_API_KEY, OPENCODE_SERVER_PASSWORD
#    optional: JEV_API_KEY (cloud Jev is disabled), SUBQ_API_KEY
./scripts/web.sh              # start/recover web + caddy
python3 scripts/maintenance/observability-extras.py --once  # refresh Network/n8n snapshots
./scripts/preflight.sh        # fail-closed health + budget check
./scripts/harness.sh --fast   # gates, telemetry, cost, TODO
```

Then open the agent at `https://10.100.0.24:4096` (Basic auth from
`.env.local`) and the dashboard at `https://10.100.0.24:5099`. The MUI app is
`/app/`; use `https://10.100.0.24/app/` (443) if you want no port. The current
read-only views are `https://10.100.0.24:5099/app/#network` (fleet +
backchannel) and `https://10.100.0.24:5099/app/#n8n` (local n8n snapshot).
Trust the CA once with `./scripts/trust-ca-client.sh --server https://10.100.0.24:5099`
or download `/ca.crt`. `10.100.0.1` is the client PC, not the server. For
backchannel and n8n operating steps, limits, and source links see
[`How to use`](#how-to-use).

## Remote client: clipboard, network, self-heal (2026-11-08)

### How we got here

- **Symptom:** pasting into the agent failed from a terminal that reached the
  server over SSH, while the browser worked. Two causes, both now gated:
  1. a display-less SSH shell has no `DISPLAY`, so `xclip` can only see the
     *server* clipboard, not the client's;
  2. an advertised **image** flavour makes OpenCode's paste probe
     (`hasClipboardImage`/`fromClipboard`) log `ImageDecodeError` and abort the
     prompt ("Failed to send prompt").
- **Fix path:** `scripts/clipboard-preflight.sh` (RULE #95) gates the paste
  path and exits `3` on an image flavour (`--clear-text`); a guarded `~/.bashrc`
  block plus `rotate-server-password.sh` recover `DISPLAY` for interactive
  shells; `scripts/network-change-probe.sh` proves the access plane after a
  roam (`--watch`, and `--peer HOST` for the client side).
- **Trust decision:** `ssh -Y` each time is not reproducible. X11 trust is now
  encoded once in a managed `~/.ssh/config` Host block by
  `scripts/ssh-x11-setup.sh` (`ForwardX11 yes` plus `ForwardX11Trusted yes`,
  scoped to that one Host; keepalives so a roam reconnects and is detected).
- **One shot:** `scripts/client-setup.sh` composes those pieces so a fresh
  client is configured with a single command and repairs itself afterwards.

### Where we are

- The server is `ws24` (`10.100.0.24` Nebula, `100.119.125.16` Tailscale,
  `192.168.4.24` LAN). The client is `10.100.0.1`. `10.100.0.24` is stable
  across the client's LAN changes, so it is the default target.
- `scripts/client-setup.sh` discovers a reachable address (mesh → Tailscale →
  LAN), writes the managed SSH block, checks the local X server (XQuartz on
  macOS), and installs a **self-heal timer** (systemd user on Linux, launchd on
  macOS) that re-discovers the server and refreshes the block after a network
  change. It is dependency-free (pure-bash editor, no `python3`, macOS
  `bash 3.2` safe) and keeps a custom alias/user/trust across heals.
- The timers: `opencode-client-heal.timer` (Linux) /
  `com.opencode.deepseek.jev.client-heal` (macOS), every 5 minutes.
- Both self-heal and the server-side watchdog are self-tested: `harness.sh` is
  **4/0** (lint, test-hygiene, test-patterns, test-dashboard).

### How to use

> Historical snapshot — current operating instructions are in [Current state — How to use](#how-to-use).

```bash
# One-time, on the client (Linux or macOS):
git clone https://github.com/swipswaps/opencode-deepseek-jev
./opencode-deepseek-jev/scripts/client-setup.sh      # discover + configure + install timer

# Daily use:
ssh opencode-jev                                     # managed alias (X11 + keepalives)
./scripts/client-setup.sh --check                    # platform, host, reachability, X server, timer
./scripts/client-setup.sh --heal                     # one repair pass (the timer runs this)
./scripts/client-setup.sh --discover                 # print the chosen server and exit
./scripts/client-setup.sh --uninstall                # remove SSH block + timer
./scripts/overlay-status.sh                          # read-only audit of BOTH .24 and .1
```

Options: `--server HOST` (skip discovery), `--candidates "a b c"`,
`--prefer mesh|tailscale|lan`, `--alias NAME`, `--user USER`,
`--interval SEC`, `--untrusted`, `--no-heal`, `--quiet`, `--install-deps`
(best-effort; installs XQuartz via `brew` on macOS).

Notes:

- Clipboard still crosses the network only through X11 forwarding: the server's
  `xclip` talks to the client's X server. On macOS install/run **XQuartz**; the
  setup tries to start it. On Linux run this on the desktop session that owns
  the clipboard.
- Reachability comes from the mesh: the client needs Nebula (or Tailscale) up to
  reach `10.100.0.24` when the two machines are on different networks. The
  script falls back to the LAN address when they share one.
- Changing networks (for example the `10.100.0.1` laptop to a phone hotspot):
  run `./scripts/hotspot-test.sh --before`, switch the laptop to the hotspot,
  then `./scripts/hotspot-test.sh --after` (or `--auto` to be prompted). It
  settles up to 20s for a re-handshake, then requires **either** overlay
  (Nebula `10.100.0.24` **or** Tailscale `100.119.125.16`) to answer
  `:4096`/`:5099`; `--require mesh|tailscale` pins one. It also checks the LAN
  address as the control, DNS, and runs `client-setup.sh --heal`.
- `192.168.4.45` (`10.100.0.1`) is the **Nebula lighthouse**. Moving a
  lighthouse behind a phone hotspot/CGNAT removes the inbound UDP anchor peers
  need to re-handshake, so Nebula can fail while Tailscale survives (this is
  TUNNEL-1, `proxmox-dual-plane-mesh#5`). For that box, pin the reachable path:
  `./scripts/client-setup.sh --prefer tailscale`, or keep the lighthouse wired.
- The server-side `./scripts/network-change-probe.sh --peer 10.100.0.24` is the
  same acceptance test from the other side; `--peer <LAN-IP>` proves the
  same-network path. Both must print `VERDICT: PASS`.
- Debug: `./scripts/client-setup.sh --check`, `./scripts/clipboard-preflight.sh`,
  and the heal log at `~/.local/state/opencode-client-heal.log`.

## What runs where

| Piece | Type | Where | Address | What it does |
|---|---|---|---|---|
| `opencode-web` | container | Docker | `:4096`, `:5099` | agent web UI + dashboard sidecar |
| `caddy` | container | Docker | `:443`, `:4096`, `:5099` | TLS edge; loopback + Nebula + LAN + Tailscale |
| `litellm` | container | Docker | `127.0.0.1:4000` | local model proxy / master key |
| `litellm-db` | container | Docker | internal | private Postgres for proxy auth + spend |
| `opencode-grafana` | container | Docker | `127.0.0.1:3001` | optional ops view (may be paused) |
| `dockge`, `mesh-console`, `paypal` | containers | Docker | internal | optional services |
| `ollama` | host service | host | `127.0.0.1:11434` | optional local models (RAG) |
| `scripts/*` | host tools | host | — | gates, runbooks, rotation, recovery |

Data lives under `data/` (`opencode/` store, `observability/` logs and DBs).
`.env.local` is the only secret store; it is 0600 and gitignored.

## Project words (not acronyms)

- **Jev** — the name of this stack; also the old cloud guard/review service.
  Cloud Jev is **disabled by policy** (2026-10-21).
- **SubQ** — the current guard backend (`JEV_BASE_URL=https://api.subq.ai`),
  reached through `jev-guard`, a plugin that classifies tool calls.
- **Laya** — optional self-hosted model server for the same guard protocol;
  slower on this CPU, used for batch/A-B only.
- **RAG** — the separate retrieval engine at
  `~/Documents/2282af3557819803/repo/production-local-rag`.
- **Harness** — this repo's gate/telemetry/learning layer (`scripts/harness.sh`).
- **TLS / HTTPS** — Caddy serves `443`, `4096`, and `5099` on loopback, `10.100.0.24` (Nebula), `192.168.4.24` (LAN), and `100.119.125.16` (Tailscale). Canonical URLs use the ports (`:5099`, `:4096`); the 443 site redirects `/5099` and `/4096` to those ports for convenience. The cert SANs cover all of them plus `localhost`/`127.0.0.1`. Download the public CA at `https://10.100.0.24:5099/ca.crt` and trust it once (or run `./docker/certs-trust.sh` on the host). `10.100.0.1` is a **client** address (the PC), not the server; use `.24`.
- **Dashboard** — the read-only `:5099` observability UI; it is not the agent UI.

## Common tasks

| I want to... | Run |
|---|---|
| start / restart / stop the web stack | `./scripts/web.sh` / `./scripts/web-restart.sh` / `./scripts/web-stop.sh` |
| check current state | `./scripts/preflight.sh`, `./scripts/harness.sh --fast` |
| run the full delivery gate | `./scripts/harness.sh` |
| diagnose a sick host | `./scripts/doctor.sh` |
| read logs | `./scripts/logs.sh --source error|guard|signal` |
| triage a known log signature | `./scripts/incident-resolve.sh --db --auto` |
| rotate provider keys | `./scripts/rotate-provider-keys.sh`, `./scripts/open-rotation-pages.sh --open` |
| set up / repair the LiteLLM DB + UI | `./scripts/litellm-db.sh --apply` |
| verify the guard | `./scripts/guard-verify.sh` |
| run the adversarial gate | `./scripts/red-team.sh` (`--offline` skips SubQ) |
| audit security posture | `./scripts/security-posture.sh` |
| rotate the TLS leaf (same CA) | `./scripts/rotate-tls.sh --apply --yes` |
| monitor/self-heal HTTPS + CA | `./scripts/https-selfheal.sh --check` / `--fix --watch` |
| trust the CA on the PC | `./scripts/trust-ca-client.sh --server https://10.100.0.24:5099` |
| refresh screenshots | `python3 scripts/panels-tour.py --no-video` |
| scrub leaked artifacts | `./scripts/scrub-secrets.sh --apply --yes --purge-snapshots --purge-env-backups` |
| inspect model policy/cost | `./scripts/models.sh`, `./scripts/cost.sh` |
| use the RAG engine | `cd ../2282af3557819803/repo/production-local-rag && ./scripts/04-retrieval-only.sh --query "..."` |

## If something is wrong

- **WiFi primary flapped / USB link vanished:** on the client
  (`10.100.0.1`) run `/usr/local/sbin/wifi-prefer --plan` to print the unit,
  route, signal, loss, monitor counters, and the decision. The
  `wifi-prefer.timer` runs `--auto` every 2 minutes: it reverts USB→b43 on loss
  ≥20%, a missing link/route, or a monitor `failed over from USB`, and
  re-prefers USB only after healthy probes plus a 10-minute hold. Logs:
  `/var/log/wifi-prefer.log`; state: `/var/lib/wifi-prefer/state`. Deploy or
  upgrade from ws24 with
  `scripts/remote-run.sh --host 10.100.0.1 --script scripts/maintenance/wifi-prefer.sh -- --install`.

- **Prompt jumps to the top / a new command does not advance below the old
  text:** the shell loaded terminal guard v1–v5, which homes the cursor before
  every prompt. Run `source ~/.bashrc` then `reset`, or open a new SSH tab; see
  **Terminal guard v6** above for the full procedure.

- **`opencode-web` / dashboard fails to open or keeps restarting:** both
  `:4096` and `:5099` require Basic auth. Authenticate with
  `OPENCODE_SERVER_PASSWORD` (username ignored); 401 without it is expected.
  `web-health.sh` accepts 401 on `:5099` (fixed 2026-11-11), so it no longer
  relaunches the dashboard. If the browser does not prompt, clear stored Basic
  auth/site data or use a private window; clear the `/app/` service worker if
  the shell is stale. The chat DB was verified with `quick_check(1)=ok`.

- **`Certificate invalid: name is not a listed principal`** on
  `ssh owner@10.100.0.1`: re-sign the client host cert with the address as a
  principal (the CA key stays on the client):
  `ssh owner@10.100.0.1 'bash /tmp/host-cert-sign.sh --sign'` (or copy
  `scripts/host-cert-sign.sh` and run `--sign`). Verified after the 2026-11-10
  re-sign: principals include `10.100.0.1` and the warning is gone.

- **opencode TUI overlap or `[Image 1]` instead of pasted text:** a server
  `wall` broadcast writes into the full-screen TUI. `hotspot-reconnect.sh` now
  logs via `logger` and sends a notification; `HOTSPOT_WALL=1` opts back in.
  For paste, the clipboard holds an image or an image path (e.g. the screenshot
  path), so opencode's paste handler inserts `[Image 1]`. Clear it with
  `printf '' | xclip -selection clipboard`, copy the text lines, and paste with
  **Ctrl-Shift-V** (or Shift-Insert); `Ctrl-V` can be the TUI's image paste.
  The durable offer is persistent: a body click keeps it open; **Cancel** ends
  it. Re-open it with `bash scripts/hotspot-reconnect.sh --offer-durable`.

- `preflight.sh` prints **STOP** for a missing key, a red last gate, low
  balance, an off-policy model, or an over-budget session. Fix the named cause;
  do not bypass it.
- Caddy publishes on the wildcard address (`ports: - "4096:4096"`), so a missing
  DHCP/tunnel IP cannot abort the bind. `web-health.timer` re-probes every 2 min
  and re-runs `web.sh` on failure; `WEB_BIND_IPS` still overrides the legacy wait list.
- The LiteLLM admin UI is DB-backed: `./scripts/litellm-db.sh --apply` starts
  the private `litellm-db`, writes `LITELLM_DATABASE_URL`, and proves
  `admin` + `LITELLM_MASTER_KEY` login. If the UI says **"Not connected to
  DB!"**, run that script before trying the console.
- A guard `401` means the running web container has an old/revoked key.
  `env_file` is read at container creation: recreate the web container to pick
  up `.env.local`.
- Host-secret reads (`/etc/passwd`, `~/.ssh`, `~/.aws`, `/proc/*/environ`) are
  blocked by the blacklist `sensitive-read` rule. A changed plugin loads only
  in a new process: `./scripts/web-restart.sh --recreate` (drops the session).
- If `rotate-tls.sh --check` says the live key matches a snapshot, run
  `./scripts/rotate-tls.sh --apply --yes` (same CA, so clients keep trust).
  Then run `./scripts/scrub-secrets.sh --apply --yes --purge-snapshots`
  yourself; the agent guard blocks destructive purges by design.
- `./scripts/incident-resolve.sh --db --auto` classifies recurring signatures
  (tmux no-server, already-paused, embedding cold-load, `pgrep` >15 chars,
  pubkey denial, guard blocks, stale edits) and resolves the safe ones.

## Security posture (residual risks)

- `./scripts/security-posture.sh` checks the invariants that are not one
  command: host-home exposure, container caps/user, loopback-only LiteLLM,
  secret-file modes, artifact cleanliness, TLS, the local red-team layer, and
  the 2026-11-10 hardening set (dashboard auth/CORS, semantic opt-in +
  redaction, untrusted X11 default, `auth.json` `0600`, `harvest.py`
  SSRF/local-read block, non-dangling global guard link, bounded hotspot
  notifications). Run `--offline` when Docker is unavailable.
- Residual risks and the exact next action for each are tracked in
  [`docs/OUTSTANDING-ISSUES-2026-11-10.md`](docs/OUTSTANDING-ISSUES-2026-11-10.md).
  The client Wi-Fi root cause (b43/2.4 GHz beacon loss) still needs a driver or
  wired-link change; dashboard auth takes effect on the next restart.
- The compose override no longer mounts `/home/owner`. The repo is still
  mounted at `/workspace`, so `.env.local`, `docker/litellm-db.env`, and
  `docker/certs/*` were readable by the web container. The override now hides
  them with empty binds (`/dev/null`, `empty-certs`); the **running** container
  still needs `./scripts/web-restart.sh --recreate` to apply them. The file-level
  posture check is **22 pass / 1 fail** (the one fail is the host `../notes/`
  secret finding). `.env.local` values still enter the container environment
  because the app needs them; a separate app/agent user is the next structural
  step.
- The RAG repo is mounted read-only at `/rag`. Host access uses the durable
  `~/.config/opencode/container_key`, authorized with OpenSSH `restrict` **by
  default** via `authorize-container-key.sh` (2026-11-10; `RESTRICT=0` is the
  explicit opt-out). A pre-existing unrestricted line must be removed and
  re-authorized. The host home is not mounted.
- Tool results are scanned for prompt-injection markers and logged as
  `"verdict":"injection"` (advisory, value-free). This is telemetry, not
  prevention: model-level prompt injection remains a residual risk.
- The regex blacklist and `sensitive-read` are defense-in-depth, not a sandbox.
  The LiteLLM UI is `127.0.0.1:4000`; Postgres has no published port.

## Read next

- Detailed tool catalog: [`scripts/README.txt`](scripts/README.txt)
- Roadmap/PR bodies: [`docs/plans/README.md`](docs/plans/README.md)
- RAG engine README: `~/Documents/2282af3557819803/repo/production-local-rag/README.txt`
- Horizon and lessons: [`ECC-SKILLS.md`](ECC-SKILLS.md), [`HANDOFF.md`](HANDOFF.md)

## Glossary — acronyms and rule citations

**Rule citations.** A rule is cited by **name, number, and link** — for example
[RULE #67 — Telemetry/visualization doctrine](RULES.md#rule-67) — never by a
bare number. [`RULES.md`](RULES.md) is the source of truth; each anchor lands on
the rule's row and carries its enforcement text plus evidence of use.

**Acronyms** used in this document, with their expansions (each is also spelled
out at its first prose use where the abbreviation could be ambiguous):

| Acronym | Expansion |
|---|---|
| ACL | Access Control List |
| API | Application Programming Interface |
| ARIA | Accessible Rich Internet Applications (W3C specification) |
| ASK | Ask-tier: a model policy verdict that requires human approval |
| BM25 | Best Matching 25 (a ranking function for full-text search) |
| CA | Certificate Authority |
| CDP | Chrome DevTools Protocol |
| CLI | Command-Line Interface |
| CSV | Comma-Separated Values |
| DB | Database |
| DNS | Domain Name System |
| DOM | Document Object Model |
| e2e | End-to-end (a test that exercises the whole path) |
| ECC | The external ECC skills catalog (`github.com/affaan-m/ECC`) |
| FTS5 | Full-Text Search version 5 (SQLite extension) |
| HTTP / HTTPS | Hypertext Transfer Protocol / HTTP Secure |
| JS | JavaScript |
| JSON | JavaScript Object Notation |
| LAN | Local Area Network |
| MCP | Model Context Protocol |
| NSS | Network Security Services (Mozilla certificate store) |
| OCR | Optical Character Recognition |
| PNA | Private Network Access |
| REST | Representational State Transfer |
| RFC | Request for Comments (IETF standards document) |
| SAN | Subject Alternative Name (TLS certificate field) |
| SQL | Structured Query Language |
| SSH | Secure Shell |
| SSE | Server-Sent Events |
| TLS | Transport Layer Security |
| TSN | Tailscale DNS Name |
| TTL | Time To Live |
| TUI | Terminal User Interface |
| UI / UX | User Interface / User Experience |
| UID | User Identifier |
| URL | Uniform Resource Locator |
| WAI | Web Accessibility Initiative (W3C) |
| WAL | Write-Ahead Logging (SQLite journal mode) |
| WCAG | Web Content Accessibility Guidelines (W3C) |

## Current state — 2026-11-03 (CPU recovery + resource telemetry)

### How we got here
- The host (`.24`) had a platform/EC frequency lock: all Ryzen 7 4700U cores at
  **399 MHz** with `scaling_max_freq=2000 MHz` and governor `performance`. An
  EC reset (power off, unplug AC, pinhole/power hold, boot) restored
  **3.2–4.2 GHz**. The runbook records the baseline and compares after reboot.
- Caddy once exited **255** at Docker start because it bound specific host
  addresses (`192.168.4.24:4096`, `10.100.0.24:4096`, `127.0.0.1:4096`) before
  those addresses were assigned. It now publishes on the wildcard address, so
  every present interface (loopback, LAN, Nebula `10.100.0.24`, Tailscale)
  reaches it and a missing one cannot abort the set. `scripts/web-health.sh`
  runs from a 2-minute timer: it rotates TLS SANs on a network change and
  re-runs `web.sh` when a client path is down. `WEB_BIND_IPS` overrides the
  legacy per-IP wait list; `docker compose up -d opencode-web caddy` is still
  the manual recovery.
- Dashboard commit `65b8d41` adds `GET /api/resources` (cgroup, PSI, RSS, SSE
  clients), a nav badge (`cpu <psi>% rss <MB> live <n>`), and segment controls:
  `DASH_SEGMENTS`, `DASH_SSE_MS`, `DASH_AUTO_SHED` (drop activity when CPU
  PSI > 30).

### Where we are
- Stack: `opencode-web` + `caddy`, Basic auth from `.env.local`; web UI
  `https://127.0.0.1:4096` (401 = alive), dashboard `https://127.0.0.1:5099`
  (or `10.100.0.24:5099`). `/api/resources` and `/api/rev` return 200.
- CPU recovered; contention remains from the web/opencode process, the
  dashboard sidecar, Chrome, and optional containers. The dashboard stays
  enabled; use the toggles or `05-resource-toggles.sh` in the RAG repo.
- Bottleneck migration after the EC reset: CPU PSI is low (`cpu_psi_10` < 1)
  while I/O PSI can be high (observed `full` ~60%). Check for `updatedb`/
  `plocate` scans and dashboard DB/SSE load; reduce with `DASH_SSE_MS`,
  `DASH_SEGMENTS`, or `DASH_AUTO_SHED`.
- RAG engine: `~/Documents/2282af3557819803/repo/production-local-rag`
  (v1.3.1 + hardening): CLI, retrieval-only MCP (`search_docs`/`status`),
  tests, and runbooks 01–06. Retrieval works; local generation is optional.
- `reload-opencode-web.sh` is obsolete; `scripts/web.sh` and
  `scripts/web-restart.sh` are the canonical entry points.

### How to use now

> Historical snapshot — current operating instructions are in [Current state — How to use](#how-to-use).

```
cd ~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
./scripts/web.sh            # start/ensure web + caddy (wildcard bind + retry)
./scripts/web-restart.sh    # restart
./scripts/web-logs.sh       # logs
./scripts/web-stop.sh       # stop
```

```
curl -sS https://127.0.0.1:5099/api/resources   # resource/segment telemetry
DASH_SEGMENTS=cost,activity,todos
DASH_SSE_MS=5000
DASH_AUTO_SHED=1
```

```
cd ~/Documents/2282af3557819803/repo/production-local-rag
./scripts/rag-cli.sh status
./scripts/04-retrieval-only.sh --query "What is the pet policy?"
./scripts/06-runbook.sh --phase 1 --stress 10
```

- Desktop: `~/.local/share/applications/opencode-web.desktop` and
  `~/Desktop/opencode-web.desktop` run `~/.local/bin/opencode-web-launch.sh`.
- If the host IP changes, nothing to edit: the wildcard bind follows the
  interface and `web-health.sh` rotates the cert SANs. `WEB_BIND_IPS` remains an
  override for a legacy per-IP compose.
- The 2026-10-16 status below is historical.

## Status — 2026-10-16 (historical)

### How we got here
A dockerized OpenCode + DeepSeek + Jev stack with a read-only `:5099` dashboard,
grown a fail-closed monitoring family (**sentinel T1–T7**, cursor-bounded,
de-cry-wolfed via stable per-incident ledger keys), a zero-dependency
**Chrome DevTools Protocol (CDP)** browser path
([**`cdp-tab.mjs`**](scripts/cdp-tab.mjs); see
[RULE #62 — Drive a live browser over CDP, never X11 automation](RULES.md#rule-62)
and [RULE #64 — Benchmark-informed browser-driver choice with failover](RULES.md#rule-64)),
a user-experience (**UX**) gate ([**`ux-smoke.py`**](scripts/ux-smoke.py),
**Document Object Model (DOM)** + local **Optical Character Recognition (OCR)**
`--vision`) with a **light theme** so tesseract can read
([RULE #65 — Prefer local OCR over a paid cloud vision-language model](RULES.md#rule-65)
and [RULE #66 — Light theme so local OCR can read the screen](RULES.md#rule-66)),
and the telemetry doctrine
([RULE #67 — Telemetry/visualization doctrine: declarative, database-driven,
drill-down-native](RULES.md#rule-67) +
`.opencode/skills/telemetry-dashboard`: Grafana/Vega-Lite/TanStack; not Flutter).
Fixed the served-page defects the operator hit (time-zone labels, poll-loop
freeze, STALE-revision banner, empty Session-detail, inline-expand collapse,
buried Gantt). Full causal chain in `HANDOFF.md`.

### Where we are
- Sentinel **T1–T7**; ledger deduped; DB-only **digests** auto-written on a trip;
  alerting now **fires** (`sentinel.sh` → `notify.sh` when `NOTIFY_WEBHOOK` is
  set; the unit loads `.env.local`).
- Dashboard: **clickable Gantt** (bar → in-page span timeline with per-part ms),
  a **Flags** panel (bottlenecks · cost · slowdowns · stalls, clickable), a
  **projected-schedule estimate Gantt**, **trends** (cost/sessions per day), a
  **light theme**, and **snapshot→deltas Server-Sent Events (SSE)**
  (`/api/stream`) instead of polling. `/api/board` is **offloaded** to
  `query-worker.mjs`.
- Browser: `cdp-tab.mjs` (Node) + `browser_bench.py` failover; a **semantic
  beforeTool guard** (`guard-classify.py`) layered into `blacklist-guard.js`.
- Ops: `web-restart.sh` kills all dashboard pids before relaunch (no more `:5099`
  down-race); `host-path-probe.sh` breaks the hop into Domain Name System
  (DNS) / Transport Layer Security (TLS) / time-to-first-byte (TTFB);
  `tui-audit.py` audits a **terminal user interface (TUI)** session causally;
  and the browser/telemetry rules
  [#62 — drive a live browser over CDP](RULES.md#rule-62) ·
  [#63 — UI-only consent steps](RULES.md#rule-63) ·
  [#64 — benchmark-informed browser drivers](RULES.md#rule-64) ·
  [#65 — local OCR over cloud vision](RULES.md#rule-65) ·
  [#66 — light theme for OCR](RULES.md#rule-66) ·
  [#67 — telemetry/visualization doctrine](RULES.md#rule-67) ·
  [#68 — Claude is ASK-tier](RULES.md#rule-68) ·
  [#69 — durable-harness doctrine](RULES.md#rule-69)
  plus the `telemetry-dashboard` skill.
- **Host-only, pending:** the CDP-bound screenshot/video capture (needs Chrome on
  `:9222` or `playwright install chromium`), the host browser-venv wiring, and
  standing up Grafana.

### Next steps (in order)
1. **Capture the README media** — `python3 scripts/panels-tour.py` (per-panel
   screenshots + a `.webm` tour); needs a launchable chromium (host).
2. **Host browser stack** — point `ux-smoke.py` / `browser_bench.py` at the host
   venv (`/home/owner/.venvs/browser`) so the vision/failover legs have a home.
3. **Host path** — the probe shows the hop is **TLS-dominated**; cut the caddy
   handshake cost (Hypertext Transfer Protocol version 2, HTTP/2, keep-alive /
   CPU contention) or bypass it.
4. **Grafana + SQLite** (below) as the non-bespoke ops view.

### Optional: a hosted-grade ops view (Grafana + SQLite)
`docker/docker-compose.observability.yml` runs Grafana with the two SQLite
stores mounted read-only and a provisioned `frser-sqlite-datasource`. On the
host: `docker compose -f docker/docker-compose.observability.yml up -d` → open
`http://127.0.0.1:3000` (anonymous viewer on localhost). Use it for metrics,
**alerting**, **annotations**, and **saved views** instead of hand-rolling
panels ([RULE #67 — Telemetry/visualization doctrine](RULES.md#rule-67));
`:5099` stays the in-app view. Verify the plugin id/schema on first run.

### Screenshots (light theme)

Regenerate every panel + a short `.webm` tour with the scripted capture:
`python3 scripts/panels-tour.py` (needs a launchable chromium —
`playwright install chromium`; the sandbox lacks the system libs, so run it on
the host). It writes
`docs/ux/status-{home,overview,board,trends,signals,patterns}.png`, a focused
`docs/ux/status-timeline.png`, `docs/ux/status-mobile.png`, the four
`docs/ux/status-mui-*.png` shots, and `docs/ux/tour.webm`, shrinking each shot
under the 150 KiB image budget (from the original, so it never double-shrinks)
and recording a separate 960x540 tour under the 2 MiB video budget.
`python3 scripts/panels-tour.py --check` lists any expected shot that is still
missing (it reports, it does not fake a pass).

Dashboard home — **Flags** (bottlenecks · cost · slowdowns · stalls), sessions
with time-zone-labelled times, cost, and the combined activity timeline. The
mobile/MUI/PWA decision and sources are in
[`docs/UX-MOBILE-AUDIT.md`](docs/UX-MOBILE-AUDIT.md):

![Dashboard home](docs/ux/status-home.png)

Activity timeline — one card for the same `/api/activity` rows (no duplicate
list). Newest first, filter chips, 30/all toggle, expand/collapse and copy per
row, a start dot on the time axis, a relative-duration bar, and the exact
duration. The red dashed line is "now"; **copy JSON** copies the visible rows:

![Activity timeline](docs/ux/status-timeline.png)

Android layout at 390 px — no horizontal page overflow, 44 px touch targets,
single-column rows, and the activity card moved near the top. The manifest +
service worker pass Chrome's installability check (`Page.getInstallabilityErrors`
returns `[]`); use Chrome's **Install app** after trusting the local CA:

![Android activity timeline](docs/ux/status-mobile.png)

### Material UI app (`/app/`)

The full React version lives in `web/` (React 19 + Material UI 9.5 + Vite 8).
It reuses the same `/api/*` endpoints and has an Overview (including a 14-day
cost trend), Activity timeline (steps hidden by default; `/` focuses search;
`time · now`/relative-duration axis), Sessions (sort by recent/cost/tokens/
duration), and Todos. Desktop uses a permanent MUI Drawer; under `md` it uses a
MUI `BottomNavigation`; rows/cards stack at 390 px; Chrome's install prompt is
wired to a visible Install action. Hash routes preserve the view.
Build once:

```bash
cd web && npm ci && npm run build
```

`scripts/dashboard.mjs` serves `web/dist` at `/app/` and the hashed assets under
`/app/assets/*`; `/app-manifest.webmanifest` sets `start_url=/app/`. See
[`web/README.md`](web/README.md) for dev/PWA notes. The app is also installable (`Page.getInstallabilityErrors: []`) and the build is
571 kB minified / 176 kB gzip. The legacy no-build page at `/` remains.

A standalone **public Pages app** is live at
<https://swipswaps.github.io/opencode-observability/> (repo
`swipswaps/opencode-observability`). It probes `https://10.100.0.24:5099` and
renders the live MUI shell when the browser permits private-network access and
trusts the CA; otherwise it shows real captures from the live UI
(`status-mui-*.png`), never synthetic metrics. The dashboard permits only
`https://swipswaps.github.io` via CORS/PNA. The local `/app/` keeps the live
APIs. The new repo's Pages deploy is active and monitored with `gh`.

![MUI Overview](docs/ux/status-mui-desktop.png)

![MUI Activity](docs/ux/status-mui-activity-desktop.png)

![MUI Android Overview](docs/ux/status-mui-mobile.png)

![MUI Android Activity](docs/ux/status-mui-activity.png)

`/explore ▸ overview` — search everything + the compact sessions table:

![Explore overview](docs/ux/status-overview.png)

`/explore ▸ board · gantt` — Kanban (pending / in-progress / completed) + the
**clickable Gantt** + the **projected-schedule estimate**:

![Explore board](docs/ux/status-board.png)

`/explore ▸ charts` — **trends**: sessions & cost per day:

![Trends](docs/ux/status-trends.png)

`/explore ▸ signals` — **session health** (stalled / blank turns) + the guard
panel; a health finding drills into the session detail:

![Explore signals](docs/ux/status-signals.png)

`/explore ▸ patterns` — recurring tool-sequence n-grams + known fixes; each
bigram drills into an example session:

![Explore patterns](docs/ux/status-patterns.png)

A short click-through tour (960x540, six panels):
[`docs/ux/tour.webm`](docs/ux/tour.webm).

Clicking a Gantt bar drills into that session's **timeline in-page** (`detail()`):

![Gantt bar drilled into a session](docs/ux/status-gantt-drill.png)

See [RULE #62 — drive a live browser over CDP](RULES.md#rule-62) through
[RULE #67 — telemetry/visualization doctrine](RULES.md#rule-67),
`.opencode/skills/telemetry-dashboard`, `HANDOFF.md`, and `TODO.md` for the
full queue.

## Prerequisites
- Docker Engine (daemon reachable by current user)
- GitHub Command-Line Interface (`gh`), authenticated
- DeepSeek Application Programming Interface (API) key (prefix sk-)
  https://platform.deepseek.com/api_keys
- Jev API key (prefix apikey_)
  https://console.typesafe.ai/keys

## Quick Start
cd docker
./build.sh
./run.sh

Keys are cached in ../.env.local (mode 0600, gitignored).

## Vision / image input
DeepSeek V4.1 Flash natively ingests images. `opencode.json` declares this
(`attachment: true` + `modalities.input: ["text","image"]`), so OpenCode
sends screenshots to DeepSeek directly — no separate provider needed.
(OpenCode gates image input on the model's declared `modalities`; a custom
provider entry without that declaration is treated as text-only.)

If a model rejects an image anyway, read it locally instead:

    ./scripts/ocr-image.sh <image.png>      # tesseract Command-Line Interface (CLI), tesseract.js, or PaddleOCR
    ./scripts/ocr-image.sh --check          # report which engine is available

Each run is persisted to data/observability/ocr_run and surfaced in the
dashboard: /api/ocr lists runs, /api/export/ocr downloads Comma-Separated
Values (CSV), and the OCR
text is folded into /api/semantic so the search box finds screenshots too.

The engines match github.com/swipswaps/receipts-ocr: tesseract.js (browser)
and PaddleOCR (backend/app.py). **tesseract.js + pngjs are pinned in
package.json** and installed via `npm install`, so it reads screenshots out
of the box with no apt/pip and no API model; oversized images are
downscaled before OCR so very tall screenshots don't stall. `tesseract-ocr`
is also baked into the image. PaddleOCR is available with
`pip install paddleocr paddlepaddle`.

## Linting
    ./scripts/lint.sh

Static gate over the repo: `bash -n` on every script, `shellcheck` (baked
into the image), `node --check` on the JavaScript (JS) (including
`.opencode/plugins/*.js`), `py_compile` on the Python, a `subprocess.run`
check, a `scan-constraints.py` pass (code vs string/comment) over
`scripts/*.sh`, and a RULES grep (no `sed`, no `2>/dev/null`).

Every check line carries `ms=<wall time since the previous check>` and the
slowest check is named at the end — the actionable signal that a bare timeout
is not. `shellcheck` runs in parallel (one background job per file); serially
it was ~40s and was what pushed the combined gate past its budget.
`test-dashboard.sh` already runs `lint.sh` and `test-hygiene.sh`, so run it
alone rather than chaining all three (chaining doubles the lint cost).

If tool output looks empty, suspect suppressed streams: the blacklist guard
exists so `2>/dev/null` cannot hide the diagnostic. Audit with
`./scripts/audit-tool-calls.py` — it reports exactly which commands hid stderr.

## Blacklist enforcement (three layers)
The blacklist (`sed`, `2>/dev/null`, `subprocess.run`, `rm -rf`, `echo`) is
enforced at three points: files (`lint.sh` + `scan-constraints.py` fail the
build), runtime detection (`scripts/audit-tool-calls.py` reports what the agent
ran), and runtime prevention (`.opencode/plugins/blacklist-guard.js`, auto-loaded
from the plugin dir — no `opencode.json` entry, which would double-load it).
The guard hooks `tool.execute.before` and acts on the agent's own bash commands
during "Thinking" before they run: **block** (`sed`/`rm -rf`/`subprocess.run`,
throws with the substitute), **fix** (`2>/dev/null` — the redirect is removed so
stderr, the proof, reaches the result), **warn** (`echo`). Matching is
quote-aware (`grep 'sed'` passes). Policy: `OPENCODE_BLACKLIST_GUARD` =
unset/`block` | `warn` | `off`; reload with
`docker compose -f docker/docker-compose.yml restart opencode-web`. Full detail:
HANDOFF "Hygiene enforcement"; unit test: `blacklist-guard-self-test.mjs`.

## Writing prompts
A prompt is an interface contract: state the falsifiable outcome, the
constraints, and the evidence. This keeps the work checkable without
re-reading the whole chat — which is also what keeps context (and cost)
down. Template:

    ## Objective
    <one sentence: the falsifiable outcome>
    ## Context (read first)
    HANDOFF.md, RULES.md, README.md; <specific files / endpoints>
    ## Constraints (non-negotiable)
    RULES.md; blacklist enforced by .opencode/plugins/blacklist-guard.js;
    read-only over data/opencode/opencode.db.
    ## Deliverable
    <exact artifacts>
    ## Acceptance criteria (each independently checkable)
    - [ ] `<command>` prints `<expected>`
    - [ ] `./scripts/<gate>.sh` exits 0
    ## Evidence (paste back)
    gate outputs, `git diff --stat`, exact commands.
    ## Out of scope
    <what not to touch>

`./scripts/prompt-lint.py --prompt "..."` classifies a prompt, fuzzy-matches
it against past prompts, surfaces recurring errors, and flags blacklist
mentions / secrets / vagueness / missing acceptance criteria. Use it before
sending a large request.

To use a *different* vision model (e.g. Muse Spark via OpenCode Zen), on a
host terminal with browser access run `opencode`, `/connect` → OpenCode Zen,
`/models`. Avoid pasting secret-bearing screenshots to Free-tier models.

## Telemetry policy
Smoke tests stream stdout and stderr live via process substitution
(> >(tee file)). No buffering. The user sees the model's response
as it arrives. The safety timeout (120s) fires only if the process
genuinely makes no progress.

## Smoke test methodology
opencode 1.18.31 exits non-zero after a successful non-TTY (teletypewriter /
terminal) response.
The staging script asserts on response text ("OK") instead of exit
code. Elapsed time and exit code are reported for diagnostic purposes
but do not determine pass/fail.

## UID (User Identifier) handling
Container runs with --user $(id -u):$(id -g). /home/node is chmod 777
at build time.

## Secrets hygiene
- Keys never appear on docker CLI argv (bare -e VAR).
- curl Authorization headers written to mode-0600 temp files.
- .env.local is gitignored and mode 0600.
- The web user interface (UI, port 4096) requires OPENCODE_SERVER_PASSWORD; web.sh
  refuses to start without it (pass --insecure to override).
- Port 4096 is bound to 127.0.0.1 only (loopback). The password is the single
  gate, so it must not be the only thing between the service and a Local Area
  Network (LAN).
  Widening it is a three-part change — rotate first, widen only the publish
  line, then firewall the CIDR; see HANDOFF "Exposing 4096 to the LAN". Never
  widen the port alone.
- data/opencode/ and data/observability/ are gitignored, so session text and
  telemetry are never pushed. Session EXPORTS (/api/export/session, the sessions
  CSV) are **redacted** at the boundary by `scripts/redact.mjs` (key shapes and
  `NAME=value` assignments), so a leaked value in the transcript does not leave
  the system; `node scripts/redact.mjs` also filters stdin.
- Stale *.bak.* snapshots (including old .env.local.bak.* key copies)
  are removed with ./scripts/cleanup-baks.sh --apply.

## Logs
Full staging output captured to ../staging.log.

## Verification (V1 command surface)
opencode V1 has no "mcp list" subcommand. **Model Context Protocol (MCP)**
servers are read from opencode.json. The staging script verifies:
- opencode --help loads the binary
- opencode.json parses and lists mcp.servers keys via python3
- the image builds
- DeepSeek smoke test returns response text "OK"
- plugin list returns output (exit code informational)

## Cost monitoring
    ./scripts/cost.sh
    ./scripts/cost-bottlenecks.sh --top N

Prints DeepSeek cost accounting from two sources: the opencode database
(per-session USD cost and input/output/reasoning/cache tokens) and the
provider balance endpoint (https://api.deepseek.com/user/balance). The
API key is read from .env.local and never printed. Note that jev-review
MCP calls are billed separately by TypeSafe and do not appear in the
DeepSeek balance.

Model choice is the dominant cost lever. Keep the agent on `deepseek-flash`
(the opencode.json default) or a free model: a non-flash reasoning model
(e.g. `deepseek-v4-pro`) re-prices the whole context every turn — 2.9x the
input price. Three long "audit" sessions on v4-pro were ~94% of lifetime
spend at their peak; the live share drifts, so read it from
`cost-bottlenecks.sh` "model mix check" (or the /models page), not from a
hard-coded number. The ceiling is `models.policy.json`.

## Live activity ("thinking")
    ./scripts/thinking.sh            (terminal)
    ./scripts/dashboard.sh           (web: http://127.0.0.1:5099)

thinking.sh tails the opencode database and prints what the agent is doing
in real time: step boundaries, tool calls (with running/completed/error
state and the command), reasoning text, and answer text. dashboard.sh is
the same data in a read-only browser view, with cost cards and the todo
list. Both poll the database (2s) and run in the container and on the
host. Predictive cost: ./scripts/cost.sh --estimate IN OUT [REASONING].

The dashboard drills down. Click a session row to see its detail panel
(cost, tokens, span, message count) and the ordered tool/reasoning/text
parts. Each detail panel offers a per-session chat-history download as
txt, md, or json (/api/export/session). The search box runs ranked
full-text search across every session — text, reasoning, and tool
commands — via an in-memory SQLite **Full-Text Search version 5 (FTS5)** /
**Best Matching 25 (BM25)** index (/api/semantic).
http://127.0.0.1:5099/runbooks lists the operational runbooks (host vs
container) with copy buttons; ./scripts/runbook.sh runs them as a menu.
scripts/runbooks.json is the single source for both — add entries there, not
in dashboard.mjs. Entries include the blacklist guard (pause/resume), balance
top-up, and the log miner below. Note the dashboard on :5099 runs inside the
opencode-web container (web-entrypoint.sh starts it), so restarting that
container takes :5099 down for a few seconds.

## Learning from the logs
    ./scripts/issue-solutions.py [--top N]        # issues -> proven fixes
    ./scripts/logs.sh [--source S] [--since MIN]  # raw telemetry

Free, local, no model call. `issue-solutions.py` reads the chat database
read-only and pairs each error tool call with the next completed call in the
same session, then ranks the recurring (issue, fix) pairs with the log
evidence. Example output: "JEV_API_KEY rejected" x8 -> the env/`.env.local`
checks that fixed it; "Could not find oldString" x4 -> the grep that located
the real text. Run it with `--write` to persist
data/observability/solutions.json, served at /api/solutions and shown as
"known fixes" on /explore ▸ patterns.

`logs.sh` is the raw layer behind that: `--source guard` (every blacklist
block/fix/warn the agent's own "Thinking" triggered, from
data/observability/guard.log), `error` (tool failures + stack trace),
`event` (the opencode event bus), `app` (~/.local/share/opencode/log/
opencode.log), `system` (docker logs; host only), `packet` (the exact
tcpdump command). Use it when a step is slow or output looks empty — the
`ms=` telemetry names the slow check; `logs.sh` shows why.

## Repo code index
    ./scripts/code-index.py            # assemble + flag the repo's own code
    ./scripts/code-index.py --flags    # file:line flag list
    ./scripts/code-index.py --grep RE  # files whose path/symbols match

Indexes the repo's own code/config/docs (per-file metadata + top-level symbols)
into data/observability/code.db and flags blacklist patterns plus TODO/FIXME —
so code can be inspected alongside the chat database and, later, classified by
Jev/Laya/DeepSeek. Surfaced at /api/code and /explore ▸ code.

## Duplicate prompts (dedup / semantic cache)
`prompt-lint.py` flags a prompt that is >= 0.9 similar to a prior user prompt
(token Jaccard): reuse the prior answer instead of spending another session.
That is the local, deterministic form of a semantic cache.

`learn-rules.py` goes a step further: it builds **(state, action, outcome)**
triples from the log — the error signature, the shape of the next call, and
whether it completed — and emits advisory *avoid* / *prefer* / *recovery*
rules to data/observability/learned-rules.json. Run it with `--since-days` so
a stale pattern expires. The guard reads the rules and records `learned`
advisories; nothing is blocked until a confirmed pattern is promoted into
RULES.md / the guard's fixed blacklist. Learn → review → codify → enforce.

`TODO.md` is the running backlog: HANDOFF.md is the durable state, TODO.md is
the queue. Update both at the end of a session.

## Navigating the observability UI

Accessibility is a gate here, not a style note: `scripts/a11y-audit.mjs` checks
`lang`, title, viewport, heading order, a named `nav` landmark, the skip-link
target (`#main` with `tabindex="-1"`), accessible names for controls, a visible
`:focus-visible` outline, reduced motion, and WCAG contrast for both themes.
`test-dashboard.sh` runs it against the scratch build on every gate.

Every page (/ dashboard, /explore, /runbooks, /docs) shares one sticky nav:
`dashboard · explore · models · runbooks · manage · docs · csv`. The /explore tabs
(overview · charts · signals · ocr) are linkable and restore from the Uniform
Resource Locator (URL) hash, so `http://127.0.0.1:5099/explore#charts` opens the
charts tab and the
browser back/forward buttons work. /docs renders this repo's own HANDOFF.md,
RULES.md, README.md, scripts/README.txt and HANDOFF-PROMPT.txt in-UI
(read-only, whitelisted names via /api/doc), so the rules are reachable
without leaving the browser. /manage (API /api/tools, source scripts/tools.json)
surfaces the repo's tools — purpose, host/container, copyable commands — so the
scripts are discoverable from the UI, not only the terminal. The nav shows the
**served git revision**; if the on-disk HEAD differs it turns red
(`STALE served … vs HEAD …`) — restart opencode-web to serve new code. Data
exports: `/api/export` (sessions CSV), `/api/export/session`, `/api/export/ocr`,
`/api/export/patterns`, `/api/export/guard`. The **signals** tab also carries a
**session-health** panel (`/api/health`) that flags stalled/blank turns from the
database alone — the route-around when the interactive web view freezes.
Async panels never render blank: each carries a `loading...` skeleton that
is replaced on render (`data-error` on failure), and the signals pane
re-renders on every tab activation so live adjudication converges without
a reload. Proof screenshots (all captured with Playwright against a
scratch dashboard build, none retouched):

- docs/ux/signals-adjudicated.png — /explore ▸ signals showing
  `running 0 · blank 0 · dead 3 · dead-blank 6` (live-adjudicated;
  scratch :5225 serving this HEAD).
- docs/ux/loading-runbooks.png — /runbooks mid-fetch with the
  `loading...` skeleton visible (Playwright route-delayed /api/runbooks
  by 4 s; asserted `list == "loading..."` before capture).
- docs/ux/explore-sessions.png — /explore overview sessions table
  (42 sessions, same scratch build).

## Features and tools

One entry point, `bash scripts/ux.sh <verb>` (`help|status|chrome|probe|
findings|recall|cost|net`); the contract lives in
`agents/probe.yaml`. Built rea-style: every tool states behavior, emits
evidence, and names its limitations — findings always carry all three.

| Tool | Behavior → evidence |
|---|---|
| `ux.sh status` | Chrome + probe end-to-end → `probe: PASS` + `logs/cdp/probe-latest.json` |
| `probe-diagnose.sh` / `cdp-tab.mjs` | Hypertext Transfer Protocol Secure (HTTPS) + authentication + render evidence over CDP (zero-dependency, no Playwright install) |
| `ux-findings.sh` | `:5099` findings in plain language (means / care / action) |
| `recall-sessions.py` | Keyword recall over sessions with provenance |
| `cost.sh` | Spend headline: sessions, tokens, balance, estimates |
| `dns-guard.sh` / `dns-audit.sh` | Detect → ledger-record → staged remediation (daemon-safe first) |
| `verify-loads.sh` / `verify-caddy-audit.sh` | Served-config proof (fallbacks, MCP entry, bindings, denials sweep) |
| `gate-all.sh` | 15 asserts (lint/hygiene/patterns/self-tests/contract/freshness/certs/secrets/recall/pages) → PASS/FAIL/SKIP |
| `repo-mcp.mjs` | The four read-only tools as an MCP server (`repo-tools` in `opencode.json`) |
| `enable-lan-cert.sh` / `certs-init.sh` / `certs-trust.sh` | Local Area Network (LAN) Subject Alternative Name (SAN) rotation + Certificate Authority (CA) trust (system/Firefox/Chromium Network Security Services, NSS) |
| Skills | `jev-harness` (workflow), `repo-wizard` (human-only steps + grill), `typed-must-be-scripted`, `ux-verify` |
| Dashboard `:5099` | Panes: dashboard, explore, models, runbooks, manage, docs + cmdk palette |

## Usage guide (step by step, with screenshots)

Video walkthrough (39 s, 13 captioned steps with pan/zoom into each
feature, captured live against the served build with scripted
Playwright): `docs/ux/usage-tour.mp4`. Full-site walkthrough (42 s,
14 captioned steps across every page and all eight explore tabs,
pans down long pages, zooms into panes): `docs/ux/fullsite-tour.mp4`.
Keyboard users: Tab reaches
every control, arrows switch explore tabs, Enter sorts table columns,
`/` focuses search, Escape blurs — step 12 of the video shows the
focus ring in action.

Short interaction clips (real usage, ~8 s each — click a thumbnail
to play):

[![Drill down](docs/ux/thumb-drill.png)](docs/ux/clip-drill.mp4)
[![Brush to filter](docs/ux/thumb-brush.png)](docs/ux/clip-brush.mp4)
[![Ops drill](docs/ux/thumb-ops.png)](docs/ux/clip-ops.mp4)
[![Keyboard first](docs/ux/thumb-kbd.png)](docs/ux/clip-kbd.mp4)
[![CDP probe](docs/ux/thumb-cdp.png)](docs/ux/cdp-probe-tour.mp4)

Session-resume tour (33 s): when the upstream web UI cannot list old
sessions, resume via transcript — `docs/ux/resume-tour.mp4` demonstrates
the empty list, the data proof, the resume pointer, the agent
continuing, and two upstream API defects with repro lines.

CDP probe tour (36 s): the `:4096` → `:5099` chain made visible —
home sessions table (12 recent rows, live counts), the runbooks page
with the `cdp-probe` entry, then `/explore`. Captured with scripted
Playwright against this HEAD (rev banner on screen, no STALE flag):
`docs/ux/cdp-probe-tour.mp4`. Reproduce every frame from the terminal:

```bash
node scripts/cdp-tab.mjs --self-test                             # offline, 10 checks
node scripts/cdp-tab.mjs tabs                                     # live browser tabs
node scripts/cdp-tab.mjs openauth http://127.0.0.1:4096/session  # answer the login dialog
node scripts/cdp-tab.mjs probe                                    # PASS + logs/cdp/probe-latest.json
```

Why `openauth` exists: `:4096` is JavaScript Object Notation (JSON)-API-only
and answers browsers
with `401 + Basic realm` and an empty body, so an opened tab parks on
the login dialog with nothing to display. Answering the challenge
renders the session JSON in the tab (43 sessions); the human-readable
view of the same data stays `:5099`.

### Resume a session (read this — two stores exist)

The host TUI reads your **host-local** session store (2 sessions);
the `:4096` server holds **43 sessions** (counted 2026-10-03). A bare `opencode attach`
fails with `401 Unauthorized` because the server requires the
password and the command sends none — load it from `.env.local`
first (this prints nothing secret):

```bash
cd /home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
set -a; source .env.local; set +a
opencode attach http://localhost:4096 -s ses_f1d27512affeO4Z3ZoeWK9noI6
```

Variants: `--continue` resumes the last session, `--fork` copies
instead of continuing, `-p/-u` pass credentials explicitly (avoid:
they land in shell history). If the web UI shows "Nothing here yet"
or a deep link renders only the title, that is an upstream client
hydration gap, not data loss — verify with
`opencode session list` (local) vs `/api/session` (server), then
resume via transcript: start a new session and point it at
`logs/transcript-ses_f1d27512.md` (see `docs/ux/resume-tour.mp4`).

All shots captured with Playwright against a scratch dashboard build;
see `docs/ux/` for the files. The served revision banner (top right)
tells you whether you are looking at current code.

### 1. Dashboard — costs, sessions, live activity

Open `http://127.0.0.1:5099/`. The stat cards show total cost, session
count and token use; the sessions table (click a row) drills into one
session; live activity streams tool calls as they happen.

![](docs/ux/guide-dashboard.png)

### 2. Explore — overview, charts, signals

`/explore` has seven tabs. The overview table sorts/filters all
sessions by cost and tokens:

![](docs/ux/explore-sessions.png)

The charts tab carries cumulative spend (drag to brush-filter every
view below it), latency-x-cost scatter, token flow, sessions-over-time
and the word cloud:

![](docs/ux/guide-charts.png)

The signals tab adjudicates stalls against the live server — dead
findings are archival, not live stalls:

![](docs/ux/signals-adjudicated.png)

### 3. Runbooks — filter, read, copy

`/runbooks` lists the 19 operational runbooks with host/container
tags. Filter by tag, read the steps inline, copy commands with the
copy button. Async panels show a `loading...` skeleton while fetching,
never a blank shell:

![](docs/ux/guide-runbooks.png)
![](docs/ux/loading-runbooks.png)

### 4. Models — catalog and policy

`/models` shows the model catalog, the cost policy verdict
(ALLOW/ASK/BLOCK) and per-model tool-error ledgers:

![](docs/ux/guide-models.png)

### 5. Network — fleet truth, backchannel, and n8n

Open `/app/#network` for the live fleet/recovery panels and the **Encrypted
spare-radio backchannel** panel. `latest PASS` means the last recorded bounded
run passed; check its timestamp, hold-sync bar, peer bus, and queued requests
(read-only). Open `/app/#n8n` for the separate read-only local n8n snapshot
(workflows, execution health, recent runs, stopped/historical notice). Neither
view exposes n8n credentials or workflow parameters, and neither starts an open
AP or n8n process. For safe commands, monitoring rules, and security limits, use
[`How to use`](#how-to-use) above.

## Session health (stalls / blank turns)
The interactive web view can freeze ("Shell" stuck, blank message pane) while
the agent is not actually stalled; the server's store is still complete.
`scripts/session-health.mjs` reads data/opencode/opencode.db read-only and
reports two low-false-positive signals straight from the row log:

- running_tool — a tool part still state.status="running" past --run-ms
  (default 120s): the sharpest agent-stall fingerprint.
- blank_tail — a recent session whose last part is a tool with no text part
  after it: the "no answer printed" fingerprint.

It deliberately does NOT report long inter-part gaps: measured here they were
~100% overnight user-idle, and a noisy alert is worse than none ("cry wolf").
Served at /api/health and /explore ▸ signals; --live additionally reads
GET /session/status; --self-test runs offline on synthetic fixtures and is
gated in test-hygiene.sh. No model call, no browser.

The UI follows DESIGN.md: one accent (#2ea043), an 8px grid, Material
elevation on cards (rest on --e1, rise to --e2 on hover), 8px radius on
surfaces and 999px pills. The tokens + overrides live in `THEME_CSS` in
scripts/dashboard.mjs and are injected on every page.

## Status, measurements, and decisions (2026-11-06)
    ./scripts/pulse.py                 # truth, scores, attention, next action
    ./scripts/issue-benchmark.py --run # prove security + stalls with numbers
    ./scripts/choice-gate.py           # pending decisions as multiple choice
    xdg-open http://127.0.0.1:5099/graph

`pulse` composes `next-action`, the benchmark, and the choice gate into one
screen (also the **Project pulse** card on `/` and `GET /api/pulse`). The
benchmark records named metrics for security posture, guard/injection counts,
running/blank tools, over-budget sessions, and the tunnel probe in
`observability.issue_bench`; SKIP is never PASS. `choice-gate` makes the
remaining human items explicit (`scripts/choices.json`), auto-runs only safe
local options, and records the selection + ledger row. `/graph` is an
editable 3D force graph of real repo data (tools, runbooks, files, APIs,
stores, metrics, decisions, issues); edits persist in `graph_edit`.
Full map: [`docs/STATUS-AUTOMATION.md`](docs/STATUS-AUTOMATION.md).

## Usability testing (cited, reproducible, always-on)
    ./scripts/usability-suite.py --self-test
    ./scripts/usability-suite.py --static-only
    ./scripts/usability-suite.py --browser --axe    # Playwright + axe-core
    ./scripts/usability-install.sh                 # 30-minute static timer
    xdg-open http://127.0.0.1:5099/usability       # guided human test + evidence

The suite operationalises ISO 9241-11 effectiveness/efficiency, a WCAG 2.2
A/AA automated subset, Core Web Vitals lab proxies, target size, keyboard
navigation, reflow, and reduced motion. Every result row carries its threshold
and citation; SKIP is never PASS. The static layer needs no browser, the
timer keeps it running, and `.github/workflows/usability.yml` runs the browser
layer nightly. The MUI app (`/app/`) now has a **Usability** view and a
Project pulse card; `/usability` is the classic guided runner. Both store a
human session separately from the automated screen. Method, validity threats,
and verified references:
[`docs/USABILITY-TESTING.md`](docs/USABILITY-TESTING.md).

## Closeout before "done"
    ./scripts/closeout-gate.py --check
    ./scripts/web-build-restart.sh          # build + restart from the repo root

RULES #93 makes completion a gate. It blocks on a stale build, stale server,
stale gate, a UI change without a new guided session, untracked scripts, or a
missing citation log. A deferral needs a reason and is recorded. The
`web-build-restart.sh` wrapper exists because `cd web && ./scripts/web-restart.sh`
fails: the second path is relative to `web/`.

## One command for the whole state
    ./scripts/harness.sh [--fast] [--export]

Runs every gate (lint, test-hygiene, test-patterns, test-dashboard), then the
live telemetry (guard actions + tool errors), the cost headline, the learned
rules, the model catalog, the doc budget and the TODO "in flight" list, and
prints a summary. `--fast` skips the slow dashboard gate; `--export` writes a
timestamped report to logs/; `--json` emits only
`{ts,rev,passed,failed,gates[]}` for a wrapper. Robust: a failing gate is
reported and the run continues.

The tooling's machine interfaces are contract-tested:

    ./scripts/test-tooling.sh     # every --json tool emits the keys callers read
    ./scripts/test-hygiene.sh     # runs test-tooling.sh too

test-tooling.sh proves preflight, doc-budget, learn-rules, issue-solutions,
audit-tool-calls, prompt-lint, models and logs emit parseable JSON with the
expected keys; it never calls harness.sh, so it cannot recurse.

The doc corpus that a session reads first (RULES/HANDOFF/README/TODO/DESIGN/
skills) is itself context cost:

    ./scripts/doc-budget.sh          # ~tokens + content hash; unchanged = cached

It records a hash in data/observability/docs.json, so an unchanged corpus means
nothing new to re-learn (the ECC external-skills-catalog context-budget /
content-hash-cache pattern).

Before spending on a session, run the fail-closed spend gate:

    ./scripts/preflight.sh          # exit 1 = do NOT spend until resolved

It checks keys, the last `harness.sh` gate result
(data/observability/last-gate.json), the DeepSeek balance (`MIN_BALANCE`,
default $1.00) and the model, and stops if any are wrong. Best practice for
"avoid API spend while a gate is red": gate on a cheap local signal, fail
closed, and capture `logs.sh` output before any retry so a retry is not blind.

"Laya before Jev" (self-hosted Laya first, hosted Jev on escalation) cuts
Jev/TypeSafe calls — small here (11 jev-review invocations total). It does not
cut DeepSeek: Laya is a Jev-compatible classifier, not a chat model. The big
lever is pinning `deepseek-flash` (v4-pro was 75% of spend).

## Verification status (2026-10-12, rev 338e142)

Sandbox-runnable gates, all green: `lint.sh` 177 pass, `test-hygiene.sh`
39 pass, `test-patterns.sh` 6 pass, `cdp-tab.mjs --self-test` 10/10,
`blacklist-guard-self-test` PASS, `ux-trace.py --self-test` 9/9,
`gate-all.sh` 15 pass / 0 fail / 1 skip (host-only probe/litellm).
Host-side `ux.sh status` (chrome + probe): `probe: PASS` — dash 79,
opencode 54, rendered 12 rows, browser 54/54, drift note by design.
Pages export (`pages-export.sh --shell`): 78 sessions, `site/index.html` +
`data.json` built; deploy stays manual (`workflow_dispatch`).

Second environment (2026-10-12): `.45` moved `belkin2` → Samsung Galaxy
hotspot. `dns-guard.sh` HEALTHY on the new uplink, `.24` stack re-probed
PASS unaffected (isolation proven), tailnet cross-plane 5–17ms 0% loss.
Same `docs/ux` shots below (refreshed 09:20 run).

## How-to guides

```bash
# PASS check (the whole state, one command)
bash scripts/ux.sh status
# Backup (atomic, Write-Ahead Logging (WAL)-safe) + verify
python3 -c "import sqlite3; s=sqlite3.connect('file:data/opencode/opencode.db?mode=ro',uri=True); print(s.execute('SELECT COUNT(*) FROM session').fetchone())"
# Cert rotate + trust (LAN SAN, then relaunch Chrome)
CERT_EXTRA_SANS="IP:192.168.4.24" ./docker/certs-init.sh && ./docker/certs-trust.sh
# DNS recovery (detect/record always; remediate only with --fix)
bash scripts/dns-guard.sh && bash scripts/dns-guard.sh --fix
# Uplink switch survival (.45 belkin2 → Galaxy proven 2026-10-12)
bash /tmp/dns-guard.sh && ping -c3 100.70.43.78
# Redacted Pages build
./scripts/pages-export.sh --shell --yes --limit 500
```

### Hotspot roaming test (.45 → Samsung Galaxy, annotated)

On `.45`, switch the uplink, then prove the overlay outlives the LAN.
Copy `hotspot-test.sh` over first (`.45` has no repo checkout):
`scp owner@192.168.4.24:.../repo/scripts/hotspot-test.sh /tmp/` then
`bash /tmp/hotspot-test.sh`. What to press when:

| When | Press / run | Expect |
|---|---|---|
| Phone | Hotspot ON | `.45` joins new LAN |
| `.45` shell | `bash /tmp/hotspot-test.sh` | §1 DNS ok |
| Same run | (automatic) | §2 overlay `401` + `200`; §3 belkin URL times out (control) |
| Same run | (automatic) | §4 Pages `200`; §5 Chrome version or SKIP |
| `.45` Chrome | Open `https://10.100.0.24:4096/` → **accept** cert if asked → Basic login `opencode` → sessions render | Interactive UI on hotspot |
| Done | Paste the whole output back | Recorded as the next environment row |

Proven 2026-10-12: DNS HEALTHY, `.24` stack PASS unaffected, tailnet
5–17ms lossless, Pages reachable.

Hotspot anomaly under watch: from `.45`-on-Galaxy, Nebula `:5099`
answers `200` but `:4096/session` stalls past 10s with zero bytes while
the same endpoint is instant on-LAN. Small-response-OK vs
large-response-stall fits an MTU/PMTUD blackhole on the phone uplink
(Nebula runs mtu 1300; `/session` ships 54 sessions). Not yet proven —
re-run §2 on a quiet link and, if it persists, `tracepath 10.100.0.24`
from `.45` to find the clamping hop. The deduced-links panel this
motivates ships in the Pages build below.

![probe :4096](docs/ux/probe-4096.png)
![probe :5099](docs/ux/probe-5099.png)

## Choosing a model
    ./scripts/models.sh              # catalog + cost policy verdict
    ./scripts/models.sh --write      # persist data/observability/models.json

Model choice is a policy, not a hard-coded name. models.policy.json sets the
ceiling (max_input_per_m_usd), the allow and deny lists; free models always
pass. The catalog (from `opencode models --verbose`) currently has 7 free Zen
models plus deepseek-flash and v4-pro. The verdict is ALLOW / ASK / BLOCK:
ASK means over policy but cheaper/qualified alternatives exist, so alert the
user rather than silently stop. The interactive chooser is the /models page in
the observer UI (dashboard · explore · models · runbooks · manage · docs · csv); switch
from the TUI with /models or `opencode run -m <id>`.

## Adding a provider (Google Gemini)
Gemini is not a native provider in this opencode build (`opencode models
google` → "Provider not found"), so it is wired exactly like DeepSeek: an
OpenAI-compatible provider block in opencode.json.

1. Create a key at https://aistudio.google.com/apikey.
2. Add `GEMINI_API_KEY=<key>` to .env.local (mode 0600). Compose passes it to
   the web container via `env_file` and to the TUI via the environment list.
3. Restart: `docker compose -f docker/docker-compose.yml restart opencode-web`.
4. `./scripts/models.sh --write && ./scripts/preflight.sh`.
5. Select it: `/models` (TUI) or `opencode run -m gemini/gemini-2.5-flash`.

The block points at https://generativelanguage.googleapis.com/v1beta/openai/.
`gemini-2.5-flash` and `gemini-2.5-flash-lite` are allow-listed in
models.policy.json (Flash input ~$0.30/1M is above the $0.20 ceiling, so it is
explicitly allowed). The same steps are a "connect-gemini" runbook at /runbooks.

## Configuration reference (all tunable settings)

Default model: `opencode.json` field `"model": "deepseek/deepseek-flash"`.
Change it for one run (`opencode run -m <id>`), interactively (`/models`
in the TUI), or permanently (edit the field, restart the server).

`.env.local` keys (mode 0600, never printed; values with shell
metacharacters must be single-quoted or `source` aborts partway):

- `DEEPSEEK_API_KEY` — execution model billing.
- `JEV_API_KEY` — Jev review MCP + guard plugin auth.
- `GEMINI_API_KEY` — optional second provider (placeholder ok if unused).
- `OPENCODE_SERVER_PASSWORD` — Basic auth for :4096 and the dashboard.
- `LITELLM_MASTER_KEY` — LiteLLM proxy admin (generated on setup).

Ports (all loopback-only): `4096` opencode web/API, `5099`
observability dashboard (override with `DASH_PORT`), `4000` LiteLLM
proxy. Test scratch ports default to 5196+ (`TEST_DASH_PORT`).

Performance TTLs (env overrides, defaults in parentheses): cache
freshness windows, not correctness knobs — raise them to trade
staleness for less recompute: `HEALTH_TTL_MS` (15000),
`POLL_TTL_MS` (10000), `CACHE_TTL_MS` (15000), `SIGNALS_TTL_MS`
(30000); per-model ledger is fixed at 60 s. `QUERY_WORKER_PATH`
overrides the aggregation worker entry (fault-injection seam);
`LEDGER_DB` overrides the event-ledger path (test seam).

Budgets: `models.policy.json` gates model choice pre-flight
(deny-list wins); `docker/litellm.config.yaml` `max_budget: 5.0`
covers proxy-routed traffic only, and is unenforced without
`DATABASE_URL` — direct `api.deepseek.com` callers bypass it.

## Working process (project skill + command)
.opencode/skills/jev-harness/SKILL.md is auto-loaded by opencode and codifies
the loop for this repo: search-first (read HANDOFF/RULES/TODO + run preflight),
respect the enforced blacklist, keep the model on policy, gate every change
with harness.sh, learn from the corpus, and keep the docs current. Adapted from
the ECC agent-harness pattern (github.com/affaan-m/ECC); do not stack a full
ECC install on top of it. See HANDOFF.md "ECC skills (audit)".

The recurring "list outstanding issues + implement the doable queue" prompt is
a command, not a paste: run /status (`.opencode/command/status.md`). It lists
issues in both senses, classifies work A local-now / B needs-host / C larger /
D external, implements one doable segment, gates, and records a reason on each
deferral — so a request that is impossible or ballooning is named, not half-done.

Visual exploration lives at /explore (/viz 302-redirects there): a tabbed
database tool (overview · charts · signals · patterns · code · data · ocr) —
ranked search, a sortable sessions table, duplicate grouping, the DB map,
integrations, the A/B panel, patterns + known fixes, signals + guard +
session-health, and the charts. d3 v7.9.0 and d3-sankey v0.12.3 are vendored
under scripts/vendor/ and served at /vendor/*.js (offline, pinned). Full list:
HANDOFF "Navigating the observability UI".

The headless UI test (test-dashboard-ui.mjs) resolves element ids strictly (an
id absent from the served HTML is null, as in a browser) — which caught the
missing `#tabs` id that made the page dead.

Host-only UX tools (Playwright; run as `python3 scripts/…` from the repo root):
`ux-audit.py [url]` (height, panel counts, tab toggle, page errors, screenshot),
`ux-test.py [url]` (assertions; `--check` prerequisites; SKIP not PASS when
absent), `ux-trace.py [url]` (records every click/drag/scroll + hotspots into
`data/observability/ux.db` + `logs/ux/report.md`; `--ocr` reads each shot back
to text; `--self-test` offline). `node scripts/cdp-tab.mjs` (live-browser
CDP: tabs/open/text/eval/shot/openauth/probe; `--self-test` offline).
Runbooks: "ux-test", "ux-trace", "cdp-probe" (host).

## Search from the terminal
    ./scripts/semantic-search.sh <query...>     # ranked, across sessions
    ./scripts/semantic-search.sh --rebuild      # rebuild the on-disk index
    ./scripts/semantic-search.sh --fuzzy <q...> # typo-tolerant ("edti" -> "edit")

Builds a persistent FTS5 index at data/search/opencode-index.db (gitignored)
and prints bm25-ranked hits with snippets. Same index the dashboard serves
from memory; this on-disk copy is the substrate for a future Laya/Jev
semantic reranker. `--fuzzy` (or `fuzzy-search.py`) adds a local `difflib`
rerank over the index so a mistyped token still finds the right material.

## Cost bottlenecks
    ./scripts/cost-bottlenecks.sh [--top N]

Ranks the cost drivers in the database: effective $/1k-input, top sessions
by cost and by input tokens, worst effective $/1k-input, tiny-session
overhead, per-model cost share, a "model mix check" that flags any spend
outside the `deepseek-flash` default, and a prompt cache-hit report
(cache-read vs fresh input; 99.0% overall here). Read-only; host or container.
It also prints a "context budget (latest session)" line (`CONTEXT_BUDGET`,
default 200k input tokens); `opencode.json` sets `compaction` (auto + prune,
`tail_turns: 20`) to bound replayed context.

## Session database & tool-use methods
Everything the agent does — including every tool call — is one SQLite
database at data/opencode/opencode.db. The dashboard and scripts read it
read-only (node:sqlite / --experimental-sqlite); nothing is ever written
back. Tables that matter:

    session    one row per session (title, cost, tokens_*, model, times)
    message    one row per turn (data.role)
    part       one row per message part — the granular event log
    todo       the live plan (content, status, priority, position)

A tool call is a `part` row whose `data` is JSON:

    {"type":"tool","tool":"bash",
     "state":{"status":"running|completed|error",
              "input":{"command":"...","filePath":"..."}}}

so the ordered tool sequence for a session is

    SELECT json_extract(data,'$.tool') FROM part
    WHERE session_id=? AND json_extract(data,'$.type')='tool'
    ORDER BY time_created;

and a corpus-wide n-gram count is a single window query (lead() over
PARTITION BY session_id). ./scripts/test-patterns.sh proves this substrate
read-only (tool parts, distinct tools, bigrams, error chains) and gates the
deferred "patterns view" candidate.

## Next candidates (deferred, not started)
   1. finos/perspective pivot grid    new /explore tab (vendored like d3)
   2. Observable Plot / Vega-Lite     declarative charts (largest refactor)
   3. Patterns view (tool-sequence    /api/patterns + /explore tab, mined
      n-grams)                        from `part` tool sequences

Attack order: 3 → 1 → 2. See HANDOFF.md "Next candidates" for the scope,
and HANDOFF-PROMPT.txt for the verbatim prompt to paste into the next
session.

## Jev functional proof
    ./scripts/test-jev-functional.sh

Invokes the jev-review MCP tool for real and fails (non-zero) unless the
tool fires and returns at least one applicable metric with a score. Runs
from the host. doctor.sh --full (Tier 9) runs it automatically.

## Image tooling
The image includes python3 and sqlite3 (docker/Dockerfile apt install).
The database lives at data/opencode/opencode.db, mounted from
../data/opencode into the container. The base image is pinned by digest
and the opencode installer is pinned to 1.18.32 for reproducible builds.

## Two modes (operator vs. agent)
There are two distinct surfaces and the scripts do not cross over.

    Operator (host terminal)     docker, docker compose, the scripts
                                 under scripts/ that call docker.

    Agent (browser UI, 4096)     edits /workspace, runs opencode run,
                                 calls DeepSeek/Jev. No docker inside.

Do not paste host-script paths into the browser chat; the agent's shell
has no docker. To verify the agent's environment from inside the
container, run:

    ./scripts/verify-from-inside.sh [--full]

To confirm a session streams into the sidebar while it processes:

    ./scripts/test-sidebar-streaming.sh [--insecure]

## Troubleshooting
Scheme mismatch: plain `http://` on a TLS port answers `Client sent an HTTP
  request to an HTTPS server` — always use `https://` (there is no
  same-port redirect by design; the TLS listener owns 4096/5099).
  Drill-down silent on slow links: detail fetches are bounded at 60 parts
  (full transcripts via the txt/md/json download links); right-click has
  no "open link" because rows drill via JS, not anchors.
EACCES on /workspace: host UID mismatch. Script uses --user $(id -u).
HTTP 401 from DeepSeek: verbatim body printed by the script.
HTTP 422 from TypeSafe: request body format issue.
docker build permission denied: add user to docker group.
Smoke test FAIL despite OK response: known opencode exit-code bug.
  Script asserts on text, not exit code, to work around this.
Silent stall during smoke test: process substitution ensures live
  streaming. If this recurs, check that bash is version 4+ (process
  substitution is a bash feature).

## References (links verified 200 on 2026-09-30)

Specs/standards: W3C Accessible Rich Internet Applications (ARIA) Authoring
Practices Guide (APG) tabs
https://www.w3.org/WAI/ARIA/apg/patterns/tabs/ · Web Content Accessibility
Guidelines (WCAG) 2.1
https://www.w3.org/TR/WCAG21/ · RFC 5861 stale-while-revalidate
https://httpwg.org/specs/rfc5861.html · Go singleflight
https://pkg.go.dev/golang.org/x/sync/singleflight · CSP3 script-src
https://www.w3.org/TR/CSP3/ · SQLite WAL https://www.sqlite.org/wal.html ·
JSON1 https://www.sqlite.org/json1.html · window functions
https://www.sqlite.org/windowfunctions.html · FTS5+BM25
https://www.sqlite.org/fts5.html

API/library docs: Observable Plot https://github.com/observablehq/plot ·
d3-brush https://github.com/d3/d3-brush · d3-sankey
https://github.com/d3/d3-sankey · LiteLLM retries
https://docs.litellm.ai/docs/completion/reliable_completions · budgets
https://docs.litellm.ai/docs/proxy/virtual_keys · DeepSeek JSON mode
https://api-docs.deepseek.com/guides/json_mode · Meta structured output
https://ai.developer.meta.com/docs/features/structured-output · Playwright
evaluating https://playwright.dev/docs/evaluating · opencode CLI
https://dev.opencode.ai/docs/cli · opencode MCP
https://opencode.ai/docs/mcp-servers · GitHub Representational State Transfer
(REST) pagination
https://docs.github.com/en/rest/using-the-rest-api · Stripe pagination
https://stripe.com/docs/api/pagination

Books (ISBNs): Raymond, The Art of Unix Programming (AW, 2003, 978-0131429017)
— clarity/pasteability, §1.6.2. Kleppmann, Designing Data-Intensive
Applications (O'Reilly, 2017, 978-1449373320) — derived-data caching, ch. 11.
