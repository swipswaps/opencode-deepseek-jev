#!/usr/bin/env python3
"""radio-best-practices.py — evidence-backed Wi-Fi/RF rules, fixes, and deltas.

Separate SQLite store (default data/observability/radio-best-practices.db):
  references, practices, fixes, rules, lessons, snapshots, observations,
  evaluations, evaluation_observations, findings, fix_log.

Design rules:
  * Observations are normalized from existing telemetry (backchannel.json,
    mesh-soak-report.json, wifi-link-forensics JSON) and keyed by snapshot.
  * Rules are data in SQLite, not hard-coded branches. Qualifiers and numeric
    thresholds are visible in the DB and printed with each finding.
  * Fix plans are proposals only. This tool never applies, restarts, or runs a
    destructive/radio-changing command. Commands include read-only dry-runs
    and explicit manual apply/rollback steps for a human/operator.
  * Every finding cites a practice with local evidence and external refs.
  * Before/after uses evaluation IDs and stores measured metric deltas; it
    does not infer causation from a single post-fix sample.

Usage:
  python3 scripts/radio-best-practices.py --init
  python3 scripts/radio-best-practices.py --import data/observability/backchannel.json \
      data/observability/mesh-soak-report.json --evaluate --report
  python3 scripts/radio-best-practices.py --report --json
  python3 scripts/radio-best-practices.py --fix-plan
  python3 scripts/radio-best-practices.py --compare 1 2 --json
  python3 scripts/radio-best-practices.py --record-fix --fix-id FIX-B43-MIGRATE \
      --node Lighthouse --iface wlp2s0b1 --before 1 --after 2 \
      --outcome improved --note "24h post-check"
  python3 scripts/radio-best-practices.py --practices
  python3 scripts/radio-best-practices.py --lessons
  python3 scripts/radio-best-practices.py --self-test

Exit: 0 ok, 1 failure/no data, 2 usage.
"""
import argparse
import json
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "observability" / "radio-best-practices.db"
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS refs (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  publisher TEXT NOT NULL,
  url TEXT NOT NULL,
  scope TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS practices (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  recommendation TEXT NOT NULL,
  rationale TEXT NOT NULL,
  ref_ids TEXT NOT NULL,
  local_evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fixes (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  risk TEXT NOT NULL,
  reversible INTEGER NOT NULL,
  requires_root INTEGER NOT NULL,
  automation TEXT NOT NULL,
  plan TEXT NOT NULL,
  dry_run TEXT NOT NULL,
  apply_manual TEXT NOT NULL,
  verify TEXT NOT NULL,
  rollback TEXT NOT NULL,
  note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
  id TEXT PRIMARY KEY,
  practice_id TEXT NOT NULL,
  fix_id TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'observation',
  metric TEXT NOT NULL,
  operator TEXT NOT NULL,
  value TEXT NOT NULL,
  qualifiers_json TEXT NOT NULL DEFAULT '{}',
  severity TEXT NOT NULL,
  message TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS lessons (
  id TEXT PRIMARY KEY,
  observed_at TEXT NOT NULL,
  node TEXT NOT NULL,
  driver TEXT NOT NULL,
  intervention TEXT NOT NULL,
  outcome TEXT NOT NULL,
  decision TEXT NOT NULL,
  metrics_json TEXT NOT NULL,
  source TEXT NOT NULL,
  note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  collected_at TEXT NOT NULL,
  collected_epoch REAL,
  label TEXT NOT NULL DEFAULT '',
  imported_at TEXT NOT NULL,
  UNIQUE(source, collected_at, label)
);
CREATE TABLE IF NOT EXISTS observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_id INTEGER NOT NULL,
  node TEXT NOT NULL,
  iface TEXT NOT NULL,
  driver TEXT,
  role TEXT,
  is_primary INTEGER,
  operstate TEXT,
  signal_dbm REAL,
  retry_ratio REAL,
  beacon_loss REAL,
  power_save TEXT,
  usb_id TEXT,
  firmware TEXT,
  tx_failed INTEGER,
  rx_dropped INTEGER,
  tx_dropped INTEGER,
  guidance_action TEXT,
  guidance_age_s REAL,
  guidance_stale INTEGER,
  flags_json TEXT NOT NULL DEFAULT '[]',
  raw_json TEXT NOT NULL,
  UNIQUE(snapshot_id, node, iface, driver)
);
CREATE TABLE IF NOT EXISTS evaluations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluation_observations (
  evaluation_id INTEGER NOT NULL,
  observation_id INTEGER NOT NULL,
  PRIMARY KEY(evaluation_id, observation_id)
);
CREATE TABLE IF NOT EXISTS findings (
  evaluation_id INTEGER NOT NULL,
  rule_id TEXT NOT NULL,
  observation_id INTEGER,
  node TEXT NOT NULL,
  iface TEXT NOT NULL,
  driver TEXT,
  metric TEXT NOT NULL,
  value TEXT NOT NULL,
  threshold TEXT NOT NULL,
  severity TEXT NOT NULL,
  message TEXT NOT NULL,
  PRIMARY KEY(evaluation_id, rule_id, node, iface)
);
CREATE TABLE IF NOT EXISTS fix_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  logged_at TEXT NOT NULL,
  node TEXT NOT NULL,
  iface TEXT NOT NULL,
  fix_id TEXT NOT NULL,
  before_eval INTEGER NOT NULL,
  after_eval INTEGER NOT NULL,
  outcome TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  delta_json TEXT NOT NULL
);
"""

REFS = [
    ("REF-KERNEL-CFG80211", "Linux kernel 802.11 configuration and station statistics",
     "Linux kernel documentation", "https://docs.kernel.org/networking/cfg80211.html",
     "Station counters such as beacon loss, retries, and signal are driver-reported and may reset on reload."),
    ("REF-KERNEL-PM", "Runtime power management",
     "Linux kernel documentation", "https://docs.kernel.org/power/runtime_pm.html",
     "USB/radio runtime suspend can add latency or drop traffic if an adapter or driver is not latency-safe."),
    ("REF-NM-WIRELESS", "NetworkManager 802-11-wireless settings",
     "NetworkManager project", "https://networkmanager.dev/docs/api/latest/settings-802-11-wireless.html",
     "Connection profile controls include powersave, BSSID pinning, band, MAC identity, and route metrics."),
    ("REF-NM-CONF", "NetworkManager.conf configuration",
     "NetworkManager project", "https://networkmanager.dev/docs/api/latest/NetworkManager.conf.html",
     "Global Wi-Fi powersave policy belongs in a NetworkManager drop-in when it must survive reboots."),
    ("REF-WPA-SUPPLICANT", "wpa_supplicant README and event/control interface",
     "hostap/wpa_supplicant", "https://w1.fi/cgit/hostap/plain/wpa_supplicant/README",
     "BEACON-LOSS, deauth, and association events are supplicant-visible link-health evidence."),
    ("REF-LOCAL-BT", "Bluetooth coexistence and the b43 beacon-loss hypothesis",
     "This repository", "docs/BT-COEXISTENCE-2026-11-10.md",
     "Local measurements: H1 reduced a short post sample, then follow-up 24 h showed 195 post vs 32 pre; H1 rejected."),
    ("REF-LOCAL-TRIAGE", "Audit triage: B43-1 and TUNNEL-1",
     "This repository", "docs/AUDIT-TRIAGE-2026-11-10.md",
     "Local diagnosis and next actions for b43 beacon loss, tunnel flaps, and link recovery evidence."),
    ("REF-LOCAL-FORENSICS", "wifi-link-forensics.sh",
     "This repository", "scripts/wifi-link-forensics.sh",
     "Read-only RF/interface/counter collector with --json, --fix --dry-run, and offline self-test."),
    ("REF-LOCAL-BEACON", "beacon-watch.sh",
     "This repository", "scripts/beacon-watch.sh",
     "Splits BEACON-LOSS around an intervention timestamp so pre history is not mistaken for post evidence."),
    ("REF-LOCAL-DURABLE", "wifi-durable-fix.sh",
     "This repository", "scripts/wifi-durable-fix.sh",
     "Guarded wl migration with read-only --check/--plan and automatic rollback path."),
    ("REF-LOCAL-MODEL", "radio-link-model.py",
     "This repository", "scripts/maintenance/radio-link-model.py",
     "zd1211rw reports an uncalibrated 0..100 quality value, not absolute dBm; do not compare it as RSSI."),
    ("REF-LOCAL-CAL", "radio-calibrate.py",
     "This repository", "scripts/maintenance/radio-calibrate.py",
     "Attempts external calibration across radios; refuses to invent absolute RSSI when underdetermined."),
    ("REF-LOCAL-BACKCHANNEL", "wifi-backchannel.py",
     "This repository", "scripts/maintenance/wifi-backchannel.py",
     "Isolated no-NAT management subnet with encrypted envelopes and reversible role swap."),
    ("REF-LOCAL-RECONCILE", "wifi-reconcile.py and wifi-role-fix.sh",
     "This repository", "scripts/maintenance/wifi-reconcile.py",
     "Profiles bound by permanent MAC and ranked metrics; role repair has plan/apply/revert paths."),
]

PRACTICES = [
    ("BP-BEACON-FIRST",
     "Treat repeated beacon loss as a link-health failure, not a nuisance",
     "measurement",
     "Measure BEACON-LOSS and station counters over 24-48 h before and after any RF change; split windows at the intervention timestamp and record counter resets.",
     "Intermittent beacon loss is the earliest reliable symptom of coexistence, channel, firmware, or AP faults; a single short sample can miss it or mistake old history for a post-fix result.",
     ["REF-WPA-SUPPLICANT", "REF-KERNEL-CFG80211", "REF-LOCAL-BEACON", "REF-LOCAL-TRIAGE"],
     "docs/BT-COEXISTENCE-2026-11-10.md: 24 h total 185 (pre 184/post 1) then follow-up 24 h showed pre 32/post 195; short samples were misleading."),
    ("BP-STOP-B43-TUNING",
     "Stop repeating rejected b43 coexistence tuning; stage a supported path",
     "architecture",
     "On BCM4331/b43, do not repeat H1 (Bluetooth off + btcoex=0 + BSSID pin) as if it were unproven; keep monitoring, verify the available AP alternative, and prepare the guarded wl or USB/Ethernet migration with rollback.",
     "Local follow-up rejected H1. Continuing to tune a legacy reverse-engineered driver delays movement to a supported driver or wired path.",
     ["REF-LOCAL-BT", "REF-LOCAL-TRIAGE", "REF-LOCAL-DURABLE"],
     "docs/BT-COEXISTENCE-2026-11-10.md#9: post 195 vs pre 32, post ~11.5/h, H1 rejected; next H2 AP, then H3/hardware."),
    ("BP-RETRY-BUDGET",
     "Keep retry ratio on critical links below 20%",
     "threshold",
     "When retry_ratio is at or above 0.20, cross-check beacon loss, signal, channel contention, and driver state before changing configuration; treat sustained retries as degraded service.",
     "High retries indicate collisions, weak modulation, coexistence, or driver/AP instability; retrying hides loss as latency and queuing.",
     ["REF-KERNEL-CFG80211", "REF-WPA-SUPPLICANT"],
     "data/observability/backchannel.json: Lighthouse b43 retry_ratio 0.4996 with beacon_loss 2605; mesh-soak similarly flags 49.7%."),
    ("BP-DISABLE-POWERSAVE",
     "Disable Wi-Fi powersave on always-on or latency-sensitive links",
     "configuration",
     "Verify powersave is off at runtime and persist wifi.powersave=2 through a NetworkManager drop-in; re-check after NetworkManager reload or reboot.",
     "Driver powersave can add wake latency or drop frames; a runtime-only fix is lost after reconnect or reboot.",
     ["REF-NM-WIRELESS", "REF-NM-CONF", "REF-KERNEL-PM"],
     "scripts/wifi-link-forensics.sh recommends and dry-runs powersave-off; docs/BT-COEXISTENCE-2026-11-10.md keeps powersave off."),
    ("BP-SIGNAL-FLOOR",
     "Do not treat a real signal reading below -75 dBm as healthy for a critical link",
     "threshold",
     "Improve placement, antenna, channel, or move to wired when a calibrated dBm reading stays at or below -75 dBm; never compare zd1211rw quality values as if they were dBm.",
     "Low SNR increases retries and rate drops; uncalibrated quality scales create false confidence or false alarms.",
     ["REF-LOCAL-MODEL", "REF-LOCAL-CAL", "REF-KERNEL-CFG80211"],
     "scripts/maintenance/radio-link-model.py and radio-calibrate.py document the zd1211rw 0..100 quality caveat."),
    ("BP-DRIVER-HONESTY",
     "Record driver and band limits instead of assuming capability",
     "architecture",
     "Treat b43/BCM4331 as 2.4 GHz-only legacy hardware and zd1211rw signal as uncalibrated quality; prefer known-supported drivers/hardware and verify supported bands before planning a channel change.",
     "False 5 GHz assumptions or invented RSSI produce invalid comparisons and bad AP-selection decisions.",
     ["REF-LOCAL-BT", "REF-LOCAL-MODEL", "REF-LOCAL-CAL"],
     "docs/BT-COEXISTENCE-2026-11-10.md records b43 5 GHz unsupported and firmware 666.2; radio-link-model.py records zd1211rw quality semantics."),
    ("BP-ENCRYPT-ISOLATED-BACKCHANNEL",
     "Keep the management backchannel isolated and encrypted with no default route",
     "security",
     "Use a separate AP/subnet with no NAT or Internet sharing, client isolation, WPA2-CCMP, and authenticated application/TLS encryption; verify cleanup and primary restoration.",
     "A spare-radio recovery path must not become an unauthenticated bridge into the primary network or Internet.",
     ["REF-LOCAL-BACKCHANNEL"],
     "scripts/maintenance/wifi-backchannel.py: 10.42.78.0/24, no NAT/default route, ap-isolation, AES-CBC+HMAC envelopes, optional TLS 1.3."),
    ("BP-MEASURE-LONG-WINDOW",
     "Use long observation windows for intermittent RF faults",
     "measurement",
     "Do not accept a 20 s A/B or one quiet hour as proof; use at least 24 h, ideally 48 h, and account for driver reload counter reset and AP-side drift.",
     "RF faults are bursty; short windows have low power and commonly produce false conclusions.",
     ["REF-LOCAL-BT", "REF-LOCAL-BEACON"],
     "docs/BT-COEXISTENCE-2026-11-10.md: 20 s A/B inconclusive; 24-48 h required; reload confounds counters."),
    ("BP-FRESH-GUIDANCE",
     "Never act on stale guidance as if it were current telemetry",
     "observability",
     "When guidance age exceeds one hour, collect fresh backchannel/forensics status before failover or fix; do not let stale standby advice hide new RF degradation.",
     "Guidance derived from an old peer snapshot can recommend standby while the primary path has since degraded.",
     ["REF-LOCAL-FORENSICS", "REF-LOCAL-BACKCHANNEL"],
     "data/observability/backchannel.json: guidance age_s 17183-17184 with stale=true for Lighthouse/ws24."),
    ("BP-PRIMARY-REQUIRED",
     "Every node needs at least one live primary path",
     "availability",
     "If no primary link is up for a node, verify routes/DNS and use the role-repair plan before changing profiles; keep the encrypted backchannel as standby, not the normal data path.",
     "A node with only a standby/down interface cannot reach peers or receive recovery guidance.",
     ["REF-LOCAL-RECONCILE", "REF-LOCAL-BACKCHANNEL"],
     "scripts/maintenance/wifi-role-fix.sh and wifi-reconcile.py expose plan/apply/revert and distinct route metrics."),
    ("BP-DETERMINISTIC-METRICS",
     "Give each Wi-Fi path a distinct route metric and bind profiles by adapter identity",
     "configuration",
     "Assign primary the lower metric and standby/backchannel a higher metric; bind NetworkManager profiles by permanent MAC rather than transient interface name.",
     "Equal metrics can create multiple default routes or flapping, and name-based binding breaks when USB adapters re-enumerate.",
     ["REF-NM-WIRELESS", "REF-LOCAL-RECONCILE"],
     "scripts/maintenance/wifi-reconcile.py documents MAC binding and metric base + step * rank."),
    ("BP-USB-POWER",
     "Do not let USB Wi-Fi adapters be sacrificed to aggressive runtime suspend",
     "configuration",
     "Check usb_authorized and link recovery after idle; disable autosuspend for the adapter/port when latency matters and keep a recovery path.",
     "USB runtime power management can stall or reset adapters that are expected to stay associated.",
     ["REF-KERNEL-PM", "REF-LOCAL-RECONCILE"],
     "scripts/wifi-link-forensics.sh records usb_id/usb_authorized; scripts/maintenance/wifi-usb-recover.sh exists for adapter recovery."),
    ("BP-VALIDATE-FIX-ROLLBACK",
     "Every RF change needs a reversible plan and before/after evidence",
     "operations",
     "Prefer --check/--plan/--dry-run; require explicit operator action for writes/reboots; record before/after evaluation IDs with outcomes and roll back on failure.",
     "Radio changes can drop the very link used to manage the host; guarded rollback and measured deltas prevent unverifiable tuning.",
     ["REF-LOCAL-DURABLE", "REF-LOCAL-TRIAGE"],
     "docs/BT-COEXISTENCE-2026-11-10.md documents one-command rollback and detached guarded reload."),
]

FIXES = [
    ("FIX-B43-MIGRATE",
     "Stage guided b43 -> wl migration or supported USB/Ethernet after fresh evidence",
     "high", 1, 1, "manual",
     "python3 scripts/radio-best-practices.py --report\n./scripts/wifi-link-forensics.sh --json --since 24\n./scripts/beacon-watch.sh --hours 24 --intervention ~/.local/state/b43-tune.applied --json\n./scripts/wifi-durable-fix.sh --check\n./scripts/wifi-durable-fix.sh --plan",
     "./scripts/wifi-durable-fix.sh --check --json",
     "sudo ./scripts/wifi-durable-fix.sh --apply --yes",
     "./scripts/wifi-link-forensics.sh --json --since 24; re-run --import/--evaluate/--compare",
     "sudo ./scripts/wifi-durable-fix.sh --rollback --yes",
     "Migration installs packages and schedules a reboot with guarded auto-rollback. Requires root and a maintenance window; the BP tool never runs it. Prefer wired USB/Ethernet if wl is not viable."),
    ("FIX-BEACON-DIAG",
     "Collect aligned beacon and station evidence before changing RF settings",
     "low", 1, 0, "read-only",
     "./scripts/beacon-watch.sh --hours 24 --intervention ~/.local/state/b43-tune.applied --json\n./scripts/wifi-link-forensics.sh --json --since 24",
     "./scripts/beacon-watch.sh --hours 24 --intervention ~/.local/state/b43-tune.applied --json",
     "No write step; collect 24-48 h evidence and compare evaluations.",
     "Re-import fresh JSON, run --evaluate and --compare BEFORE AFTER.",
     "No rollback needed (read-only).",
     "Prefer read-only collection; do not rerun a rejected coexistence intervention."),
    ("FIX-RETRY-DIAG",
     "Diagnose sustained retry/beacon degradation without guessing",
     "low", 1, 0, "read-only",
     "./scripts/wifi-link-forensics.sh --json --since 24\npython3 scripts/maintenance/radio-link-model.py --self-test",
     "./scripts/wifi-link-forensics.sh --json --since 24",
     "No write step; collect evidence and select a reversible plan.",
     "Fetch fresh telemetry and compare metric deltas and findings.",
     "No rollback needed (read-only).",
     "Cross-check AP contention, coexistence, power save, and driver state before changing BSSID/channel."),
    ("FIX-POWERSAVE-OFF",
     "Disable Wi-Fi powersave at runtime and persist it through NetworkManager",
     "medium", 1, 1, "manual",
     "./scripts/wifi-link-forensics.sh --iface IFACE\n./scripts/wifi-link-forensics.sh --iface IFACE --fix --dry-run",
     "./scripts/wifi-link-forensics.sh --iface IFACE --fix --dry-run",
     "./scripts/wifi-link-forensics.sh --iface IFACE --fix",
     "iw dev IFACE get power_save; re-import fresh JSON and evaluate",
     "iw dev IFACE set power_save on; remove /etc/NetworkManager/conf.d/99-wifi-powersave-off.conf and reload NetworkManager",
     "Runtime change is immediate; persistence rewrites a NM drop-in. Requires root; some drivers ignore powersave requests."),
    ("FIX-RF-SITE",
     "Improve RF path: placement, antenna, non-overlapping 2.4 GHz channel, or wired",
     "medium", 1, 1, "manual",
     "python3 scripts/maintenance/radio-calibrate.py --json\n./scripts/wifi-link-forensics.sh --json --since 24",
     "python3 scripts/maintenance/radio-calibrate.py --json",
     "After an RF survey, relocate the AP/client, adjust antenna, or select a measured better AP/channel manually; do not command a blind channel hop.",
     "Repeat calibrated survey and compare signal/retry/beacon metrics over 24 h.",
     "Restore previous AP placement/channel profile; keep a wired or encrypted standby path while changing RF.",
     "Never treat zd1211rw quality values as dBm. Calibration needs a reference radio; otherwise report relative quality only."),
    ("FIX-REFRESH-BACKCHANNEL",
     "Refresh stale backchannel guidance before trusting a standby decision",
     "medium", 1, 0, "manual",
     "python3 scripts/maintenance/wifi-backchannel.py --status\npython3 scripts/maintenance/backchannel-e2e.py --print-iface",
     "python3 scripts/maintenance/wifi-backchannel.py --status",
     "If a live bounded e2e is explicitly approved and a spare iface exists: python3 scripts/maintenance/backchannel-e2e.py --arm --hold-seconds 120",
     "python3 scripts/maintenance/wifi-backchannel.py --status; re-import backchannel JSON and evaluate",
     "Bounded hold cleans up; stop-host/leave restores the previous role profile.",
     "Do not arm a live AP/e2e automatically; it needs sudo and owner approval. No spare interface means defer and investigate adapter availability."),
    ("FIX-ROLE-RECONCILE",
     "Repair missing primary path with a planned role/standby change",
     "high", 1, 1, "manual",
     "bash scripts/maintenance/wifi-role-fix.sh --plan\npython3 scripts/maintenance/wifi-reconcile.py --plan",
     "bash scripts/maintenance/wifi-role-fix.sh --plan",
     "sudo bash scripts/maintenance/wifi-role-fix.sh --apply",
     "Verify a primary link is up and routes/DNS work; re-import forensics and evaluate",
     "sudo bash scripts/maintenance/wifi-role-fix.sh --revert",
     "Role changes can drop connectivity; plan first and keep console/physical access. Prefer wifi-reconcile --plan for metric/profile checks."),
]

RULES = [
    ("R-B43-BEACON", "BP-STOP-B43-TUNING", "FIX-B43-MIGRATE", "observation",
     "beacon_loss", ">=", "10", {"driver_prefix": ["b43", "bcma"]}, "high",
     "beacon_loss={value} on legacy {driver} link {node}/{iface}: H1 tuning was rejected; collect fresh 24-48 h evidence and stage a supported path"),
    ("R-BEACON-GENERIC", "BP-BEACON-FIRST", "FIX-BEACON-DIAG", "observation",
     "beacon_loss", ">=", "50", {"driver_not_prefix": ["b43", "bcma"]}, "high",
     "beacon_loss={value} on {node}/{iface} ({driver}): repeated beacon loss needs aligned evidence before any RF change"),
    ("R-RETRY", "BP-RETRY-BUDGET", "FIX-RETRY-DIAG", "observation",
     "retry_ratio", ">=", "0.20", {}, "high",
     "retry_ratio={value} on {node}/{iface} ({driver}) exceeds 0.20: diagnose contention/coexistence/driver evidence"),
    ("R-POWERSAVE", "BP-DISABLE-POWERSAVE", "FIX-POWERSAVE-OFF", "observation",
     "power_save", "==", "on", {}, "high",
     "powersave is on for {node}/{iface}: disable at runtime and persist via NetworkManager"),
    ("R-SIGNAL-WEAK", "BP-SIGNAL-FLOOR", "FIX-RF-SITE", "observation",
     "signal_dbm", "<=", "-75", {"driver_not_in": ["zd1211rw"]}, "medium",
     "signal_dbm={value} on {node}/{iface} ({driver}) is at or below -75 dBm: improve RF path or move to wired"),
    ("R-B43-LEGACY", "BP-DRIVER-HONESTY", "FIX-B43-MIGRATE", "observation",
     "driver", "==", "b43", {}, "info",
     "{node}/{iface} uses legacy b43 (2.4 GHz-only, reverse-engineered): keep a supported migration plan ready"),
    ("R-STALE-GUIDANCE", "BP-FRESH-GUIDANCE", "FIX-REFRESH-BACKCHANNEL", "observation",
     "guidance_age_s", ">=", "3600", {}, "medium",
     "backchannel guidance for {node} is stale ({value}s old): refresh status before trusting standby advice"),
    ("R-NO-PRIMARY", "BP-PRIMARY-REQUIRED", "FIX-ROLE-RECONCILE", "node_primary",
     "primary_up", "==", "1", {}, "high",
     "node {node} has no primary link up: plan role/standby repair and verify routes/DNS"),
]

LESSONS = [
    ("B43-H1-REJECTED", "2026-11-11T11:22:00-05:00", "Lighthouse", "b43",
     "Bluetooth radio off + b43 btcoex=0 + BSSID pin + powersave off",
     "rejected",
     "Do not repeat H1. Test H2 (different 2.4 GHz AP); if H2 fails, H3/hardware: supported USB Wi-Fi or Ethernet via guarded migration.",
     {"initial_24h_window": {"pre": 184, "post": 1, "post_window_h": 2.5},
      "followup_24h_window": {"pre": 32, "post": 195, "post_rate_per_h": 11.5}},
     "docs/BT-COEXISTENCE-2026-11-10.md#9",
     "The quiet first post sample was not proof: a later 24 h window had clustered post events and rejected H1."),
    ("B43-SHORT-AB-INCONCLUSIVE", "2026-11-10T18:20:14-05:00", "Lighthouse", "b43",
     "20 s A/B/A Bluetooth-on/off benchmark before intervention",
     "inconclusive",
     "Use 24-48 h windows; account for driver reload resetting counters and AP-side drift.",
     {"beacon_loss_all_phases": 0, "ping_loss_percent": [5, 10, 15]},
     "docs/BT-COEXISTENCE-2026-11-10.md#4",
     "Short RF A/B samples have low power for intermittent beacon loss."),
]


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_epoch(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def as_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def as_int(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def driver_matches(obs, qualifiers):
    for key, expected in qualifiers.items():
        values = expected if isinstance(expected, list) else [expected]
        values = [str(x) for x in values]
        if key.endswith("_not_prefix"):
            field = key[:-11]
            val = str(obs.get(field) or "")
            if any(val.startswith(prefix) for prefix in values):
                return False
        elif key.endswith("_prefix"):
            field = key[:-7]
            val = str(obs.get(field) or "")
            if not any(val.startswith(prefix) for prefix in values):
                return False
        elif key.endswith("_not_in"):
            field = key[:-7]
            if str(obs.get(field)) in values:
                return False
        elif key.endswith("_in"):
            field = key[:-3]
            if str(obs.get(field)) not in values:
                return False
        else:
            if str(obs.get(key)) != values[0]:
                return False
    return True


def condition_matches(value, operator, threshold):
    if value is None:
        return False
    if operator in (">=", "<=", ">", "<"):
        left = as_float(value)
        right = as_float(threshold)
        if left is None or right is None:
            return False
        return {
            ">=": left >= right,
            "<=": left <= right,
            ">": left > right,
            "<": left < right,
        }[operator]
    if operator == "contains":
        if isinstance(value, list):
            return str(threshold) in [str(x) for x in value]
        return str(threshold) in str(value)
    if operator == "not_contains":
        if isinstance(value, list):
            return str(threshold) not in [str(x) for x in value]
        return str(threshold) not in str(value)
    if operator == "==":
        return str(value).strip().lower() == str(threshold).strip().lower()
    if operator == "!=":
        return str(value).strip().lower() != str(threshold).strip().lower()
    return False


def connect(db_path):
    path = Path(db_path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    seed(conn)
    conn.commit()
    return conn


def seed(conn):
    with conn:
        conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','1')")
        conn.executemany(
            "INSERT OR IGNORE INTO refs(id,title,publisher,url,scope) VALUES(?,?,?,?,?)",
            REFS,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO practices(id,title,category,recommendation,rationale,ref_ids,local_evidence) VALUES(?,?,?,?,?,?,?)",
            [(pid, title, cat, rec, why, json.dumps(refs), ev)
             for pid, title, cat, rec, why, refs, ev in PRACTICES],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO fixes(id,title,risk,reversible,requires_root,automation,plan,dry_run,apply_manual,verify,rollback,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            FIXES,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO rules(id,practice_id,fix_id,scope,metric,operator,value,qualifiers_json,severity,message,enabled) VALUES(?,?,?,?,?,?,?,?,?,?,1)",
            [(rid, pid, fid, scope, metric, op, val, json.dumps(qual), sev, msg)
             for rid, pid, fid, scope, metric, op, val, qual, sev, msg in RULES],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO lessons(id,observed_at,node,driver,intervention,outcome,decision,metrics_json,source,note) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(lid, ts, node, drv, iv, out, dec, json.dumps(metrics), src, note)
             for lid, ts, node, drv, iv, out, dec, metrics, src, note in LESSONS],
        )


def detect_source(data):
    if not isinstance(data, dict):
        raise ValueError("top-level JSON must be an object")
    if isinstance(data.get("links"), list):
        return "backchannel"
    if isinstance(data.get("nodes"), list) and ("totals" in data or "window" in data):
        return "mesh-soak"
    if "driver" in data and "iface" in data and (
        "beacon_loss" in data or "verdicts" in data or "powersave" in data
    ):
        return "wifi-link-forensics"
    raise ValueError("cannot detect telemetry shape (expected backchannel, mesh-soak, or wifi-link-forensics)")


def split_flags(value):
    if isinstance(value, list):
        return [str(v) for v in value if str(v)]
    if not value:
        return []
    text = str(value).replace(",", " ")
    return [part for part in text.split() if part]


def normalize_backchannel(data, default_ts):
    collected = data.get("ts") or (data.get("rf") or {}).get("collected") or default_ts
    guidance = data.get("guidance") or {}
    link_primaries = data.get("link_primaries") or {}
    links = data.get("links") or []
    guided_iface = dict(link_primaries)
    for node in {str(x.get("node", "")) for x in links if isinstance(x, dict)}:
        if node in guided_iface:
            continue
        for link in links:
            if isinstance(link, dict) and str(link.get("node", "")) == node and link.get("primary"):
                guided_iface[node] = link.get("iface")
                break
    obs = []
    for link in links:
        if not isinstance(link, dict):
            continue
        node = str(link.get("node") or "unknown")
        iface = str(link.get("iface") or "")
        if not iface:
            continue
        guide = guidance.get(node) if isinstance(guidance, dict) and guided_iface.get(node) == iface else None
        guide = guide if isinstance(guide, dict) else {}
        obs.append({
            "node": node,
            "iface": iface,
            "driver": link.get("driver"),
            "role": link.get("role"),
            "is_primary": 1 if link.get("primary") else (0 if link.get("primary") is False else None),
            "operstate": link.get("operstate"),
            "signal_dbm": as_float(link.get("signal_dbm")),
            "retry_ratio": as_float(link.get("retry_ratio")),
            "beacon_loss": as_float(link.get("beacon_loss")),
            "power_save": link.get("power_save"),
            "usb_id": link.get("usb_id"),
            "firmware": link.get("firmware"),
            "tx_failed": as_int(link.get("tx_failed")),
            "rx_dropped": as_int(link.get("rx_dropped")),
            "tx_dropped": as_int(link.get("tx_dropped")),
            "guidance_action": guide.get("action"),
            "guidance_age_s": as_float(guide.get("age_s")),
            "guidance_stale": 1 if guide.get("stale") else (0 if guide.get("stale") is False else None),
            "flags": split_flags(link.get("rf_warnings") or link.get("verdicts")),
            "raw": link,
        })
    return "backchannel", collected, obs


def normalize_mesh(data, default_ts):
    collected = data.get("ts") or default_ts
    obs = []
    for node in data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        name = str(node.get("name") or node.get("node") or "unknown")
        iface = str(node.get("primary_if") or node.get("iface") or "")
        if not iface:
            continue
        online = node.get("online")
        obs.append({
            "node": name,
            "iface": iface,
            "driver": node.get("driver"),
            "role": node.get("role"),
            "is_primary": 1 if online is not False else 0,
            "operstate": "up" if online is not False else "down",
            "signal_dbm": as_float(node.get("signal_dbm")),
            "retry_ratio": as_float(node.get("retry_ratio")),
            "beacon_loss": as_float(node.get("beacon_loss")),
            "power_save": node.get("power_save"),
            "usb_id": node.get("usb_id"),
            "firmware": node.get("firmware"),
            "tx_failed": as_int(node.get("tx_failed")),
            "rx_dropped": as_int(node.get("rx_dropped")),
            "tx_dropped": as_int(node.get("tx_dropped")),
            "guidance_action": None,
            "guidance_age_s": None,
            "guidance_stale": None,
            "flags": split_flags(node.get("rf_warnings")),
            "raw": node,
        })
    return "mesh-soak", collected, obs


def normalize_forensics(data, default_ts):
    collected = default_ts
    signal = as_float(data.get("signal"))
    if signal is None and data.get("signal") is not None:
        text = str(data.get("signal"))
        cleaned = "".join(ch for ch in text.replace("dBm", "").strip() if ch.isdigit() or ch in ".-")
        signal = as_float(cleaned)
    node = str(data.get("host") or data.get("node") or "unknown")
    iface = str(data.get("iface") or "")
    if not iface:
        raise ValueError("wifi-link-forensics JSON has no iface")
    flags = split_flags(data.get("verdicts"))
    obs = [{
        "node": node,
        "iface": iface,
        "driver": data.get("driver"),
        "role": data.get("role"),
        "is_primary": 1 if data.get("primary") else None,
        "operstate": data.get("operstate") or "up",
        "signal_dbm": signal,
        "retry_ratio": as_float(data.get("retry_ratio")),
        "beacon_loss": as_float(data.get("beacon_loss")),
        "power_save": data.get("powersave") or data.get("power_save"),
        "usb_id": data.get("usb_id"),
        "firmware": data.get("firmware"),
        "tx_failed": as_int(data.get("tx_failed")),
        "rx_dropped": as_int(data.get("rx_dropped")),
        "tx_dropped": as_int(data.get("tx_dropped")),
        "guidance_action": None,
        "guidance_age_s": None,
        "guidance_stale": None,
        "flags": flags,
        "raw": data,
    }]
    return "wifi-link-forensics", collected, obs


def import_document(conn, data, source="auto", collected_at="", label="", default_ts=None):
    src = detect_source(data) if source in ("", "auto") else source
    if src == "backchannel":
        source, collected, obs = normalize_backchannel(data, collected_at or default_ts)
    elif src == "mesh-soak":
        source, collected, obs = normalize_mesh(data, collected_at or default_ts)
    elif src == "wifi-link-forensics":
        source, collected, obs = normalize_forensics(data, collected_at or default_ts)
    else:
        raise ValueError("unsupported source: %s" % src)
    if collected_at:
        collected = collected_at
    if not collected:
        collected = now_iso()
    epoch = parse_epoch(collected)
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO snapshots(source,collected_at,collected_epoch,label,imported_at) VALUES(?,?,?,?,?)",
            (source, str(collected), epoch, label, now_iso()),
        )
        if cur.rowcount == 0:
            row = conn.execute(
                "SELECT id FROM snapshots WHERE source=? AND collected_at=? AND label=?",
                (source, str(collected), label),
            ).fetchone()
            snapshot_id = row["id"] if row else None
            existing = conn.execute(
                "SELECT COUNT(*) AS n FROM observations WHERE snapshot_id=?",
                (snapshot_id,),
            ).fetchone()["n"] if snapshot_id else 0
            return {"source": source, "collected_at": str(collected), "snapshot_id": snapshot_id,
                    "observations": existing, "imported": 0, "skipped": True}
        snapshot_id = cur.lastrowid
        inserted = 0
        for item in obs:
            conn.execute(
                """INSERT OR IGNORE INTO observations
                   (snapshot_id,node,iface,driver,role,is_primary,operstate,signal_dbm,
                    retry_ratio,beacon_loss,power_save,usb_id,firmware,tx_failed,
                    rx_dropped,tx_dropped,guidance_action,guidance_age_s,guidance_stale,
                    flags_json,raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, item["node"], item["iface"], item["driver"], item["role"],
                 item["is_primary"], item["operstate"], item["signal_dbm"],
                 item["retry_ratio"], item["beacon_loss"], item["power_save"], item["usb_id"],
                 item["firmware"], item["tx_failed"], item["rx_dropped"], item["tx_dropped"],
                 item["guidance_action"], item["guidance_age_s"], item["guidance_stale"],
                 json.dumps(item["flags"]), json.dumps(item["raw"], sort_keys=True)),
            )
            inserted += 1
    return {"source": source, "collected_at": str(collected), "snapshot_id": snapshot_id,
            "observations": inserted, "imported": inserted, "skipped": False}


def import_file(conn, path, source="auto", collected_at=""):
    path = Path(path)
    data = json.loads(path.read_text())
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
    return import_document(conn, data, source=source, collected_at=collected_at,
                           label=path.name, default_ts=mtime)


def row_to_obs(row):
    item = dict(row)
    try:
        item["flags"] = json.loads(item.pop("flags_json") or "[]")
    except ValueError:
        item["flags"] = []
    item.pop("raw_json", None)
    return item


def latest_observations(conn):
    rows = conn.execute(
        """SELECT o.*, s.source, s.collected_at, s.collected_epoch
           FROM observations o JOIN snapshots s ON s.id = o.snapshot_id
           ORDER BY COALESCE(s.collected_epoch, 0) DESC, o.id DESC"""
    ).fetchall()
    picked = {}
    for row in rows:
        obs = row_to_obs(row)
        key = (obs["source"], obs["node"], obs["iface"], obs["driver"])
        if key not in picked:
            picked[key] = obs
    return list(picked.values())


def severity_rank(sev):
    return {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}.get(str(sev), 0)


def evaluate_all(conn, label=""):
    obs = latest_observations(conn)
    if not obs:
        raise ValueError("no observations; import telemetry first")
    rules = [dict(r) for r in conn.execute("SELECT * FROM rules WHERE enabled=1 ORDER BY id").fetchall()]
    with conn:
        cur = conn.execute(
            "INSERT INTO evaluations(label,created_at) VALUES(?,?)",
            (label, now_iso()),
        )
        eval_id = cur.lastrowid
        for item in obs:
            conn.execute(
                "INSERT OR IGNORE INTO evaluation_observations(evaluation_id,observation_id) VALUES(?,?)",
                (eval_id, item["id"]),
            )
        by_node = {}
        for item in obs:
            by_node.setdefault(item["node"], []).append(item)
        candidates = {}
        for rule in rules:
            qualifiers = json.loads(rule["qualifiers_json"] or "{}")
            if rule["scope"] == "node_primary":
                for node, items in by_node.items():
                    ok = any(
                        x.get("is_primary") == 1 and str(x.get("operstate") or "").lower() == "up"
                        for x in items
                    )
                    if ok:
                        continue
                    rep = items[0]
                    value = "0"
                    message = rule["message"].format(
                        node=node, iface=rep["iface"], driver=rep.get("driver") or "unknown",
                        value=value, threshold=rule["value"], rule=rule["id"],
                    )
                    key = (rule["id"], node, rep["iface"])
                    candidates[key] = {
                        "rule_id": rule["id"], "observation_id": rep["id"], "node": node,
                        "iface": rep["iface"], "driver": rep.get("driver"),
                        "metric": rule["metric"], "value": value,
                        "threshold": rule["value"], "severity": rule["severity"],
                        "message": message,
                    }
                continue
            for item in obs:
                if not driver_matches(item, qualifiers):
                    continue
                value = item.get(rule["metric"])
                if not condition_matches(value, rule["operator"], rule["value"]):
                    continue
                rendered = value
                if isinstance(value, list):
                    rendered = ",".join(str(v) for v in value)
                elif isinstance(value, float):
                    rendered = ("%.4f" % value).rstrip("0").rstrip(".")
                message = rule["message"].format(
                    node=item["node"], iface=item["iface"],
                    driver=item.get("driver") or "unknown",
                    value=rendered, threshold=rule["value"], rule=rule["id"],
                )
                key = (rule["id"], item["node"], item["iface"])
                candidate = {
                    "rule_id": rule["id"], "observation_id": item["id"],
                    "node": item["node"], "iface": item["iface"],
                    "driver": item.get("driver"), "metric": rule["metric"],
                    "value": str(rendered), "threshold": rule["value"],
                    "severity": rule["severity"], "message": message,
                }
                prior = candidates.get(key)
                if prior is None or severity_rank(candidate["severity"]) > severity_rank(prior["severity"]):
                    candidates[key] = candidate
        for item in candidates.values():
            conn.execute(
                """INSERT OR REPLACE INTO findings
                   (evaluation_id,rule_id,observation_id,node,iface,driver,metric,value,threshold,severity,message)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (eval_id, item["rule_id"], item["observation_id"], item["node"],
                 item["iface"], item["driver"], item["metric"], item["value"],
                 item["threshold"], item["severity"], item["message"]),
            )
    return eval_id, len(obs), len(candidates)


def get_eval_id(conn, requested=0):
    if requested:
        row = conn.execute("SELECT id FROM evaluations WHERE id=?", (requested,)).fetchone()
        if not row:
            raise ValueError("evaluation %s not found" % requested)
        return requested
    row = conn.execute("SELECT id FROM evaluations ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("no evaluations; run --evaluate first")
    return row["id"]


def get_findings(conn, eval_id):
    return [dict(r) for r in conn.execute(
        """SELECT f.*, r.practice_id, r.fix_id, p.title AS practice_title,
                  fx.title AS fix_title
           FROM findings f
           JOIN rules r ON r.id=f.rule_id
           JOIN practices p ON p.id=r.practice_id
           JOIN fixes fx ON fx.id=r.fix_id
           WHERE f.evaluation_id=?
           ORDER BY CASE f.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1
                    WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END,
                    f.node, f.iface, f.rule_id""",
        (eval_id,),
    ).fetchall()]


def eval_summary(conn, eval_id):
    row = conn.execute("SELECT * FROM evaluations WHERE id=?", (eval_id,)).fetchone()
    if not row:
        raise ValueError("evaluation %s not found" % eval_id)
    obs_count = conn.execute(
        "SELECT COUNT(*) AS n FROM evaluation_observations WHERE evaluation_id=?", (eval_id,)
    ).fetchone()["n"]
    findings = get_findings(conn, eval_id)
    counts = {}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    return {
        "id": row["id"], "label": row["label"], "created_at": row["created_at"],
        "observations": obs_count, "findings": findings,
        "counts": {k: counts.get(k, 0) for k in ("critical", "high", "medium", "low", "info")},
    }


def build_fix_plan(conn, eval_id):
    findings = get_findings(conn, eval_id)
    by_fix = {}
    for finding in findings:
        by_fix.setdefault(finding["fix_id"], []).append(finding)
    fixes = []
    for fix_id in sorted(by_fix):
        row = conn.execute("SELECT * FROM fixes WHERE id=?", (fix_id,)).fetchone()
        fix = dict(row)
        fix["reversible"] = bool(fix["reversible"])
        fix["requires_root"] = bool(fix["requires_root"])
        fix["affected"] = [
            {"node": f["node"], "iface": f["iface"], "severity": f["severity"],
             "rule_id": f["rule_id"], "message": f["message"]}
            for f in by_fix[fix_id]
        ]
        fixes.append(fix)
    return {
        "evaluation_id": eval_id,
        "warning": "Proposals only. This tool never runs apply_manual or changes radio state; use dry_run/plan read-only commands first and require owner confirmation.",
        "fixes": fixes,
    }


METRICS = (
    "beacon_loss", "retry_ratio", "signal_dbm", "power_save",
    "guidance_age_s", "guidance_stale", "operstate", "driver",
)


def eval_metrics(conn, eval_id):
    rows = conn.execute(
        """SELECT o.*, s.collected_epoch, s.collected_at
           FROM evaluation_observations eo
           JOIN observations o ON o.id=eo.observation_id
           JOIN snapshots s ON s.id=o.snapshot_id
           WHERE eo.evaluation_id=?
           ORDER BY COALESCE(s.collected_epoch, 0) DESC, o.id DESC""",
        (eval_id,),
    ).fetchall()
    grouped = {}
    for row in rows:
        obs = row_to_obs(row)
        key = (obs["node"], obs["iface"])
        grouped.setdefault(key, []).append(obs)
    metrics = {}
    for key, items in grouped.items():
        merged = {}
        for metric in METRICS:
            for item in items:
                if item.get(metric) is not None:
                    merged[metric] = item[metric]
                    break
        merged["driver"] = merged.get("driver") or items[0].get("driver")
        metrics[key] = merged
    return metrics


def compare_evals(conn, before_id, after_id):
    before_metrics = eval_metrics(conn, before_id)
    after_metrics = eval_metrics(conn, after_id)
    keys = sorted(set(before_metrics) | set(after_metrics))
    changes = []
    for key in keys:
        node, iface = key
        b = before_metrics.get(key, {})
        a = after_metrics.get(key, {})
        metric_deltas = {}
        for metric in METRICS:
            if metric not in b and metric not in a:
                continue
            bv = b.get(metric)
            av = a.get(metric)
            if bv == av:
                continue
            entry = {"before": bv, "after": av}
            bnum = as_float(bv)
            anum = as_float(av)
            if bnum is not None and anum is not None and not isinstance(bv, str):
                entry["delta"] = round(anum - bnum, 6)
            metric_deltas[metric] = entry
        if metric_deltas:
            changes.append({"node": node, "iface": iface, "metrics": metric_deltas})
    before_findings = {(f["rule_id"], f["node"], f["iface"]) for f in get_findings(conn, before_id)}
    after_findings = {(f["rule_id"], f["node"], f["iface"]) for f in get_findings(conn, after_id)}
    return {
        "before": before_id, "after": after_id,
        "resolved": [list(x) for x in sorted(before_findings - after_findings)],
        "remaining": [list(x) for x in sorted(before_findings & after_findings)],
        "new": [list(x) for x in sorted(after_findings - before_findings)],
        "changes": changes,
    }


def record_fix(conn, fix_id, node, iface, before_id, after_id, outcome, note):
    if not conn.execute("SELECT 1 FROM fixes WHERE id=?", (fix_id,)).fetchone():
        raise ValueError("unknown fix id: %s" % fix_id)
    if not conn.execute("SELECT 1 FROM evaluations WHERE id=?", (before_id,)).fetchone():
        raise ValueError("before evaluation not found")
    if not conn.execute("SELECT 1 FROM evaluations WHERE id=?", (after_id,)).fetchone():
        raise ValueError("after evaluation not found")
    delta = compare_evals(conn, before_id, after_id)
    node_changes = [
        c for c in delta["changes"]
        if c["node"] == node and (not iface or c["iface"] == iface)
    ]
    node_resolved = [x for x in delta["resolved"] if x[1] == node and (not iface or x[2] == iface)]
    node_new = [x for x in delta["new"] if x[1] == node and (not iface or x[2] == iface)]
    detail = {"node": node, "iface": iface, "changes": node_changes,
              "resolved": node_resolved, "new": node_new}
    with conn:
        cur = conn.execute(
            """INSERT INTO fix_log(logged_at,node,iface,fix_id,before_eval,after_eval,outcome,note,delta_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (now_iso(), node, iface, fix_id, before_id, after_id, outcome, note,
             json.dumps(detail, sort_keys=True)),
        )
        log_id = cur.lastrowid
    detail["id"] = log_id
    detail["fix_id"] = fix_id
    detail["outcome"] = outcome
    detail["before_eval"] = before_id
    detail["after_eval"] = after_id
    return detail


def practices_payload(conn):
    rows = conn.execute("SELECT * FROM practices ORDER BY category,id").fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["ref_ids"] = json.loads(item["ref_ids"])
        item["refs"] = [
            dict(conn.execute("SELECT * FROM refs WHERE id=?", (rid,)).fetchone())
            for rid in item["ref_ids"]
        ]
        rules = [r["id"] for r in conn.execute("SELECT id FROM rules WHERE practice_id=? ORDER BY id", (item["id"],))]
        item["rules"] = rules
        out.append(item)
    return out


def lessons_payload(conn):
    out = []
    for row in conn.execute("SELECT * FROM lessons ORDER BY observed_at,id"):
        item = dict(row)
        item["metrics"] = json.loads(item.pop("metrics_json"))
        out.append(item)
    return out


def print_report(summary):
    print("evaluation #%s %s at %s; observations=%s" % (
        summary["id"], ("[%s]" % summary["label"]) if summary["label"] else "",
        summary["created_at"], summary["observations"]))
    counts = summary["counts"]
    print("findings: high=%s medium=%s low=%s info=%s critical=%s" % (
        counts["high"], counts["medium"], counts["low"], counts["info"], counts["critical"]))
    if not summary["findings"]:
        print("No open findings against the seeded rules.")
        return
    for f in summary["findings"]:
        print("[%s] %s %s/%s: %s (fix=%s practice=%s)" % (
            f["severity"], f["rule_id"], f["node"], f["iface"], f["message"],
            f["fix_id"], f["practice_id"]))


def print_fix_plan(plan):
    print("Fix plan for evaluation #%s" % plan["evaluation_id"])
    print(plan["warning"])
    if not plan["fixes"]:
        print("No fixes proposed.")
        return
    for fix in plan["fixes"]:
        print("\n%s [%s] risk=%s reversible=%s requires_root=%s automation=%s" % (
            fix["id"], fix["title"], fix["risk"], fix["reversible"],
            fix["requires_root"], fix["automation"]))
        print("  affected: %s" % ", ".join(
            "%s/%s(%s)" % (a["node"], a["iface"], a["rule_id"]) for a in fix["affected"]))
        print("  plan (read-only):\n    " + fix["plan"].replace("\n", "\n    "))
        print("  dry-run (read-only): %s" % fix["dry_run"])
        print("  manual apply (not run by this tool): %s" % fix["apply_manual"])
        print("  verify: %s" % fix["verify"])
        print("  rollback: %s" % fix["rollback"])
        print("  note: %s" % fix["note"])


def print_compare(result):
    print("compare eval #%s -> #%s" % (result["before"], result["after"]))
    print("resolved=%s remaining=%s new=%s" % (
        len(result["resolved"]), len(result["remaining"]), len(result["new"])))
    for label in ("resolved", "new", "remaining"):
        for item in result[label]:
            print("  %s: %s %s/%s" % (label, item[0], item[1], item[2]))
    for change in result["changes"]:
        parts = []
        for metric, delta in change["metrics"].items():
            if "delta" in delta:
                parts.append("%s %s->%s (%+g)" % (metric, delta["before"], delta["after"], delta["delta"]))
            else:
                parts.append("%s %s->%s" % (metric, delta["before"], delta["after"]))
        print("  %s/%s: %s" % (change["node"], change["iface"], "; ".join(parts)))


def print_practices(items):
    for item in items:
        print("[%s] %s (%s)" % (item["category"], item["title"], item["id"]))
        print("  do: %s" % item["recommendation"])
        print("  why: %s" % item["rationale"])
        print("  local: %s" % item["local_evidence"])
        print("  refs: %s" % ", ".join(r["url"] for r in item["refs"]))
        print("  rules: %s" % (", ".join(item["rules"]) or "none"))


def print_lessons(items):
    for item in items:
        print("[%s] %s %s/%s: %s" % (
            item["outcome"], item["id"], item["node"], item["driver"], item["intervention"]))
        print("  decision: %s" % item["decision"])
        print("  metrics: %s" % json.dumps(item["metrics"], sort_keys=True))
        print("  source: %s" % item["source"])
        print("  note: %s" % item["note"])


def self_test():
    checks = 0
    with tempfile.TemporaryDirectory(prefix="radio-bp-") as tmp:
        db = Path(tmp) / "test.db"
        conn = connect(db)
        counts = {
            "practices": conn.execute("SELECT COUNT(*) AS n FROM practices").fetchone()["n"],
            "rules": conn.execute("SELECT COUNT(*) AS n FROM rules").fetchone()["n"],
            "fixes": conn.execute("SELECT COUNT(*) AS n FROM fixes").fetchone()["n"],
            "refs": conn.execute("SELECT COUNT(*) AS n FROM refs").fetchone()["n"],
            "lessons": conn.execute("SELECT COUNT(*) AS n FROM lessons").fetchone()["n"],
        }
        assert counts["practices"] >= 13 and counts["rules"] >= 8
        assert counts["fixes"] >= 7 and counts["refs"] >= 10 and counts["lessons"] >= 2
        checks += 1

        stage1 = {
            "ts": "2026-12-22T12:00:00-05:00",
            "links": [
                {"node": "Lighthouse", "iface": "wlp2s0b1", "driver": "b43",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": -42, "retry_ratio": 0.5, "beacon_loss": 2605.0,
                 "power_save": "off"},
                {"node": "ws24", "iface": "wlp5s0", "driver": "rtl8188ee",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": -40, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "on"},
                {"node": "Broken", "iface": "wlp9s0", "driver": "rtl8188ee",
                 "role": "client", "primary": False, "operstate": "down",
                 "signal_dbm": -80, "retry_ratio": 0.25, "beacon_loss": 120.0,
                 "power_save": "off"},
                {"node": "Calib", "iface": "wlp0s20u1", "driver": "zd1211rw",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": 10, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "off"},
            ],
            "link_primaries": {"Lighthouse": "wlp2s0b1", "ws24": "wlp5s0",
                               "Broken": "wlp9s0", "Calib": "wlp0s20u1"},
            "guidance": {
                "Lighthouse": {"action": "standby", "age_s": 7200, "stale": True},
                "ws24": {"action": "standby", "age_s": 60, "stale": False},
            },
        }
        p1 = Path(tmp) / "stage1.json"
        p1.write_text(json.dumps(stage1))
        first = import_file(conn, p1)
        assert first["imported"] == 4
        again = import_file(conn, p1)
        assert again["skipped"] and again["imported"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM observations").fetchone()["n"] == 4
        checks += 1

        eval1, seen, nfind = evaluate_all(conn, "before")
        assert seen == 4
        findings = {(f["rule_id"], f["node"], f["iface"]) for f in get_findings(conn, eval1)}
        expected = {
            ("R-B43-BEACON", "Lighthouse", "wlp2s0b1"),
            ("R-RETRY", "Lighthouse", "wlp2s0b1"),
            ("R-B43-LEGACY", "Lighthouse", "wlp2s0b1"),
            ("R-STALE-GUIDANCE", "Lighthouse", "wlp2s0b1"),
            ("R-POWERSAVE", "ws24", "wlp5s0"),
            ("R-RETRY", "Broken", "wlp9s0"),
            ("R-BEACON-GENERIC", "Broken", "wlp9s0"),
            ("R-SIGNAL-WEAK", "Broken", "wlp9s0"),
            ("R-NO-PRIMARY", "Broken", "wlp9s0"),
        }
        assert findings == expected, (findings, expected)
        assert not any(rule == "R-SIGNAL-WEAK" and node == "Calib" for rule, node, _ in findings)
        plan = build_fix_plan(conn, eval1)
        fix_ids = {f["id"] for f in plan["fixes"]}
        assert {"FIX-B43-MIGRATE", "FIX-POWERSAVE-OFF", "FIX-RETRY-DIAG",
                "FIX-BEACON-DIAG", "FIX-RF-SITE", "FIX-REFRESH-BACKCHANNEL",
                "FIX-ROLE-RECONCILE"}.issubset(fix_ids)
        assert "never runs" in plan["warning"]
        checks += 1

        stage2 = {
            "ts": "2026-12-23T12:00:00-05:00",
            "links": [
                {"node": "Lighthouse", "iface": "wlp2s0b1", "driver": "b43",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": -42, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "off"},
                {"node": "ws24", "iface": "wlp5s0", "driver": "rtl8188ee",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": -40, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "off"},
                {"node": "Broken", "iface": "wlp9s0", "driver": "rtl8188ee",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": -55, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "off"},
                {"node": "Calib", "iface": "wlp0s20u1", "driver": "zd1211rw",
                 "role": "client", "primary": True, "operstate": "up",
                 "signal_dbm": 10, "retry_ratio": 0.0, "beacon_loss": 0.0,
                 "power_save": "off"},
            ],
            "link_primaries": {"Lighthouse": "wlp2s0b1", "ws24": "wlp5s0",
                               "Broken": "wlp9s0", "Calib": "wlp0s20u1"},
            "guidance": {
                "Lighthouse": {"action": "standby", "age_s": 30, "stale": False},
                "ws24": {"action": "standby", "age_s": 30, "stale": False},
            },
        }
        p2 = Path(tmp) / "stage2.json"
        p2.write_text(json.dumps(stage2))
        import_file(conn, p2)
        eval2, _, _ = evaluate_all(conn, "after")
        result = compare_evals(conn, eval1, eval2)
        resolved = {tuple(x) for x in result["resolved"]}
        remaining = {tuple(x) for x in result["remaining"]}
        assert ("R-B43-BEACON", "Lighthouse", "wlp2s0b1") in resolved
        assert ("R-NO-PRIMARY", "Broken", "wlp9s0") in resolved
        assert ("R-B43-LEGACY", "Lighthouse", "wlp2s0b1") in remaining
        assert result["new"] == []
        change = {(c["node"], c["iface"]): c for c in result["changes"]}[("Lighthouse", "wlp2s0b1")]
        assert change["metrics"]["beacon_loss"]["delta"] == -2605.0
        assert change["metrics"]["retry_ratio"]["delta"] == -0.5
        assert change["metrics"]["guidance_age_s"]["delta"] == -7170.0
        checks += 1

        logged = record_fix(conn, "FIX-B43-MIGRATE", "Lighthouse", "wlp2s0b1",
                            eval1, eval2, "improved", "self-test")
        assert logged["id"] == 1 and logged["outcome"] == "improved"
        assert any(x[0] == "R-B43-BEACON" for x in logged["resolved"])
        assert conn.execute("SELECT COUNT(*) AS n FROM fix_log").fetchone()["n"] == 1
        checks += 1

        mesh = {
            "ts": "2026-12-22T15:30:00-05:00",
            "totals": {"nodes": 1},
            "nodes": [{"name": "Lighthouse", "primary_if": "wlp2s0b1",
                       "driver": "b43", "online": True, "signal_dbm": -41.0,
                       "beacon_loss": 2605.0, "retry_ratio": 0.497,
                       "rf_warnings": ["tx_retry_ratio=49.7%"]}],
        }
        mp = Path(tmp) / "mesh.json"
        mp.write_text(json.dumps(mesh))
        assert import_file(conn, mp)["source"] == "mesh-soak"
        forensics = {"host": "ws24", "iface": "wlp2s0b1", "driver": "b43",
                     "signal": "-42.00 dBm", "powersave": "off",
                     "beacon_loss": 185, "verdicts": "beacon-loss,powersave-on"}
        fp = Path(tmp) / "forensics.json"
        fp.write_text(json.dumps(forensics))
        assert import_file(conn, fp)["source"] == "wifi-link-forensics"
        payload = practices_payload(conn)
        assert len(payload) >= 13 and all(r["url"].startswith("https://") or not r["url"].startswith("http") for r in payload[0]["refs"])
        assert len(lessons_payload(conn)) >= 2
        json.dumps(plan)
        json.dumps(result)
        checks += 1
        conn.close()
    print("radio-best-practices: self-test PASS (%d groups: schema/import/evaluate/fix-plan/compare/record/extra-parsers)" % checks)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Evidence-backed radio best practices, findings, fix proposals, and before/after deltas. Proposals only; never applies fixes."
    )
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database path")
    parser.add_argument("--init", action="store_true", help="create schema and seed evidence/rules")
    parser.add_argument("--import", dest="imports", nargs="+", metavar="FILE",
                        help="import telemetry JSON (backchannel, mesh-soak, wifi-link-forensics)")
    parser.add_argument("--source", default="auto",
                        choices=["auto", "backchannel", "mesh-soak", "wifi-link-forensics"],
                        help="override auto-detected telemetry source")
    parser.add_argument("--collected-at", default="", help="override observation timestamp")
    parser.add_argument("--evaluate", action="store_true", help="evaluate latest observations against rules")
    parser.add_argument("--label", default="", help="label for a new evaluation")
    parser.add_argument("--report", action="store_true", help="show findings for an evaluation")
    parser.add_argument("--eval", dest="eval_id", type=int, default=0, help="evaluation ID (default latest)")
    parser.add_argument("--fix-plan", action="store_true", help="propose fixes for findings; never runs them")
    parser.add_argument("--compare", nargs=2, type=int, metavar=("BEFORE", "AFTER"),
                        help="compare evaluation IDs: findings and metric deltas")
    parser.add_argument("--record-fix", action="store_true", help="record an applied-fix outcome and delta")
    parser.add_argument("--fix-id", default="")
    parser.add_argument("--node", default="")
    parser.add_argument("--iface", default="")
    parser.add_argument("--before", type=int, default=0)
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--outcome", default="",
                        choices=["improved", "resolved", "regressed", "nochange", "inconclusive", ""])
    parser.add_argument("--note", default="")
    parser.add_argument("--practices", action="store_true", help="show best practices and references")
    parser.add_argument("--lessons", action="store_true", help="show measured lessons learned")
    parser.add_argument("--json", action="store_true", help="emit the selected result as JSON")
    parser.add_argument("--self-test", action="store_true", help="offline self-test in a temp DB")
    args = parser.parse_args(argv)

    if args.self_test:
        try:
            self_test()
            return 0
        except AssertionError as exc:
            print("FAIL self-test: %s" % exc, file=sys.stderr)
            return 1

    try:
        if args.record_fix and (not args.fix_id or not args.node or not args.before or not args.after or not args.outcome):
            parser.error("--record-fix needs --fix-id, --node, --before, --after, --outcome")
        conn = connect(args.db)
        imported = []
        if args.init:
            pass
        if args.imports:
            for path in args.imports:
                imported.append(import_file(conn, path, source=args.source, collected_at=args.collected_at))
        new_eval = None
        if args.evaluate:
            eval_id, seen, nfind = evaluate_all(conn, args.label)
            new_eval = {"evaluation_id": eval_id, "observations": seen, "findings": nfind}
        selected = None
        kind = None
        if args.record_fix:
            selected = record_fix(conn, args.fix_id, args.node, args.iface,
                                  args.before, args.after, args.outcome, args.note)
            kind = "record_fix"
        elif args.compare:
            selected = compare_evals(conn, args.compare[0], args.compare[1])
            kind = "compare"
        elif args.fix_plan:
            selected = build_fix_plan(conn, get_eval_id(conn, args.eval_id))
            kind = "fix_plan"
        elif args.practices:
            selected = practices_payload(conn)
            kind = "practices"
        elif args.lessons:
            selected = lessons_payload(conn)
            kind = "lessons"
        elif args.report or new_eval or (not args.imports and not args.init):
            selected = eval_summary(conn, get_eval_id(conn, args.eval_id))
            kind = "report"
        if args.json:
            payload = selected if selected is not None else {}
            if kind is None:
                payload = {"imported": imported, "evaluation": new_eval}
            elif new_eval and kind == "report":
                payload = {"imported": imported, "evaluation": new_eval, "report": selected}
            elif new_eval and args.imports and kind != "report":
                payload = {"imported": imported, "evaluation": new_eval, "result": selected}
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            if args.imports:
                for item in imported:
                    print("imported %s snapshot=%s observations=%s%s" % (
                        item["source"], item["snapshot_id"], item["imported"],
                        " (already imported)" if item.get("skipped") else ""))
            if new_eval:
                print("evaluated #%s: observations=%s findings=%s" % (
                    new_eval["evaluation_id"], new_eval["observations"], new_eval["findings"]))
            if kind == "report":
                print_report(selected)
            elif kind == "fix_plan":
                print_fix_plan(selected)
            elif kind == "compare":
                print_compare(selected)
            elif kind == "record_fix":
                print("logged fix #%s %s on %s/%s outcome=%s resolved=%s new=%s" % (
                    selected["id"], selected["fix_id"], selected["node"], selected["iface"],
                    selected["outcome"], len(selected["resolved"]), len(selected["new"])))
            elif kind == "practices":
                print_practices(selected)
            elif kind == "lessons":
                print_lessons(selected)
            elif args.init and not args.imports and not args.evaluate and not args.report:
                print("initialized %s" % args.db)
        conn.close()
        return 0
    except (ValueError, sqlite3.Error, OSError, json.JSONDecodeError) as exc:
        print("FAIL: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
