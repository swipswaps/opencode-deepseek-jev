#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""collect-error-evidence.py — gather logs/DBs for the DuckDB error/solution index.

Writes:
  data/observability/error-raw.json  (deduplicated error records for DuckDB ETL)
  data/observability/incident-timeline.json (syswatch/lifecycle/config markers)

Usage:
  python3 scripts/maintenance/collect-error-evidence.py --build
"""

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data" / "observability"
KNOWLEDGE = REPO / "scripts" / "maintenance" / "incident-knowledge.json"
SYSWATCH = Path("/mnt/nvme/syswatch/syswatch.db")
LIFECYCLE = Path("/mnt/nvme/observability-data/lifecycle.db")
CAPTURE_DIR = Path("/mnt/nvme/ws24-logs")

ENTITY_PATTERNS = [
    ("hw-usb-root", r"\bjms?578\b|152d|usb[- ]storage|\buas\b|/dev/sdb|\bsdb[123]?\b|sdc|usb .*reset"),
    ("hw-internal-ssd", r"/dev/sda|\bsda[123]\b|root00|home00|@opencode|f45|fedora 45"),
    ("hw-gpu", r"\bradeon\b|\bamdgpu\b|drm"),
    ("hw-wifi", r"wlp\d|wifi|wlan|\bssid\b|networkmanager|backchannel"),
    ("settings-boot-args", r"modprobe\.blacklist|usb-storage\.quirks|kernel cmdline|/proc/cmdline|grub"),
    ("settings-docker-order", r"firewalld|ordering cycle|docker\.service|containerd"),
    ("settings-f45", r"f45-|x-gvfs|readonly\.service|fstab"),
    ("settings-log-capture", r"kernel-console|kernel-capture|pstore|journald|journal"),
    ("kernel-btrfs", r"\bbtrfs\b|subvol|snapshot|remount|mounted|filesystem"),
    ("runtime-docker", r"\bdocker\b|containerd|opencode-web|opencode-caddy|container restore|stale container"),
    ("runtime-services", r"n8n|backchannel|earlyoom|resource-gate|observability|autoheal|duckdns|ws24-f45|systemd\[1\]|nm-|thunar|gvfs|udisks|issue-autorecover|remediation"),
    ("desktop-taskbar", r"xfce4-panel|taskbar|fullscreen"),
    ("symptom-boot", r"boot|freeze|panic|unclean|clocksource|watchdog|oom|out of memory|d-state|io_full|io stall"),
    ("symptom-web", r"5099|4096|failed to start opencode-web|http 502|connection refused|down"),
    ("symptom-mount", r"thunar|dolphin|mount|x-gvfs|internal-ssd|missing"),
]

SEV_RE = re.compile(r"(?i)error|fail|panic|crash|timeout|timed out|denied|corrupt|critical|stall|blocked|i/o error|reset|oom|killed|refused")
NOISE_RE = re.compile(r"(?i)filter_IN_|martian source|ll header|kauditd_printk_skb|net_ratelimit|callbacks suppressed|preferred minimum i/o size")
SECRET_RE = re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key|authorization)\s*[:=]\s*[^\s,;]+")


def redact(text):
    s = SECRET_RE.sub(r"\1=***", str(text or ""))
    return s


def normalize(text):
    s = redact(text).strip()
    s = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?", "<ts>", s)
    s = re.sub(r"(?i)\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "<uuid>", s)
    s = re.sub(r"(?i)\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", "<mac>", s)
    s = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", s)
    s = re.sub(r"(?i)\b(?:[0-9a-f]{2,}:){2,}[0-9a-f]+\b", "<hex>", s)
    s = re.sub(r"\b0x[0-9a-f]+\b", "<hex>", s, flags=re.I)
    s = re.sub(r"\b\d+(?:\.\d+)?\b", "<n>", s)
    s = re.sub(r"\[[0-9 ]{3,}\]", "[]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:260]


def entity_for(text):
    low = str(text or "").lower()
    for eid, pat in ENTITY_PATTERNS:
        if re.search(pat, low):
            return eid
    return "unmapped"


def fingerprint(signature):
    return hashlib.sha256(signature.encode("utf-8", "replace")).hexdigest()[:16]


def add(raw, ts, message, source, unit="", severity="warning", count=1, example=None):
    message = redact(message)
    sig = normalize(message)
    if not sig:
        return
    key = (sig, source, unit, severity, entity_for(sig))
    rec = raw.get(key)
    if rec is None:
        raw[key] = {"ts": ts, "signature": sig, "signature_hash": fingerprint(sig),
                    "source": source, "unit": unit, "severity": severity,
                    "entity": key[4], "count": int(count), "example": redact(example or message)[:300],
                    "first_seen": ts, "last_seen": ts}
    else:
        rec["count"] += int(count)
        if ts and (not rec["first_seen"] or ts < rec["first_seen"]):
            rec["first_seen"] = ts
        if ts and (not rec["last_seen"] or ts > rec["last_seen"]):
            rec["last_seen"] = ts


def iso_now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def get_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return default


def collect():
    raw = {}
    now = iso_now()
    # Solutions/session error corpus.
    sols = get_json(OBS / "solutions.json", {})
    for issue in sols.get("issues", []):
        add(raw, now, issue.get("sample") or issue.get("signature", ""), "solutions.json", "session",
            "error", issue.get("count", 1), issue.get("signature"))
    # System snapshot events.
    sysdoc = get_json(OBS / "system.json", {})
    for ev in sysdoc.get("events", []):
        add(raw, ev.get("ts") or now, ev.get("message", ""), "system.json",
            ev.get("unit") or ev.get("source", ""), ev.get("severity", "warning"),
            ev.get("count", 1))
    # Syswatch events.
    if SYSWATCH.exists():
        con = sqlite3.connect("file:" + str(SYSWATCH) + "?mode=ro", uri=True)
        for ts, kind, detail, action, result in con.execute(
                "select ts,kind,detail,action,result from events order by ts desc limit 4000"):
            sev = "error" if kind in ("io-stall", "wifi-down") else "warning"
            msg = "%s %s %s %s" % (kind, action or "", result or "", detail or "")
            add(raw, ts, msg, "syswatch.event", kind, sev, 1, detail)
        con.close()
    # Lifecycle flags (recent).
    if LIFECYCLE.exists():
        con = sqlite3.connect("file:" + str(LIFECYCLE) + "?mode=ro", uri=True)
        try:
            for ts, kind, resource, observed, threshold, severity, detail in con.execute(
                    "select ts,kind,resource,observed,threshold,severity,detail from flags order by ts desc limit 1200"):
                sev = "error" if str(severity).lower() in ("error", "critical", "fail", "failed") else "warning"
                msg = "%s %s observed=%s threshold=%s %s" % (kind, resource, observed, threshold, detail or "")
                add(raw, ts, msg, "lifecycle.flags", resource or "", sev, 1)
        except Exception:
            pass
        con.close()
    # Kernel capture logs.
    kernel_files = [CAPTURE_DIR / name for name in (
        "kernel-capture-errors.log", "kernel-console.log", "kernel-console.log.1",
        "kernel-capture-errors-user.log", "kernel-console-user.log", "kernel-console-user.log.1")]
    for kf in kernel_files:
        if not kf.exists():
            continue
        mtime = datetime.fromtimestamp(kf.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        try:
            with open(kf, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if len(line) > 1200:
                        continue
                    if NOISE_RE.search(line):
                        continue
                    if not SEV_RE.search(line):
                        continue
                    ts = mtime
                    m = re.match(r"^([A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})", line)
                    if m:
                        try:
                            dt = datetime.strptime("%d %s" % (datetime.now().year, m.group(1)), "%Y %b %d %H:%M:%S")
                            ts = dt.astimezone().isoformat(timespec="seconds")
                        except ValueError:
                            pass
                    add(raw, ts, line.strip(), "kernel.capture", "kernel", "error" if re.search(r"(?i)error|panic|i/o error|btrfs|reset|timeout", line) else "warning", 1)
        except OSError:
            pass
    # Journal warnings/errors for current and previous boot.
    for boot in ("0", "-1"):
        try:
            p = subprocess.Popen(["journalctl", "-b", boot, "-p", "warning", "--no-pager", "-o", "json"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, _err = p.communicate(timeout=35)
        except Exception:
            continue
        if p.returncode != 0:
            continue
        for line in out.splitlines():
            try:
                j = json.loads(line)
            except Exception:
                continue
            msg = str(j.get("MESSAGE", ""))
            if not msg or NOISE_RE.search(msg):
                continue
            unit = j.get("_SYSTEMD_UNIT") or j.get("SYSLOG_IDENTIFIER") or "journal"
            try:
                prio = int(j.get("PRIORITY", 4))
            except Exception:
                prio = 4
            sev = "error" if prio <= 3 else "warning"
            ts = j.get("__REALTIME_TIMESTAMP")
            try:
                ts = datetime.fromtimestamp(int(ts) / 1_000_000).astimezone().isoformat(timespec="seconds")
            except Exception:
                ts = iso_now()
            add(raw, ts, msg, "journal.boot" + boot, unit, sev, 1)
    records = sorted(raw.values(), key=lambda r: (-r["count"], r["signature"]))
    return records, sysdoc


def build_timeline(knowledge):
    buckets = {}
    if SYSWATCH.exists():
        con = sqlite3.connect("file:" + str(SYSWATCH) + "?mode=ro", uri=True)
        for ts, io_full, load1, mem_kb, swap_kb, dstate in con.execute(
                "select ts,io_full,load1,mem_avail_kb,swap_used_kb,dstate from samples"):
            try:
                t = int(datetime.fromisoformat(ts).timestamp())
            except Exception:
                continue
            b = (t // 900) * 900
            item = buckets.setdefault(b, {"t": b * 1000, "n": 0, "io_sum": 0.0, "load_sum": 0.0,
                                           "d_sum": 0, "mem_sum": 0.0, "swap_sum": 0.0,
                                           "io_max": 0.0, "d_max": 0, "load_max": 0.0,
                                           "io_stall": 0, "wifi_down": 0, "powersave_drift": 0})
            item["n"] += 1
            item["io_sum"] += float(io_full or 0)
            item["load_sum"] += float(load1 or 0)
            item["d_sum"] += int(dstate or 0)
            item["mem_sum"] += float(mem_kb or 0) / 1048576.0
            item["swap_sum"] += float(swap_kb or 0) / 1048576.0
            item["io_max"] = max(item["io_max"], float(io_full or 0))
            item["d_max"] = max(item["d_max"], int(dstate or 0))
            item["load_max"] = max(item["load_max"], float(load1 or 0))
        for ts, kind in con.execute("select ts,kind from events"):
            try:
                t = int(datetime.fromisoformat(ts).timestamp())
            except Exception:
                continue
            b = (t // 900) * 900
            item = buckets.setdefault(b, {"t": b * 1000, "n": 0, "io_sum": 0.0, "load_sum": 0.0,
                                           "d_sum": 0, "mem_sum": 0.0, "swap_sum": 0.0,
                                           "io_max": 0.0, "d_max": 0, "load_max": 0.0,
                                           "io_stall": 0, "wifi_down": 0, "powersave_drift": 0})
            key = {"io-stall": "io_stall", "wifi-down": "wifi_down",
                   "powersave-drift": "powersave_drift"}.get(kind)
            if key:
                item[key] += 1
        con.close()
    samples = []
    for b in sorted(buckets):
        x = buckets[b]
        n = max(1, x["n"])
        samples.append({
            "t": x["t"], "n": x["n"],
            "io_full": round(x["io_sum"] / n, 2), "io_max": round(x["io_max"], 2),
            "load1": round(x["load_sum"] / n, 2), "load_max": round(x["load_max"], 2),
            "mem_gb": round(x["mem_sum"] / n, 2), "swap_gb": round(x["swap_sum"] / n, 2),
            "dstate": round(x["d_sum"] / n, 2), "dstate_max": x["d_max"],
            "io_stall": x["io_stall"], "wifi_down": x["wifi_down"], "powersave_drift": x["powersave_drift"],
        })
    # Config-change markers inferred from operator backup filenames (UTC stamps).
    changes = []
    labels = [
        ("fstab.bak-20261219T194509Z", "fstab: x-gvfs-show Internal-SSD added"),
        ("fstab.bak-20261219T214108Z", "fstab/readonly: Fedora 45 auto-mount configured"),
        ("firewalld-after-docker.conf.bak-20261219T201157Z", "systemd: firewalld after-docker drop-in removed"),
        ("grub.cfg.bak-20261219T043220Z", "GRUB: snapshot menu capped at 10, grub.cfg regenerated"),
        ("ws24-f45-readonly.service.bak-20261219T220350Z", "Fedora 45 read-only oneshot service rewritten"),
        ("snapshot-cleanup-backup-20261219T041638Z.json", "snapshots: legacy cleanup metadata backup"),
    ]
    for name, label in labels:
        p = CAPTURE_DIR / name
        stamp = re.search(r"-(20\d{6}T\d{6}Z)", name)
        if stamp:
            try:
                dt = datetime.strptime(stamp.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                changes.append({"t": int(dt.timestamp() * 1000), "title": label,
                                "category": "config", "source": str(p), "exists": p.exists()})
            except ValueError:
                pass
    incidents = []
    for inc in knowledge.get("incidents", []):
        try:
            start = int(datetime.fromisoformat(inc["start"]).timestamp() * 1000)
            end = int(datetime.fromisoformat(inc["end"]).timestamp() * 1000)
        except Exception:
            continue
        incidents.append({"id": inc["id"], "title": inc["title"], "start": start, "end": end,
                          "entities": inc.get("entities", []), "summary": inc.get("summary", "")})
    return {"generated_at": iso_now(), "bucket_seconds": 900, "samples": samples,
            "config_changes": sorted(changes, key=lambda x: x["t"]),
            "incidents": sorted(incidents, key=lambda x: x["start"])}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", action="store_true")
    args = ap.parse_args(argv)
    if not args.build:
        ap.print_help()
        return 2
    OBS.mkdir(parents=True, exist_ok=True)
    knowledge = get_json(KNOWLEDGE, {})
    records, sysdoc = collect()
    (OBS / "error-raw.json").write_text(json.dumps(records, indent=1, sort_keys=True), encoding="utf-8")
    timeline = build_timeline(knowledge)
    (OBS / "incident-timeline.json").write_text(json.dumps(timeline, sort_keys=True), encoding="utf-8")
    summary = {"raw_records": len(records), "total_occurrences": sum(r["count"] for r in records),
               "timeline_buckets": len(timeline["samples"]),
               "config_changes": len(timeline["config_changes"]),
               "incidents": len(timeline["incidents"]),
               "sources": sorted({r["source"] for r in records})}
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
