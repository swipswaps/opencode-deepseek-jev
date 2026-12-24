# HANDOFF - System and Incident Evidence repair, index rebuild, and Obsidian tooling (2026-12-23)

## TL;DR

Plain terms: the `:5099` dashboard's System and Incident Evidence pages passed their layout checks but were actually empty — the DuckDB incident index files were missing, the Fedora 45 storage helper was not installed, a harmless kernel line was shown as an error, and XFCE did not let `xdg-desktop-portal` activate. This pass rebuilt the index, fixed the classification and UI states, installed the helper and portal override, installed Obsidian from `github.com/obsidianmd`, and verified the populated pages.

The code and docs are committed in `7c95dd1`; this handoff is the second commit. A Cua Driver computer-use pass then verified both views in Firefox, the operator mounted Fedora 45 read-only through the UI, and the Obsidian vault and CLI were exercised. The Fedora 45 read-only auto-mount remains an operator root step by explicit choice.

## Answers checked

Measured 2026-12-23 Eastern Time (EST, UTC-05:00):

- Chat-log source: `data/opencode/opencode.db`, session `ses_d5ca6ffb5ffeJW7n48r4t1QNri` ("Brief session log review"), read `logs/ux-closeout/sys-evi-2026-12-23/system.png` at `2026-12-23T23:46:45Z` and `evidence.png` at `2026-12-23T23:46:47Z`. That session stated it could not view images and concluded "no outstanding issues remain"; that conclusion was not supported by the screenshots.
- OCR read-back (`node scripts/ocr-tesseractjs.mjs <png> eng`) of the prior screenshot showed: `#system` had `0 error signatures | 0 occurrences`, `helper unavailable` for Fedora 45, `Preferred minimum I/O size 4096 bytes` as an error, `Dependency failed for xdg-desktop-portal.service` x14, and `unit-slow-start docker.service ... (baseline 38000ms)` x8. `#evidence` had `0 actionable clusters | 0 occurrences | 0 solutions`, an empty evidence graph, an empty timeline, and one recurring taskbar flag.
- Pre-fix API state: `/api/incidents` returned `{"ok": false, "available": false}`, `/api/incident-timeline` returned `{"available": false}`, and `/api/f45/status` returned HTTP 503 `Fedora 45 storage helper unavailable` (no listener on `172.28.0.1:5680`).
- Post-fix index (`data/observability/error-index.json`, `incident-timeline.json`): `raw_records=960`, `clusters=727`, `actionable_clusters=725`, `noise_clusters=2`, `total_occurrences=12967`, `solutions=33` (`14` verified), `similar_pairs=4000`; timeline `samples=1025`, `incidents=6`, `config_changes=6`; `0` clusters match the benign `Preferred minimum I/O size` line.
- Post-fix HTTP: `/api/incidents` HTTP 200 (1,023,085 bytes at the check), `/api/incident-timeline` HTTP 200 (198,689 bytes), `/api/f45/status` HTTP 200 with `ok: true`, `available: true`, `helper: "ws24-f45-storage"`, targets unmounted.
- UI audits: view-level audit `#system` + `#evidence` desktop 1280x900 and mobile 390x844 `findings: 0`; inventory `#system` 53 components / `#evidence` 145 components, `findings=0`; keyboard focus order `findings: none` (all focus stops `:focus-visible`, named, no positive tabindex, no premature cycle).
- Contrast repair: once clusters rendered, the view audit found 4 HIGH WCAG AA contrast failures (`2,410x` warning chip 4.07-4.08:1 and `verified fix` success chip 4.24:1 on the selected `#ebebeb` row, needing 4.5:1). Light theme values changed `warning #9a6700 -> #8a5a00` (4.97:1) and `success #1a7f37 -> #146c2e` (5.48:1); re-audit returned 0 findings.
- Portal: `xdg-desktop-portal.service` active, D-Bus activation via `busctl --user call org.freedesktop.portal.Desktop ... Ping` returned rc 0, and `0` new `Dependency failed for xdg-desktop-portal` lines appeared after the override at 20:05 EST.
- Fedora 45: `python3 scripts/maintenance/f45-storage-helper.py --install-user-service` installed and enabled `ws24-f45-storage.service`; unit is active and the API is HTTP 200. Auto-mount remains 0/2.
- Obsidian sources and installs:
  - Skills: `https://github.com/obsidianmd/obsidian-skills` at commit `43d0e1f`, 7 skills copied to `/home/owner/.config/opencode/skills/`: `obsidian-markdown`, `obsidian-bases`, `json-canvas`, `obsidian-cli`, `obsidian-headless`, `defuddle`, `knap`. That directory is bind-mounted into the web container at `/home/node/.config/opencode`.
  - Headless CLI: `https://github.com/obsidianmd/obsidian-headless` at commit `0d0ec43`; `ob --version` prints `0.0.14` at `/home/owner/.local/bin/ob`.
  - Desktop app: `https://github.com/obsidianmd/obsidian-releases` release `v1.16.2` (`obsidian-1.16.2.tar.gz`, sha256 `22c9fb2747ce7c960e030087cc3d6fc2a1e4402a09fdb82ec131485a348527bd`) at `/home/owner/.local/opt/obsidian-1.16.2/`; `/home/owner/.local/bin/obsidian` and `obsidian-cli` point at the bundled `obsidian-cli` client, and the desktop entries launch `/home/owner/.local/opt/obsidian-1.16.2/obsidian` with `--disable-gpu --disable-gpu-sandbox`. The default GUI launch aborts with `GPU process isn't usable. Goodbye.`; the flagged launch stayed alive for a 20 s test with a renderer.
- Repo gates: `harness.sh --fast` 4 passed / 0 failed (`lint` 574/0/0, `test-hygiene` 149/0/0, `test-patterns` 6/0, `check-placeholders` PASS); `test-dashboard.sh` 174 pass / 0 fail; `test-incident-explorer.py` desktop+mobile PASS; `test-system-ux-upgrade.py` desktop+mobile PASS; `doc-budget.sh --fail` ~34,758 / 35,000 tier-1 tokens, exit 0.

## What changed

- `7c95dd1` `fix(system): rebuild incident evidence index and resolve System/Evidence findings`
  - `scripts/maintenance/rebuild-error-index.sh` (new): runs both ETL steps (`collect-error-evidence.py --build`, `duckdb-error-index.mjs --build`) and verifies non-empty outputs.
  - `scripts/maintenance/observability-cycle.py`: added an hourly, optional `error-index` task (timeout 180 s) with updated self-tests.
  - `scripts/maintenance/kernel-console-capture.py`, `scripts/maintenance/collect-error-evidence.py`, `scripts/maintenance/observability-extras.py`: stop treating `Preferred minimum I/O size` as an error (`i/o` -> `i/o error`, benign filter, self-test case); `observability-extras.py` dedupes lifecycle flags by kind+resource with a 24 h cutoff and filters benign capture lines.
  - `scripts/lifecycle-watch.sh`: start-timing flags (`unit-slow-start`, `unit-start-regression`, `unit-very-slow`) fire only when `ExecMainStartTimestamp` changes, so one historical start is not re-flagged every 30 minutes; detail includes the threshold.
  - `web/src/components/DuckDbErrorSearch.jsx`, `web/src/components/IncidentExplorer.jsx`: explicit "index unavailable" / "timeline unavailable" warnings instead of misleading zero counts; empty-query message is no longer `No log/database errors match ""`.
  - `web/src/theme.js`: light warning/success colors darkened to meet WCAG AA on selected rows.
  - `scripts/maintenance/xdg-portal-xfce-fix.sh` (new): installs `~/.config/systemd/user/xdg-desktop-portal.service` without `Requisite=graphical-session.target` (the XFCE session is graphical but does not start `graphical-session.target`) and scopes `QT_NO_XDG_DESKTOP_PORTAL=1` to `dnfdragora-updater`'s user autostart entry.
  - `scripts/maintenance/README.md`, `TODO.md` (`SYS-EVI-1` entry).
- Host state outside git:
  - `~/.config/systemd/user/ws24-f45-storage.service` installed and enabled/running.
  - `~/.config/systemd/user/xdg-desktop-portal.service` user override; `~/.config/autostart/org.mageia.dnfdragora-updater.desktop`.
  - Obsidian skills/plugins/CLI/app under `/home/owner/.config/opencode/skills/`, `/home/owner/.local/bin/`, `/home/owner/.local/opt/obsidian-1.16.2/`, `/home/owner/.local/share/obsidian-skills/`, `/home/owner/.local/share/obsidian-headless/`, and desktop entries.
- Evidence (gitignored): `logs/ux-closeout/sys-evi-2026-12-24-fixed/{system,evidence}.png` and `*-desktop.png`/`*-mobile.png`; ledger rows in `data/observability/observability.db:ledger` (ids 89, 90, 91 and the final UX row) record the verification. Generated files under `data/observability/` and `logs/` are intentionally not committed.

## Outstanding work

Unresolved or operator-bound (remaining):

1. **Fedora 45 auto-mount (0/2)**: the helper is now available and the Mount dialog/button works, but configuring read-only auto-mounts needs host root. Operator command: `sudo python3 scripts/maintenance/f45-storage-helper.py --install-automount` (or enter the root password in the UI Mount dialog). Per instruction, this root step is left to the operator.
2. **Obsidian vault / CLI**: the vault `/home/owner/Documents/ObsidianVault` now exists and the Command line interface setting was enabled through the app's Settings > General > Advanced; the CLI socket is active and the vault contains the review notes. `ob login` must still be run by the account owner in their own terminal. The desktop app needs the GPU flags already present in its launchers on this host.
3. **Old root-owned evidence log**: `/mnt/nvme/ws24-logs/kernel-capture-errors.log` still contains the benign `Preferred minimum I/O size` line because it is root-owned; readers/classification now filter it, so the UI no longer shows it. The old journal lines (pre-fix portal failures, pre-fix Obsidian crash-test coredumps) remain until the 4 h journal window rolls over.
4. **Real Google Chrome is not installed** on this host; UX verification used bundled Chromium and the next pass will use the desktop browser through Cua Driver. Record the browser used with each screenshot.
5. **Session-level preflight**: the current session is over the context budget and has one earlier guard block, so `preflight.sh` prints a session STOP. This is a harness/session condition, not a repo gate failure; rotate to a fresh session after reading this handoff.

Outstanding in the other sense (verified strong — preserve):

1. The incident evidence views are now populated end-to-end: `725` actionable clusters, `12,967` occurrences, `33` solutions (`14` verified), `17` graph nodes / `18` edges, `1,025` timeline buckets, `6` incidents, `6` config changes; no false-positive `Preferred minimum I/O size` clusters.
2. Both views pass the repository UI audits with `0` findings at desktop and mobile widths, and the keyboard focus order is clean.
3. The hourly `error-index` maintenance task ran successfully (49.66 s, rc 0) and regenerated both index files; the Fedora 45 helper and the portal service are active.

What will fail if an assumption breaks:

- If the hourly `error-index` task stops or `rebuild-error-index.sh` exits non-zero, `error-index.json`/`incident-timeline.json` go stale and the `#system` DuckDB card and `#evidence` view stop updating (the UI now shows an explicit unavailable warning rather than zeros).
- If `ws24-f45-storage.service` stops, `/api/f45/status` returns 503 and the Fedora 45 panel shows `helper unavailable`; if auto-mount is attempted without host root, `f45-storage-helper.py --install-automount` fails with `root required`.
- If the user portal override is removed, `xdg-desktop-portal.service` fails with `Dependency failed` on every Chromium/Electron portal request.
- If Obsidian is launched without the desktop entry's `--disable-gpu --disable-gpu-sandbox` flags on this host, the GPU process aborts with `GPU process isn't usable. Goodbye.`
- If the platform provides no desktop/AT-SPI session (or Cua Driver fails to start), the computer-use pass is blocked; fall back to the repo's Playwright audit (`bash scripts/app-ux-audit.sh --views system,evidence`) and report the exact error.

Computer-use verification status:

- Completed with Cua Driver 0.76.3 as described in the "Computer-use pass" section below: `#system` and `#evidence` were inspected and exercised in Firefox, the Fedora 45 mounts were performed by the operator, and Obsidian launched with the vault and CLI enabled. No new application defect remained after the proxy `Host` fix.

## Rollback

- Revert the code/docs commit: `git revert 7c95dd1` (and any follow-up computer-use commit).
- Host Fedora 45 helper: `systemctl --user disable --now ws24-f45-storage.service` and remove `~/.config/systemd/user/ws24-f45-storage.service`.
- Host portal override: `bash scripts/maintenance/xdg-portal-xfce-fix.sh --uninstall` (stops the portal and removes the user unit and dnfdragora autostart override).
- Obsidian tooling: remove the 7 directories under `~/.config/opencode/skills/` (`obsidian-*`, `json-canvas`, `defuddle`, `knap`), `/home/owner/.local/bin/{ob,obsidian,obsidian-cli}`, `/home/owner/.local/opt/obsidian-1.16.2`, `/home/owner/.local/share/obsidian-{skills,headless}`, and the two `obsidian.desktop` files.
- Generated index files (`error-raw.json`, `error-index.json`, `incident-timeline.json`) can be deleted or rebuilt with `bash scripts/maintenance/rebuild-error-index.sh`.

## Next unit

- **Objective:** start a fresh session on this handoff; optionally run the operator root step for Fedora 45 auto-mount; continue the queue at `TUNNEL-1 LINK` if network work is wanted.
- **Deliverable:** fresh-session orientation from this handoff and `HANDOFF.md`; operator runs `sudo python3 scripts/maintenance/f45-storage-helper.py --install-automount` only if automatic read-only mounts are desired.
- **Evidence:** `python3 scripts/handoff-validate.py --check`; `./scripts/doc-budget.sh --fail`; live `/api/f45/status`; Cua Driver screenshots under `logs/ux-closeout/cua-2026-12-23/`.

## Computer-use pass (2026-12-23 22:00-22:45 EST)

Method: Cua Driver 0.76.3 at `/home/owner/hermes-eval/home/.hermes/tools/cua-driver-0.76.3-linux-x64/cua-driver` (`serve --no-overlay`), Firefox on X11 read through AT-SPI plus screenshots and OCR, and Obsidian 1.16.2 launched through the installed desktop entry. A temporary loopback-only proxy on `127.0.0.1:5098` read the dashboard credential locally and added the Basic Authorization header server-side, so the password was not placed in a URL, command argument, screenshot, or log; the proxy is stopped after the review.

Measured in the real browser:

- `#system`: shows `725 error signatures | 12,967 occurrences`; searching `duckdns` shows `80 of 725 actionable signatures match` and the solution "Recover DuckDNS updater after Wi-Fi/route outage"; the Fedora 45 card shows `mounted read-only` and `auto-mount 0/2`.
- Fedora 45 mount: the Mount dialog opened and the operator entered the root password; the operator mounted both targets at `2026-12-23T22:00:04-0500` per `/mnt/nvme/ws24-logs/f45-storage-audit.log`. `/api/f45/status` returns HTTP 200 with `home` and `root` `mounted=true`, `read_only=true`, and `home.documents_present=true`. The first popup attempt returned `cross-origin mutation blocked` because the temporary proxy had rewritten `Host`; after preserving `Host`, an empty-password POST returned `400 {"ok":false,"error":"root password required"}`, proving same-origin passed. Auto-mount remains `0/2` and is left to the operator by instruction.
- `#evidence`: shows `725 actionable clusters | 12,967 occurrences | 33 solutions`; a graph node click selected `USB root disk`; searching `flush-btrfs` filtered the cluster list and the selected detail showed `verified runbook` with the top fix beginning "Reduce memory/IO pressure".
- Obsidian: vault `/home/owner/Documents/ObsidianVault` was created through the app; `Settings > General > Advanced > Command line interface` was toggled on, `/run/user/1000/.obsidian-cli.sock` exists, `obsidian vaults` lists `ObsidianVault` and `test`, and `obsidian vault=ObsidianVault files total` returned `3` after the review notes were written. Obsidian's Browse button opened the `xdg-desktop-portal-gtk` file chooser, proving the portal works end to end. `ob --version` returns `0.0.14`.
- Evidence files (gitignored) in `logs/ux-closeout/cua-2026-12-23/`: `system-live.png` (sha256 `61eaa7dbb3e9...`), `system-live-2.png` (`9bead45f827c...`), `evidence-live.png` (`311a64ecdc73...`), `system-f45-mounted.png` (`f9ca8f65ecae...`), `evidence-search-flush-btrfs.png` (`d1b3b740aecf...`), `obsidian-vault-open.png` (`a991ae3a8563...`), `f45-status.json` (`a936cd92452c...`), `system.json` (`053699bd7829...`).
- Transient journal noise from the pass (the portal-gtk parent-window warning from the Electron file chooser, one failed sudo auth before the successful mount, and dnfdragora-portal lines from the still-running pre-override tray process) will age out of the 4 h `system.json` window; the portal and F45 helper remain active.

## Caveats

- `preflight.sh` reports a session-level STOP (over-budget context and an earlier blocked tool call); a fresh session should read this handoff rather than continuing this one.
- `data/` and `logs/` are gitignored; the evidence files and generated index are local-only and rebuildable.
- The prior screenshot review could not use native image input; it used OCR and DOM/AT-SPI measurements. Visual claims in this handoff are grounded in those tools.
- Obsidian desktop/headless packages carry their own upstream license terms and require a user account for Sync/Publish; no credentials were stored.
- The incident index is a periodic snapshot (hourly through `observability-cycle.py`); counts can change after each rebuild.

## Verification

```text
=== 2026-12-23T21:36:48-0500 ===
$ git rev-parse --short HEAD
7c95dd1
$ python3 -c "...error-index stats..."
clusters=727 actionable=725 occurrences=12967 solutions=33 raw=960
timeline_buckets=1025 incidents=6 config_changes=6
$ systemctl --user is-active ws24-f45-storage.service xdg-desktop-portal.service
active
active
$ bash scripts/app-ux-audit.sh --views system,evidence
browser-python: using /home/owner/.venvs/browser/bin/python
findings: 0
exit=0
2026-12-23T21:37:07-0500
```

```text
$ ./scripts/harness.sh --fast
ts=02:31:23 level=INFO status=PASS gate lint pass  === lint result: 574 pass, 0 fail, 0 skip ===
ts=02:35:18 level=INFO status=PASS gate test-hygiene pass  === result: 149 pass, 0 fail, 0 skip ===
ts=02:35:28 level=INFO status=PASS gate test-patterns pass  === result: 6 pass, 0 fail ===
ts=02:35:31 level=INFO status=PASS gate check-placeholders pass  === result: PASS check-placeholders
gates passed: 4   gates failed: 0
[2026-12-23T21:35:31-0500] exit=0
```
