#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""mesh-soak-report.py — read-only soak/evidence rollup for the mesh.

Collects per-node watchdog state and event histories over SSH (no topology
changes), correlates gateway/WAN MTU and Eero RF utilization, appends one
sample to data/observability/mesh-soak-samples.jsonl, and writes:
  data/observability/mesh-soak-report.json
  data/observability/mesh-soak-report.md
Metrics: Wi-Fi retry ratio / beacon loss, attached_no_path incidents, recovery
success/failure and latency, MTU evidence, Eero 2.4GHz utilization.

Usage:
  python3 scripts/maintenance/mesh-soak-report.py --once [--json]
  python3 scripts/maintenance/mesh-soak-report.py --status
  python3 scripts/maintenance/mesh-soak-report.py --install-user-timer
  python3 scripts/maintenance/mesh-soak-report.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
NETWORKS = OBS / "node-networks.json"
WAN_MTU = OBS / "wan-mtu.json"
EERO = OBS / "eero-network.json"
EERO_ANALYSIS = OBS / "eero-contention-analysis.json"
REPORT_JSON = OBS / "mesh-soak-report.json"
REPORT_MD = OBS / "mesh-soak-report.md"
SAMPLES = OBS / "mesh-soak-samples.jsonl"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]
FAIL_STATES = ("attached_no_path", "offline")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[soak] " + msg, flush=True)


def run(argv, timeout=25):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default if default is not None else {}


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def read_events_local(path):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-600:]:
        try:
            e = json.loads(line)
            if isinstance(e, dict):
                out.append(e)
        except ValueError:
            pass
    return out


def fetch_node_events(node):
    path = node.get("event_path") or ""
    if not path:
        return []
    if node.get("local"):
        return read_events_local(path)
    user = node.get("user") or "owner"
    ip = node.get("mesh_ip") or ""
    if not ip:
        return []
    cmd = ["ssh"] + SSH_OPTS + ["%s@%s" % (user, ip), "tail -n 600 %s" % path]
    rc, out, err = run(cmd, timeout=18)
    if rc != 0:
        return []
    events = []
    for line in out.splitlines():
        try:
            e = json.loads(line)
            if isinstance(e, dict):
                events.append(e)
        except ValueError:
            pass
    return events


def analyze_events(events):
    state = {"incidents": 0, "recoveries_ok": 0, "recoveries_fail": 0,
             "recovery_latencies_s": [], "last_recovery": None,
             "last_incident": None, "state_changes": 0, "evidence_events": 0,
             "actions": {}}
    in_incident_since = None
    in_incident_overall = None
    for ev in sorted(events, key=lambda e: parse_ts(e.get("ts")) or 0):
        typ = ev.get("type")
        ts = parse_ts(ev.get("ts"))
        if typ == "state_change":
            state["state_changes"] += 1
            overall = ev.get("overall")
            if overall in FAIL_STATES:
                if in_incident_since is None:
                    in_incident_since = ts
                    in_incident_overall = overall
                    state["incidents"] += 1
                state["last_incident"] = {"ts": ev.get("ts"), "overall": overall,
                                          "why": (ev.get("why") or [])[:3]}
            elif overall in ("healthy", "degraded") and in_incident_since is not None:
                if ts is not None and in_incident_since is not None:
                    state["recovery_latencies_s"].append(round(max(0.0, ts - in_incident_since), 1))
                in_incident_since = None
        elif typ == "evidence":
            state["evidence_events"] += 1
        elif typ == "recovery":
            attempt = ev.get("attempt") or {}
            action = attempt.get("action") or "unknown"
            state["actions"][action] = state["actions"].get(action, 0) + 1
            ok = bool(attempt.get("ok"))
            if ok:
                state["recoveries_ok"] += 1
                if in_incident_since is not None and ts is not None:
                    state["recovery_latencies_s"].append(round(max(0.0, ts - in_incident_since), 1))
                    in_incident_since = None
                state["last_recovery"] = {"ts": ev.get("ts"), "action": action,
                                          "iface": attempt.get("iface") or "",
                                          "detail": (attempt.get("detail") or "")[:200]}
            else:
                state["recoveries_fail"] += 1
    lats = state.get("recovery_latencies_s") or []
    state["recovery_latency_avg_s"] = round(sum(lats) / len(lats), 1) if lats else None
    state["recovery_latency_max_s"] = max(lats) if lats else None
    state["recovery_latencies_s"] = lats[-20:]
    return state


def node_overview(node):
    radios = node.get("radios") or {}
    primary = node.get("primary_if") or ""
    r = radios.get(primary) or {}
    mtu = node.get("mtu_probe") or {}
    return {
        "name": node.get("name"),
        "mesh_ip": node.get("mesh_ip"),
        "online": node.get("online"),
        "mode": node.get("mode"),
        "recovery_enabled": node.get("recovery_enabled"),
        "overall": node.get("overall"),
        "primary_if": primary,
        "driver": r.get("driver"),
        "retry_ratio": r.get("retry_ratio"),
        "beacon_loss": r.get("beacon_loss"),
        "beacon_rx": r.get("beacon_rx"),
        "signal_dbm": r.get("signal_dbm"),
        "gateway_ok": r.get("gateway_ok"),
        "rf_warnings": r.get("rf_warnings") or [],
        "mtu": mtu.get("mtu"),
        "mtu_ok": mtu.get("ok"),
        "why": (node.get("why") or [])[:2],
    }


def eero_overview():
    e = read_json(EERO)
    a = e.get("assessment") or {}
    row = next((r for r in (e.get("utilization") or []) if r.get("band") == "band_2_4GHz"), {})
    return {"ts": e.get("ts"), "network": (e.get("network") or {}).get("id"),
            "name": (e.get("network") or {}).get("name"),
            "action": a.get("action"), "contention": a.get("eero_2g_contention"),
            "channel": row.get("channel"), "bandwidth": row.get("channel_bandwidth"),
            "avg_util": row.get("average_utilization"), "max_util": row.get("max_utilization"),
            "over_busy_min": row.get("minutes_over_busy_threshold"),
            "acs_events": row.get("acs_events_count")}


def wan_overview():
    w = read_json(WAN_MTU)
    return {"ts": w.get("ts"), "ok": w.get("ok"), "issues": w.get("issues") or [],
            "nodes": [{"name": n.get("name") or n.get("host"), "gateway_mtu": (n.get("gateway") or {}).get("mtu"),
                       "wan_mtu": (n.get("wan") or {}).get("mtu"),
                       "iface": n.get("iface"), "interface_mtu": n.get("interface_mtu")}
                      for n in (w.get("nodes") or [])]}


def sample_history():
    rows = []
    try:
        lines = SAMPLES.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines[-2000:]:
        try:
            r = json.loads(line)
            if isinstance(r, dict):
                rows.append(r)
        except ValueError:
            pass
    return rows


def compute_alerts(samples, b43_threshold=0.60, b43_consecutive=3, eero_busy_snapshots=2,
                   eero_analysis=None):
    alerts = []
    # Sustained high retry ratio per node across the tail of samples.
    names = []
    seen = set()
    for row in samples:
        for n in row.get("nodes") or []:
            name = n.get("name")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    for name in names:
        streak = 0
        latest = None
        for row in samples:
            n = next((x for x in (row.get("nodes") or []) if x.get("name") == name), None)
            if not n:
                continue
            rr = n.get("retry_ratio")
            if rr is not None and float(rr) >= b43_threshold:
                streak += 1
                latest = rr
            else:
                streak = 0
                latest = rr
        if streak >= b43_consecutive:
            alerts.append({"kind": "node_retry_high", "node": name, "consecutive": streak,
                           "threshold": b43_threshold, "latest_retry_ratio": latest,
                           "detail": "%s retry_ratio %.3f >= %.2f for %d consecutive samples" % (
                               name, float(latest), b43_threshold, streak)})
    # Sustained Eero 2.4GHz busy/contention. Prefer the non-overlapping 24h
    # time-series analysis (rolling 1h snapshots repeat the same spike).
    if eero_analysis:
        stats = ((eero_analysis.get("eero_24h") or {}).get("series_stats") or {})
        n_busy = int(stats.get("samples_at_or_above_warn") or 0)
        avg_busy = float(stats.get("avg_busy") or 0)
        if n_busy >= 3 or avg_busy >= 40:
            alerts.append({"kind": "eero_2g_busy", "samples_at_or_above_warn": n_busy,
                           "avg_busy": avg_busy, "threshold": 3,
                           "detail": "Eero 24h 2.4GHz series: %d samples >= warn, avg %.1f%%" % (n_busy, avg_busy)})
    else:
        seen_ts = []
        busy_streak = 0
        latest_eero = None
        for row in samples:
            e = row.get("eero") or {}
            ts = e.get("ts")
            if not ts or ts in seen_ts:
                continue
            seen_ts.append(ts)
            busy = bool(e.get("contention")) or bool(e.get("over_busy_min") and int(e.get("over_busy_min") or 0) > 0)
            if busy:
                busy_streak += 1
                latest_eero = e
            else:
                busy_streak = 0
                latest_eero = e
        if busy_streak >= eero_busy_snapshots:
            alerts.append({"kind": "eero_2g_busy", "snapshots": busy_streak,
                           "threshold": eero_busy_snapshots,
                           "latest": {"ts": (latest_eero or {}).get("ts"),
                                      "avg_util": (latest_eero or {}).get("avg_util"),
                                      "max_util": (latest_eero or {}).get("max_util"),
                                      "over_busy_min": (latest_eero or {}).get("over_busy_min")},
                           "detail": "Eero 2.4GHz busy/contention on %d consecutive unique snapshots" % busy_streak})
    return alerts


def build_report():
    net = read_json(NETWORKS)
    nodes = []
    for n in net.get("nodes") or []:
        overview = node_overview(n)
        events = fetch_node_events(n)
        overview["event_analysis"] = analyze_events(events)
        nodes.append(overview)
    eero = eero_overview()
    wan = wan_overview()
    sample = {"ts": now_iso(), "nodes": [
        {"name": n["name"], "overall": n["overall"], "retry_ratio": n["retry_ratio"],
         "beacon_loss": n["beacon_loss"], "signal_dbm": n["signal_dbm"],
         "mtu": n["mtu"], "recoveries_ok": n["event_analysis"]["recoveries_ok"],
         "recoveries_fail": n["event_analysis"]["recoveries_fail"]}
        for n in nodes],
        "eero": eero, "wan_mtu": wan}
    rows = sample_history()
    rows.append(sample)
    OBS.mkdir(parents=True, exist_ok=True)
    try:
        if SAMPLES.exists() and SAMPLES.stat().st_size > 2_000_000:
            SAMPLES.replace(SAMPLES.with_name(SAMPLES.name + ".1"))
        with SAMPLES.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(sample, sort_keys=True) + "\n")
    except OSError:
        pass
    all_rows = rows + [sample]
    first_ts = parse_ts(all_rows[0].get("ts")) if all_rows else None
    last_ts = parse_ts(all_rows[-1].get("ts")) if all_rows else None
    eero_analysis = read_json(EERO_ANALYSIS) if EERO_ANALYSIS.is_file() else None
    alerts = compute_alerts(all_rows, eero_analysis=eero_analysis)
    report = {
        "ts": now_iso(),
        "source": "mesh-soak-report.py",
        "window": {
            "samples": len(all_rows),
            "first_sample": all_rows[0].get("ts") if all_rows else None,
            "last_sample": all_rows[-1].get("ts") if all_rows else None,
            "duration_s": round((last_ts - first_ts), 1) if first_ts and last_ts else 0,
        },
        "nodes": nodes,
        "eero": eero,
        "wan_mtu": wan,
        "totals": {
            "recoveries_ok": sum(n["event_analysis"]["recoveries_ok"] for n in nodes),
            "recoveries_fail": sum(n["event_analysis"]["recoveries_fail"] for n in nodes),
            "incidents": sum(n["event_analysis"]["incidents"] for n in nodes),
            "nodes_degraded": [n["name"] for n in nodes if n.get("overall") == "degraded"],
            "nodes_unhealthy": [n["name"] for n in nodes if n.get("overall") in FAIL_STATES],
            "mtu_issues": wan.get("issues") or [],
            "eero_action": eero.get("action"),
            "alerts": len(alerts),
        },
        "alerts": alerts,
    }
    tmp = REPORT_JSON.with_name(REPORT_JSON.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, REPORT_JSON)
    md = ["# Mesh soak/evidence report", "",
          "- generated: %s" % report["ts"],
          "- samples: %s over %s s" % (report["window"]["samples"], report["window"]["duration_s"]),
          "- totals: recoveries ok=%s fail=%s incidents=%s" % (
              report["totals"]["recoveries_ok"], report["totals"]["recoveries_fail"],
              report["totals"]["incidents"]),
          "- Eero: action=%s 2.4GHz ch=%s avg=%s%% max=%s%% contention=%s" % (
              eero.get("action"), eero.get("channel"), eero.get("avg_util"),
              eero.get("max_util"), eero.get("contention")),
          "- WAN/gateway MTU: ok=%s issues=%s" % (wan.get("ok"), "; ".join(wan.get("issues") or []) or "none"),
          "", "| node | overall | driver | retry | beacon_loss | incidents | rec_ok/fail | latency avg/max s | MTU |",
          "|---|---|---|---|---|---|---|---|---|"]
    for n in nodes:
        ea = n["event_analysis"]
        md.append("| %s | %s | %s | %s | %s | %s | %s/%s | %s/%s | %s |" % (
            n["name"], n["overall"], n["driver"], n["retry_ratio"], n["beacon_loss"],
            ea["incidents"], ea["recoveries_ok"], ea["recoveries_fail"],
            ea.get("recovery_latency_avg_s"), ea.get("recovery_latency_max_s"), n["mtu"]))
    md += ["", "## Alerts", ""]
    if report.get("alerts"):
        for a in report["alerts"]:
            md.append("- ALERT [%s] %s" % (a.get("kind"), a.get("detail")))
    else:
        md.append("- none")
    md += ["", "## Latest incident/recovery evidence", ""]
    for n in nodes:
        ea = n["event_analysis"]
        if ea.get("last_incident"):
            md.append("- %s last incident: %s %s" % (n["name"], ea["last_incident"].get("ts"),
                                                    ea["last_incident"].get("overall")))
        if ea.get("last_recovery"):
            md.append("- %s last recovery: %s %s iface=%s" % (
                n["name"], ea["last_recovery"].get("ts"), ea["last_recovery"].get("action"),
                ea["last_recovery"].get("iface")))
    REPORT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    return report


def print_report(report):
    print("soak ts=%s samples=%s duration_s=%s" % (
        report["ts"], report["window"]["samples"], report["window"]["duration_s"]))
    print("totals:", json.dumps(report["totals"], sort_keys=True))
    for n in report["nodes"]:
        ea = n["event_analysis"]
        print("  %-12s overall=%-16s driver=%-9s retry=%-6s beacon=%-5s incidents=%-2s rec=%s/%s lat=%s/%s mtu=%s" % (
            n["name"], n["overall"], n["driver"], n["retry_ratio"], n["beacon_loss"],
            ea["incidents"], ea["recoveries_ok"], ea["recoveries_fail"],
            ea.get("recovery_latency_avg_s"), ea.get("recovery_latency_max_s"), n["mtu"]))
    print("  eero:", json.dumps(report["eero"], sort_keys=True)[:300])
    print("  wan_mtu:", json.dumps(report["wan_mtu"], sort_keys=True)[:300])
    print("  alerts:", json.dumps(report.get("alerts") or [], sort_keys=True)[:500])


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    service = (
        "[Unit]\nDescription=Mesh soak/evidence rollup\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nIOSchedulingClass=idle\nTimeoutStartSec=60\n\n[Install]\nWantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\nDescription=Append mesh soak sample every minute\n\n"
        "[Timer]\nOnBootSec=120s\nOnUnitActiveSec=60s\nAccuracySec=10s\n"
        "RandomizedDelaySec=13s\n"
        "Unit=mesh-soak-report.service\n\n[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "mesh-soak-report.service").write_text(service, encoding="utf-8")
    (unit_dir / "mesh-soak-report.timer").write_text(timer, encoding="utf-8")
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "mesh-soak-report.timer"],
                 ["--user", "start", "mesh-soak-report.service"]):
        rc, out, err = run(["systemctl"] + args, timeout=30)
        if rc != 0:
            say("timer step failed %s: %s" % (" ".join(args), (err or out).strip()[:160]))
            return 1
    say("installed user timer mesh-soak-report.timer (60s)")
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    events = [
        {"ts": "2026-01-01T00:00:00-05:00", "type": "state_change", "overall": "attached_no_path",
         "why": ["gateway unreachable"]},
        {"ts": "2026-01-01T00:00:05-05:00", "type": "recovery",
         "attempt": {"action": "reconnect_primary", "ok": True, "iface": "wlpX", "detail": "down/up"}},
        {"ts": "2026-01-01T00:01:00-05:00", "type": "state_change", "overall": "healthy"},
    ]
    a = analyze_events(events)
    check("incident counted", a["incidents"] == 1)
    check("recovery counted", a["recoveries_ok"] == 1 and a["recoveries_fail"] == 0)
    check("recovery latency computed", a["recovery_latency_avg_s"] == 5.0)
    check("actions grouped", a["actions"].get("reconnect_primary") == 1)
    bad = analyze_events([{"ts": "2026-01-01T00:00:00Z", "type": "state_change", "overall": "offline"},
                          {"ts": "2026-01-01T00:00:10Z", "type": "state_change", "overall": "healthy"}])
    check("natural recovery latency", bad["recovery_latency_avg_s"] == 10.0)
    samples = [
        {"nodes": [{"name": "Lighthouse", "retry_ratio": 0.7}], "eero": {"ts": "t1", "contention": True, "over_busy_min": 2}},
        {"nodes": [{"name": "Lighthouse", "retry_ratio": 0.72}], "eero": {"ts": "t1", "contention": True, "over_busy_min": 2}},
        {"nodes": [{"name": "Lighthouse", "retry_ratio": 0.68}], "eero": {"ts": "t2", "contention": True, "over_busy_min": 1}},
    ]
    alerts = compute_alerts(samples)
    kinds = {a["kind"] for a in alerts}
    check("sustained retry alert", "node_retry_high" in kinds)
    check("sustained Eero alert dedupes snapshots", "eero_2g_busy" in kinds)
    check("24h Eero series suppresses repeated rolling-window false alert",
          not any(a["kind"] == "eero_2g_busy" for a in compute_alerts(
              samples, eero_analysis={"eero_24h": {"series_stats": {"samples_at_or_above_warn": 1, "avg_busy": 14.7}}})))
    clean_samples = [{"nodes": [{"name": "Lighthouse", "retry_ratio": 0.5}], "eero": {"ts": "t1", "contention": False, "over_busy_min": 0}}]
    check("no false alert", not compute_alerts(clean_samples))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--install-user-timer", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_timer:
        return install_user_timer()
    if args.status:
        report = read_json(REPORT_JSON)
        if not report:
            say("no soak report yet")
            return 2
        print(json.dumps(report, indent=2, sort_keys=True) if args.json else json.dumps(report["totals"], sort_keys=True))
        return 0
    report = build_report()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
