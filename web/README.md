# MUI observability app (`/app/`)

This is the React 19 + Material UI 9.5 + Vite 8 version of the `:5099`
observability dashboard. It is a separate, buildable app; the original
no-build dashboard remains at `/`.

## Build and serve

```bash
cd web
npm ci
npm run build
```

The Node dashboard (`scripts/dashboard.mjs`) serves `web/dist` at `/app/` and
hashes assets under `/app/assets/*`. If `web/dist` is missing, `/app/` returns
a 503 with the build command. `dist/` and `node_modules/` are gitignored.

Local development:

```bash
cd web
npm run dev -- --host 0.0.0.0
# http://127.0.0.1:5174/app/
```

Vite proxies `/api` to `https://127.0.0.1:5099` (self-signed cert accepted
for local dev). The production app is served at `/app/` by `dashboard.mjs`.
The public Pages build lives in the separate `opencode-observability` repo.

## What it shows

- **Overview** — total cost, token mix, health findings, a 14-day cost trend,
  and recent sessions.
- **Network** — `/api/network`, `/api/network/live`, and `/api/backchannel`:
  topology/fleet cards, RustDesk reachability, live telemetry, and the
  **Encrypted spare-radio backchannel** panel. The backchannel panel is read-only
  and on-demand: it shows transport/allowlist, AP idle/active state, latest
  recorded PASS/FAIL and hold-sync bar, snapshot age/staleness, per-node
  guidance, host `iw` RF station counters (including deltas between collector
  samples), peer bus with stale age, **per-node resource contention** (load/CPU,
  IO full, memory, swap, D-state, local 24h peaks) with threshold flags and an
  alert, queued allowlisted requests (never auto-executed), and provenance. A
  header jump button scrolls to the panel; `mode managed` / `AP idle` means the
  AP is off while resource flags show host contention independently of link
  state. **Observability storage placement (read-only)** shows each SQLite DB's
  resolved path, mount/source, size, symlink state, and a `hot DBs on /mnt/nvme`
  chip or warning if lifecycle/desktop-forensics fall back to `/home`. AP
  profiles now set NetworkManager `ap-isolation=1`; optional TLS 1.3 mTLS is
  available on the backchannel CLI (see root README).
- **n8n** — `/api/n8n`: read-only snapshot of the local n8n SQLite database
  plus loopback metrics status. Shows version, listening/loopback state, DB
  size/modified time, snapshot age, workflows active/inactive with per-workflow
  runs/errors/success percentage/error highlighting, execution health bar,
  recent metadata, host-resource contention, and a loopback note. It does not
  expose credentials, node parameters, emails, or secrets.
- **n8n Editor** — `/app/#n8n-editor`: same-origin authenticated iframe for
  `/n8n/` plus an Open-in-new-tab button; uses the existing n8n owner login
  after dashboard Basic auth. The host `n8n-editor-proxy.service` bridges
  Caddy to loopback n8n, while `/n8n/*` assets and `/rest/*` API paths pass
  through Caddy TLS; direct `tcp/5678` and `/metrics` remain loopback-only.
- **System** — `/api/system` read-only view of applications/processes
  (nm-applet, XFCE panel/session, OpenCode, autoheal circuit), system/user
  services and timers, Docker containers, ws24 resources/storage placement, top
  memory processes, Boot integrity & previous boot (unclean-shutdown evidence,
  previous journal/syswatch sample/gaps, load/IO/swap/D-state), USB root-disk
  driver/quirk and `wl` blacklist state, off-root kernel capture status (NVMe
  log bytes/time, EFI pstore state, captured critical Btrfs/sdb/USB/panic lines),
  last resource-gate decision, cycle pressure-backoff state, Fedora 45
  internal-SSD card (read-only mount status, auto-mount count, Dolphin paths,
  root-password-gated Mount/Unmount dialog via host helper), and deduplicated
  recent journal warnings/errors plus
  lifecycle/autoheal/resource/storage state issues (secrets redacted). Links go
  to Network, n8n Editor, and
  local Grafana; no action buttons/auto-kill. Use
  `scripts/maintenance/n8n-observability.py` for the loopback metrics stack
  and `n8n-plugins.py --status` for the installed observability node; no
  Alertmanager receiver is configured.
- **Activity timeline** — the same `/api/activity` rows: newest first, filters
  (All/Tools/Text/Reasoning/Errors), a Steps switch (off by default), `/`
  focuses search, last-30/all, expand/collapse, copy, duration, and a
  start-dot/relative-bar timeline with a `time · now` axis on desktop.
- **Sessions** — `/api/sessions?limit=200`, search, sort by recent/cost/tokens/
  duration, cost/tokens/model/update, desktop table and mobile cards, links into
  the OpenCode session URL.
- **Todos** — `/api/todos` with status chips.
- **Install** — Chrome `beforeinstallprompt` surfaces an Install button/icon.

Live data uses one `EventSource` on `/api/stream` (snapshot → delta) with an
initial REST fallback. `/api/health` and `/api/sessions` are fetched separately
on a 60 s interval. `/api/backchannel` and `/api/n8n` are read-only JSON
snapshots written every 30 s by `scripts/maintenance/observability-extras.py`.

## How to use

Open the app on the control host at `https://10.100.0.24:5099/app/` (Basic auth
user `opencode`; password from `.env.local`, never printed or committed). Direct
views:

- `https://10.100.0.24:5099/app/#network` — Network + Encrypted spare-radio backchannel
- `https://10.100.0.24:5099/app/#n8n` — n8n automation (read-only snapshot)

Quick read-only verification from the repo root on ws24:

```bash
# Refresh server-side snapshots and confirm timers/services
python3 scripts/maintenance/observability-extras.py --self-test
python3 scripts/maintenance/observability-extras.py --once
systemctl --user is-active observability-extras.timer observability-cycle.timer
python3 scripts/maintenance/n8n-observability.py --status
python3 scripts/maintenance/n8n-editor-proxy.py --self-test
python3 scripts/maintenance/n8n-plugins.py --status

# Browser/UX verification (desktop 1440x1000 + mobile 390x844, 0 errors/failed requests/overflow)
set -a; . ./.env.local; set +a
python3 scripts/maintenance/resource-gate.py --self-test
python3 scripts/maintenance/resource-gate.py --check
python3 scripts/maintenance/resource-gate.py --run -- /home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py --self-test
python3 scripts/maintenance/resource-gate.py --run -- /home/owner/.venvs/browser/bin/python scripts/test-backchannel-n8n.py --screenshots /tmp/opencode
```

Expected: `result: PASS` from the self-test and Playwright; Network shows a fresh
`snapshot ...` age, `latest PASS` evidence (normally on-demand/idle), and
resource flags (`resources ok` when clean); n8n shows `editor listening
(loopback)` with an SSH-tunnel note while `n8n-metrics.service` is up (or
`editor stopped` / `Historical snapshot` when stopped), plus a host-resource
contention alert when ws24 is under pressure. A stale-snapshot warning means
`observability-extras.timer` is inactive: run
`python3 scripts/maintenance/observability-extras.py --install-user-timer`.
The loopback metrics stack is started/checked with
`python3 scripts/maintenance/n8n-observability.py --up|--status`; the editor
proxy is verified with `n8n-editor-proxy.py --self-test`; installed community
nodes with `n8n-plugins.py --status`; timer coordinator state by
`observability-cycle.py --status` (legacy heavy timers disabled while the
sequential cycle runs them with phase offsets/inactive cadence/jitter/idle I/O);
remaining timer jitter by `timer-stagger.py --plan|--apply`; hot DB placement by
`migrate-observability-storage.py --plan|--plan-n8n`.
The canonical full operating procedure, safety limits, and research references
live in the root [`README.md`](../README.md#how-to-use). Do not expose n8n or the
backchannel AP to untrusted networks; both are read-only in this app.

## Layout / Android

- MUI permanent `Drawer` at `md+`; MUI `BottomNavigation` below `md`.
- AppBar, drawer, bottom nav, and body respect safe-area insets.
- Activity rows stack under 900 px; the time lane and relative bar are hidden
  on mobile while time/type/duration/detail/copy remain.
- The app has its own `/app-manifest.webmanifest` (`start_url=/app/`,
  `scope=/app/`) and uses the shared `/sw.js` service worker (scope `/`), so
  Chrome can install it; verify with `Page.getInstallabilityErrors`.
- Hash routes (`#overview`, `#network`, `#system`, `#n8n`, `#n8n-editor`,
  `#activity`, `#sessions`, `#lineage`, `#todos`, `#usability`, `#settings`)
  preserve the view through Android back/refresh; the desktop drawer also links
  to the classic `/` view, while System/n8n Editor remain reachable in the
  mobile More menu.
- n8n recent-executions table has a 680 px minimum width inside an
  `overflow-x: auto` container so mobile keeps readable columns instead of
  wrapping status/workflow cells; the page itself must not overflow.
- Current verification: zero page/console errors on Network and n8n at desktop
  and mobile; 390 px width = viewport; installability `[]`; strict TLS 200 on
  5099/443/LAN after the CA import.

## Tests / evidence

- `npm run build` (Vite build is the source-level gate).
- `python3 scripts/test-backchannel-n8n.py --self-test` proves its summary,
  navigation-abort, and helper checks; `python3 scripts/test-backchannel-n8n.py`
  verifies `/app/#network` and `/app/#n8n` at 1440×1000 and 390×844 with zero
  page errors, zero non-abort failed requests, no horizontal page overflow,
  jump-button behavior, resource contention/storage sections, host-resource
  notice, mobile scroll hint, DB size, System applications/services/containers/
  resources/events/Boot-integrity panel, and n8n Editor iframe/open-new-tab
  checks; heavy Playwright runs use resource-gate cgroup limits (2GB max/1.5GB high). Add
  `--screenshots DIR` for full-page PNG evidence.
- Playwright (host browser) also exercised Overview, Activity, Sessions (123
  rows), Todos (5), desktop 1280×900 and mobile 390×844.
- Screenshots (refreshed 2026-11-05):
  - `docs/ux/status-mui-desktop.png`
  - `docs/ux/status-mui-activity-desktop.png`
  - `docs/ux/status-mui-mobile.png`
  - `docs/ux/status-mui-activity.png`
- Public Pages app: <https://swipswaps.github.io/opencode-observability/>
  (auto-probes the API; falls back to these real screenshots).

## Libraries / notes

- MUI 9.5, React 19.3, Emotion 11.14, Vite 8.3.
- No MUI X dependency yet. Add `@mui/x-charts` for burn-down/trend charts.
- The bundle is ~571 kB minified / ~176 kB gzip; code-split if it grows.
- The app is read-only and uses the server's existing API/CSP. Do not put
  secrets in this app; it is served from the same local origin.
- Live API on Pages: Caddy allows only `https://swipswaps.github.io` with
  CORS + Private Network Access. If the browser blocks private access, use
  the **Open live app** link or allow local-network access; otherwise the
  screenshot fallback is shown.
- Host HTTPS self-heal/CA bootstrap:
  `./scripts/https-selfheal.sh --check` and
  `./scripts/trust-ca-client.sh --server https://10.100.0.24:5099`.
