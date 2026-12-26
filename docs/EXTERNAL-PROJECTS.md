# External projects boundary (2026-12-24)

Plain terms: this repository is the OpenCode/DeepSeek/Jev harness. Several
sibling projects under `~/Documents` are wired into it as mounts, references,
migration inputs, or audit targets. They are **not** part of this codebase.
This note records which ones are actually coupled, how, and what will fail if
that coupling is assumed incorrectly.

Measured read-only on 2026-12-24 while the repo was at `f29d5f0` on
`feat/rtk-oss`. Live container `opencode-deepseek-web` is healthy.

## Front-loaded sudo stage (user terminal only)

`sudo -n true` fails in the agent shell (`sudo: a password is required`), but
`lsblk` and Docker are readable without sudo (owner is in the `docker` group).
Run these first in your own terminal; do not run migration `--apply` until the
serials below match.

```bash
lsblk -o NAME,SERIAL,MODEL,SIZE,TYPE,MOUNTPOINT
sudo smartctl -x /dev/sdb
python3 scripts/maintenance/f45-migration-preflight.py --plan
```

Safety rule: `scripts/maintenance/f45-migration-*.py` hard-code
`/dev/sdb3` as the Fedora 43 rollback disk. On 2026-12-24, `/dev/sdb` is the
Apple hard disk drive (HDD) clone destination `JD8002D8HV9LDD`, **not** the
original rollback source `ST1000LM035-1RK172_ZDE8XT6P`. Do not run `--apply`
against the clone while expecting the original ST1000 source. Power off
before reconnecting or swapping Universal Serial Bus (USB) disks; see
`README.md` recovery row.

## Direct wiring

| External item | Coupling | Evidence |
|---|---|---|
| `2282af3557819803/repo/production-local-rag` | Retrieval reference, mounted read-only at `/rag`; `references.rag` in `opencode.json:172-175`; `RAG_DIR` in `scripts/09-refresh-handoff.sh:23`, `scripts/incident-resolve.sh:23` | Git `main` clean at `118c0a3`; container mount present |
| `6af8cd4d-.../foil-cfd-site` | Audit/monitoring target at `/audit`; `FOIL_REPO` in `scripts/selfheal-monitor.sh:33-35`, `scripts/stack-diagnostics.py:45-47` | Git `main` clean at `b120285`; `bash scripts/audit-source.sh` PASS (75 files) |
| `c014e170dbcae936/repo/subvox-android` | Writable worktree at `/subvox`; notes read-only at `/subvox-notes`; in Fedora 45 (F45) migration manifest | Git `main` at `58f0bed`, **clean** (dirty tree disposed 2026-12-24: stash + patch backup, see below); `audit-source.sh` PASS on its 3 scanned Python/shell files (Kotlin is outside that scanner's include set) |
| `058b61d871e126f2/repo` | Minimal migrated dataset only (`repo/`, 0.86 GiB in `README.md:354`); F45 scripts `f45-migration-apply.py:8,36-37`, `f45-migration-review.py:35,47-49` | No `.git`; 44 `.gd` scripts; 612 megabytes of assets |
| `ObsidianVault` | Curated memory layer; read vault → dated handoff → database (`docs/HANDOFF-2026-12-24-closeout.md:62`) | Notes link back to `docs/HANDOFF-2026-12-23-system-evidence.md` |

## Verified details

### Mounts (live container)

`docker inspect opencode-deepseek-web` shows:

- `/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839 -> /audit (rw,z)`
- `/home/owner/Documents/2282af3557819803/repo/production-local-rag -> /rag (ro,z)`
- `/home/owner/Documents/c014e170dbcae936/repo/subvox-android -> /subvox (rw,z)`
- `/home/owner/Documents/c014e170dbcae936/notes -> /subvox-notes (ro,z)`

Host shell does not have `/rag`, `/audit`, or `/subvox`; those paths exist
only inside the container. Host checks must use the `~/Documents/...` paths.

### `058b...` stale audit corrected

`058b.../repo/audit_report.txt` is dated 2026-07-11 and claims
`scenes/main.tscn`, `scripts/SqliteDb.gd`, and related autoloads are missing.
Re-measured 2026-12-24: `scenes/main.tscn` (2026-08-02), `scripts/SqliteDb.gd`
(2026-08-03), `DatabaseGuard.gd`, `ResourceThrottle.gd`,
`PerformanceMonitor.gd`, `InputManager.gd`, `GameIntegrity.gd`, `audit.gd`,
the four checked autoloads, and `addons/godot-sqlite/gdsqlite.gdextension`
are present. One discrepancy remains: `scripts/forensic_hud.gd` is absent,
while `scenes/forensic_hud.gd` exists and `project.godot:38` references
`autoloads/forensic_panel.gd`. Do not cite the July audit as current state.

### Disk clone vs. Fedora 43 rollback disk

`6b268155-.../notes/preflight-20261219-090756.json`:

- Source: `ST1000LM035-1RK172_ZDE8XT6P`, resolved `/dev/sdb` on 2026-12-19.
- Destination: `APPLE HDD HTS541010A9E632_JD8002D8HV9LDD`, resolved `/dev/sdc`
  on 2026-12-19; capacity `1000204886016` bytes each.

The source matches the Fedora 43 USB root/home disk named in `README.md:979`
(Seagate `ST1000LM035` behind JMicron JMS578) and
`docs/HANDOFF-2026-12-20-ws24-root-home-migration.md` (`/dev/sdb3`, 930 GiB
Btrfs, Fedora 43 root/home). The destination is the clone destination; on
2026-12-24 it is currently `/dev/sdb` (`JD8002D8HV9LDD`, `/dev/sdb3` 929.9G).
`docs/HANDOFF-2026-12-21-f45-operational.md:20,67` recorded `/dev/sdb` absent
on 2026-12-21, so the clone destination has been reconnected since then.
Treat the clone as a copy of the rollback source, not as the named rollback
source in the F45 handoffs.

Closeout (2026-12-24): `f45-migration-preflight.py --apply --deep
--budget-gib 140` ran against the clone at `/dev/sdb3` and finished PASS;
report `/mnt/nvme/ws24-logs/f45-migration-preflight-deep-20261224T173012Z.md`
(`budget_status=PASS`, `included_without_documents_gib=69.39`, identical
candidate totals to the 2026-12-21 run on the ST1000 source, confirming clone
fidelity for the measured paths; `free_estimated_gib` fell 173.76 → 163.96
as the Fedora 45 SSD filled). Both mounts unmounted cleanly (`umount rc=0`;
`findmnt` empty afterwards). SMART on the clone destination (Apple HDD
`JD8002D8HV9LDD`): overall-health PASSED, 0 reallocated/pending/uncorrectable
sectors, 29 °C at read time, 7,728 power-on hours. Live watch telemetry via
`scripts/maintenance/watch-f43-preflight.sh`. Clone powered off afterwards
(`udisksctl power-off -b /dev/sdb` exit 0; `/dev/sdb` absent from `lsblk`),
restoring the Fedora 45 steady state recorded 2026-12-21.

### `subvox-android` dirty-tree assessment

Disposal (2026-12-24): the dirty tree (17 lines: 13 modified, 1 staged
deletion of `subvox-android.__quarantined__`, 3 untracked; 278 insertions,
68 deletions) was preserved then cleaned, reversibly. Backup at
`/mnt/nvme/ws24-logs/subvox-dispose-20261224/` (`tracked-vs-HEAD.patch`
sha256 `8e6073011b4a0e2550606be97fa86c0d34592f5a4763ceb6da33380cff9b7169`,
plus copies of the 3 untracked files and status/diffstat snapshots), then
`git stash push -u -m dispose-dirty-tree-20261224` (`stash@{0}`), generated
`scripts/__pycache__` removed, tree verified clean at `58f0bed`. Restore
with `git stash pop` in that repo when the work resumes. Its `README.txt`
limitations remain
authoritative for efficacy claims: phone inertial measurement unit (IMU)
measures the phone not the jaw; 20-take leave-one-out (LOO) accuracy 0.35 vs
majority 0.30, permutation p = 0.15; Vosk model not bundled; release
signing/application ID/software development kit (SDK) target are placeholders.

## Indirect or research-only items

- `403080c9...` (GitHub Pages provisioning notes): no reference from this
  repo. Applicable only as a pattern reference for static sibling sites such
  as `foil-cfd-site`. The script uses unpinned Action tags and is not
  compliant with this repo's pinning/audit posture; do not copy as-is.
- `kody-celld` notes: no reference from this repo. Potential future Model
  Context Protocol (MCP) server entry in `opencode.json` `mcp.servers`
  (`opencode.json:160-170` currently has only local `repo-tools`), but that
  requires operator secret/network decisions and preflight updates. Not
  integrated.
- `syn-hole` notes: no reference from this repo. Cloudflare Durable Objects /
  PartyServer architecture does not match this repo's single-host
  Docker/SQLite dashboard. Reference only.

## What will fail

- Moving any external repo without updating the compose override,
  `opencode.json` references, `RAG_DIR` defaults, and F45 migration manifest
  will break mounts or silently point at stale paths.
- Running F45 migration `--apply` while `/dev/sdb` is the `JD8002...` clone
  destination will mount the clone copy, not the original `ST1000...`
  rollback source named in the handoffs.
- Treating `/subvox` as reproducible will fail: the external work is stashed
  (`stash@{0}`), not committed; pop the stash or reapply the patch backup
  before building on it.
- Treating `058b.../audit_report.txt` as current will produce false missing-
  file findings.
- Treating the `403...` Pages script or Kody notes as installed capability
  will fail: neither is wired into this repo.

## Verification

```bash
docker inspect opencode-deepseek-web --format '{{range .Mounts}}{{.Source}} -> {{.Destination}} ({{.Mode}}){{"\n"}}{{end}}'
git -C /home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site status --short
git -C /home/owner/Documents/c014e170dbcae936/repo/subvox-android status --short
git -C /home/owner/Documents/2282af3557819803/repo/production-local-rag status --short
bash scripts/audit-source.sh /home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site
bash scripts/doc-budget.sh --fail
lsblk -o NAME,SERIAL,MODEL,SIZE,TYPE,MOUNTPOINT
```
