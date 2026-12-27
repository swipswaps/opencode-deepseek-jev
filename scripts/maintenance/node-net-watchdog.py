#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""node-net-watchdog.py — per-node network truth, causal events, bounded WiFi self-heal.

NetworkManager reports a radio as "connected" while the IPv4 data path can be
dead (gateway unreachable, beacon loss, low-ACK deauth, USB re-enumeration,
stale activation loops). This watchdog records that distinction with evidence,
explains why in a durable JSONL event log, and reconnects only after hysteresis
and a persisted circuit breaker.

Usage:
  python3 scripts/maintenance/node-net-watchdog.py --once
  python3 scripts/maintenance/node-net-watchdog.py --once --recover
  python3 scripts/maintenance/node-net-watchdog.py --status [--json]
  python3 scripts/maintenance/node-net-watchdog.py --render-service root
  python3 scripts/maintenance/node-net-watchdog.py --render-service user
  sudo python3 scripts/maintenance/node-net-watchdog.py --install-service
  python3 scripts/maintenance/node-net-watchdog.py --install-user-service
  python3 scripts/maintenance/node-net-watchdog.py --self-test

Exit: 0 ok/healthy or observe-only, 1 failure (or offline), 2 usage.

State/log paths: env NODE_NET_STATE_DIR, else /mnt/nvme/syswatch (writable),
else /var/lib/syswatch (root), else ~/.local/state/syswatch.
Files: node-network-watchdog.json (state), node-network-events.jsonl (events).
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

INSTALL_PATH = Path("/usr/local/sbin/node-net-watchdog.py")
SERVICE_PATH = Path("/etc/systemd/system/node-net-watchdog.service")
TIMER_PATH = Path("/etc/systemd/system/node-net-watchdog.timer")
UNIT_NAME = "node-net-watchdog"
DISPATCHER_PATH = Path("/etc/NetworkManager/dispatcher.d/90-device-manager")
LEGACY_CONFLICT_UNITS = (
    "wifi-monitor.service",
    "device-manager-recover.timer",
    "device-manager-recover.service",
    "wifi-prefer.timer",
    "wifi-selfheal.service",
)
EVENT_LOG_MAX = 2_000_000
HISTORY_MAX = 40
EVIDENCE_WINDOW_S = 120
EVIDENCE_KEYWORDS = (
    "wlp", "wlan", "wifi", "networkmanager", "wpa_supplicant", "disassoc",
    "deauth", "beacon", "usb ", "zd1211", "b43", "rtl", "ssid-not-found",
    "association took too long", "supplicant-timeout", "link timed out",
    "new-activation", "connection-activate", "dhcp4", "no lease",
)
EVIDENCE_RULES = (
    ("disassoc_low_ack", "DISASSOC_LOW_ACK", re.compile(r"DISASSOC_LOW_ACK|Reason: 34=DISASSOC|reason=34")),
    ("beacon_loss", "beacon loss", re.compile(r"beacon loss|beacon.*lost", re.I)),
    ("usb_reset", "USB reset/reenumeration", re.compile(r"usb .*reset|deregistering interface driver|renamed from wlan|selected rate control|reset high-speed usb", re.I)),
    ("ssid_not_found", "SSID not found", re.compile(r"ssid-not-found|SSID-TEMP-DISABLED")),
    ("association_timeout", "association/supplicant timeout", re.compile(r"association took too long|supplicant-timeout")),
    ("link_timeout", "link timeout", re.compile(r"link timed out")),
    ("dhcp_no_lease", "DHCP no lease", re.compile(r"state changed no lease|dhcp4.*timeout|dhcp.*timed out", re.I)),
    ("gateway_ping_failed", "gateway ping failed", re.compile(r"Gateway ping failed", re.I)),
    ("monitor_recovery", "old monitor heal/failover", re.compile(r"\[MON:(?:HEAL|FAILOVER)\]")),
    ("activation_request", "forced reactivation", re.compile(r"new-activation|connection-activate|Activation: starting connection")),
    ("connection_failed", "activation failed", re.compile(r"Activation: failed|failed for connection")),
    ("disconnect", "disconnect/deauth", re.compile(r"state change: .*disconnected|CTRL-EVENT-DISCONNECTED|deauthenticating from")),
)


def now_iso(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch).astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[node-net] " + msg, flush=True)


def run(argv, timeout=6, env=None):
    full_env = dict(os.environ)
    full_env["LC_ALL"] = "C"
    if env:
        full_env.update(env)
    proc = None
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=full_env)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def state_dir():
    override = os.environ.get("NODE_NET_STATE_DIR")
    if override:
        return Path(override)
    names = ["/mnt/nvme/syswatch"]
    if os.geteuid() == 0:
        names.append("/var/lib/syswatch")
    names.append(str(Path.home() / ".local/state/syswatch"))
    for name in names:
        p = Path(name)
        if p.is_dir() and os.access(str(p), os.W_OK):
            return p
    if os.geteuid() == 0:
        return Path("/var/lib/syswatch")
    return Path.home() / ".local/state/syswatch"


def state_paths():
    d = state_dir()
    return d / "node-network-watchdog.json", d / "node-network-events.jsonl"


def load_state(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"actions": {}, "history": [], "radios": {}}


def save_state(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def append_event(path, event):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size > EVENT_LOG_MAX:
            old = path.with_name(path.name + ".1")
            try:
                if old.exists():
                    old.unlink()
                path.rename(old)
            except OSError:
                pass
    except OSError:
        pass
    line = json.dumps(event, sort_keys=True, ensure_ascii=True)
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
    except OSError:
        pass
    return line


def split_nmcli_t(line, maxsplit):
    parts = re.split(r"(?<!\\):", line, maxsplit=maxsplit)
    return [p.replace("\\:", ":").replace("\\\\", "\\") for p in parts]


def parse_nmcli_wifi(text):
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = split_nmcli_t(line, 3)
        if len(parts) < 4:
            continue
        iface, typ, state, connection = [p.strip() for p in parts[:4]]
        if typ != "wifi":
            continue
        if connection in ("--", ""):
            connection = ""
        out.append({"iface": iface, "state": state, "connection": connection})
    return out


def nm_wifi_devices():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=5)
    if rc != 0:
        return []
    return parse_nmcli_wifi(out)


def parse_nmcli_profiles(text):
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = split_nmcli_t(line, 3)
        if len(parts) < 4:
            continue
        name, uuid, typ, device = [p.strip() for p in parts[:4]]
        if typ != "802-11-wireless":
            continue
        out.append({"name": name, "uuid": uuid, "device": "" if device in ("--", "") else device})
    return out


def nm_profiles():
    rc, out, err = run(["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE", "connection", "show"], timeout=5)
    if rc != 0:
        return []
    return parse_nmcli_profiles(out)


def profile_for_iface(profiles, dev, iface):
    active = (dev or {}).get("connection") or ""
    if active:
        for p in profiles:
            if p.get("name") == active:
                return active
    for p in profiles:
        if p.get("device") == iface and p.get("name"):
            return p["name"]
    return ""


def parse_iw_link(text):
    out = {"connected": False, "ssid": "", "bssid": "", "freq_mhz": None, "signal_dbm": None}
    for raw in (text or "").splitlines():
        s = raw.strip()
        if s.startswith("Connected to "):
            out["connected"] = True
            m = re.search(r"Connected to ([0-9a-fA-F:]{17})", s)
            if m:
                out["bssid"] = m.group(1).lower()
        elif s.startswith("SSID:"):
            out["ssid"] = s.split(":", 1)[1].strip()
        elif s.startswith("freq:"):
            m = re.search(r"-?\d+(?:\.\d+)?", s.split(":", 1)[1])
            if m:
                out["freq_mhz"] = float(m.group(0))
        elif s.startswith("signal:"):
            m = re.search(r"-?\d+(?:\.\d+)?", s.split(":", 1)[1])
            if m:
                out["signal_dbm"] = float(m.group(0))
    return out


def iw_link(iface):
    rc, out, err = run(["iw", "dev", iface, "link"], timeout=3)
    if rc != 0 and not out.strip():
        return parse_iw_link("")
    return parse_iw_link(out)


def parse_iw_station(text):
    fields = {}
    for raw in (text or "").splitlines():
        if raw.strip().startswith("Station "):
            continue
        if ":" not in raw:
            continue
        k, v = raw.split(":", 1)
        fields.setdefault(k.strip().lower(), v.strip())

    def num(key):
        v = fields.get(key)
        if not v:
            return None
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        return float(m.group(0)) if m else None

    def num2(key='signal'):
        v = fields.get(key, "")
        nums = re.findall(r"-?\d+(?:\.\d+)?", v)
        return float(nums[0]) if nums else None

    return {
        "signal_dbm": num2("signal"),
        "signal_avg_dbm": num2("signal avg"),
        "tx_bitrate_mbps": num2("tx bitrate"),
        "rx_bitrate_mbps": num2("rx bitrate"),
        "tx_packets": num("tx packets"),
        "tx_retries": num("tx retries"),
        "tx_failed": num("tx failed"),
        "rx_packets": num("rx packets"),
        "beacon_loss": num("beacon loss"),
        "beacon_rx": num("beacon rx"),
        "inactive_ms": num("inactive time"),
    }


def iw_station(iface):
    rc, out, err = run(["iw", "dev", iface, "station", "dump"], timeout=3)
    return parse_iw_station(out if rc == 0 else "")


def iface_ip(iface):
    rc, out, err = run(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=4)
    if rc != 0:
        return "", ""
    for line in out.splitlines():
        parts = line.split()
        if "inet" in parts:
            idx = parts.index("inet")
            if idx + 1 < len(parts):
                cidr = parts[idx + 1]
                return cidr, cidr.split("/", 1)[0]
    return "", ""


def parse_default_routes(text):
    rows = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line.startswith("default"):
            continue
        parts = line.split()
        gw = ""
        dev = ""
        metric = 0
        i = 0
        while i < len(parts):
            if parts[i] == "via" and i + 1 < len(parts):
                gw = parts[i + 1]
                i += 2
                continue
            if parts[i] == "dev" and i + 1 < len(parts):
                dev = parts[i + 1]
                i += 2
                continue
            if parts[i] == "metric" and i + 1 < len(parts):
                try:
                    metric = int(parts[i + 1])
                except ValueError:
                    metric = 0
                i += 2
                continue
            i += 1
        if dev:
            rows.append({"gw": gw, "dev": dev, "metric": metric, "raw": line})
    rows.sort(key=lambda r: (r["metric"], r["dev"]))
    return rows


def default_routes():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=4)
    if rc != 0:
        return []
    return parse_default_routes(out)


def driver_kind(iface):
    link = Path("/sys/class/net") / iface / "device" / "driver"
    driver = ""
    try:
        driver = Path(os.path.realpath(str(link))).name if link.exists() else ""
    except OSError:
        driver = ""
    devlink = Path("/sys/class/net") / iface / "device"
    try:
        real = os.path.realpath(str(devlink)) if devlink.exists() else ""
    except OSError:
        real = ""
    kind = "usb" if "/usb" in real else ("pci" if real else "unknown")
    mac = ""
    try:
        mac = (Path("/sys/class/net") / iface / "address").read_text(encoding="utf-8").strip().lower()
    except OSError:
        pass
    return driver, kind, mac


def ping_stats(iface, gw):
    out = {"ok": False, "healthy": False, "loss_pct": 100.0, "rtt_ms": None}
    if not iface or not gw:
        return out
    rc, text, err = run(["ping", "-n", "-q", "-I", iface, "-c", "2", "-i", "0.2", "-W", "1", gw], timeout=4)
    if rc not in (0, 1):
        return out
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s+packet loss", text)
    loss = float(m.group(1)) if m else 100.0
    rtt = None
    r_m = re.search(r"=\s*[0-9.]+/([0-9.]+)/", text)
    if r_m:
        try:
            rtt = float(r_m.group(1))
        except ValueError:
            rtt = None
    return {"ok": rc == 0 and loss < 100.0, "healthy": rc == 0 and loss == 0.0,
            "loss_pct": loss, "rtt_ms": rtt}


def mtu_candidates(current_mtu):
    out = []
    for size in (current_mtu, 1492, 1476, 1460, 1450, 1430, 1420, 1400, 1380, 1360, 1280):
        if size <= current_mtu and size >= 1280 and size not in out:
            out.append(size)
    return out


def parse_ping_df_ok(out, err, rc):
    blob = ((out or "") + "\n" + (err or "")).lower()
    if "frag needed" in blob or "message too long" in blob or "packet too big" in blob:
        return False
    return (rc == 0 and "bytes from" in (out or "").lower()
            and "0% packet loss" in (out or "").lower())


def path_mtu_probe(iface, target, current_mtu):
    result = {"ok": False, "mtu": 0, "current_mtu": current_mtu, "target": target,
              "iface": iface, "method": "ping-df", "checked_at": now_iso(),
              "checked_ms": int(time.time() * 1000)}
    if not iface or not target:
        result["reason"] = "missing iface or target"
        return result
    for candidate in mtu_candidates(int(current_mtu)):
        payload = candidate - 28
        for attempt in range(2):
            rc, out, err = run(["ping", "-n", "-M", "do", "-s", str(payload), "-c", "3",
                                "-i", "0.2", "-W", "1", "-I", iface, target], timeout=6)
            if parse_ping_df_ok(out, err, rc):
                result.update({"ok": True, "mtu": candidate, "reason": "ok"})
                return result
    result["reason"] = "no DF probe size succeeded"
    return result


def mtu_adjust_decision(probe, auto_enabled=True):
    if not auto_enabled or not isinstance(probe, dict):
        return False, "disabled"
    if not probe.get("ok"):
        return False, "probe_failed"
    mtu = int(probe.get("mtu") or 0)
    current = int(probe.get("current_mtu") or 0)
    if mtu < 1280:
        return False, "below_ipv4_minimum"
    if current and mtu < current:
        return True, "lower_to_%d" % mtu
    return False, "no_change"


def classify_evidence_lines(lines, interfaces):
    ifaces = [i for i in interfaces if i]
    out = []
    for raw in lines or []:
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if not any(k in low for k in EVIDENCE_KEYWORDS):
            continue
        matched_if = ""
        for iface in ifaces:
            if iface and iface in line:
                matched_if = iface
                break
        kind = ""
        label = ""
        for k, lab, rx in EVIDENCE_RULES:
            if rx.search(line):
                kind = k
                label = lab
                break
        if not kind:
            continue
        ts = ""
        if line and line[0].isdigit():
            ts = line.split(None, 1)[0]
        body = line
        if ts:
            body = line[len(ts):].strip()
        body = " ".join(body.split())[:220]
        out.append({"ts": ts, "iface": matched_if, "kind": kind, "label": label, "line": body})
    return out[-120:]


def summarize_evidence(evidence):
    counts = {}
    for ev in evidence or []:
        key = (ev.get("iface", ""), ev.get("kind", ""), ev.get("label", ""))
        rec = counts.setdefault(key, {"iface": key[0], "kind": key[1], "label": key[2],
                                      "count": 0, "last_ts": ""})
        rec["count"] += 1
        if ev.get("ts"):
            rec["last_ts"] = ev.get("ts")
    rows = list(counts.values())
    rows.sort(key=lambda r: (-int(r["count"]), r["iface"], r["kind"]))
    return rows


def evidence_for(iface, summary):
    rows = [r for r in (summary or []) if r.get("iface") == iface]
    if not rows:
        rows = [r for r in (summary or []) if not r.get("iface")]
    return rows


FLAP_KINDS = ("disassoc_low_ack", "usb_reset", "association_timeout",
              "connection_failed", "dhcp_no_lease")


def flapping_count(summary, iface):
    return sum(int(r.get("count") or 0) for r in evidence_for(iface, summary)
               if r.get("kind") in FLAP_KINDS)


def journal_evidence(interfaces, seconds=EVIDENCE_WINDOW_S):
    since = int(time.time() - seconds)
    cmd = ["journalctl", "--since", "@%d" % since, "--no-pager", "-o", "short-iso", "-n", "1200"]
    rc, out, err = run(cmd, timeout=4)
    if rc != 0 or not out.strip():
        return []
    return classify_evidence_lines(out.splitlines(), interfaces)


def regress_streak(prev_radio, radio):
    prev = prev_radio or {}
    if radio.get("path_ok"):
        return 0
    active = bool(radio.get("nm_connected") or radio.get("nm_connecting") or radio.get("associated"))
    if not active:
        return 0
    return int(prev.get("fail_streak") or 0) + 1


def derive(radios, primary_if, evidence_summary=None):
    ev_summary = evidence_summary or []
    why = []
    primary = None
    for r in radios:
        if r.get("iface") == primary_if:
            primary = r
            break
    if primary is None and radios:
        primary = radios[0]
        primary_if = primary.get("iface", "")
    any_path_ok = any(bool(r.get("path_ok")) for r in radios)
    primary_path_ok = bool(primary and primary.get("path_ok"))
    if not radios:
        overall = "offline"
        why.append("no wireless interfaces found")
    elif primary_path_ok:
        bad_secondary = []
        for r in radios:
            if r.get("iface") == primary.get("iface") or r.get("direct_link"):
                continue
            iface = r.get("iface", "")
            active_secondary = bool(r.get("nm_connected") or r.get("nm_connecting") or r.get("associated"))
            flapping = active_secondary and flapping_count(ev_summary, iface) >= int(os.environ.get("NODE_NET_FLAP_THRESHOLD") or "3")
            if r.get("state") in ("attached_no_ip", "connecting") or (
                    r.get("state") == "attached_no_path" and (r.get("nm_connecting") or flapping)) or flapping:
                bad_secondary.append(r)
        if bad_secondary:
            overall = "degraded"
        else:
            rf_bad = [r for r in radios if r.get("rf_warnings")]
            overall = "degraded" if rf_bad else "healthy"
    elif any_path_ok:
        overall = "degraded"
        why.append("primary path is down but another radio currently carries the IPv4 default path")
    elif any(bool(r.get("nm_connected") or r.get("nm_connecting") or r.get("associated")) for r in radios):
        overall = "attached_no_path"
    else:
        overall = "offline"

    for r in radios:
        iface = r.get("iface", "?")
        is_primary = iface == primary_if
        state = r.get("state", "down")
        conn = r.get("connection") or "-"
        ip = r.get("ipv4") or "none"
        gw = r.get("gateway") or "unknown"
        has_default = "yes" if r.get("has_default") else "no"
        ev_rows = evidence_for(iface, ev_summary)
        ev_bits = ", ".join("%s x%d" % (x["label"], x["count"]) for x in ev_rows)
        if state == "attached_no_path":
            if is_primary or r.get("nm_connecting") or ev_bits:
                msg = ("%s: NetworkManager=%s connection=%s ip=%s default=%s but gateway %s is unreachable "
                       "(loss %.0f%%, rtt %s ms)" % (
                           iface, r.get("nm_state") or "?", conn, ip, has_default, gw,
                           float(r.get("loss_pct") or 100.0), r.get("rtt_ms")))
                if r.get("driver"):
                    msg += "; driver=%s kind=%s" % (r.get("driver"), r.get("kind") or "?")
                if r.get("signal_dbm") is not None:
                    msg += "; signal=%s dBm" % r.get("signal_dbm")
                if r.get("beacon_loss") is not None or r.get("tx_retries") is not None:
                    msg += "; beacon_loss=%s/%s tx_retries=%s tx_failed=%s" % (
                        r.get("beacon_loss"), r.get("beacon_rx"), r.get("tx_retries"), r.get("tx_failed"))
                if ev_bits:
                    msg += "; recent evidence: " + ev_bits
                why.append(msg)
        elif state == "attached_no_ip":
            if is_primary or r.get("nm_connecting") or ev_bits:
                why.append("%s: NetworkManager=%s connection=%s is associated/connected but has no IPv4 address" % (
                    iface, r.get("nm_state") or "?", conn))
        elif state == "attached_no_default":
            if is_primary or r.get("nm_connecting") or ev_bits:
                why.append("%s: NetworkManager=%s connection=%s has ip=%s and gateway probe is ok but no default route" % (
                    iface, r.get("nm_state") or "?", conn, ip))
        elif state == "connecting":
            msg = "%s: NetworkManager=%s connection=%s is stuck connecting (no usable path yet)" % (
                iface, r.get("nm_state") or "?", conn)
            if ev_bits:
                msg += "; recent evidence: " + ev_bits
            why.append(msg)
        active_secondary = bool(r.get("nm_connected") or r.get("nm_connecting") or r.get("associated"))
        flapping = active_secondary and flapping_count(ev_summary, iface) >= int(os.environ.get("NODE_NET_FLAP_THRESHOLD") or "3")
        if not is_primary and ev_bits and (state in ("attached_no_path", "connecting") or flapping):
            why.append("%s: secondary flapping/activation loop — %s; primary=%s carries the path" % (
                iface, ev_bits, primary_if or "?"))
        if r.get("rf_warnings"):
            why.append("%s: path is up but RF/link risk — %s; driver=%s signal=%s dBm" % (
                iface, ", ".join(r.get("rf_warnings") or []), r.get("driver") or "?",
                r.get("signal_dbm")))

    if not any_path_ok and any(not r.get("has_default") for r in radios):
        why.append("no wireless radio holds a working IPv4 default route")
    if not why:
        why.append("wireless path is healthy")
    return {
        "overall": overall,
        "primary_if": primary_if,
        "primary_path_ok": primary_path_ok,
        "any_path_ok": any_path_ok,
        "why": why,
    }


def observe(prev=None):
    prev = prev or {}
    prev_radios = prev.get("radios") or {}
    now = time.time()
    wifi = nm_wifi_devices()
    routes = default_routes()
    profiles = nm_profiles()
    route_by_if = {}
    for r in routes:
        if r["dev"] not in route_by_if:
            route_by_if[r["dev"]] = r
    global_gw = routes[0]["gw"] if routes and routes[0].get("gw") else ""
    interfaces = [d["iface"] for d in wifi]
    evidence = journal_evidence(interfaces)
    evidence_summary = summarize_evidence(evidence)
    radios = []
    for d in wifi:
        iface = d["iface"]
        link = iw_link(iface)
        station = iw_station(iface)
        cidr, ipv4 = iface_ip(iface)
        driver, kind, mac = driver_kind(iface)
        route = route_by_if.get(iface)
        has_default = bool(route)
        gateway = (route or {}).get("gw") or global_gw
        ping = ping_stats(iface, gateway) if ipv4 and gateway else {"ok": False, "healthy": False, "loss_pct": 100.0, "rtt_ms": None}
        nm_state = d.get("state") or ""
        nm_connected = nm_state.startswith("connected")
        nm_connecting = nm_state.startswith("connecting") or nm_state.startswith("configuring")
        associated = bool(link.get("connected"))
        has_ip = bool(ipv4)
        link_ok = associated and has_ip and ping.get("ok")
        path_ok = link_ok and has_default
        if path_ok:
            state = "healthy"
        elif nm_connected and associated and has_ip and not ping.get("ok"):
            state = "attached_no_path"
        elif nm_connected and associated and not has_ip:
            state = "attached_no_ip"
        elif nm_connected and associated and has_ip and not has_default and ping.get("ok"):
            state = "attached_no_default"
        elif nm_connected and not associated:
            state = "attached_no_path"
        elif nm_connecting:
            state = "connecting"
        elif associated and has_ip and not path_ok:
            state = "attached_no_path" if not ping.get("ok") else "attached_no_default"
        else:
            state = "down"
        signal = link.get("signal_dbm") if link.get("signal_dbm") is not None else station.get("signal_dbm")
        radio = {
            "iface": iface,
            "driver": driver,
            "kind": kind,
            "mac": mac,
            "nm_state": nm_state,
            "connection": d.get("connection", ""),
            "profile": profile_for_iface(profiles, d, iface),
            "direct_link": str(d.get("connection", "")).startswith(("mesh-direct-", "wifi-backchannel-")),
            "nm_connected": nm_connected,
            "nm_connecting": nm_connecting,
            "associated": associated,
            "ssid": link.get("ssid", ""),
            "bssid": link.get("bssid", ""),
            "freq_mhz": link.get("freq_mhz"),
            "signal_dbm": signal,
            "ipv4": ipv4,
            "ipv4_cidr": cidr,
            "has_ip": has_ip,
            "has_default": has_default,
            "metric": (route or {}).get("metric"),
            "gateway": gateway,
            "gateway_ok": bool(ping.get("ok")),
            "gateway_healthy": bool(ping.get("healthy")),
            "loss_pct": ping.get("loss_pct"),
            "rtt_ms": ping.get("rtt_ms"),
            "link_ok": bool(link_ok),
            "path_ok": bool(path_ok),
            "state": state,
            "beacon_loss": station.get("beacon_loss"),
            "beacon_rx": station.get("beacon_rx"),
            "tx_packets": station.get("tx_packets"),
            "tx_retries": station.get("tx_retries"),
            "tx_failed": station.get("tx_failed"),
            "tx_bitrate_mbps": station.get("tx_bitrate_mbps") or link.get("tx_bitrate_mbps"),
            "inactive_ms": station.get("inactive_ms"),
            "checked_at": now_iso(now),
        }
        if station.get("tx_retries") is not None and station.get("tx_packets"):
            try:
                radio["retry_ratio"] = round(float(station["tx_retries"]) / float(station["tx_packets"]), 3)
            except (ValueError, ZeroDivisionError):
                radio["retry_ratio"] = None
        rf_warnings = []
        try:
            retry_warn = float(os.environ.get("NODE_NET_RETRY_WARN") or "0.35")
        except ValueError:
            retry_warn = 0.25
        try:
            beacon_warn = float(os.environ.get("NODE_NET_BEACON_WARN") or "0.15")
        except ValueError:
            beacon_warn = 0.05
        try:
            signal_warn = float(os.environ.get("NODE_NET_SIGNAL_WARN") or "-78")
        except ValueError:
            signal_warn = -78.0
        if radio.get("path_ok"):
            if radio.get("retry_ratio") is not None and radio["retry_ratio"] >= retry_warn:
                rf_warnings.append("tx_retry_ratio=%.1f%%" % (radio["retry_ratio"] * 100))
            if station.get("beacon_loss") is not None and station.get("beacon_rx"):
                total_b = float(station["beacon_loss"]) + float(station["beacon_rx"])
                if total_b > 0:
                    ratio = float(station["beacon_loss"]) / total_b
                    if ratio >= beacon_warn:
                        rf_warnings.append("beacon_loss=%.1f%% (%s/%s)" % (
                            ratio * 100, int(station["beacon_loss"]), int(station["beacon_rx"])))
            if radio.get("signal_dbm") is not None and float(radio["signal_dbm"]) <= signal_warn:
                rf_warnings.append("signal=%s dBm <= %s" % (radio["signal_dbm"], signal_warn))
        radio["rf_warnings"] = rf_warnings
        radio["fail_streak"] = regress_streak(prev_radios.get(iface), radio)
        if path_ok:
            radio["ok_streak"] = int((prev_radios.get(iface) or {}).get("ok_streak") or 0) + 1
            radio["last_ok"] = now_iso(now)
            radio["last_fail"] = (prev_radios.get(iface) or {}).get("last_fail")
        else:
            radio["ok_streak"] = 0
            radio["last_ok"] = (prev_radios.get(iface) or {}).get("last_ok")
            radio["last_fail"] = now_iso(now)
        radios.append(radio)

    primary_if = os.environ.get("NODE_NET_PRIMARY_IF") or ""
    radio_map = {r["iface"]: r for r in radios}
    if primary_if not in radio_map:
        primary_if = ""
        if routes and routes[0].get("dev") in radio_map:
            primary_if = routes[0]["dev"]
        if not primary_if:
            for r in radios:
                if r.get("path_ok"):
                    primary_if = r["iface"]
                    break
        if not primary_if:
            for r in radios:
                if r.get("nm_connected") or r.get("nm_connecting") or r.get("associated"):
                    primary_if = r["iface"]
                    break
        if not primary_if and radios:
            primary_if = radios[0]["iface"]
    derived = derive(radios, primary_if, evidence_summary)
    prev_fail = int(prev.get("consecutive_path_failures") or 0)
    consecutive = 0 if derived["any_path_ok"] else prev_fail + 1
    primary_radio = radio_map.get(primary_if) or {}
    current_mtu = 0
    try:
        current_mtu = int((Path("/sys/class/net") / primary_if / "mtu").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        current_mtu = 0
    prev_probe = prev.get("mtu_probe") if isinstance(prev.get("mtu_probe"), dict) else None
    probe_interval = int(os.environ.get("NODE_NET_MTU_INTERVAL_S") or "300")
    mtu_probe = prev_probe
    if primary_radio.get("gateway_ok") and primary_if and primary_radio.get("gateway"):
        if (not prev_probe or int(prev_probe.get("checked_ms") or 0) < int((now - probe_interval) * 1000)
                or prev_probe.get("iface") != primary_if or prev_probe.get("target") != primary_radio.get("gateway")
                or int(prev_probe.get("current_mtu") or 0) != current_mtu):
            mtu_probe = path_mtu_probe(primary_if, primary_radio.get("gateway"), current_mtu)
            if mtu_probe.get("ok") and mtu_probe.get("mtu") and current_mtu and mtu_probe["mtu"] < current_mtu:
                derived["why"].append("%s: path MTU probe found %d < interface MTU %d; consider MTU adjustment" % (
                    primary_if, mtu_probe["mtu"], current_mtu))
    hostname = socket.gethostname()
    mesh_ip = ""
    rc_m, out_m, err_m = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=3)
    if rc_m == 0:
        for token in out_m.split():
            if token.startswith("10.100.0.") and "/" in token:
                mesh_ip = token.split("/", 1)[0]
                break
    doc = {
        "ts": now_iso(now),
        "ts_ms": int(now * 1000),
        "host": hostname,
        "mesh_ip": mesh_ip,
        "overall": derived["overall"],
        "primary_if": derived["primary_if"],
        "primary_path_ok": derived["primary_path_ok"],
        "any_path_ok": derived["any_path_ok"],
        "consecutive_path_failures": consecutive,
        "why": derived["why"],
        "default_routes": routes,
        "mtu_probe": mtu_probe or {},
        "radios": {r["iface"]: r for r in radios},
        "evidence": evidence[-30:],
        "evidence_summary": evidence_summary[:30],
        "source": "node-net-watchdog.py",
    }
    return doc


def allow_action(actions, key, now, max_actions=2, window_s=900, cooldown_s=900):
    rec = actions.get(key)
    if not isinstance(rec, dict):
        rec = {"times": [], "circuit_until": 0, "last_result": ""}
        actions[key] = rec
    if now < float(rec.get("circuit_until") or 0):
        return False, "circuit_open", rec
    times = [float(t) for t in rec.get("times", []) if now - float(t) < window_s]
    if len(times) >= max_actions:
        rec["times"] = times
        rec["circuit_until"] = now + cooldown_s
        rec["last_result"] = "circuit_opened"
        return False, "circuit_opened", rec
    rec["times"] = times
    return True, "ok", rec


def record_action(rec, now, result):
    rec.setdefault("times", []).append(now)
    rec["last_result"] = result
    rec["last_at"] = now


def recovery_candidates(obs):
    radios = obs.get("radios") or {}
    primary = obs.get("primary_if") or ""
    order = []
    if primary in radios and not radios[primary].get("direct_link"):
        order.append(primary)
    for iface, r in sorted(radios.items()):
        if iface not in order and not r.get("direct_link") and (
                r.get("nm_connected") or r.get("nm_connecting") or r.get("state") != "down"):
            order.append(iface)
    for iface in sorted(radios):
        if iface not in order:
            order.append(iface)
    return order


def nm_recover_cmd(iface, profile_name):
    if profile_name:
        return ["nmcli", "--wait", "8", "connection", "up", profile_name, "ifname", iface]
    return ["nmcli", "--wait", "8", "device", "connect", iface]


def nm_reconnect_steps(iface, profile_name):
    if profile_name:
        return [["nmcli", "connection", "down", profile_name],
                ["nmcli", "--wait", "8", "connection", "up", profile_name, "ifname", iface]]
    return [["nmcli", "device", "disconnect", iface],
            ["nmcli", "--wait", "8", "device", "connect", iface]]


def recovery_budget():
    try:
        max_actions = int(os.environ.get("NODE_NET_MAX_ACTIONS") or "4")
    except ValueError:
        max_actions = 4
    try:
        window_s = int(os.environ.get("NODE_NET_ACTION_WINDOW_S") or "900")
    except ValueError:
        window_s = 900
    try:
        cooldown_s = int(os.environ.get("NODE_NET_COOLDOWN_S") or "300")
    except ValueError:
        cooldown_s = 300
    return max_actions, window_s, cooldown_s


def reconnect_candidate(prev, obs, events_path, actions, iface, now, action_name, require_primary):
    max_actions, window_s, cooldown_s = recovery_budget()
    key = "recover:" + iface
    allowed, why, rec = allow_action(actions, key, now, max_actions, window_s, cooldown_s)
    r = (obs.get("radios") or {}).get(iface) or {}
    if not allowed:
        return {"iface": iface, "action": "skipped", "reason": why,
                "state": r.get("state")}, obs, actions
    profile = r.get("profile") or profile_for_iface(
        nm_profiles(), {"connection": r.get("connection", "")}, iface)
    steps = nm_reconnect_steps(iface, profile)
    step_results = []
    last_rc = 0
    for argv in steps:
        rc, out, err = run(argv, timeout=14 if "--wait" in argv else 8)
        last_rc = rc
        detail = " ".join(((err or out).strip().splitlines() or ["rc=%d" % rc])[-1:])[:220]
        step_results.append({"command": " ".join(argv), "rc": rc, "detail": detail})
    time.sleep(1.0)
    after = observe(prev)
    ar = (after.get("radios") or {}).get(iface) or {}
    ok = bool(ar.get("path_ok")) if require_primary else bool(after.get("any_path_ok"))
    record_action(rec, now, "ok" if ok else "fail")
    rec["last_command"] = " ; ".join(x["command"] for x in step_results)
    rec["last_detail"] = step_results[-1]["detail"] if step_results else ""
    rec["last_rc"] = last_rc
    result = {
        "iface": iface,
        "profile": profile,
        "action": action_name,
        "steps": step_results,
        "command": " ; ".join(x["command"] for x in step_results),
        "rc": last_rc,
        "ok": ok,
        "detail": " ; ".join("%s rc=%s %s" % (x["command"], x["rc"], x["detail"]) for x in step_results)[:900],
        "before_state": r.get("state", "?"),
        "before_overall": obs.get("overall"),
        "after_state": ar.get("state"),
        "after_overall": after.get("overall"),
        "after_primary": after.get("primary_if"),
        "after_why": after.get("why", [])[:6],
    }
    event = {
        "type": "recovery", "ts": now_iso(now), "ts_ms": int(now * 1000),
        "host": obs.get("host"), "mesh_ip": obs.get("mesh_ip"),
        "attempt": result, "why": (obs.get("why") or [])[:8],
        "evidence": obs.get("evidence", [])[-12:],
        "evidence_summary": obs.get("evidence_summary", [])[:12],
    }
    line = append_event(events_path, event)
    say("%s iface=%s profile=%s rc=%s ok=%s detail=%s" % (
        action_name, iface, profile or "-", last_rc, ok, result["detail"][:220]))
    result["last_event"] = line[:240]
    return result, after, actions


def norm_mac(value):
    return re.sub(r"\\(.)", r"\1", value or "").strip().lower()


def quiesce_target_profiles(iface, active_profile):
    profiles = nm_profiles()
    mac = ""
    try:
        mac = norm_mac((Path("/sys/class/net") / iface / "address").read_text(encoding="utf-8"))
    except OSError:
        pass
    targets = {}
    for p in profiles:
        uuid = p.get("uuid") or p.get("name") or ""
        if not uuid or uuid in targets:
            continue
        if p.get("name") == active_profile or p.get("device") == iface:
            targets[uuid] = p
            continue
        if mac:
            rc, out, err = run(["nmcli", "-g", "802-11-wireless.mac-address",
                                "connection", "show", uuid], timeout=6)
            vals = {norm_mac(x) for x in (out if rc == 0 else "").splitlines() if x.strip()}
            if mac in vals:
                targets[uuid] = p
    return list(targets.values())


def quiesce_secondary(prev, obs, events_path, actions, iface, cnt, now):
    max_actions, window_s, cooldown_s = recovery_budget()
    key = "quiesce:" + iface
    allowed, why, rec = allow_action(actions, key, now, max_actions=2, window_s=window_s,
                                     cooldown_s=max(cooldown_s, 600))
    if (not allowed and why == "circuit_open" and rec.get("last_result") == "ok"
            and now - float(rec.get("last_at") or 0) < 1800):
        allowed = True
        why = "retry_after_ok_bounce"
    if not allowed:
        return {"iface": iface, "action": "skipped", "reason": why,
                "evidence_count": cnt}, obs, actions
    r = (obs.get("radios") or {}).get(iface) or {}
    profile = (r.get("connection") or "").strip()
    if not profile and (r.get("nm_connected") or r.get("nm_connecting")):
        profile = profile_for_iface(nm_profiles(), {"connection": ""}, iface)
    targets = quiesce_target_profiles(iface, profile)
    steps = []
    for p in targets:
        uid = p.get("uuid") or p.get("name")
        if uid:
            steps.append(["nmcli", "connection", "modify", uid, "connection.autoconnect", "no"])
    active_uuid = ""
    for p in targets:
        if p.get("name") == profile and (p.get("device") == iface or not active_uuid):
            active_uuid = p.get("uuid") or ""
    if active_uuid:
        steps.append(["nmcli", "connection", "down", active_uuid])
    elif profile:
        steps.append(["nmcli", "connection", "down", profile])
    steps.append(["nmcli", "device", "disconnect", iface])
    step_results = []
    last_rc = 0
    for argv in steps:
        rc, out, err = run(argv, timeout=10)
        last_rc = rc
        detail = " ".join(((err or out).strip().splitlines() or ["rc=%d" % rc])[-1:])[:220]
        step_results.append({"command": " ".join(argv), "rc": rc, "detail": detail})
    time.sleep(0.8)
    after = observe(prev)
    ar = (after.get("radios") or {}).get(iface) or {}
    still = bool(ar.get("nm_connected") or ar.get("nm_connecting") or ar.get("associated"))
    ok = last_rc == 0 and not still
    record_action(rec, now, "ok" if ok else "fail")
    rec["last_command"] = " ; ".join(x["command"] for x in step_results)
    rec["last_detail"] = step_results[-1]["detail"] if step_results else ""
    result = {"iface": iface, "profile": profile, "action": "quiesce_secondary",
              "steps": step_results, "command": " ; ".join(x["command"] for x in step_results),
              "rc": last_rc, "ok": ok,
              "detail": " ; ".join("%s rc=%s %s" % (x["command"], x["rc"], x["detail"])
                                   for x in step_results)[:900],
              "evidence_count": cnt, "after_state": ar.get("state"),
              "after_overall": after.get("overall")}
    event = {
        "type": "recovery", "ts": now_iso(now), "ts_ms": int(now * 1000),
        "host": obs.get("host"), "mesh_ip": obs.get("mesh_ip"),
        "attempt": result, "why": (obs.get("why") or [])[:8],
        "evidence": obs.get("evidence", [])[-12:],
        "evidence_summary": obs.get("evidence_summary", [])[:12],
    }
    line = append_event(events_path, event)
    say("quiesce iface=%s profile=%s evidence=%d rc=%s ok=%s detail=%s" % (
        iface, profile or "-", cnt, last_rc, ok, result["detail"][:220]))
    result["last_event"] = line[:240]
    return result, after, actions


def maybe_recover(prev, obs, events_path, allow_recover, now):
    actions = prev.get("actions") or {}
    if not isinstance(actions, dict):
        actions = {}
    base = {"enabled": bool(allow_recover), "action": "none", "reason": "healthy"}
    if obs.get("overall") == "healthy":
        return base, actions
    primary = obs.get("primary_if") or ""
    radios = obs.get("radios") or {}
    pr = radios.get(primary) or {}
    primary_attached_not_ok = bool(
        primary and (pr.get("nm_connected") or pr.get("nm_connecting") or pr.get("associated"))
        and not pr.get("path_ok"))
    primary_attempt = None
    if primary_attached_not_ok and allow_recover:
        if os.geteuid() != 0 and os.environ.get("NODE_NET_ALLOW_USER_RECOVER") != "1":
            base.update({"action": "blocked", "reason": "root_required",
                         "detail": "run as root to reconnect NetworkManager profiles",
                         "primary_if": primary})
            return base, actions
        primary_attempt, after, actions = reconnect_candidate(
            prev, obs, events_path, actions, primary, now,
            action_name="reconnect_primary", require_primary=True)
        if primary_attempt.get("ok"):
            return {"enabled": True, "action": "reconnected_primary", "iface": primary,
                    "reason": "nm_attached_but_gateway_failed",
                    "results": [primary_attempt],
                    "last_event": primary_attempt.get("last_event", "")}, actions
        if obs.get("any_path_ok"):
            base.update({"action": "reconnect_failed", "reason": "primary_path_still_down",
                         "results": [primary_attempt]})
            return base, actions
    if obs.get("any_path_ok"):
        threshold = int(os.environ.get("NODE_NET_FLAP_THRESHOLD") or "3")
        flapping = []
        for iface, r in radios.items():
            if iface == primary:
                continue
            active_secondary = bool(r.get("nm_connected") or r.get("nm_connecting") or r.get("associated"))
            cnt = flapping_count(obs.get("evidence_summary"), iface)
            if active_secondary and cnt >= threshold:
                flapping.append((iface, cnt, r))
        if not flapping or not allow_recover:
            base["reason"] = "path_present_but_degraded"
            if flapping:
                base["flapping_secondary"] = [iface for iface, _, _ in flapping]
            if primary_attempt:
                base["primary_attempt"] = primary_attempt
            return base, actions
        if os.geteuid() != 0 and os.environ.get("NODE_NET_ALLOW_USER_RECOVER") != "1":
            base.update({"action": "blocked", "reason": "root_required",
                         "flapping_secondary": [iface for iface, _, _ in flapping]})
            return base, actions
        results = []
        for iface, cnt, r in flapping:
            result, after, actions = quiesce_secondary(prev, obs, events_path, actions,
                                                       iface, cnt, now)
            results.append(result)
            if result.get("ok"):
                return {"enabled": True, "action": "quiesced_secondary", "iface": iface,
                        "reason": "flapping_standby_parked", "results": results,
                        "last_event": result.get("last_event", "")}, actions
        if primary_attempt:
            results.insert(0, primary_attempt)
        last_result = results[-1] if results else {}
        reason = last_result.get("reason") or "secondary_still_active"
        base.update({"action": "quiesce_failed", "reason": reason,
                     "results": results})
        return base, actions
    if not allow_recover:
        base["reason"] = "observe_only"
        return base, actions
    threshold = int(os.environ.get("NODE_NET_FAIL_THRESHOLD") or "1")
    consecutive = int(obs.get("consecutive_path_failures") or 0)
    if consecutive < threshold:
        base.update({"action": "pending", "reason": "hysteresis",
                     "consecutive_failures": consecutive, "threshold": threshold})
        return base, actions
    if os.geteuid() != 0 and os.environ.get("NODE_NET_ALLOW_USER_RECOVER") != "1":
        base.update({"action": "blocked", "reason": "root_required",
                     "detail": "run as root to reconnect NetworkManager profiles"})
        return base, actions
    results = []
    if primary_attempt:
        results.append(primary_attempt)
    for iface in recovery_candidates(obs):
        if primary_attempt and iface == primary:
            continue
        result, after, actions = reconnect_candidate(
            prev, obs, events_path, actions, iface, now,
            action_name="reconnect" if iface == primary else "failover",
            require_primary=(iface == primary))
        results.append(result)
        if result.get("ok"):
            return {"enabled": True, "action": "reconnected" if iface == primary else "failed_over",
                    "iface": iface, "profile": result.get("profile"),
                    "reason": "path_restored", "results": results,
                    "last_event": result.get("last_event", "")}, actions
    if not results:
        base.update({"action": "none", "reason": "no_candidate"})
    else:
        base.update({"action": "reconnect_failed", "reason": "all_candidates_failed",
                     "results": results})
    return base, actions


def compact_event(doc, prev_doc=None):
    return {
        "ts": doc.get("ts"),
        "host": doc.get("host"),
        "mesh_ip": doc.get("mesh_ip"),
        "overall": doc.get("overall"),
        "from_overall": (prev_doc or {}).get("overall", "unknown"),
        "primary_if": doc.get("primary_if"),
        "consecutive_path_failures": doc.get("consecutive_path_failures"),
        "why": (doc.get("why") or [])[:8],
        "radios": {k: {"state": v.get("state"), "nm_state": v.get("nm_state"),
                       "connection": v.get("connection"), "ipv4": v.get("ipv4"),
                       "has_default": v.get("has_default"), "gateway_ok": v.get("gateway_ok"),
                       "loss_pct": v.get("loss_pct"), "path_ok": v.get("path_ok"),
                       "fail_streak": v.get("fail_streak")}
                   for k, v in (doc.get("radios") or {}).items()},
    }


def repair_unconfirmed_mtu(events_path, obs):
    iface = obs.get("primary_if") or ""
    probe = obs.get("mtu_probe") or {}
    current = int(probe.get("current_mtu") or 0)
    if not iface or current <= 0:
        return False
    try:
        lines = Path(events_path).read_text(encoding="utf-8").splitlines()[-200:]
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") != "mtu_adjust" or ev.get("iface") != iface or ev.get("confirmed") is True:
            continue
        if int(ev.get("to_mtu") or 0) != current:
            continue
        old = int(ev.get("from_mtu") or 0)
        if old < 1280 or old <= current:
            return False
        rc, out, err = run(["ip", "link", "set", "dev", iface, "mtu", str(old)], timeout=5)
        append_event(events_path, {"type": "mtu_restore", "ts": now_iso(), "ts_ms": int(time.time() * 1000),
                                   "host": obs.get("host"), "mesh_ip": obs.get("mesh_ip"),
                                   "iface": iface, "from_mtu": current, "to_mtu": old,
                                   "rc": rc, "ok": rc == 0,
                                   "detail": "restore unconfirmed legacy mtu adjustment: %s" % (err or out).strip()[:180]})
        say("mtu restore unconfirmed legacy adjustment iface=%s -> %s rc=%s" % (iface, old, rc))
        return rc == 0
    return False


def run_once(allow_recover=False):
    sp, ep = state_paths()
    prev = load_state(sp)
    lock_path = sp.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        say("another watchdog tick is running; skipping")
        return 0
    try:
        now = time.time()
        obs = observe(prev)
        if os.geteuid() == 0 and repair_unconfirmed_mtu(ep, obs):
            obs = observe(prev)
        prev_sig = {
            "overall": prev.get("overall"),
            "primary_if": prev.get("primary_if"),
            "radios": {k: (v or {}).get("state") for k, v in (prev.get("radios") or {}).items()},
        }
        cur_sig = {
            "overall": obs.get("overall"),
            "primary_if": obs.get("primary_if"),
            "radios": {k: (v or {}).get("state") for k, v in (obs.get("radios") or {}).items()},
        }
        state_change_ev = None
        if cur_sig != prev_sig:
            state_change_ev = compact_event(obs, prev)
            state_change_ev["type"] = "state_change"
            state_change_ev["evidence_summary"] = (obs.get("evidence_summary") or [])[:12]
            append_event(ep, state_change_ev)
            say("state %s -> %s primary=%s why=%s" % (
                prev_sig.get("overall") or "unknown", obs.get("overall"),
                obs.get("primary_if") or "-", "; ".join((obs.get("why") or [])[:2])[:280]))
        prev_ev_sig = sorted({(r.get("iface"), r.get("kind")) for r in (prev.get("evidence_summary") or [])})
        cur_ev_sig = sorted({(r.get("iface"), r.get("kind")) for r in (obs.get("evidence_summary") or [])})
        new_ev_kinds = [k for k in cur_ev_sig if k not in prev_ev_sig]
        if obs.get("overall") != "healthy" and new_ev_kinds:
            ev = {
                "type": "evidence",
                "ts": now_iso(now),
                "ts_ms": int(now * 1000),
                "host": obs.get("host"),
                "mesh_ip": obs.get("mesh_ip"),
                "overall": obs.get("overall"),
                "why": (obs.get("why") or [])[:8],
                "evidence_summary": obs.get("evidence_summary", [])[:20],
                "evidence": obs.get("evidence", [])[-30:],
            }
            append_event(ep, ev)
            say("evidence overall=%s summary=%s" % (
                obs.get("overall"),
                "; ".join("%s:%s x%s" % (r.get("iface") or "global", r.get("label"), r.get("count"))
                          for r in (obs.get("evidence_summary") or [])[:5])[:280]))
        initial_overall = obs.get("overall")
        initial_why = list(obs.get("why") or [])
        initial_evidence_summary = list(obs.get("evidence_summary") or [])
        initial_evidence = list(obs.get("evidence") or [])
        probe_now = obs.get("mtu_probe") or {}
        probe_prev = prev.get("mtu_probe") or {}
        mtu_confirmed = (isinstance(probe_prev, dict) and probe_prev.get("ok")
                         and probe_now.get("ok")
                         and probe_prev.get("mtu") == probe_now.get("mtu")
                         and probe_prev.get("current_mtu") == probe_now.get("current_mtu")
                         and probe_prev.get("checked_ms") != probe_now.get("checked_ms"))
        if os.geteuid() == 0 and os.environ.get("NODE_NET_AUTO_MTU", "1") != "0":
            auto_ok, auto_reason = mtu_adjust_decision(probe_now, bool(mtu_confirmed))
            if auto_ok:
                iface_mtu = obs.get("primary_if") or ""
                target_mtu = int(obs["mtu_probe"]["mtu"])
                rc_mtu, out_mtu, err_mtu = run(["ip", "link", "set", "dev", iface_mtu,
                                                "mtu", str(target_mtu)], timeout=5)
                append_event(ep, {"type": "mtu_adjust", "ts": now_iso(now),
                                  "ts_ms": int(now * 1000), "host": obs.get("host"),
                                  "mesh_ip": obs.get("mesh_ip"), "iface": iface_mtu,
                                  "from_mtu": obs["mtu_probe"].get("current_mtu"),
                                  "to_mtu": target_mtu, "confirmed": True,
                                  "rc": rc_mtu, "ok": rc_mtu == 0,
                                  "detail": (err_mtu or out_mtu).strip()[:180]})
                say("mtu adjust iface=%s -> %s rc=%s (%s)" % (iface_mtu, target_mtu, rc_mtu, auto_reason))
        recovery, actions = maybe_recover(prev, obs, ep, allow_recover, now)
        if recovery.get("action") in ("reconnected", "reconnected_primary", "failed_over",
                                      "quiesced_secondary"):
            obs = observe(prev)
            obs["why"] = obs.get("why") or []
            say("recovery complete action=%s overall=%s" % (recovery.get("action"), obs.get("overall")))
        last_incident = prev.get("last_incident")
        if initial_overall != "healthy" and (cur_sig != prev_sig or not last_incident):
            last_incident = {
                "ts": now_iso(now),
                "overall": initial_overall,
                "primary_if": obs.get("primary_if"),
                "why": initial_why[:8],
                "evidence_summary": initial_evidence_summary[:12],
                "evidence": initial_evidence[-12:],
                "recovered": recovery.get("action") in ("reconnected", "reconnected_primary", "failed_over"),
            }
        elif recovery.get("action") in ("reconnected", "reconnected_primary", "failed_over") and isinstance(last_incident, dict):
            last_incident = dict(last_incident)
            last_incident["recovered"] = True
            last_incident["recovered_at"] = now_iso(now)
        if state_change_ev is None:
            state_change_ev = compact_event(obs, prev)
        history = prev.get("history") or []
        history.append({"ts": obs.get("ts"), "overall": initial_overall,
                        "after_recovery": obs.get("overall"), "primary_if": obs.get("primary_if"),
                        "action": recovery.get("action"), "why": initial_why[:3]})
        out = dict(obs)
        out["actions"] = actions
        out["recovery"] = recovery
        out["last_incident"] = last_incident
        out["last_state_change"] = state_change_ev
        out["history"] = history[-HISTORY_MAX:]
        out["lock"] = ""
        save_state(sp, out)
        if recovery.get("action") not in (None, "none"):
            say("recovery %s reason=%s" % (recovery.get("action"), recovery.get("reason")))
        return 0 if obs.get("overall") in ("healthy", "degraded") else 1
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def render_service(mode="root"):
    if mode == "root":
        service = (
            "[Unit]\n"
            "Description=Per-node network truth watchdog and bounded WiFi recovery\n"
            "After=NetworkManager.service network-online.target\n"
            "Wants=NetworkManager.service\n"
            "ConditionPathExists=/usr/local/sbin/node-net-watchdog.py\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            "User=root\n"
            "ExecStart=/usr/bin/python3 /usr/local/sbin/node-net-watchdog.py --once --recover\n"
            "Nice=5\n"
            "TimeoutStartSec=45\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        )
        timer = (
            "[Unit]\n"
            "Description=Run node network watchdog every 15s\n\n"
            "[Timer]\n"
            "OnBootSec=20s\n"
            "OnUnitActiveSec=15s\n"
            "AccuracySec=3s\n"
            "RandomizedDelaySec=4s\n"
            "Unit=node-net-watchdog.service\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )
        return {"install_path": str(INSTALL_PATH), "service_path": str(SERVICE_PATH),
                "timer_path": str(TIMER_PATH), "service": service, "timer": timer}
    script = str(Path.home() / ".local/bin/node-net-watchdog.py")
    service = (
        "[Unit]\n"
        "Description=Per-node network truth observer (user)\n"
        "After=NetworkManager.service\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "ExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\n"
        "TimeoutStartSec=45\n\n"
        "[Install]\n"
        "WantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\n"
        "Description=Observe node network truth every 15s\n\n"
        "[Timer]\n"
        "OnBootSec=10s\n"
        "OnUnitActiveSec=15s\n"
        "AccuracySec=3s\n"
        "RandomizedDelaySec=4s\n"
        "Unit=node-net-watchdog.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {"install_path": script,
            "service_path": str(Path.home() / ".config/systemd/user/node-net-watchdog.service"),
            "timer_path": str(Path.home() / ".config/systemd/user/node-net-watchdog.timer"),
            "service": service, "timer": timer}


def systemctl_run(args, timeout=20):
    return run(["systemctl"] + args, timeout=timeout)


def systemctl_unit_state(unit):
    rc_a, out_a, err_a = systemctl_run(["is-active", unit], timeout=5)
    rc_e, out_e, err_e = systemctl_run(["is-enabled", unit], timeout=5)
    return (out_a.strip() or "unknown"), (out_e.strip() or "unknown")


def disable_conflicting_units(units=LEGACY_CONFLICT_UNITS, log=False):
    results = []
    ok = True
    for unit in units:
        active, enabled = systemctl_unit_state(unit)
        if active != "active" and enabled != "enabled":
            results.append({"unit": unit, "action": "already-inactive",
                            "active": active, "enabled": enabled})
            continue
        rc, out, err = systemctl_run(["disable", "--now", unit], timeout=15)
        systemctl_run(["stop", unit], timeout=10)
        after_active, after_enabled = systemctl_unit_state(unit)
        still = after_active == "active" or after_enabled == "enabled"
        action = "still-active" if still else "disabled"
        if still:
            ok = False
        results.append({"unit": unit, "action": action, "rc": rc,
                        "detail": (err or out).strip()[:180],
                        "active": after_active, "enabled": after_enabled})
        if log and action in ("disabled", "still-active"):
            say("takeover: %s %s" % (unit, action))
    return ok, results


def disable_conflicting_dispatcher():
    path = Path(os.environ.get("NODE_NET_DISPATCHER_PATH") or str(DISPATCHER_PATH))
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    if "device-manager.py" not in text:
        return False
    backup = path.with_name(path.name + ".disabled-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    try:
        shutil.copy2(str(path), str(backup))
        os.chmod(str(backup), 0o644)
    except OSError:
        pass
    path.write_text("#!/bin/sh\n# disabled by node-net-watchdog.py; old dispatcher re-queued recovery on every down\n:\n", encoding="utf-8")
    os.chmod(str(path), 0o755)
    say("takeover: disabled NetworkManager dispatcher hook %s (backup %s)" % (path, backup))
    return True


def install_service(takeover=True):
    if os.geteuid() != 0:
        say("root privileges required; run: sudo python3 %s --install-service" % os.path.abspath(__file__))
        return 2
    unit = render_service("root")
    INSTALL_PATH.parent.mkdir(parents=True, exist_ok=True)
    if INSTALL_PATH.exists():
        backup = INSTALL_PATH.with_name(
            INSTALL_PATH.name + ".bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        shutil.copy2(str(INSTALL_PATH), str(backup))
        say("backup %s" % backup)
    shutil.copy2(os.path.abspath(__file__), str(INSTALL_PATH))
    os.chmod(str(INSTALL_PATH), 0o755)
    SERVICE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SERVICE_PATH.write_text(unit["service"], encoding="utf-8")
    TIMER_PATH.write_text(unit["timer"], encoding="utf-8")
    os.chmod(str(SERVICE_PATH), 0o644)
    os.chmod(str(TIMER_PATH), 0o644)
    if takeover:
        disable_conflicting_dispatcher()
        units_ok, unit_results = disable_conflicting_units(log=True)
        if not units_ok:
            blocked = [r for r in unit_results if r.get("action") == "still-active"]
            say("takeover failed: legacy recovery unit still active: %s"
                % ", ".join("%s=%s/%s" % (r["unit"], r.get("active"), r.get("enabled"))
                            for r in blocked))
            return 1
    rc, out, err = systemctl_run(["daemon-reload"], timeout=15)
    if rc != 0:
        say("daemon-reload failed: %s" % ((err or out).strip()[:180]))
        return 1
    rc, out, err = systemctl_run(["enable", "--now", "node-net-watchdog.timer"], timeout=20)
    if rc != 0:
        say("enable timer failed: %s" % ((err or out).strip()[:180]))
        return 1
    rc, out, err = systemctl_run(["start", "node-net-watchdog.service"], timeout=45)
    if rc != 0:
        say("initial watchdog run failed: %s" % ((err or out).strip()[:180]))
        return 1
    say("installed %s; timer enabled; initial run complete; state=%s" % (INSTALL_PATH, state_paths()[0]))
    return 0


def install_user_service():
    unit = render_service("user")
    install_path = Path(unit["install_path"])
    service_path = Path(unit["service_path"])
    timer_path = Path(unit["timer_path"])
    install_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(os.path.abspath(__file__), str(install_path))
    os.chmod(str(install_path), 0o755)
    service_path.parent.mkdir(parents=True, exist_ok=True)
    service_path.write_text(unit["service"], encoding="utf-8")
    timer_path.write_text(unit["timer"], encoding="utf-8")
    for args in (["--user", "daemon-reload"],
                 ["--user", "enable", "--now", "node-net-watchdog.timer"],
                 ["--user", "start", "node-net-watchdog.service"]):
        rc, out, err = systemctl_run(args, timeout=30)
        if rc != 0 and args[-2:] != ["--now", "node-net-watchdog.timer"]:
            say("user install step failed %s: %s" % (" ".join(args), (err or out).strip()[:180]))
            return 1
    say("installed user observer %s; state=%s" % (install_path, state_paths()[0]))
    return 0


def print_status(payload=False):
    sp, ep = state_paths()
    doc = load_state(sp)
    if not doc.get("ts"):
        say("no state at %s" % sp)
        return 2
    if payload:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print("node-net ts=%s host=%s mesh=%s overall=%s primary=%s failures=%s" % (
            doc.get("ts"), doc.get("host"), doc.get("mesh_ip") or "-", doc.get("overall"),
            doc.get("primary_if") or "-", doc.get("consecutive_path_failures")))
        for line in doc.get("why", [])[:6]:
            print("  why: " + line)
        for iface, r in sorted((doc.get("radios") or {}).items()):
            print("  radio %-12s state=%-18s nm=%-22s conn=%-16s ip=%-16s default=%-3s gw_ok=%-5s loss=%s beacon=%s/%s retry=%s" % (
                iface, r.get("state"), r.get("nm_state"), r.get("connection") or "-",
                r.get("ipv4") or "-", r.get("has_default"), r.get("gateway_ok"),
                r.get("loss_pct"), r.get("beacon_loss"), r.get("beacon_rx"), r.get("retry_ratio")))
        rec = doc.get("recovery") or {}
        if rec:
            print("  recovery action=%s reason=%s iface=%s" % (
                rec.get("action"), rec.get("reason"), rec.get("iface") or "-"))
        inc = doc.get("last_incident")
        if inc:
            print("  last_incident ts=%s overall=%s recovered=%s" % (
                inc.get("ts"), inc.get("overall"), inc.get("recovered")))
            for line in (inc.get("why") or [])[:3]:
                print("    why: " + line)
        print("  events=%s" % ep)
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

    lines = [
        "2026-12-16T18:44:15-05:00 host NetworkManager[1]: device (wlp0s20u1): state change: config -> deactivating (reason 'new-activation')",
        "2026-12-16T18:44:15-05:00 host kernel: wlp0s20u1: disassociated from 24:f3:e3:52:1a:06 (Reason: 34=DISASSOC_LOW_ACK)",
        "2026-12-16T18:41:10-05:00 host kernel: usb 2-1: reset high-speed USB device number 2 using xhci_hcd",
        "2026-12-16T18:44:10-05:00 host NetworkManager[1]: device (wlp0s20u1): state change: activated -> failed (reason 'supplicant-timeout')",
        "2026-12-16T18:44:15-05:00 host kernel: wlp2s0b1: disassociated from 24:f3:e3:52:1a:06 (Reason: 34=DISASSOC_LOW_ACK)",
    ]
    ev = classify_evidence_lines(lines, ["wlp2s0b1", "wlp0s20u1"])
    kinds = {e["kind"] for e in ev}
    check("edge evidence parser labels", {"disassoc_low_ack", "usb_reset", "activation_request", "association_timeout"} <= kinds)
    check("edge evidence per-interface", any(e["iface"] == "wlp2s0b1" for e in ev))
    summ = summarize_evidence(ev)
    check("edge evidence summaries", sum(r["count"] for r in summ if r["kind"] == "disassoc_low_ack") == 2 and
          any(r["iface"] == "wlp0s20u1" for r in summ))
    base_radio = {
        "iface": "wlp2s0b1", "driver": "b43", "kind": "pci", "nm_state": "connected",
        "connection": "belkin2", "associated": True, "ssid": "belkin2", "ipv4": "192.168.4.25",
        "has_default": True, "gateway": "192.168.4.1", "gateway_ok": False, "loss_pct": 100.0,
        "rtt_ms": None, "path_ok": False, "state": "attached_no_path", "nm_connected": True,
        "nm_connecting": False, "signal_dbm": -41, "beacon_loss": 1309, "beacon_rx": 16278,
        "tx_packets": 75753, "tx_retries": 39339, "tx_failed": 1061,
    }
    d = derive([base_radio], "wlp2s0b1", [{"iface": "wlp2s0b1", "kind": "association_timeout", "label": "association/supplicant timeout", "count": 2}])
    check("derive attached_no_path", d["overall"] == "attached_no_path")
    check("derive why has gateway+evidence", any("gateway 192.168.4.1 is unreachable" in w for w in d["why"]) and
          any("recent evidence" in w for w in d["why"]))
    ok_radio = dict(base_radio, gateway_ok=True, loss_pct=0.0, path_ok=True, state="healthy",
                    gateway_healthy=True)
    d2 = derive([ok_radio], "wlp2s0b1", [])
    check("derive healthy", d2["overall"] == "healthy" and d2["any_path_ok"])
    bad_secondary = dict(base_radio, iface="wlp0s20u1", connection="belkin2 1",
                         state="connecting", nm_state="connecting (configuring)", path_ok=False,
                         nm_connected=False, nm_connecting=True)
    d3 = derive([ok_radio, bad_secondary], "wlp2s0b1",
                [{"iface": "wlp0s20u1", "kind": "disassoc_low_ack", "label": "DISASSOC_LOW_ACK", "count": 4}])
    check("derive degraded secondary loop", d3["overall"] == "degraded" and
          any("secondary flapping" in w or "stuck connecting" in w for w in d3["why"]))
    check("derive offline no radio", derive([], "", [])["overall"] == "offline")
    profiles = parse_nmcli_profiles("belkin2:u1:802-11-wireless:wlp2s0b1\nbelkin2 1:u2:802-11-wireless:--\nlo:u3:loopback:lo\n")
    check("profile parse", len(profiles) == 2 and profiles[0]["name"] == "belkin2")
    check("profile match", profile_for_iface(profiles, {"connection": "belkin2 1"}, "wlp0s20u1") == "belkin2 1")
    check("profile fallback", profile_for_iface(profiles, {"connection": ""}, "wlp2s0b1") == "belkin2")
    actions = {}
    ok1, _, rec = allow_action(actions, "recover:wlp2s0b1", 1000.0, max_actions=2, window_s=900, cooldown_s=900)
    record_action(rec, 1000.0, "fail")
    ok2, _, rec = allow_action(actions, "recover:wlp2s0b1", 1001.0, max_actions=2, window_s=900, cooldown_s=900)
    record_action(rec, 1001.0, "fail")
    ok3, why3, rec = allow_action(actions, "recover:wlp2s0b1", 1002.0, max_actions=2, window_s=900, cooldown_s=900)
    check("circuit breaker opens", ok1 and ok2 and not ok3 and why3 == "circuit_opened")
    with tempfile.TemporaryDirectory(prefix="node-net-selftest.") as td:
        old = os.environ.get("NODE_NET_STATE_DIR")
        os.environ["NODE_NET_STATE_DIR"] = td
        try:
            sp, ep = state_paths()
            e1 = append_event(ep, {"type": "state_change", "ts": now_iso(), "why": ["x"]})
            e2 = append_event(ep, {"type": "recovery", "ts": now_iso(), "ok": True})
            check("event JSONL append", len(ep.read_text().splitlines()) == 2 and "state_change" in e1 and "recovery" in e2)
            save_state(sp, {"ts": now_iso(), "overall": "healthy", "radios": {}})
            check("state roundtrip", load_state(sp).get("overall") == "healthy")
        finally:
            if old is None:
                os.environ.pop("NODE_NET_STATE_DIR", None)
            else:
                os.environ["NODE_NET_STATE_DIR"] = old
    root_unit = render_service("root")
    user_unit = render_service("user")
    check("root service has bounded recovery", "--once --recover" in root_unit["service"] and
          "OnUnitActiveSec=15s" in root_unit["timer"])
    check("user service observe only", "--once" in user_unit["service"] and "--recover" not in user_unit["service"])
    check("recover candidates order", recovery_candidates({"primary_if": "wlp2s0b1", "radios": {
        "wlp0s20u1": {"state": "connecting"}, "wlp2s0b1": {"state": "down"}}})[0] == "wlp2s0b1")
    cmd = nm_recover_cmd("wlp2s0b1", "belkin2")
    check("recover command bounded", "--wait" in cmd and "connection" in cmd and cmd[-2:] == ["ifname", "wlp2s0b1"])
    steps = nm_reconnect_steps("wlp2s0b1", "belkin2")
    check("reconnect is down-then-up", len(steps) == 2 and steps[0][1:3] == ["connection", "down"] and
          "--wait" in steps[1] and steps[1][-2:] == ["ifname", "wlp2s0b1"])
    check("reconnect device fallback", len(nm_reconnect_steps("wlp0s20u1", "")) == 2)
    check("mtu candidates bounded", mtu_candidates(1500)[:2] == [1500, 1492] and 1280 in mtu_candidates(1500))
    check("mtu adjust decision", mtu_adjust_decision({"ok": True, "mtu": 1400, "current_mtu": 1500}, True)[0] and
          not mtu_adjust_decision({"ok": True, "mtu": 1500, "current_mtu": 1500}, True)[0])
    check("ping DF parser", parse_ping_df_ok("3 packets transmitted, 3 received, 0% packet loss, time 400ms\n64 bytes from 1.1.1.1: icmp_seq=1 ttl=58 time=12 ms", "", 0) and
          not parse_ping_df_ok("", "ping: local error: message too long, mtu=1400", 1) and
          not parse_ping_df_ok("3 packets transmitted, 2 received, 33.3333% packet loss", "", 0))
    check("flap count helper", flapping_count([{"iface": "wlp0s20u1", "kind": "disassoc_low_ack", "count": 4}], "wlp0s20u1") == 4)
    with tempfile.TemporaryDirectory(prefix="node-net-dispatcher.") as td:
        dp = Path(td) / "90-device-manager"
        dp.write_text("#!/bin/sh\nexec /usr/bin/python3 /usr/local/sbin/device-manager.py dispatcher\n", encoding="utf-8")
        old_dp = os.environ.get("NODE_NET_DISPATCHER_PATH")
        os.environ["NODE_NET_DISPATCHER_PATH"] = str(dp)
        try:
            changed = disable_conflicting_dispatcher()
            backups = list(Path(td).glob("90-device-manager.disabled-*"))
            check("dispatcher takeover disabled", changed and "device-manager.py" not in dp.read_text() and len(backups) == 1)
        finally:
            if old_dp is None:
                os.environ.pop("NODE_NET_DISPATCHER_PATH", None)
            else:
                os.environ["NODE_NET_DISPATCHER_PATH"] = old_dp
    orig_systemctl = globals()["systemctl_run"]
    try:
        state = {"device-manager-recover.timer": ["active", "enabled"]}

        def fake_systemctl(args, timeout=20):
            cmd = args[0]
            unit = args[-1]
            row = state.get(unit, ["inactive", "disabled"])
            if cmd == "is-active":
                return (0 if row[0] == "active" else 3), row[0], ""
            if cmd == "is-enabled":
                return (0 if row[1] == "enabled" else 1), row[1], ""
            if cmd == "disable":
                row[0], row[1] = "inactive", "disabled"
                return 0, "", ""
            if cmd == "stop":
                row[0] = "inactive"
                return 0, "", ""
            return 0, "", ""

        globals()["systemctl_run"] = fake_systemctl
        ok_units, unit_results = disable_conflicting_units(("device-manager-recover.timer",))
        check("legacy timer takeover verified",
              ok_units and unit_results[0]["action"] == "disabled" and
              state["device-manager-recover.timer"] == ["inactive", "disabled"])

        def stubborn_systemctl(args, timeout=20):
            cmd = args[0]
            if cmd == "is-active":
                return 0, "active", ""
            if cmd == "is-enabled":
                return 0, "enabled", ""
            return 0, "", ""

        globals()["systemctl_run"] = stubborn_systemctl
        ok_stubborn, stubborn_results = disable_conflicting_units(("device-manager-recover.timer",))
        check("legacy timer takeover fails closed",
              not ok_stubborn and stubborn_results[0]["action"] == "still-active")
    finally:
        globals()["systemctl_run"] = orig_systemctl
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    args_in = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--install-service", action="store_true")
    parser.add_argument("--no-takeover", action="store_true")
    parser.add_argument("--install-user-service", action="store_true")
    parser.add_argument("--render-service", choices=("root", "user"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(args_in)
    if args.self_test:
        return self_test()
    if args.render_service:
        print(json.dumps(render_service(args.render_service), indent=2, sort_keys=True))
        return 0
    if args.install_service:
        return install_service(takeover=not args.no_takeover)
    if args.install_user_service:
        return install_user_service()
    if args.status:
        return print_status(payload=args.json)
    if args.once or not args_in:
        return run_once(allow_recover=args.recover)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
