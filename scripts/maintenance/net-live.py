#!/usr/bin/env python3
"""net-live.py — 1 s host network/device sampler for the :5099 dashboard.

Writes a single JSON snapshot atomically to /mnt/nvme/syswatch/live.json
(shared with the dashboard container's read-only mount). Read-only: kernel
counters, iw station dumps, nmcli state, and a bounded gateway ping. No
packet capture, no payloads, no secrets.

Settings come from the shared syswatch SQLite settings table:
  wifi.ifaces        auto | comma-separated wireless interfaces
  live.enabled       1 | 0
  live.interval_ms   1000 (clamped 250..10000)
  live.ping_enabled  1 | 0
  live.mesh_ping_enabled 1 | 0
  nebula.lighthouse_mesh  configured mesh target (e.g. 10.100.0.1)

Usage:
  python3 scripts/maintenance/net-live.py --once
  python3 scripts/maintenance/net-live.py --loop
  python3 scripts/maintenance/net-live.py --install-service
  python3 scripts/maintenance/net-live.py --uninstall-service
  python3 scripts/maintenance/net-live.py --self-test

Exit: 0 ok, 1 failure, 2 usage.
"""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime

DEFAULTS = {
    "wifi.ifaces": "auto",
    "live.enabled": "1",
    "live.interval_ms": "1000",
    "live.ping_enabled": "1",
    "live.mesh_ping_enabled": "1",
    "live.mesh_tcp_fallback": "1",
    "nebula.lighthouse_mesh": "",
    "nebula.probe_tcp_port": "4242",
}


def default_db():
    env = os.environ.get("SYSWATCH_DB") or os.environ.get("NETWORK_SETTINGS_DB")
    if env:
        return env
    for path in ("/mnt/nvme/syswatch/syswatch.db",
                 os.path.expanduser("~/.local/state/syswatch/syswatch.db")):
        parent = os.path.dirname(path)
        if os.path.isdir(parent) and os.access(parent, os.W_OK):
            return path
    return os.path.expanduser("~/.local/state/syswatch/syswatch.db")


def default_out():
    env = os.environ.get("NET_LIVE_OUT")
    if env:
        return env
    for directory in ("/mnt/nvme/syswatch", os.path.expanduser("~/.local/state/syswatch")):
        if os.path.isdir(directory) and os.access(directory, os.W_OK):
            return os.path.join(directory, "live.json")
    return os.path.expanduser("~/.local/state/syswatch/live.json")


def get_setting(db_path, key, default=None):
    if not os.path.exists(db_path):
        return DEFAULTS.get(key, default)
    try:
        db = sqlite3.connect("file:%s?mode=ro&immutable=1" % db_path, uri=True)
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        db.close()
    except sqlite3.Error:
        return DEFAULTS.get(key, default)
    if row is not None and row[0] is not None and row[0] != "":
        return row[0]
    return DEFAULTS.get(key, default)


def run(argv, timeout=1.5):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_net_dev(text):
    out = {}
    lines = text.splitlines()
    for line in lines[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        parts = rest.split()
        if len(parts) < 16:
            continue
        try:
            out[name.strip()] = {
                "rx_bytes": int(parts[0]), "rx_packets": int(parts[1]),
                "rx_errs": int(parts[2]), "rx_drop": int(parts[3]),
                "tx_bytes": int(parts[8]), "tx_packets": int(parts[9]),
                "tx_errs": int(parts[10]), "tx_drop": int(parts[11]),
            }
        except ValueError:
            continue
    return out


def read_net_dev():
    try:
        with open("/proc/net/dev", encoding="utf-8") as fh:
            return parse_net_dev(fh.read())
    except OSError:
        return {}


def parse_station(text):
    fields = {}
    for line in text.splitlines():
        if line.strip().startswith("Station "):
            continue
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        fields[key.strip().lower()] = val.strip()

    def num(key):
        v = fields.get(key)
        if not v:
            return None
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        return float(m.group(0)) if m else None

    out = {
        "associated": fields.get("associated") == "yes",
        "authorized": fields.get("authorized") == "yes",
        "signal_dbm": num("signal"),
        "signal_avg_dbm": num("signal avg"),
        "tx_bitrate_mbps": num("tx bitrate"),
        "rx_bitrate_mbps": num("rx bitrate"),
        "tx_retries": num("tx retries"),
        "tx_failed": num("tx failed"),
        "beacon_loss": num("beacon loss"),
        "beacon_rx": num("beacon rx"),
        "inactive_ms": num("inactive time"),
        "rx_bytes_station": num("rx bytes"),
        "tx_bytes_station": num("tx bytes"),
    }
    return out


def parse_iw_link(text):
    out = {"ssid": "", "freq_mhz": None, "connected": False}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Connected to "):
            out["connected"] = True
        elif s.startswith("SSID:"):
            out["ssid"] = s.split(":", 1)[1].strip()
        elif s.startswith("freq:"):
            m = re.search(r"-?\d+(?:\.\d+)?", s.split(":", 1)[1])
            out["freq_mhz"] = float(m.group(0)) if m else None
    return out


def parse_power_save(text):
    m = re.search(r"Power save:\s*(\w+)", text or "")
    return m.group(1) if m else None


def parse_default_routes(text):
    routes = {}
    for line in (text or "").splitlines():
        m = re.search(r"^default via (\S+) dev (\S+)", line.strip())
        if m:
            routes[m.group(2)] = m.group(1)
    return routes


def parse_ping_rtt(text):
    m = re.search(r"time=([0-9.]+)\s*ms", text or "")
    return float(m.group(1)) if m else None


def compute_rates(cur, prev, dt):
    if not cur or not prev or dt <= 0:
        return {"rx_bps": None, "tx_bps": None, "rx_pps": None, "tx_pps": None,
                "rx_drop_delta": None, "tx_drop_delta": None}
    def delta(k):
        return max(0, cur.get(k, 0) - prev.get(k, 0))
    return {
        "rx_bps": round(delta("rx_bytes") / dt, 1),
        "tx_bps": round(delta("tx_bytes") / dt, 1),
        "rx_pps": round(delta("rx_packets") / dt, 1),
        "tx_pps": round(delta("tx_packets") / dt, 1),
        "rx_drop_delta": delta("rx_drop"),
        "tx_drop_delta": delta("tx_drop"),
    }


def mesh_probe_doc(target, rtt=None, probed=False, reason="", method="icmp", fallback=""):
    target = (target or "").strip()
    if not target:
        return {"configured": False, "target": None, "probed": False, "up": None,
                "rtt_ms": None, "reason": "not configured", "method": method,
                "fallback": fallback, "source": "nebula.lighthouse_mesh"}
    if not probed:
        return {"configured": True, "target": target, "probed": False, "up": None,
                "rtt_ms": None, "reason": reason or "not probed", "method": method,
                "fallback": fallback, "source": "nebula.lighthouse_mesh"}
    up = rtt is not None
    return {"configured": True, "target": target, "probed": True, "up": up,
            "rtt_ms": rtt, "reason": "" if up else (reason or "no reply"),
            "method": method, "fallback": fallback,
            "source": "net-live.py %s probe" % method}


def tcp_probe_target(target, port, timeout=0.8):
    if not target or not port:
        return None
    host = target
    try:
        if ":" in target and target.rsplit(":", 1)[1].isdigit():
            host, target_port = target.rsplit(":", 1)
            port = int(target_port)
        port = int(port)
        if port <= 0 or port > 65535:
            return None
    except ValueError:
        return None
    start = time.monotonic()
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
        return {"up": True, "rtt_ms": round((time.monotonic() - start) * 1000, 2),
                "method": "tcp-fallback", "reason": "tcp connect ok"}
    except ConnectionRefusedError:
        return {"up": True, "rtt_ms": round((time.monotonic() - start) * 1000, 2),
                "method": "tcp-fallback", "reason": "tcp refused (host reachable)"}
    except OSError as exc:
        return {"up": False, "rtt_ms": None, "method": "tcp-fallback",
                "reason": "tcp probe failed: %s" % str(exc)[:100]}


def read_host_metrics():
    out = {"load1": None, "io_full": None, "mem_avail_kb": None,
           "swap_used_kb": None, "dstate": None}
    try:
        out["load1"] = float(open("/proc/loadavg", encoding="utf-8").read().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in open("/proc/pressure/io", encoding="utf-8"):
            if line.startswith("full "):
                m = re.search(r"avg10=([0-9.]+)", line)
                if m:
                    out["io_full"] = float(m.group(1))
                break
    except OSError:
        pass
    try:
        info = {}
        for line in open("/proc/meminfo", encoding="utf-8"):
            if ":" in line:
                k, v = line.split(":", 1)
                info[k.strip()] = int(v.strip().split()[0])
        total = info.get("SwapTotal", 0)
        free = info.get("SwapFree", 0)
        out["mem_avail_kb"] = info.get("MemAvailable")
        out["swap_used_kb"] = max(0, total - free)
    except (OSError, ValueError):
        pass
    try:
        dstate = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                stat = open("/proc/%s/stat" % pid, encoding="utf-8").read()
                rp = stat.rfind(")")
                if rp > 0 and stat[rp + 2:rp + 3] == "D":
                    dstate += 1
            except OSError:
                continue
        out["dstate"] = dstate
    except OSError:
        pass
    return out


def wifi_ifaces(setting):
    base = "/sys/class/net"
    present = []
    if os.path.isdir(base):
        for iface in sorted(os.listdir(base)):
            path = os.path.join(base, iface)
            if os.path.exists(os.path.join(path, "wireless")) and os.path.exists(os.path.join(path, "device")):
                present.append(iface)
    if not setting or setting in ("auto", "all"):
        return present
    wanted = [s.strip() for s in str(setting).split(",") if s.strip()]
    return [s for s in wanted if s in present]


def nmcli_status():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], 1.5)
    status = {}
    if rc != 0:
        return status
    for line in out.splitlines():
        parts = line.split(":", 3)
        if len(parts) < 3:
            continue
        iface, typ, state = parts[0], parts[1], parts[2]
        if typ != "wifi":
            continue
        status[iface] = {"state": state, "connection": parts[3] if len(parts) > 3 else ""}
    return status


def sample_once(prev, prev_ts, settings):
    ifaces = wifi_ifaces(settings.get("ifaces", "auto"))
    nm = nmcli_status()
    counters = read_net_dev()
    rc, route_out, _ = run(["ip", "route", "show", "default"], 1.0)
    gateways = parse_default_routes(route_out if rc == 0 else "")
    default_gw = next(iter(gateways.values()), None)
    now_ts = time.time()
    dt = max(0.001, now_ts - prev_ts) if prev_ts else 0
    info = {}
    pings = []
    mesh_target = (settings.get("mesh_target") or "").strip()
    mesh_proc = None
    mesh_reason = ""
    if mesh_target and settings.get("mesh_ping_enabled", True) and settings.get("ping_enabled", True):
        try:
            mesh_proc = subprocess.Popen(["ping", "-c", "1", "-W", "1", "-n", mesh_target],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError as exc:
            mesh_reason = "ping unavailable: %s" % exc
    elif mesh_target and not settings.get("ping_enabled", True):
        mesh_reason = "ping disabled"
    elif mesh_target and not settings.get("mesh_ping_enabled", True):
        mesh_reason = "mesh ping disabled"
    for iface in ifaces:
        st = nm.get(iface, {})
        rc_link, link_out, _ = run(["iw", "dev", iface, "link"], 1.2)
        link = parse_iw_link(link_out if rc_link == 0 else "")
        rc_st, st_out, _ = run(["iw", "dev", iface, "station", "dump"], 1.2)
        station = parse_station(st_out if rc_st == 0 else "")
        rc_ps, ps_out, _ = run(["iw", "dev", iface, "get", "power_save"], 1.0)
        power_save = parse_power_save(ps_out if rc_ps == 0 else "")
        cur = counters.get(iface)
        rates = compute_rates(cur, (prev or {}).get(iface), dt)
        state = st.get("state", "unknown")
        connected = state == "connected" or link.get("connected") or station.get("associated")
        gw = gateways.get(iface) or default_gw
        item = {
            "iface": iface,
            "state": state,
            "connection": st.get("connection", ""),
            "connected": bool(connected),
            "ssid": link.get("ssid") or "",
            "freq_mhz": link.get("freq_mhz"),
            "power_save": power_save,
            "signal_dbm": station.get("signal_dbm"),
            "signal_avg_dbm": station.get("signal_avg_dbm"),
            "tx_bitrate_mbps": station.get("tx_bitrate_mbps"),
            "rx_bitrate_mbps": station.get("rx_bitrate_mbps"),
            "tx_retries": station.get("tx_retries"),
            "tx_failed": station.get("tx_failed"),
            "beacon_loss": station.get("beacon_loss"),
            "beacon_rx": station.get("beacon_rx"),
            "inactive_ms": station.get("inactive_ms"),
            "rx_bytes": cur.get("rx_bytes") if cur else None,
            "tx_bytes": cur.get("tx_bytes") if cur else None,
            "rx_packets": cur.get("rx_packets") if cur else None,
            "tx_packets": cur.get("tx_packets") if cur else None,
            "rx_errs": cur.get("rx_errs") if cur else None,
            "tx_errs": cur.get("tx_errs") if cur else None,
            "rx_drop": cur.get("rx_drop") if cur else None,
            "tx_drop": cur.get("tx_drop") if cur else None,
            "gw": gw,
            "gw_up": False,
            "rtt_ms": None,
        }
        item.update(rates)
        info[iface] = item
        if connected and settings.get("ping_enabled", True) and gw:
            proc = subprocess.Popen(["ping", "-I", iface, "-c", "1", "-W", "1", "-n", gw],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            pings.append((iface, proc))
    for iface, proc in pings:
        try:
            out, err = proc.communicate(timeout=1.4)
            rtt = parse_ping_rtt(out) if proc.returncode == 0 else None
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            rtt = None
        if iface in info:
            info[iface]["gw_up"] = rtt is not None
            info[iface]["rtt_ms"] = rtt
    mesh_doc = mesh_probe_doc(mesh_target, probed=False, reason=mesh_reason)
    if mesh_proc is not None:
        mesh_rtt = None
        try:
            out, err = mesh_proc.communicate(timeout=1.4)
            mesh_rtt = parse_ping_rtt(out) if mesh_proc.returncode == 0 else None
        except subprocess.TimeoutExpired:
            mesh_proc.kill()
            mesh_proc.communicate()
        mesh_doc = mesh_probe_doc(mesh_target, rtt=mesh_rtt, probed=True,
                                  reason="" if mesh_rtt is not None else "no reply within 1 s")
    if mesh_target and settings.get("mesh_tcp_fallback", True) and not mesh_doc.get("up"):
        tcp_result = tcp_probe_target(mesh_target, settings.get("mesh_tcp_port", 4242))
        if tcp_result:
            icmp_reason = mesh_doc.get("reason") or "no reply"
            mesh_doc.update(tcp_result)
            mesh_doc["probed"] = True
            mesh_doc["fallback"] = "icmp failed: %s" % icmp_reason
            mesh_doc["source"] = "net-live.py TCP fallback"
    elif mesh_target and settings.get("mesh_tcp_fallback", True) and mesh_doc.get("up"):
        mesh_doc["fallback"] = ""
    return {
        "source": "net-live.py",
        "ts": now_iso(),
        "ts_ms": int(now_ts * 1000),
        "host": os.uname().nodename,
        "interval_ms": int(settings.get("interval_ms", 1000)),
        "ifaces": info,
        "mesh": mesh_doc,
        "host_metrics": read_host_metrics(),
    }, counters, now_ts


def write_json(path, doc):
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    os.replace(tmp, path)


def read_settings(db_path):
    iface_setting = get_setting(db_path, "wifi.ifaces", "auto")
    enabled = get_setting(db_path, "live.enabled", "1") != "0"
    ping_enabled = get_setting(db_path, "live.ping_enabled", "1") != "0"
    try:
        interval_ms = int(get_setting(db_path, "live.interval_ms", "1000"))
    except ValueError:
        interval_ms = 1000
    interval_ms = max(250, min(10000, interval_ms))
    mesh_target = get_setting(db_path, "nebula.lighthouse_mesh", "").strip()
    mesh_ping_enabled = get_setting(db_path, "live.mesh_ping_enabled", "1") != "0"
    mesh_tcp_fallback = get_setting(db_path, "live.mesh_tcp_fallback", "1") != "0"
    try:
        mesh_tcp_port = int(get_setting(db_path, "nebula.probe_tcp_port", "4242"))
    except ValueError:
        mesh_tcp_port = 4242
    return {"ifaces": iface_setting, "enabled": enabled, "ping_enabled": ping_enabled,
            "mesh_ping_enabled": mesh_ping_enabled, "mesh_tcp_fallback": mesh_tcp_fallback,
            "mesh_tcp_port": mesh_tcp_port, "mesh_target": mesh_target,
            "interval_ms": interval_ms}


def install_service(out_path, db_path):
    script = os.path.abspath(__file__)
    unit_dir = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(unit_dir, exist_ok=True)
    service = (
        "[Unit]\n"
        "Description=Live network/device sampler (1s JSON for :5099)\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        "Nice=10\n"
        "Restart=on-failure\n"
        "RestartSec=2\n"
        "ExecStart=%s %s --loop --out %s --db %s\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    ) % (sys.executable, script, out_path, db_path)
    path = os.path.join(unit_dir, "net-live.service")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(service)
    run(["systemctl", "--user", "daemon-reload"], 10)
    rc, out, err = run(["systemctl", "--user", "enable", "--now", "net-live.service"], 15)
    rc2, out2, err2 = run(["systemctl", "--user", "is-active", "net-live.service"], 5)
    print("service=%s" % path)
    print("enabled=%s active=%s" % ("yes" if rc == 0 else "no", out2.strip() or "unknown"))
    return 0 if rc == 0 and out2.strip() == "active" else 1


def uninstall_service():
    run(["systemctl", "--user", "disable", "--now", "net-live.service"], 15)
    path = os.path.expanduser("~/.config/systemd/user/net-live.service")
    try:
        os.unlink(path)
    except OSError:
        pass
    run(["systemctl", "--user", "daemon-reload"], 10)
    print("net-live user service removed")
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    nd = parse_net_dev(
        "Inter-| Receive | Transmit\n"
        " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n"
        " wlp5s0: 1000 10 0 1 0 0 0 0 2000 20 0 2 0 0 0 0\n")
    check("parse net/dev", nd["wlp5s0"]["rx_bytes"] == 1000 and nd["wlp5s0"]["tx_drop"] == 2)
    st = parse_station(
        "Station aa:bb:cc:dd:ee:ff (on wlp5s0)\n"
        "\tauthorized:\tyes\n\tauthenticated:\tyes\n\tassociated:\tyes\n"
        "\tsignal:  \t-46 dBm\n\tsignal avg:\t-43 dBm\n"
        "\ttx bitrate:\t72.2 MBit/s MCS 7 short GI\n"
        "\ttx retries:\t0\n\ttx failed:\t0\n\tbeacon loss:\t307\n\tinactive time:\t1090 ms\n")
    check("parse station signal", st["signal_dbm"] == -46 and st["beacon_loss"] == 307)
    check("parse station bitrate", st["tx_bitrate_mbps"] == 72.2)
    link = parse_iw_link("Connected to 24:f3:e3:52:1a:06 (on wlp5s0)\n\tSSID: belkin2\n\tfreq: 2462.0\n")
    check("parse iw link", link["connected"] and link["ssid"] == "belkin2" and link["freq_mhz"] == 2462.0)
    check("parse power save", parse_power_save("Power save: off") == "off")
    routes = parse_default_routes("default via 192.168.4.1 dev wlp5s0 metric 50\ndefault via 192.168.4.1 dev wlp0s16f0u2 metric 100\n")
    check("parse default routes", routes.get("wlp5s0") == "192.168.4.1" and len(routes) == 2)
    check("parse ping rtt", parse_ping_rtt("64 bytes from 192.168.4.1: icmp_seq=1 ttl=64 time=1.628 ms") == 1.628)
    unconfigured = mesh_probe_doc("")
    check("mesh unconfigured", unconfigured["configured"] is False and unconfigured["probed"] is False)
    probed_mesh = mesh_probe_doc("10.100.0.1", rtt=2.5, probed=True)
    check("mesh probed up", probed_mesh["configured"] and probed_mesh["probed"] and
          probed_mesh["up"] is True and probed_mesh["rtt_ms"] == 2.5)
    not_probed = mesh_probe_doc("10.100.0.1", probed=False, reason="ping disabled")
    check("mesh not probed", not_probed["configured"] and not not_probed["probed"] and
          not_probed["reason"] == "ping disabled")
    fallback_doc = mesh_probe_doc("10.100.0.1", rtt=1.2, probed=True,
                                  method="tcp-fallback", fallback="icmp failed: no reply")
    check("mesh tcp fallback doc", fallback_doc["up"] and fallback_doc["method"] == "tcp-fallback" and
          "icmp failed" in fallback_doc["fallback"])
    rates = compute_rates(
        {"rx_bytes": 2000, "tx_bytes": 4000, "rx_packets": 20, "tx_packets": 40, "rx_drop": 1, "tx_drop": 2},
        {"rx_bytes": 1000, "tx_bytes": 2000, "rx_packets": 10, "tx_packets": 20, "rx_drop": 0, "tx_drop": 2}, 2.0)
    check("rates delta/dt", rates["rx_bps"] == 500.0 and rates["tx_bps"] == 1000.0 and rates["rx_pps"] == 5.0)
    check("rates null on first sample", compute_rates({"rx_bytes": 1}, None, 1.0)["rx_bps"] is None)
    w = os.path.join("/tmp", "netlive-selftest-%d" % os.getpid())
    try:
        write_json(w, {"ok": True, "ts_ms": 123})
        check("atomic json write", json.load(open(w, encoding="utf-8"))["ok"] is True)
    finally:
        try:
            os.unlink(w)
        except OSError:
            pass
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.uninstall_service:
        return uninstall_service()
    db_path = args.db or default_db()
    out_path = args.out or default_out()
    if args.install_service:
        return install_service(out_path, db_path)
    if args.once:
        settings = read_settings(db_path)
        snap, _counters, _ts = sample_once(None, None, settings)
        write_json(out_path, snap)
        mesh = snap.get("mesh", {})
        mesh_text = "probed up" if mesh.get("probed") and mesh.get("up") else (
            "probed down" if mesh.get("probed") else (mesh.get("reason") or "not configured"))
        print("wrote %s ifaces=%d mesh=%s" % (out_path, len(snap.get("ifaces", {})), mesh_text))
        return 0
    stop = {"flag": False}

    def on_signal(signum, frame):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    prev = None
    prev_ts = None
    while not stop["flag"]:
        start = time.time()
        settings = read_settings(db_path)
        interval = settings.get("interval_ms", 1000)
        if settings.get("enabled", True):
            try:
                snap, prev, prev_ts = sample_once(prev, prev_ts, settings)
                write_json(out_path, snap)
            except Exception as exc:
                print("net-live: sample failed: %s" % exc, file=sys.stderr)
        elapsed = time.time() - start
        time.sleep(max(0.05, interval / 1000.0 - elapsed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
