# HANDOFF — foil.cfd geometry validation and Gateway X review (2026-12-05)

On-demand (tier 2). This is a state and queue record, not a transcript replay. Use it to resume the foil.cfd geometry unit and the Gateway X response review.

## Summary

PR #18 is merged into `main` at `065aa54`. The GitHub Pages build is live and contains the new geometry-inspection path. Host browser tests were green: 25 live-backend tests passed, the offline/static suite was 40 passed and 1 expected skip, and 13 Python tests passed. Jev Engineering Framework (JEF) is synced (`ahead=0`). The remaining review item is the updated Gateway X letter, not code.

## In plain terms

The geometry check is shipped: a person can upload a mesh file, the local backend checks whether it is a closed mesh, and the site shows the result when that backend is connected. The browser and Python tests are green, the pull request is merged, and the public site is updated. The only unfinished review item is the Gateway X letter, which needs a human read before it is sent.

## What will fail

- Claiming buildings or solar are code-compliant will fail: the app screens, but American Society of Civil Engineers / Structural Engineering Institute (ASCE/SEI) 7-22 and a licensed engineer still govern the design.
- Sending the letter with an unsupported claim will fail: the claim ledger marks “no paying customer” and “2D channel case” as open gaps.
- Reusing the chordwise pressure-coefficient chart for bluff bodies will fail: it assumes an airfoil-like upper and lower surface.
- Pushing JEF will fail as a no-op: it is synced, and the handoff is the only uncommitted change.

## Outstanding work and outstanding commitments

The work still outstanding is external-aero geometry and force parsing. The commitment still outstanding is the customer pilot and the capital to reach first revenue. Both are named in the letter.

## Review status

| Item | Measurement | Verdict |
|---|---|---|
| PR #18 | Merged into `main` as `065aa54c052f565c3e47c2c96c4877c731a35522` | done |
| Deployed site | <https://swipswaps.github.io/foil-cfd-site/>; fetched asset contains `Watertight` and `/api/geometry/inspect` | live |
| Live browser | 25 passed in 5.6 minutes on `ws24` | green |
| Offline browser | 40 passed, 1 expected skip, 0 failed in 9.1 minutes | green |
| Python geometry/backend tests | 13 passed | green |
| PR checks | 5 successful, 1 skipped (`deploy` is skipped on pull requests) | green |
| JEF repository (`/workspace`) | `main` ahead of `origin/main` by 0 | synced |
| Gateway X letter | Draft written to `foil-cfd-site/docs/GATEWAY-X-RESPONSE-2026-12-05.md` | needs human review and send |

Evidence from the host run:

- Live Playwright: `tests/e2e/foil-advanced.spec.ts` and `tests/e2e/foil-components.spec.ts`, `25 passed`.
- Offline Playwright: `foil-static`, `foil-ux`, `foil-offline`, `foil-components`, `foil-a11y`, `40 passed, 1 skipped`.
- Python: `13 tests in 0.038s` (`geometry_adapter` plus job retention).
- Bundle budget passed; total JavaScript (JS) gzip `880079 B / 960000 B`.
- Commit and PR: `cc63d97` pushed, PR #18 merged as `065aa54`, checks green.
- Logs on the host: `/tmp/foil-offline-build.log`, `/tmp/foil-offline-playwright.log`, `/tmp/foil-tailnet-e2e.log`.

## What landed

- Dependency-free stereolithography (STL) and Wavefront object (OBJ) geometry adapter: `backend/geometry_adapter.py`.
- Camera-ready fixture: `backend/fixtures/cube.stl`.
- The `/api/geometry/inspect` endpoint in `backend/main.py`, returning source checksum, units, bounds, dimensions, volume, watertightness, edge defects, and orientation.
- Sidebar validation after STL/OBJ upload: watertight status, triangle/vertex count, volume, and warnings.
- Python tests: `backend/test_geometry_adapter.py`.
- Browser tests: live-backend coverage in `tests/e2e/foil-advanced.spec.ts` and mocked coverage in `tests/e2e/foil-components.spec.ts`.
- CI: Python compile and unittest discovery, plus a live curl check of the geometry endpoint.
- Documentation: root documentation geometry section and test instructions.

## Open items, ranked by risk

### 1. Gateway X letter needs review, then send

The draft is at `foil-cfd-site/docs/GATEWAY-X-RESPONSE-2026-12-05.md`. It is written as an email plus a reviewer appendix. Do not send the appendix; it exists so the claims and citations can be checked. The letter must not claim:

- a paying customer,
- code compliance for buildings or solar,
- full three-dimensional (3D) external-aero validation,
- hosted compute as the business model.

### 2. External geometry is still the technical gap

The live solver still runs the bundled two-dimensional (2D) channel case. Buildings, solar arrays, tents, and vegetation are screening use cases, not implemented external-aero cases. The next code unit is:

1. Add external-aero case templates and `snappyHexMesh` geometry.
2. Add the OpenFOAM `forces` function object and parse `postProcessing/forces`.
3. Add a geometry kind and provenance model so the interface (UI) says “screening” versus “solver”.
4. Do not reuse the chordwise pressure-coefficient (Cp) chart for bluff bodies.

### 3. Standards boundary

Buildings and rooftop solar are governed by American Society of Civil Engineers / Structural Engineering Institute (ASCE/SEI) 7-22. The app can screen, but it cannot replace that standard or a licensed engineer. Tree and foliage drag is an empirical, species- and porosity-specific model, not a building-code claim.

### 4. JEF does not need a push

Before this handoff file was added, JEF `main` was synced with `origin/main` (`ahead=0`). The only JEF change is this uncommitted handoff document. Do not push JEF unless the operator asks or another JEF change is committed.

## Next action

Read and send the letter if its claims and tone are acceptable. Then implement the external-aero case before making broader marketing claims.

Verification for the next session:

```bash
cd /audit/foil-cfd-site
git status -sb
git log --oneline -4
python3 -m unittest discover -s backend -p 'test_*.py' -v
```

On the host, review the letter from:

```text
/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site/docs/GATEWAY-X-RESPONSE-2026-12-05.md
```

## Abbreviations

- 2D / 3D — two-dimensional / three-dimensional.
- API — Application Programming Interface.
- ASCE/SEI — American Society of Civil Engineers / Structural Engineering Institute.
- CAD — Computer-Aided Design.
- CFD — Computational Fluid Dynamics.
- CI — continuous integration.
- Cp — pressure coefficient.
- JEF — Jev Engineering Framework.
- JS — JavaScript.
- PR — pull request.
- STL — stereolithography mesh file format.
- UI — user interface.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-12-05-foil-geometry.md
8f5d134f752236e63f45a046363b711935d83b70 2026-12-09T23:04:12-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-12-05-foil-geometry.md
117
[2026-12-11T09:55:32-0500]   exit=0
