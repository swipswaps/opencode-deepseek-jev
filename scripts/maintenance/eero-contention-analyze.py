#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""eero-contention-analyze.py — read-only Eero 24h contention + soak correlation.

Fetches Eero channel utilization for the last 24 hours (read-only), computes
spike/busy statistics, correlates unique Eero snapshots in mesh soak samples
with Lighthouse b43 retry ratios, and writes:
  data/observability/eero-contention-analysis.json
  data/observability/eero-contention-analysis.txt
No Eero writes or channel/MTU changes are made.

Usage: python3 scripts/maintenance/eero-contention-analyze.py --once|--status|--self-test
"""

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
SOAK = OBS / "mesh-soak-samples.jsonl"
EERO = OBS / "eero-network.json"
OUT_JSON = OBS / "eero-contention-analysis.json"
OUT_TXT = OBS / "eero-contention-analysis.txt"
COOKIE = Path(os.environ.get("EERO_COOKIE") or (Path.home() / ".local/share/eero-cookies"))
BUSY_WARN = 40


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[eero-analysis] " + msg, flush=True)


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default if default is not None else {}


def load_samples():
    rows = []
    try:
        for line in SOAK.read_text(encoding="utf-8").splitlines()[-4000:]:
            try:
                r = json.loads(line)
                if isinstance(r, dict):
                    rows.append(r)
            except ValueError:
                pass
    except OSError:
        pass
    return rows


def unique_eero_snapshots(samples):
    seen = {}
    for row in samples:
        e = row.get("eero") or {}
        ts = e.get("ts")
        if not ts:
            continue
        rec = seen.setdefault(ts, {
            "ts": ts, "channel": e.get("channel"), "avg_util": e.get("avg_util"),
            "max_util": e.get("max_util"), "over_busy_min": e.get("over_busy_min"),
            "contention": e.get("contention"), "samples": 0,
            "lighthouse_retry": [], "ws24_retry": [], "darkhouse_retry": [],
        })
        rec["samples"] += 1
        for n in row.get("nodes") or []:
            name = n.get("name")
            rr = n.get("retry_ratio")
            if name == "Lighthouse" and rr is not None:
                rec["lighthouse_retry"].append(float(rr))
            elif name == "ws24" and rr is not None:
                rec["ws24_retry"].append(float(rr))
            elif name == "Darkhouse" and rr is not None:
                rec["darkhouse_retry"].append(float(rr))
    out = []
    for ts, rec in sorted(seen.items()):
        for key in ("lighthouse_retry", "ws24_retry", "darkhouse_retry"):
            vals = rec[key]
            rec[key + "_avg"] = round(sum(vals) / len(vals), 4) if vals else None
            del rec[key]
        out.append(rec)
    return out


def pearson(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return None
    xv = [p[0] for p in pairs]
    yv = [p[1] for p in pairs]
    mx, my = statistics.fmean(xv), statistics.fmean(yv)
    num = sum((x - mx) * (y - my) for x, y in pairs)
    den = math.sqrt(sum((x - mx) ** 2 for x in xv) * sum((y - my) ** 2 for y in yv))
    return round(num / den, 3) if den else None


def analyze_series(series, warn=BUSY_WARN):
    busy_vals = []
    spikes = []
    for point in series or []:
        try:
            ts_ms = int(point.get("timestamp") or 0)
            busy = float(point.get("busy") or 0)
        except (TypeError, ValueError):
            continue
        busy_vals.append(busy)
        if busy >= warn:
            spikes.append({
                "ts": datetime.fromtimestamp(ts_ms / 1000.0, timezone.utc).astimezone().isoformat(timespec="seconds")
                if ts_ms else "",
                "busy": busy, "noise": point.get("noise"),
                "rx_tx": point.get("rx_tx"), "rx_other": point.get("rx_other"),
            })
    if not busy_vals:
        return {"points": 0}
    spikes.sort(key=lambda x: (-x["busy"], x["ts"]))
    vals_sorted = sorted(busy_vals)
    p95 = vals_sorted[int(0.95 * (len(vals_sorted) - 1))]
    p99 = vals_sorted[int(0.99 * (len(vals_sorted) - 1))]
    return {
        "points": len(busy_vals),
        "avg_busy": round(statistics.fmean(busy_vals), 2),
        "max_busy": round(max(busy_vals), 2),
        "p95_busy": round(p95, 2),
        "p99_busy": round(p99, 2),
        "warn_threshold": warn,
        "samples_at_or_above_warn": len(spikes),
        "top_spikes": spikes[:12],
    }


def build_recommendation(series_stats, snapshots, corr):
    notes = [
        "No Eero API writes were attempted: eero-api exposes read-only channel utilization/scan, no channel or MTU setter.",
        "Eero channel selection is automatic (ACS); a short spike is not equivalent to a persistent channel change being safe or available.",
        "Do not write undocumented Eero settings that can reboot the mesh.",
    ]
    action = "monitor_read_only"
    n_busy_snaps = sum(1 for s in snapshots if s.get("contention"))
    n_busy_series = int(series_stats.get("samples_at_or_above_warn") or 0)
    avg_busy = float(series_stats.get("avg_busy") or 0)
    notes.append("Rolling 1h snapshot flags=%d are NOT a sustained count (same 54%% spike repeats across overlapping windows); authoritative 24h series >=40%% samples=%d, avg=%.1f%%." % (
        n_busy_snaps, n_busy_series, avg_busy))
    if n_busy_series >= 3 or avg_busy >= BUSY_WARN:
        action = "manual_maintenance_review"
        notes.append("24h Eero 2.4GHz contention crossed sustained threshold: review Eero app diagnostics in a maintenance window; consider ACS replan/reseat/relocate if confirmed.")
    else:
        notes.append("24h Eero 2.4GHz series has not crossed sustained threshold; continue read-only monitoring, no Eero writes.")
    if corr is not None and abs(corr) >= 0.5:
        notes.append("Lighthouse b43 retry ratio correlates with Eero 2.4GHz max utilization across snapshots (r=%.2f); check co-channel interference timing before changing Eero." % corr)
    elif corr is not None:
        notes.append("Lighthouse b43 retry ratio shows weak correlation with Eero 2.4GHz max utilization (r=%.2f); b43 driver/radio risk remains independently significant." % corr)
    else:
        notes.append("Not enough paired snapshots to compute a stable Eero-vs-b43 correlation; keep collecting soak samples.")
    return action, notes


async def fetch_eero_24h():
    import eero
    client = eero.EeroClient(cookie_file=str(COOKIE), use_keyring=False)
    async with client:
        nets = (await client.get_networks()).get("data", {}).get("networks", [])
        if not isinstance(nets, list) or not nets:
            raise RuntimeError("no networks")
        nid = str(nets[0].get("id"))
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=24)
        fmt = lambda d: d.isoformat(timespec="seconds").replace("+00:00", "Z")
        util = await client.get_channel_utilization(nid, start=fmt(start), end=fmt(end), band="band_2_4GHz")
        data = util.get("data") if isinstance(util, dict) else {}
        row = next((r for r in (data.get("utilization") or []) if r.get("band") == "band_2_4GHz"), {})
        diag = {}
        try:
            diag = (await client.get_diagnostics(nid)).get("data") or {}
        except Exception:
            diag = {}
        scan = {}
        try:
            scan = (await client.get_network_scan(nid)).get("data") or {}
        except Exception:
            scan = {}
        return {
            "network": {"id": nid, "name": next((n.get("name") for n in nets if str(n.get("id")) == nid), "")},
            "window": {"start": fmt(start), "end": fmt(end)},
            "utilization_row": {k: row.get(k) for k in (
                "band", "channel", "center_channel", "channel_bandwidth",
                "average_utilization", "max_utilization", "p99_utilization",
                "minutes_over_busy_threshold")},
            "time_series": row.get("time_series_data") or [],
            "diagnostics_status": diag.get("status") if isinstance(diag, dict) else None,
            "network_scan_conflicting_ssid": scan.get("conflicting_ssid") if isinstance(scan, dict) else None,
        }


def build_report(live=True):
    doc = load_json(EERO)
    samples = load_samples()
    snapshots = unique_eero_snapshots(samples)
    if live:
        live_doc = asyncio.run(asyncio.wait_for(fetch_eero_24h(), timeout=60))
    else:
        live_doc = doc
    series_stats = analyze_series(live_doc.get("time_series") or [], BUSY_WARN)
    c_max = [s.get("max_util") for s in snapshots]
    c_retry = [s.get("lighthouse_retry_avg") for s in snapshots]
    corr = pearson(c_max, c_retry)
    action, notes = build_recommendation(series_stats, snapshots, corr)
    row = live_doc.get("utilization_row") or {}
    report = {
        "ts": now_iso(),
        "source": "eero-contention-analyze.py",
        "read_only": True,
        "eero_24h": {
            "network": live_doc.get("network"),
            "window": live_doc.get("window"),
            "utilization": row,
            "series_stats": series_stats,
            "diagnostics_status": live_doc.get("diagnostics_status"),
            "network_scan_conflicting_ssid": live_doc.get("network_scan_conflicting_ssid"),
        },
        "soak_snapshots": snapshots,
        "correlation": {
            "metric": "Lighthouse retry_ratio avg vs Eero 2.4GHz max_util unique snapshots",
            "pairs": len([1 for x, y in zip(c_max, c_retry) if x is not None and y is not None]),
            "pearson_r": corr,
        },
        "recommendation": {"action": action, "notes": notes},
    }
    OUT_JSON.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["Eero 2.4GHz contention analysis (read-only)", "ts: " + report["ts"],
             "network: %s %s" % ((live_doc.get("network") or {}).get("id"), (live_doc.get("network") or {}).get("name")),
             "24h utilization: channel=%s bw=%s avg=%s%% max=%s%% p99=%s%% over_busy_min=%s" % (
                 row.get("channel"), row.get("channel_bandwidth"), row.get("average_utilization"),
                 row.get("max_utilization"), row.get("p99_utilization"), row.get("minutes_over_busy_threshold")),
             "series: points=%s avg=%s%% max=%s%% p95=%s%% p99=%s%% >=%s%%=%s" % (
                 series_stats.get("points"), series_stats.get("avg_busy"), series_stats.get("max_busy"),
                 series_stats.get("p95_busy"), series_stats.get("p99_busy"), BUSY_WARN,
                 series_stats.get("samples_at_or_above_warn")),
             "diagnostics: %s; network_scan_conflicting_ssid=%s" % (
                 live_doc.get("diagnostics_status"), live_doc.get("network_scan_conflicting_ssid")),
             "soak snapshots: %s (contention=%s)" % (len(snapshots), sum(1 for s in snapshots if s.get("contention"))),
             "correlation: %s" % json.dumps(report["correlation"], sort_keys=True),
             "action: %s" % action]
    for n in notes:
        lines.append("note: " + n)
    for s in snapshots[-8:]:
        lines.append("snap %s max=%s%% avg=%s%% contention=%s lighthouse_retry=%s" % (
            s.get("ts"), s.get("max_util"), s.get("avg_util"), s.get("contention"), s.get("lighthouse_retry_avg")))
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    stats = analyze_series([{"timestamp": 1000, "busy": 10}, {"timestamp": 2000, "busy": 45},
                            {"timestamp": 3000, "busy": 55}, {"timestamp": 4000, "busy": 20}], 40)
    check("series stats", stats["max_busy"] == 55 and stats["samples_at_or_above_warn"] == 2)
    check("pearson positive", pearson([1, 2, 3], [2, 4, 6]) == 1.0)
    check("pearson insufficient", pearson([1], [2]) is None)
    action, notes = build_recommendation({"samples_at_or_above_warn": 3}, [{"contention": True}, {"contention": True}], 0.7)
    check("manual review recommendation", action == "manual_maintenance_review" and
          any("correlates" in n for n in notes))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--no-live", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.status:
        try:
            print(OUT_TXT.read_text(encoding="utf-8"))
            return 0
        except OSError:
            say("no analysis yet")
            return 2
    try:
        report = build_report(live=not args.no_live)
    except Exception as exc:
        say("FAIL: %s: %s" % (type(exc).__name__, str(exc)[:200]))
        return 2
    print(OUT_TXT.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
