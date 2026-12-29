# HANDOFF — foil.cfd live audit + fixes (2026-12-25)

State: 2026-12-26T18:30:00Z
Repo: `/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site` (branch `main`, clean, HEAD `801a371`, synced with origin)
Evidence: `/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/logs/ux-closeout/foil-cfd-2026-12-24/live-backend/`
Jobs backup: `/tmp/foil-audit-20261224T210439Z/jobs-backup.tar`

## Follow-up handoff (2026-12-26)

The deterministic finite-span 3D structured-wing handoff was written at
`/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site/docs/HANDOFF-2026-12-26-finite-span-3d-structured-gci.md`
(linked from that repo's `docs/GCI-VERIFICATION-PLAN.md` and `README.md`).
It audits the six 3D snappy attempts and completed 2D structured result, cites
official docs/forums/GitHub topology patterns, specifies a deterministic
half-wing + tip-cage `blockMesh` family, and lists M0–M4 implementation gates
plus real-Chrome verification. No new solver result or commit is claimed by
this follow-up; foil `main` remains at `801a371` until the doc change is landed.

## Commits (pushed and deployed)

- PR #51 (merged squash as `801a371`): GCI next-step guidance in UI (completed structured2d -> finite-span 3D outstanding; inconclusive snappy -> run structured 2D; synthetic preview note), evidence regression test recomputing Cd/Cl GCI from `hydrofoil-gci-structured-2d.json` (74 backend tests), README wording clarifies six 3D snappy attempts vs completed structured 2D; 3D symmetry-span probe timed out at level 3 (1800 s, rc=124) and experimental patch reverted/not shipped; CI run `51988725251` SUCCESS.
- PR #50 (merged squash as `b120285`): structured 2D NACA 0012 C-grid GCI verification mode (`backend/gci_structured.py`, `backend/cases/naca0012-2d/`, UI **Run structured 2D GCI**). Real host result `docs/evidence/hydrofoil-gci-structured-2d.json` (4000/10240/25200 cells, 1200 iter, 955 s): all Mesh OK, y+ avg 124/86/58 (max 175/120/84), **Cd GCI ok** p=4.25 fine GCI 0.94% asym 0.981, **Cl GCI ok** p=3.19 fine GCI 0.29% asym 1.004, top status completed. 2D infinite-span matched-Re/AoA section verification (no wing-tip effects). Real Chrome screenshot `docs/evidence/screenshots/gci-structured-2d-real-ui.png`; CI run `51973834450` SUCCESS; live `hydro-Bf-nxU2Q.js` contains structured button/verification line.
- PR #49 (merged squash as `0aeafea`): added `docs/GCI-VERIFICATION-PLAN.md` with v6 answer audit, B58/B60/B62/B64/B70 40-iteration probes (Cd 0.0374-0.0516, Cl 0.329-0.359; B62 anomaly confirmed), TE geometry measurements (0.0010-0.0021 m thickness at 95% chord), explicit-feature test failure (>5 min layers, skew 4.0177, coverage 95.3%), and prioritized structured C/O-grid + convergence-gate fix plan. CI run `51959847356` SUCCESS.
- PR #48 (merged squash as `4bfaa67`): finer GCI grid family 54/62/70 blocks (123,696 / 178,646 / 250,033 cells) with 1.3 mm first layer; coverage 99.6-99.9%, all Mesh OK; sixth host run `docs/evidence/hydrofoil-gci-real-v6.json` (80 iter, 2,001.7 s): body-average y+ **269.5 / 263.7 / 276.7** (all under 300; local max 1815-2050 on <0.4% unlayered), Cd 0.0468/0.0513/0.0374 and Cl 0.3400/0.3301/0.3509 both oscillatory -> inconclusive; UI now shows y+ avg/max + local-max warning, real Chrome screenshot `docs/evidence/screenshots/gci-v6-real-ui.png` verified (consoleErrors []).
- PR #47 (merged squash as `ab8c7ef`): raised GCI prism first layer to 0.0015 m -> level-1 face coverage ~99% (44,314 cells), levels 72,921 / 123,514, all Mesh OK; fifth host run `docs/evidence/hydrofoil-gci-real-v5.json` (100 iter, 1,013.6 s): body y+ averages 341 / 330 / 314 (near, still slightly >300), Cd 0.0570 / 0.0595 / 0.0472 and Cl 0.3256 / 0.1943 / 0.3451 both oscillatory, GCI inconclusive; real UI screenshot `docs/evidence/screenshots/gci-v5-real-ui.png` verified in Chrome.
- PR #46 (merged squash as `381f7cb`): snappy prism layers (5 layers, first 0.00012, relaxed skewness-limited, featureAngle 180) now attach on ~91% of body faces; GCI uses layered kEpsilon; fourth host run `docs/evidence/hydrofoil-gci-real-v4.json`: 42,074 / 72,515 / 119,516 cells, all Mesh OK, body y+ averages **176 / 97 / 81** (<=300 target), local max still 2497-3749 on ~9% unlayered faces; GCI still inconclusive (Cd monotonic p=5.33, GCI fine 20.7%, ratio 0.808; Cl oscillatory).
- PR #45 (merged squash as `0eafbb7`): GCI honesty fix (unconverged order now inconclusive), kOmegaSST with blended low/high-Re wall functions option, snappy `minMedialAxisAngle` typo fix, y+ post-processing/diagnostics in GCI levels and UI warning, third real GCI run (32,818 / 58,125 / 96,688 cells, 100 iterations, kOmegaSST) still inconclusive with body y+ averages 1302 / 1027 / 877 in `docs/evidence/hydrofoil-gci-real-v3.json`; API y+ integration rechecked at 30 iterations (418 s).
- PR #44 (merged squash as `cb29a05`): Physics boundary screens (free-surface/ventilation, cavitation inception, structural root bending/class screen, low-Re transition, unsteady pitch) with JSON export; better-scaled GCI rerun (71,699 / 108,974 / 165,556 cells, 120 iterations) still inconclusive in `docs/evidence/hydrofoil-gci-real-v2.json`; UX audit ten screenshots + 293.76 s video.
- PR #43 (merged squash as `8082f99`): parametric NACA 0012 case generation from study inputs; `/api/hydrofoil/gci` three-mesh GCI (real host inconclusive at 150 iterations) plus labelled synthetic preview; GCI panel and Trade-study comparison (2C) with CSV/HTML/JSON exports, best markers and chart; CI UX audit nine screenshots + 206.04 s video; study walkthrough 70 s.
- PR #42 (merged squash as `205852b`): multiple-choice Intent guide (three clarification questions, live Deduced intent panel, action to envelope or 3D Lab), intent persisted in URL/report/manifest, upgraded `UX-AUDIT-001` with seven screenshots and 84.68 s video, refreshed study walkthrough (33.92 s).
- PR #41 (merged squash as `03b4478`): pinned PyVista 0.43.5 / VTK 9.3.1 / NumPy 1.26.4 after CI diagnostic captured `malloc(): unaligned tcache chunk detected` under synthetic-job churn with the latest native trio; kept pure-Python FastAPI 0.162.5 / uvicorn 0.54.0 / pydantic 2.14.4.
- PR #40 (merged squash as `9b18c52`): `Upload CI UX audit artifacts` runs before offline suite; CI artifact `ux-audit-evidence` (2,930,738 B) verified with six PNGs and videos; `Diagnose backend on e2e failure` dumps container logs/state.
- PR #39 (merged squash as `6f467c2`): dependency refresh (npm latest, Python backend, Impeccable 4.5.2 -> 4.13.20), Vite 8 `--bypass-lock` CI fix, and `UX-AUDIT-001` end-to-end CI computer-use UX audit.
- PR #38 (merged squash as `2712c88`): guided four-step hydrofoil design study, envelope CSV, HTML report + JSON manifest, lab handoff banner/preflight, task playbooks, upgraded README with six screenshots and 29 s walkthrough.
- PR #37 (merged squash as `1b0d18a`): verified 3D NACA 0012 hydrofoil case; default live solve; UI/docs/tests updated.
- PR #36 (merged squash as `7dae2da`): all 5 original commits (`1389f4d`, `7cc689e`, `eeaf206`, `3b0d77a`, `5310765`) plus `2e3881c` probe ordering and `9197ea5` retention e2e retry.
- CI run `51988725251`: build, e2e, deploy SUCCESS; live https://foil.cfd/ 200, `hydro-CV61yg_k.js` contains next-step guidance strings, `media/foil-cfd-ux-audit.mp4` 200; CI artifact `ux-audit-evidence` 4,892,751 B; local health online.

## Running state (leave up)

- Backend: `foil-cfd-site-backend` (`foil-cfd-site-backend:openfoam`) healthy; `127.0.0.1:8002`, `100.119.125.16:8002`; `solver_available:true`.
- Proxy: `serve_local.py` on `127.0.0.1:4174`; root `/` = 200, `/foil-cfd-site/` = 200, `/api/health` = 200.
- Tailscale Serve: `:8443` -> `127.0.0.1:4174`; root = 200, `/api/health` = 200.
- Chrome for Testing `159.0.8154.112`: pid `427742`, window `62914563`, profile `/tmp/foil-audit-chrome-profile-2`, CDP `127.0.0.1:9222`; launched with `--use-angle=swiftshader --enable-unsafe-swiftshader --ignore-gpu-blocklist`.
- `backend/jobs`: 35 entries (33 job dirs + `default-surface.vtp` + audit-run entries); resident OpenFOAM container rebuilt with pinned PyVista/VTK/NumPy.

## Verified

- Gates: typecheck, lint, build, 59 backend unittests, `source_guard.py` 0 findings, `npm audit` 0, bundle budget PASS; `npm outdated` empty; Impeccable 4.13.20 (project and user).
- Bundle: after @kitware/vtk.js 38.3.3, VTK `1,497,992` B raw / `401,320` B gzip; lab initial gzip `415,731` B; total JS gzip `876,573` B; limits `1,650,000 / 445,000 / 460,000 / 965,000`.
- Light backend: `/api/health` `solver_available:false`; synthetic job status `synthetic:true`; UI labels `Preview surface` / `Preview summary` / `preview job`.
- OpenFOAM `hydrofoil` (new default 3D case): 436 s, 62,815 pts / 56,463 cells, checkMesh OK, Cd `0.04053772`, Cl `0.22560633` at 300 iterations; evidence `docs/evidence/external-case-hydrofoil.json`, surface `574,972` B; local Chrome default case `hydrofoil`.
- OpenFOAM `naca0012`: UI `27,083` ms, API `24.0` s; `6642` pts / `6640` cells; analysis `source: openfoam`; surface `328,889` B; second concurrent POST `429`; restart persistence OK.
- OpenFOAM parametric `hydrofoil` job `5f2dc39d-a743-4e9a-b5a4-f5a712d3edeb`: 60 iterations, 64,160 cells, checkMesh OK, Cd `0.0519`, Cl `0.3834`, Aref `0.1288 m²`, surface 742,841 B; evidence `docs/evidence/parametric-hydrofoil-solve.json`.
- OpenFOAM structured 2D GCI (PR #50): 4000/10240/25200 cells, 1200 iterations, 955 s, all Mesh OK, y+ avg 124/86/58; Cd p=4.25/GCI 0.94%/asym 0.981; Cl p=3.19/GCI 0.29%/asym 1.004; **completed**; evidence `docs/evidence/hydrofoil-gci-structured-2d.json`; real UI screenshot `docs/evidence/screenshots/gci-structured-2d-real-ui.png`.
- OpenFOAM real GCI v6 (finer family 54/62/70 blocks, 1.3 mm first layer, kEpsilon): 123,696 / 178,646 / 250,033 cells, all Mesh OK, 80 iterations (2,001.7 s); coverage 99.89 / 99.69 / 99.64%, body y+ averages **269.5 / 263.7 / 276.7** (all <=300; local max 1815-2050), Cd 0.0468 / 0.0513 / 0.0374, Cl 0.3400 / 0.3301 / 0.3509 -> **inconclusive**; evidence `docs/evidence/hydrofoil-gci-real-v6.json`; UI screenshot `docs/evidence/screenshots/gci-v6-real-ui.png`.
- OpenFOAM real GCI v5 (0.0015 m first layer, ~99% prism coverage + kEpsilon): 44,314 / 72,921 / 123,514 cells, all Mesh OK, 100 iterations (1,013.6 s); `inconclusive` (Cd 0.0570/0.0595/0.0472, Cl 0.3256/0.1943/0.3451, both oscillatory); body y+ averages 341 / 330 / 314 (local max 2557-3459); evidence `docs/evidence/hydrofoil-gci-real-v5.json`; real UI verified in Chrome `docs/evidence/screenshots/gci-v5-real-ui.png`.
- OpenFOAM real GCI v4 (prism layers + kEpsilon): 42,074 / 72,515 / 119,516 cells, all Mesh OK, 100 iterations, 1,257.4 s; `inconclusive` (Cd monotonic p=5.33, GCI fine 20.7%, asymptotic ratio 0.808; Cl oscillatory); body y+ averages **176 / 97 / 81** (min/max 4-3749 / 1-2869 / 8-2497); evidence `docs/evidence/hydrofoil-gci-real-v4.json`. Prism layers attach on ~91% patch faces (relaxed skewness<=4, max skew 1.98/2.08/1.82, non-ortho 75.6/70.8/65.1).
- OpenFOAM real GCI v3 (kOmegaSST blended wall fields): 32,818 / 58,125 / 96,688 cells, all Mesh OK, 100 iterations (790.4 s); `inconclusive` (Cd non-bracketed, Cl oscillatory); body y+ min-max/avg 268-3751/1302, 249-2872/1027, 262-2562/877; evidence `docs/evidence/hydrofoil-gci-real-v3.json`. API yPlus integration re-run at 30 iterations (418 s) returned y_plus for all levels.
- OpenFOAM real GCI v1: 25,205 / 46,706 / 93,138 cells, all Mesh OK, 150 iterations (928 s); `inconclusive` (Cd order unbracketed, Cl oscillatory); evidence `docs/evidence/hydrofoil-gci-real.json`. GCI v2 (better-scaled): 71,699 / 108,974 / 165,556 cells, all Mesh OK, 120 iterations (1,562.5 s); still `inconclusive` (both fields oscillatory); evidence `docs/evidence/hydrofoil-gci-real-v2.json`. Light backend GCI returns labelled synthetic preview.
- OpenFOAM `building`: `804` s; `96,102` pts / `88,988` cells; `Cd 1.148018`, `Cl -0.018057`; matches `docs/evidence/external-case-building.json` (`building-complete.json`, `building-analysis.json`).
- Real-Chrome Playwright: `foil-audit-fixes` 6 passed (live root/base), static subset 10 passed, tailnet 2 passed.
- Root live load: title `FOIL.CFD`, badge `Live solver ready`, console errors `[]`.
- Live deploy: https://foil.cfd/ 200, title `FOIL.CFD`, asset `assets/main-BPVXjlYM.js`; local root 4174 and tailnet 8443 HTTP 200; `/api/health` OpenFOAM online; `media/foil-cfd-ux-audit.mp4` 200 (1,435,940 B).
- CI UX audit: `UX-AUDIT-001` passes in real Chrome with Intent guide, GCI preview, trade-study comparison and physics boundary screens; artifact `ux-audit-evidence` 5,046,831 B holds ten PNGs plus videos; `Diagnose backend on e2e failure` remains for future backend failures.
- Intent guide verified in real Chrome: Racing -> highest cavitation-safe speed; efficiency -> best non-cavitating L/D; solver-ready -> parametric case caveat; e-Foil + clear + screening report -> export recommendation; report and manifest contain deduced intent and lab Deliverable panel shows it.
- Trade study verified in real Chrome: Baseline e-foil + Larger chord saved, 2 rows, best markers, chart, CSV/HTML download contents; GCI panel shows synthetic preview, p=4.04, GCI 0.81%; parametric solve API test passed on light backend; `foil-study`+`foil-a11y` passed.
- Physics panel verified in real Chrome: free-surface clear, cavitation clear, structural fail on aluminium+3 mm then pass on carbon+4 mm+SF2, low-Re turbulent, unsteady caution k=0.049; JSON download schema `foil-physics-screens/1` verified.
- Known-good preserved: provenance labels, concurrency cap/429, restart persistence, 39 job entries, zero-error local load, `final-chrome-root.png`.

## Open / next

1. Light backend image exists (`foil-cfd-site-backend:light`) but is stopped; OpenFOAM is the resident backend.
2. Remaining heavy chunks: `r3f-vendor` ~`937` kB raw / `248` kB gzip; VTK `1.50` MB raw / `406` kB gzip (limits re-recorded in `scripts/bundle-budget.json`).
3. Host Chrome needs SwiftShader flags; without them WebGL shows the fallback panel.
4. Default compose retention is `FOIL_MAX_JOBS=32`, `FOIL_JOB_TTL_DAYS=7`; running with raised env currently (`FOIL_MAX_JOBS=10000`, `FOIL_JOB_TTL_DAYS=3650`) to avoid pruning history. Default plain restart can prune old jobs.
5. Study remaining: structured 2D NACA0012 section GCI passes Cd/Cl and is now regression-tested; 3D symmetry-span prototype timed out (level3 1800 s rc=124) and was reverted; 3D finite-span wing tips/3D GCI remain outstanding. Full multiphase cavitation/free-surface CFD, FEA/class certification, transition-resolved AUV solver and URANS racing dynamics remain out of scope beyond the screening indicators.

## Commands

```bash
# Health / URLs
curl -fsS http://127.0.0.1:8002/api/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4174/
curl -sS -o /dev/null -w '%{http_code}\n' https://ws24.taile17668.ts.net:8443/

# Restart resident backend with preservation env
cd /home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site
FOIL_MAX_JOBS=10000 FOIL_JOB_TTL_DAYS=3650 FOIL_MAX_CONCURRENT_SOLVES=1 \
  docker compose -f docker-compose.openfoam.yml restart backend

# Gates
npm run typecheck && npm run lint && npm run build
node scripts/check-bundle-budget.mjs
python3 -m unittest discover -s backend -p 'test_*.py'
```

## Verification

In plain terms: the structured 2D NACA0012 verification still passes (Cd/Cl GCI ok), the UI now tells users what that does and does not prove, and a regression test recomputes the evidence GCI. A 3D symmetry-span prototype timed out at level 3 and was reverted; finite-span 3D remains outstanding.

```text
2026-12-25T17:05:00Z
$ cd /home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site && npm run typecheck && npm run lint && npm run build && node scripts/check-bundle-budget.mjs && python3 -m unittest discover -s backend -p 'test_*.py'
exit=0
$ gh run view 51988725251 -R swipswaps/foil-cfd-site --json conclusion
exit=0
$ curl -fsSL -o /dev/null -w '%{http_code} %{size_download}' https://foil.cfd/media/foil-cfd-ux-audit.mp4
200 2116190
```

## What will fail

- Leaving PyVista 0.49.3 + VTK 9.7.3 + NumPy 2.2.6 in the light backend reproduces `malloc(): unaligned tcache chunk detected` under CI synthetic-job churn.
- Splitting the Playwright UX audit out of `Run advanced e2e` or removing `Upload CI UX audit artifacts` loses the video and screenshot evidence before the offline suite cleans `test-results`.
- Vite 8 preview without `--bypass-lock` fails the second e2e step when the first preview command lock survives its wrapper process.
- Treating the CI artifact as proof of an OpenFOAM solve will fail: CI runs the light backend; the fixed 3D case remains verified only by the host run recorded in `docs/evidence/external-case-hydrofoil.json`.
