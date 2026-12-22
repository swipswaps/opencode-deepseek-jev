# Radio best practices and measured fixes — 2026-12-22

## Purpose

`scripts/radio-best-practices.py` turns existing radio telemetry into a
queryable SQLite evidence store instead of ad-hoc advice. It uses a **separate**
database at `data/observability/radio-best-practices.db` (runtime data, ignored
by git), so radio rules and before/after measurements do not mix with app
sessions or `observability.db`.

The database contains cited practices, measured lessons, rules, fix proposals,
snapshots, normalized observations, evaluations, findings, and fix logs. The
script **never applies fixes**: `--fix-plan` prints read-only checks and manual
apply/rollback commands with explicit risk and root requirements.

## Quick start

```bash
python3 scripts/radio-best-practices.py --self-test
python3 scripts/radio-best-practices.py --import \
  data/observability/backchannel.json \
  data/observability/mesh-soak-report.json --evaluate --label baseline
python3 scripts/radio-best-practices.py --report
python3 scripts/radio-best-practices.py --fix-plan
python3 scripts/radio-best-practices.py --practices
python3 scripts/radio-best-practices.py --lessons
```

After a change and fresh collection:

```bash
python3 scripts/radio-best-practices.py --import /tmp/new-backchannel.json --evaluate --label after
python3 scripts/radio-best-practices.py --compare 1 2 --json
python3 scripts/radio-best-practices.py --record-fix --fix-id FIX-B43-MIGRATE \
  --node Lighthouse --iface wlp2s0b1 --before 1 --after 2 \
  --outcome improved --note "24h post-check"
```

Accepted import shapes are auto-detected: `backchannel.json` (`links`),
`mesh-soak-report.json` (`nodes` + `totals`/`window`), and
`wifi-link-forensics.sh --json` (`driver` + `iface`). Re-importing the same
source/timestamp is idempotent.

## Data model

- `refs`, `practices`: cited external mechanisms and local evidence.
- `lessons`: measured outcomes, including the rejected b43 H1 experiment.
- `rules`: metric, operator, threshold, qualifiers, severity, message, fix.
- `fixes`: risk, reversibility, root requirement, plan, read-only dry-run,
  manual apply, verify, and rollback commands.
- `snapshots` / `observations`: normalized per-interface telemetry with raw
  JSON retained.
- `evaluations` / `findings`: rule results tied to observation IDs.
- `fix_log`: before/after evaluation IDs, outcome, note, and measured deltas.

## Rules seeded

| Rule | Trigger | Severity | Fix direction |
|---|---|---|---|
| `R-B43-BEACON` | b43/bcma and `beacon_loss >= 10` | high | fresh evidence, stage supported migration |
| `R-BEACON-GENERIC` | non-b43 and `beacon_loss >= 50` | high | aligned beacon/station evidence |
| `R-RETRY` | `retry_ratio >= 0.20` | high | diagnose contention/driver/coexistence |
| `R-POWERSAVE` | `power_save == on` | high | disable now, persist through NetworkManager |
| `R-SIGNAL-WEAK` | `signal_dbm <= -75`, excluding zd1211rw | medium | RF survey/placement/wired |
| `R-B43-LEGACY` | driver `b43` | info | keep a supported migration plan ready |
| `R-STALE-GUIDANCE` | guidance age `>= 3600 s` | medium | refresh status before trusting standby |
| `R-NO-PRIMARY` | node has no primary link up | high | plan role/standby repair |

`zd1211rw` is excluded from the dBm rule because its signal is an uncalibrated
0..100 quality value. `b43` is 2.4 GHz-only on BCM4331 in this fleet. Station
counters can reset on driver reload, so compare with aligned pre/post windows.

## Measured local lessons

- `B43-H1-REJECTED` (source:
  [BT-COEXISTENCE](BT-COEXISTENCE-2026-11-10.md)): Bluetooth off + `btcoex=0`
  + BSSID pin initially showed pre 184/post 1, but a later 24 h window had pre
  32/post 195 (~11.5/h). **H1 rejected**; test H2 (different 2.4 GHz AP), then
  H3/hardware path.
- `B43-SHORT-AB-INCONCLUSIVE`: a 20 s A/B showed zero beacon loss in all phases
  while ping loss drifted; use 24-48 h windows and account for reload resets.

Baseline evaluation of the current `backchannel.json` and
`mesh-soak-report.json` snapshots found six findings across nine observations:
three high (Lighthouse b43 beacon loss 2605, b43 retry ratio ~0.51, and
Lighthouse zd1211rw beacon loss 179), two medium (stale backchannel guidance
for Lighthouse and ws24), and one info (legacy b43). These are evidence-backed
conditions, not authorization to apply a fix automatically.

## Fix safety

`FIX-B43-MIGRATE`, `FIX-POWERSAVE-OFF`, `FIX-RF-SITE`,
`FIX-REFRESH-BACKCHANNEL`, and `FIX-ROLE-RECONCILE` include read-only plan or
dry-run commands, an explicit manual apply step, verification, and rollback.
`FIX-BEACON-DIAG` and `FIX-RETRY-DIAG` are read-only. Live backchannel arming
requires owner approval and a spare interface; b43 migration requires a
maintenance window and has guarded rollback.

## References

External references in the DB explain general mechanisms (kernel station
counters, power management, NetworkManager profile/powersave settings, and
wpa_supplicant events). Local files are the authority for this fleet:

- [BT-COEXISTENCE-2026-11-10.md](BT-COEXISTENCE-2026-11-10.md)
- [AUDIT-TRIAGE-2026-11-10.md](AUDIT-TRIAGE-2026-11-10.md)
- `scripts/wifi-link-forensics.sh`, `scripts/beacon-watch.sh`,
  `scripts/wifi-durable-fix.sh`, `scripts/maintenance/wifi-backchannel.py`,
  `scripts/maintenance/radio-link-model.py`,
  `scripts/maintenance/radio-calibrate.py`, and
  `scripts/maintenance/wifi-reconcile.py`.
