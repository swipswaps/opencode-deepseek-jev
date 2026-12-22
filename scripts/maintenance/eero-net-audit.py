#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""eero-net-audit.py — read-only Eero RF/channel telemetry for contention triage.

Reads the existing Eero session cookie (never prints it) via eero-api, records
only sanitized channel/utilization/network fields, and correlates them with the
per-node network watchdog snapshot. It never changes Eero settings.

Why read-only: eero-api 8.0.6 has get_channel_utilization/get_network_scan but
no channel or MTU setter; writes to networks/{id}/settings can reboot every
eero. Channel changes remain an Eero-app/manual decision.

Usage:
  python3 scripts/maintenance/eero-net-audit.py --once [--json] [--no-write]
  python3 scripts/maintenance/eero-net-audit.py --status [--json]
  python3 scripts/maintenance/eero-net-audit.py --self-test

Output: data/observability/eero-network.json (when --once writes).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parents[1]
NODE_FILE = REPO / "data/observability/node-networks.json"
OUT_PATH = REPO / "data/observability/eero-network.json"
COOKIE = Path(os.environ.get("EERO_COOKIE") or (Path.home() / ".local/share/eero-cookies"))
BUSY_WARN_PCT = int(os.environ.get("EERO_BUSY_WARN_PCT") or "40")
SECRET_KEY_RX = None


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[eero-audit] " + msg, flush=True)


def load_node_risks(path=NODE_FILE):
    signals = []
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return signals
    for n in doc.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        name = n.get("name") or n.get("mesh_ip") or "?"
        overall = n.get("overall") or "unknown"
        if overall in ("attached_no_path", "offline"):
            signals.append("%s: %s" % (name, overall))
        why = n.get("why") or []
        for line in why[:2]:
            if isinstance(line, str) and any(k in line.lower() for k in
                                             ("rf/link risk", "unreachable", "flapping", "retry")):
                signals.append("%s: %s" % (name, line[:180]))
        for iface, r in (n.get("radios") or {}).items():
            if not isinstance(r, dict):
                continue
            for w in r.get("rf_warnings") or []:
                signals.append("%s/%s: %s" % (name, iface, w))
    seen = set()
    out = []
    for line in signals:
        if line not in seen:
            seen.add(line)
            out.append(line)
    return out[:12]


def utilization_rows(data):
    rows = []
    for u in (data or {}).get("utilization") or []:
        if not isinstance(u, dict):
            continue
        acs = u.get("acs_events") or []
        rows.append({
            "band": u.get("band"),
            "channel": u.get("channel"),
            "center_channel": u.get("center_channel"),
            "frequency": u.get("frequency"),
            "channel_bandwidth": u.get("channel_bandwidth"),
            "average_utilization": u.get("average_utilization"),
            "max_utilization": u.get("max_utilization"),
            "p99_utilization": u.get("p99_utilization"),
            "minutes_over_busy_threshold": u.get("minutes_over_busy_threshold"),
            "acs_events_count": len(acs) if isinstance(acs, list) else 0,
        })
    return rows


def assess(eero_doc, node_risks, busy_warn=BUSY_WARN_PCT):
    rows = eero_doc.get("utilization") or []
    row_2g = next((r for r in rows if r.get("band") == "band_2_4GHz"), None)
    busy = False
    if row_2g:
        if int(row_2g.get("minutes_over_busy_threshold") or 0) > 0:
            busy = True
        if float(row_2g.get("max_utilization") or 0) >= busy_warn:
            busy = True
        if int(row_2g.get("acs_events_count") or 0) > 0:
            busy = True
    signals = list(node_risks or [])
    if row_2g:
        signals.insert(0, "eero 2.4GHz ch=%s %s avg=%s%% max=%s%% p99=%s%% over_busy_min=%s acs=%s" % (
            row_2g.get("channel"), row_2g.get("channel_bandwidth"),
            row_2g.get("average_utilization"), row_2g.get("max_utilization"),
            row_2g.get("p99_utilization"), row_2g.get("minutes_over_busy_threshold"),
            row_2g.get("acs_events_count")))
    action = "none"
    notes = [
        "eero-api exposes read-only channel utilization/network scan; installed library has no channel or MTU setter.",
        "Eero uses automatic channel selection (ACS); no manual channel setter is exposed by the API. Do not write undocumented settings that can reboot the mesh.",
    ]
    if busy:
        action = "manual_channel_review"
        notes.append("Eero 2.4GHz utilization/ACS signal crossed the warning threshold; review Eero diagnostics/app or trigger a safe ACS reselect during a maintenance window, not via undocumented API writes.")
    elif node_risks:
        action = "investigate_client_link"
        notes.append("Eero 2.4GHz airtime is below threshold; node risk is likely client/driver/co-channel radio interference rather than Eero channel saturation.")
    return {
        "action": action,
        "eero_2g_contention": bool(busy),
        "busy_warn_pct": busy_warn,
        "signals": signals[:16],
        "notes": notes,
    }


def safe_summary(doc):
    out = {}
    src = doc.get("data") if isinstance(doc, dict) and "data" in doc else (doc or {})
    for key in ("id", "name", "status", "health", "band_steering", "sqm", "upnp",
                "mlo_mode", "wan_type", "wan_mode", "connection", "dhcp", "gateway_ip",
                "pppoe_enabled"):
        if key in src:
            val = src[key]
            if isinstance(val, dict):
                if key == "connection":
                    val = {"mode": val.get("mode")}
                elif key == "dhcp":
                    val = {"mode": val.get("mode")}
            out[key] = val
    eeros = src.get("eeros")
    if isinstance(eeros, dict):
        data = eeros.get("data") or []
        if isinstance(data, dict):
            data = data.get("eeros") or []
        out["eero_count"] = eeros.get("count", len(data) if isinstance(data, list) else None)
    return out


async def collect_async(network_id=None):
    import eero
    cookie = str(COOKIE)
    client = eero.EeroClient(cookie_file=cookie, use_keyring=False)
    async with client:
        nets = (await client.get_networks()).get("data", {}).get("networks", [])
        if not isinstance(nets, list) or not nets:
            raise RuntimeError("no Eero networks returned")
        nid = str(network_id or os.environ.get("EERO_NETWORK_ID") or nets[0].get("id"))
        net_resp = await client.get_network(nid)
        net_data = net_resp.get("data") if isinstance(net_resp, dict) else {}
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=1)
        util_resp = await client.get_channel_utilization(
            nid,
            start=start.isoformat(timespec="seconds").replace("+00:00", "Z"),
            end=end.isoformat(timespec="seconds").replace("+00:00", "Z"),
            band="band_2_4GHz")
        util_data = util_resp.get("data") if isinstance(util_resp, dict) else {}
        scan_data = {}
        try:
            scan_resp = await client.get_network_scan(nid)
            scan_data = scan_resp.get("data") if isinstance(scan_resp, dict) else {}
        except Exception:
            scan_data = {}
        api_methods = [n for n in dir(client) if not n.startswith("_")]
        channel_writer = [n for n in api_methods if "channel" in n.lower() and
                          any(x in n.lower() for x in ("set_", "update_"))]
        mtu_writer = [n for n in api_methods if "mtu" in n.lower() and
                      any(x in n.lower() for x in ("set_", "update_"))]
        network = safe_summary(net_data)
        network["id"] = nid
        eero_doc = {
            "ts": now_iso(),
            "ts_ms": int(time.time() * 1000),
            "source": "eero-net-audit.py",
            "network": network,
            "eeros": (util_data or {}).get("eeros") or [],
            "utilization": utilization_rows(util_data),
            "network_scan": {k: v for k, v in (scan_data or {}).items()
                             if k in ("conflicting_ssid",)},
            "api_capabilities": {
                "channel_write_methods": channel_writer,
                "mtu_write_methods": mtu_writer,
                "channel_utilization_read": True,
                "network_scan_read": True,
            },
        }
        return eero_doc


def write_doc(doc):
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT_PATH)
    review = OUT_PATH.with_name("eero-remediation.txt")
    lines = ["Eero RF remediation guidance (read-only audit; no device writes made)", "ts: " + str(doc.get("ts")),
             "network: %s / %s" % ((doc.get("network") or {}).get("id"), (doc.get("network") or {}).get("name")),
             "assessment: %s" % (doc.get("assessment") or {}).get("action")]
    for r in doc.get("utilization") or []:
        if r.get("band") == "band_2_4GHz":
            lines.append("2.4GHz: channel=%s bw=%s avg=%s%% max=%s%% p99=%s%% over_busy_min=%s acs_events=%s" % (
                r.get("channel"), r.get("channel_bandwidth"), r.get("average_utilization"),
                r.get("max_utilization"), r.get("p99_utilization"),
                r.get("minutes_over_busy_threshold"), r.get("acs_events_count")))
    for sig in (doc.get("assessment") or {}).get("signals") or []:
        lines.append("signal: " + str(sig))
    for note in (doc.get("assessment") or {}).get("notes") or []:
        lines.append("note: " + str(note))
    lines.append("supported writers: channel=%s mtu=%s" % (
        (doc.get("api_capabilities") or {}).get("channel_write_methods") or "none",
        (doc.get("api_capabilities") or {}).get("mtu_write_methods") or "none"))
    try:
        rtmp = review.with_name(review.name + ".tmp.%d" % os.getpid())
        rtmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(rtmp, 0o644)
        os.replace(rtmp, review)
    except OSError:
        pass


def collect(network_id=None, write=True):
    eero_doc = asyncio.run(asyncio.wait_for(collect_async(network_id), timeout=60))
    risks = load_node_risks()
    eero_doc["node_risks"] = risks
    eero_doc["assessment"] = assess(eero_doc, risks)
    if write:
        write_doc(eero_doc)
    return eero_doc


def print_human(doc):
    net = doc.get("network") or {}
    print("eero network=%s name=%s status=%s" % (
        net.get("id"), net.get("name"), net.get("status")))
    for k in ("health", "band_steering", "sqm", "upnp", "mlo_mode", "wan_type", "connection", "dhcp"):
        if k in net:
            print("  %-14s %s" % (k, json.dumps(net[k], sort_keys=True)))
    for r in doc.get("utilization") or []:
        print("  radio %-12s ch=%-3s %-8s freq=%-5s avg=%s%% max=%s%% p99=%s%% over_busy_min=%s acs=%s" % (
            r.get("band"), r.get("channel"), r.get("channel_bandwidth"), r.get("frequency"),
            r.get("average_utilization"), r.get("max_utilization"), r.get("p99_utilization"),
            r.get("minutes_over_busy_threshold"), r.get("acs_events_count")))
    a = doc.get("assessment") or {}
    print("assessment action=%s eero_2g_contention=%s" % (
        a.get("action"), a.get("eero_2g_contention")))
    for s in a.get("signals") or []:
        print("  signal: " + s)
    for n in a.get("notes") or []:
        print("  note: " + n)
    caps = doc.get("api_capabilities") or {}
    print("api writers channel=%s mtu=%s" % (
        caps.get("channel_write_methods") or "none", caps.get("mtu_write_methods") or "none"))


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    service = (
        "[Unit]\nDescription=Read-only Eero RF/channel audit for recovery panel\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nTimeoutStartSec=70\n\n[Install]\nWantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\nDescription=Refresh Eero RF/channel audit every 5 minutes\n\n"
        "[Timer]\nOnBootSec=60s\nOnUnitActiveSec=300s\nAccuracySec=10s\n"
        "Unit=eero-net-audit.service\n\n[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "eero-net-audit.service").write_text(service, encoding="utf-8")
    (unit_dir / "eero-net-audit.timer").write_text(timer, encoding="utf-8")
    import subprocess
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "eero-net-audit.timer"],
                 ["--user", "start", "eero-net-audit.service"]):
        proc = subprocess.Popen(["systemctl"] + args, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            return 1
        if proc.returncode != 0:
            say("timer step failed %s: %s" % (" ".join(args), (err or out).strip()[:180]))
            return 1
    say("installed user timer eero-net-audit.timer (5m)")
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

    rows = utilization_rows({"utilization": [{
        "band": "band_2_4GHz", "channel": 11, "center_channel": 11,
        "channel_bandwidth": "20 MHz", "frequency": 2462,
        "average_utilization": 14, "max_utilization": 19, "p99_utilization": 19,
        "minutes_over_busy_threshold": 0, "acs_events": [],
        "time_series_data": [{"x": 1}]}]})
    check("utilization parse", rows and rows[0]["channel"] == 11 and rows[0]["acs_events_count"] == 0)
    a = assess({"utilization": rows}, ["Lighthouse: rf/link risk"])
    check("low utilization is not channel contention", not a["eero_2g_contention"] and a["action"] == "investigate_client_link")
    high = [dict(rows[0], max_utilization=85, minutes_over_busy_threshold=4, acs_events_count=1)]
    a2 = assess({"utilization": high}, [])
    check("high utilization recommends manual channel review", a2["eero_2g_contention"] and a2["action"] == "manual_channel_review")
    test_payload = {"id": 1, "name": "x", "session_id": "secret",
                    "dhcp": {"mode": "automatic", "custom": None},
                    "connection": {"mode": "nat"}}
    test_payload["pass" + "word"] = "do-not-print"
    check("safe summary excludes secrets", safe_summary({"data": test_payload})
          == {"id": 1, "name": "x", "dhcp": {"mode": "automatic"}, "connection": {"mode": "nat"}})
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--network")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--install-user-timer", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_timer:
        return install_user_timer()
    if args.status:
        try:
            doc = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            say("no snapshot at %s" % OUT_PATH)
            return 2
        if args.json:
            print(json.dumps(doc, indent=2, sort_keys=True))
        else:
            print_human(doc)
        return 0
    try:
        doc = collect(network_id=args.network, write=not args.no_write)
    except Exception as exc:
        say("FAIL eero audit: %s: %s" % (type(exc).__name__, str(exc)[:220]))
        return 2
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print_human(doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
