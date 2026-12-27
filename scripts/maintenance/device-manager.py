#!/usr/bin/env python3
"""device-manager.py — SQLite-managed network device lifecycle manager.

Commands:
  sync, seed, list, get, set, optimize, recover, reset, restore,
  dispatcher IFACE ACTION, install-system, uninstall-system, --self-test
"""

import argparse
import fcntl
import json
import os
import pwd
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta

MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")
RATE_LIST = ["1", "2", "5.5", "11", "6", "9", "12", "18", "24", "36", "48", "54"]
RATE_VALUES = [float(x) for x in RATE_LIST]

DEVICE_FIELDS = (
    "permanent_mac", "host", "iface", "kind", "driver", "vendor", "product",
    "profile", "ssid", "role", "metric", "rate_max_mbps", "txpower_mbm",
    "powersave", "band", "bssid", "autoconnect", "enabled", "recover_methods",
    "xhci_pci", "last_state", "last_action", "last_error", "last_seen", "updated",
)
EDITABLE_FIELDS = (
    "host", "iface", "kind", "driver", "vendor", "product", "profile", "ssid",
    "role", "metric", "rate_max_mbps", "txpower_mbm", "powersave", "band",
    "bssid", "autoconnect", "enabled", "recover_methods", "xhci_pci",
)
INT_FIELDS = ("metric", "txpower_mbm", "autoconnect", "enabled")
FLOAT_FIELDS = ("rate_max_mbps",)
BOOL_FIELDS = ("autoconnect", "enabled")
HARDWARE_METHODS = ("usbreset", "driver_reload", "xhci_reset")
POWERSAVE_VALUES = ("off", "on")
ROLE_VALUES = ("primary", "secondary")

DEFAULT_RECOVER_USB = "connect,usbreset,driver_reload,xhci_reset"
DEFAULT_RECOVER_PCI = "connect,driver_reload"
CONNECT_TIMEOUT_SECONDS = 45
HARDWARE_FAILURE_THRESHOLD = 2
HARDWARE_COOLDOWN_SECONDS = 300
TIMER_INTERVAL_SECONDS = 60
PATH_FAILURE_THRESHOLD = 2
PATH_PROBE_TIMEOUT_SECONDS = 4

SEEDS = {
    "laptop": [
        {
            "permanent_mac": "48:d2:24:81:f8:aa", "iface": "wlp5s0", "kind": "pci",
            "driver": "rtl8188ee", "vendor": "", "product": "",
            "profile": "belkin2 1", "ssid": "belkin2", "role": "primary",
            "metric": 50, "rate_max_mbps": 0, "txpower_mbm": 0,
            "powersave": "off", "band": "bg", "bssid": "24:f3:e3:52:1a:06",
            "autoconnect": 1, "enabled": 1,
            "recover_methods": DEFAULT_RECOVER_PCI, "xhci_pci": "",
        },
        {
            "permanent_mac": "00:6d:0e:02:7e:46", "iface": "wlp0s16f0u1", "kind": "usb",
            "driver": "rtl8xxxu", "vendor": "0bda", "product": "0179",
            "profile": "belkin2 2", "ssid": "belkin2", "role": "secondary",
            "metric": 100, "rate_max_mbps": 0, "txpower_mbm": 0,
            "powersave": "off", "band": "bg", "bssid": "24:f3:e3:52:1a:06",
            "autoconnect": 1, "enabled": 1,
            "recover_methods": DEFAULT_RECOVER_USB, "xhci_pci": "",
        },
    ],
    "lighthouse": [
        {
            "permanent_mac": "20:c9:d0:d9:d8:51", "iface": "wlp2s0b1", "kind": "pci",
            "driver": "b43", "vendor": "", "product": "",
            "profile": "belkin2", "ssid": "belkin2", "role": "primary",
            "metric": 50, "rate_max_mbps": 0, "txpower_mbm": 0,
            "powersave": "off", "band": "bg", "bssid": "24:f3:e3:52:1a:06",
            "autoconnect": 1, "enabled": 1,
            "recover_methods": DEFAULT_RECOVER_PCI, "xhci_pci": "",
        },
        {
            "permanent_mac": "00:13:f7:e9:50:e8", "iface": "wlp0s20u1", "kind": "usb",
            "driver": "zd1211rw", "vendor": "083a", "product": "4505",
            "profile": "belkin2 1", "ssid": "belkin2", "role": "secondary",
            "metric": 100, "rate_max_mbps": 12, "txpower_mbm": 0,
            "powersave": "off", "band": "bg", "bssid": "24:f3:e3:52:1a:06",
            "autoconnect": 0, "enabled": 1,
            "recover_methods": DEFAULT_RECOVER_USB, "xhci_pci": "0000:00:14.0",
        },
    ],
    "client": [],
}


def now_ts():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(*args):
    print(*args)


def norm_mac(value):
    cleaned = (value or "").replace("-", ":")
    m = MAC_RE.search(cleaned)
    return m.group(0).lower() if m else ""


def parse_link_output(text):
    mac = ""
    m = re.search(r"\bpermaddr\s+(" + MAC_RE.pattern + r")", text or "")
    if not m:
        m = re.search(r"\blink/ether\s+(" + MAC_RE.pattern + r")", text or "")
    if m:
        mac = m.group(1).lower()
    cur = ""
    m2 = re.search(r"\blink/ether\s+(" + MAC_RE.pattern + r")", text or "")
    if m2:
        cur = m2.group(1).lower()
    return mac, cur


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def write_text(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(argv, timeout=60):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def nmcli(*args, timeout=60):
    return run(["nmcli", *args], timeout=timeout)


def iw(*args, timeout=8):
    return run(["iw", *args], timeout=timeout)


def default_db():
    for key in ("DEVICE_MANAGER_DB", "SYSWATCH_DB", "NETWORK_SETTINGS_DB"):
        value = os.environ.get(key)
        if value:
            return value
    for path in (
        "/mnt/nvme/syswatch/syswatch.db",
        "/var/lib/device-manager/device.db",
        os.path.expanduser("~/.local/state/device-manager/device.db"),
    ):
        parent = os.path.dirname(path)
        if os.path.isdir(parent) and os.access(parent, os.W_OK):
            return path
        if path.startswith("/var/lib/") and os.geteuid() == 0:
            return path
    return os.path.expanduser("~/.local/state/device-manager/device.db")


def connect_db(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute(
        """CREATE TABLE IF NOT EXISTS devices (
            permanent_mac TEXT PRIMARY KEY,
            host TEXT DEFAULT '',
            iface TEXT DEFAULT '',
            kind TEXT DEFAULT '',
            driver TEXT DEFAULT '',
            vendor TEXT DEFAULT '',
            product TEXT DEFAULT '',
            profile TEXT DEFAULT '',
            ssid TEXT DEFAULT '',
            role TEXT DEFAULT 'secondary',
            metric INTEGER DEFAULT 100,
            rate_max_mbps REAL DEFAULT 0,
            txpower_mbm INTEGER DEFAULT 0,
            powersave TEXT DEFAULT 'off',
            band TEXT DEFAULT '',
            bssid TEXT DEFAULT '',
            autoconnect INTEGER DEFAULT 1,
            enabled INTEGER DEFAULT 1,
            recover_methods TEXT DEFAULT '',
            xhci_pci TEXT DEFAULT '',
            last_state TEXT DEFAULT '',
            last_action TEXT DEFAULT '',
            last_error TEXT DEFAULT '',
            last_seen TEXT DEFAULT '',
            updated TEXT DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS device_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            permanent_mac TEXT NOT NULL,
            iface TEXT DEFAULT '',
            action TEXT NOT NULL,
            result TEXT NOT NULL,
            detail TEXT DEFAULT ''
        )"""
    )
    db.commit()
    return db


def row_to_dict(row):
    return {k: row[k] for k in row.keys()}


def get_device(db, mac):
    mac = norm_mac(mac)
    row = db.execute("SELECT * FROM devices WHERE permanent_mac=?", (mac,)).fetchone()
    return row_to_dict(row) if row else None


def all_devices(db):
    rows = db.execute(
        "SELECT * FROM devices ORDER BY enabled DESC, metric ASC, permanent_mac ASC"
    ).fetchall()
    return [row_to_dict(r) for r in rows]


def get_device_by_iface(db, iface):
    row = db.execute(
        "SELECT * FROM devices WHERE iface=? ORDER BY metric ASC LIMIT 1", (iface,)
    ).fetchone()
    return row_to_dict(row) if row else None


def record_event(db, mac, iface, action, result, detail):
    db.execute(
        "INSERT INTO device_events(ts,permanent_mac,iface,action,result,detail) VALUES(?,?,?,?,?,?)",
        (now_ts(), mac or "", iface or "", action, result, (detail or "")[:500]),
    )
    db.commit()


def update_device(db, mac, **fields):
    if not fields:
        return
    fields["updated"] = now_ts()
    cols = ", ".join("%s=?" % k for k in fields)
    vals = list(fields.values()) + [norm_mac(mac)]
    db.execute("UPDATE devices SET %s WHERE permanent_mac=?" % cols, vals)
    db.commit()


def read_settings(db):
    out = {}
    try:
        for row in db.execute("SELECT key,value FROM settings"):
            out[row[0]] = row[1]
    except sqlite3.Error:
        pass
    return out


def parse_rate_limit(limit):
    try:
        value = float(limit)
    except (TypeError, ValueError):
        return []
    if value <= 0:
        return []
    return [rate for rate, num in zip(RATE_LIST, RATE_VALUES) if num <= value]


def format_num(value):
    if float(value).is_integer():
        return str(int(value))
    return str(value)


def rate_band_arg(dev):
    band = (dev.get("band") or "").lower()
    if band in ("a", "5"):
        return "legacy-5"
    return "legacy-2.4"


def recover_methods(dev):
    raw = dev.get("recover_methods") or ""
    return [m.strip() for m in raw.split(",") if m.strip()]


def device_kind_from_path(device_path):
    real = os.path.realpath(device_path)
    return "usb" if "/usb" in real else "pci"


def find_usb_ids(device_path):
    path = os.path.realpath(device_path)
    for _ in range(4):
        vid = read_text(os.path.join(path, "idVendor"))
        pid = read_text(os.path.join(path, "idProduct"))
        if vid and pid:
            return vid.lower(), pid.lower()
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return "", ""


def list_wifi_ifaces(base="/sys/class/net"):
    if not os.path.isdir(base):
        return []
    out = []
    for iface in sorted(os.listdir(base)):
        path = os.path.join(base, iface)
        if not (os.path.exists(os.path.join(path, "wireless")) or
                os.path.exists(os.path.join(path, "phy80211"))):
            continue
        if not os.path.exists(os.path.join(path, "device")):
            continue
        out.append(iface)
    return out


def nm_device_status():
    rc, out, err = nmcli("-t", "-f", "DEVICE,STATE", "device", "status")
    states = {}
    if rc != 0:
        return states
    for line in out.splitlines():
        if ":" not in line:
            continue
        iface, state = line.split(":", 1)
        states[iface.strip()] = state.strip()
    return states


def discover_devices(base="/sys/class/net"):
    states = nm_device_status()
    devices = []
    for iface in list_wifi_ifaces(base):
        rc, out, err = run(["ip", "-o", "link", "show", "dev", iface])
        if rc != 0:
            continue
        perm, cur = parse_link_output(out)
        if not perm:
            continue
        dev_path = os.path.join(base, iface, "device")
        kind = device_kind_from_path(dev_path)
        driver_path = os.path.realpath(os.path.join(dev_path, "driver"))
        driver = os.path.basename(driver_path) if os.path.exists(driver_path) else ""
        vendor, product = find_usb_ids(dev_path) if kind == "usb" else ("", "")
        devices.append({
            "permanent_mac": perm,
            "iface": iface,
            "current_mac": cur,
            "kind": kind,
            "driver": driver,
            "vendor": vendor,
            "product": product,
            "state": states.get(iface, ""),
            "host": os.uname().nodename,
        })
    return devices


def unescape_nm_value(raw):
    s = (raw or "").strip()
    if s == "--":
        return ""
    return s.replace("\\:", ":")


def parse_nm_fields(text):
    fields = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        fields[key.strip()] = unescape_nm_value(val.strip())
    return fields


def list_profiles():
    if not shutil.which("nmcli"):
        return []
    rc, out, err = nmcli("-t", "-f", "UUID,TYPE", "connection", "show")
    if rc != 0:
        return []
    profiles = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        uuid, typ = line.split(":", 1)
        if typ.strip() != "802-11-wireless":
            continue
        rc2, out2, err2 = nmcli(
            "-f",
            "connection.id,802-11-wireless.mac-address,802-11-wireless.ssid,connection.interface-name",
            "connection", "show", uuid.strip())
        if rc2 != 0:
            continue
        fields = parse_nm_fields(out2)
        profiles.append({
            "uuid": uuid.strip(),
            "name": fields.get("connection.id", ""),
            "mac": norm_mac(fields.get("802-11-wireless.mac-address", "")),
            "ssid": fields.get("802-11-wireless.ssid", ""),
            "ifname": fields.get("connection.interface-name", ""),
        })
    return profiles


def unique_profile_name(profiles, ssid, mac):
    suffix = re.sub(r"[^0-9a-f]", "", mac)[-4:] or "wifi"
    base = "%s-%s" % (ssid or "wifi", suffix)
    names = {p.get("name") for p in profiles}
    if base not in names:
        return base
    n = 2
    while "%s-%d" % (base, n) in names:
        n += 1
    return "%s-%d" % (base, n)


def find_template(profiles, settings, ssid):
    wanted = settings.get("wifi.template_profile", "")
    for p in profiles:
        if wanted and p.get("name") == wanted:
            return p
    for p in profiles:
        if p.get("ssid") == ssid:
            return p
    return None


def find_profile_for_device(dev, profiles):
    mac = norm_mac(dev.get("permanent_mac", ""))
    name = dev.get("profile") or ""
    if name:
        for p in profiles:
            if p.get("name") == name:
                return p, "name"
    for p in profiles:
        if mac and p.get("mac") == mac:
            return p, "mac"
    ifname = dev.get("iface") or ""
    for p in profiles:
        if ifname and p.get("ifname") == ifname:
            return p, "ifname"
    return None, "clone"


def desired_profile_fields(dev):
    desired = {
        "connection.interface-name": "",
        "802-11-wireless.mac-address": norm_mac(dev.get("permanent_mac", "")).upper(),
        "802-11-wireless.cloned-mac-address": "permanent",
        "connection.autoconnect": "yes" if int(dev.get("autoconnect") or 0) else "no",
        "connection.autoconnect-retries": "0",
        "ipv4.never-default": "no",
        "ipv6.never-default": "no",
        "ipv4.route-metric": str(int(dev.get("metric") or 100)),
        "ipv6.route-metric": str(int(dev.get("metric") or 100)),
        "802-11-wireless.powersave": "2" if dev.get("powersave") != "on" else "3",
    }
    band = dev.get("band") or ""
    if band:
        desired["802-11-wireless.band"] = band
    bssid = norm_mac(dev.get("bssid", ""))
    if bssid:
        desired["802-11-wireless.bssid"] = bssid.upper()
    return desired


DIFF_FIELDS = (
    "connection.interface-name",
    "802-11-wireless.mac-address",
    "802-11-wireless.cloned-mac-address",
    "802-11-wireless.band",
    "802-11-wireless.bssid",
    "802-11-wireless.powersave",
    "connection.autoconnect",
    "connection.autoconnect-retries",
    "ipv4.never-default",
    "ipv6.never-default",
    "ipv4.route-metric",
    "ipv6.route-metric",
)


def normalize_compare(field, value):
    v = unescape_nm_value(value)
    if " (" in v:
        v = v.split(" (", 1)[0]
    if field in ("802-11-wireless.mac-address", "802-11-wireless.bssid"):
        return v.lower()
    if field == "802-11-wireless.powersave":
        if v in ("disable", "2"):
            return "off"
        if v in ("enable", "3"):
            return "on"
        return v
    return v


def diff_profile(uuid, desired):
    rc, out, err = nmcli("-f", ",".join(DIFF_FIELDS), "connection", "show", uuid)
    if rc != 0:
        return [("connection.id", "unreadable")]
    fields = parse_nm_fields(out)
    changes = []
    for field, want in desired.items():
        have_v = normalize_compare(field, fields.get(field, ""))
        want_v = normalize_compare(field, want)
        if have_v != want_v:
            changes.append((field, want))
    return changes


def profile_state(iface):
    if not iface:
        return "absent"
    if not os.path.isdir("/sys/class/net/%s" % iface):
        return "absent"
    state = nm_device_status().get(iface, "")
    return state or "unknown"


def state_is_connected(state):
    return str(state or "").startswith("connected")


def state_is_in_progress(state):
    value = str(state or "")
    return (value.startswith("connecting") or value.startswith("deactivating") or
            value.startswith("activating"))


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
    rc, out, err = run(["ip", "-4", "route", "show", "default"],
                       timeout=PATH_PROBE_TIMEOUT_SECONDS)
    if rc != 0:
        return []
    return parse_default_routes(out)


def parse_ping_output(text, rc):
    out = {"ok": False, "healthy": False, "loss_pct": 100.0, "rtt_ms": None}
    if rc not in (0, 1):
        return out
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s+packet loss", text or "")
    loss = float(m.group(1)) if m else 100.0
    rtt = None
    r_m = re.search(r"=\s*[0-9.]+/([0-9.]+)/", text or "")
    if r_m:
        try:
            rtt = float(r_m.group(1))
        except ValueError:
            rtt = None
    return {"ok": rc == 0 and loss < 100.0,
            "healthy": rc == 0 and loss == 0.0,
            "loss_pct": loss, "rtt_ms": rtt}


def ping_stats(iface, gw):
    if not iface or not gw:
        return parse_ping_output("", 2)
    rc, text, err = run(["ping", "-n", "-q", "-I", iface, "-c", "2", "-i", "0.2",
                         "-W", "1", gw], timeout=PATH_PROBE_TIMEOUT_SECONDS)
    return parse_ping_output(text, rc)


def gateway_probe(iface, routes=None, ping_fn=None):
    route_rows = default_routes() if routes is None else list(routes)
    route = next((r for r in route_rows if r.get("dev") == iface), None)
    result = {"ok": False, "healthy": False, "has_default": bool(route),
              "gateway": (route or {}).get("gw") or "", "loss_pct": 100.0,
              "rtt_ms": None, "iface": iface, "reason": ""}
    if not route:
        result["reason"] = "no default route"
        return result
    if not result["gateway"]:
        result["reason"] = "default route has no gateway"
        return result
    ping = (ping_fn or ping_stats)(iface, result["gateway"])
    result.update({
        "ok": bool(ping.get("ok")),
        "healthy": bool(ping.get("healthy")),
        "loss_pct": ping.get("loss_pct"),
        "rtt_ms": ping.get("rtt_ms"),
        "reason": "ok" if ping.get("ok") else "gateway ping failed",
    })
    return result


def path_supervision_applies(dev):
    return (dev.get("role") or "") == "primary"


def latest_path_probe_event(db, mac):
    return db.execute(
        "SELECT ts, result, detail FROM device_events WHERE permanent_mac=? "
        "AND action='path_probe' ORDER BY id DESC LIMIT 1", (norm_mac(mac),)).fetchone()


def record_path_probe_failure(db, mac, iface, probe):
    detail = ("gateway=%s loss=%.0f%% rtt=%s ms reason=%s"
              % (probe.get("gateway") or "-", float(probe.get("loss_pct") or 100.0),
                 probe.get("rtt_ms"), probe.get("reason") or ""))
    record_event(db, mac, iface, "path_probe", "fail", detail)
    return consecutive_recover_failures(db, mac, "path_probe")


def record_path_probe_ok_if_was_failing(db, mac, iface, probe):
    last = latest_path_probe_event(db, mac)
    if last and last["result"] == "fail":
        detail = ("gateway=%s loss=%.0f%% rtt=%s ms"
                  % (probe.get("gateway") or "-", float(probe.get("loss_pct") or 0.0),
                     probe.get("rtt_ms")))
        record_event(db, mac, iface, "path_probe", "ok", detail)


def record_path_probe_reset_if_failing(db, mac, iface):
    last = latest_path_probe_event(db, mac)
    if last and last["result"] == "fail":
        record_event(db, mac, iface, "path_probe", "reset",
                     "reconnected after attached_no_path")


def iso_age_seconds(ts):
    try:
        stamp = datetime.fromisoformat(ts)
        if stamp.tzinfo is None:
            stamp = stamp.astimezone()
        return max(0.0, (datetime.now().astimezone() - stamp).total_seconds())
    except (TypeError, ValueError):
        return None


def recent_hardware_action(db, mac, cooldown=HARDWARE_COOLDOWN_SECONDS):
    placeholders = ",".join("?" for _ in HARDWARE_METHODS)
    row = db.execute(
        "SELECT ts, action FROM device_events WHERE permanent_mac=? "
        "AND action IN (%s) ORDER BY id DESC LIMIT 1" % placeholders,
        (norm_mac(mac),) + HARDWARE_METHODS).fetchone()
    if not row:
        return None
    age = iso_age_seconds(row["ts"])
    if age is not None and age < cooldown:
        return (row["action"], age)
    return None


def consecutive_recover_failures(db, mac, action):
    rows = db.execute(
        "SELECT result FROM device_events WHERE permanent_mac=? AND action=? "
        "ORDER BY id DESC LIMIT 20", (norm_mac(mac), action)).fetchall()
    count = 0
    for row in rows:
        if row["result"] == "fail":
            count += 1
        else:
            break
    return count


def overlap_lock_path():
    preferred = "/run/lock/device-manager-recover.lock"
    try:
        parent = os.path.dirname(preferred)
        if os.path.isdir(parent) and os.access(parent, os.W_OK):
            return preferred
    except OSError:
        pass
    return os.path.join(tempfile.gettempdir(),
                        "device-manager-recover-%d.lock" % os.getuid())


def acquire_overlap_lock(path=None):
    target = path or overlap_lock_path()
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        handle = open(target, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except (BlockingIOError, PermissionError, OSError):
        return None


def release_overlap_lock(handle):
    if not handle:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def runtime_commands(dev):
    iface = dev.get("iface") or ""
    cmds = []
    if not iface:
        return cmds
    if dev.get("powersave") in POWERSAVE_VALUES:
        cmds.append(["iw", "dev", iface, "set", "power_save", dev["powersave"]])
    limit = float(dev.get("rate_max_mbps") or 0)
    if limit > 0:
        rates = parse_rate_limit(limit)
        if rates:
            cmds.append(["iw", "dev", iface, "set", "bitrates", rate_band_arg(dev)] + rates)
    tx = int(dev.get("txpower_mbm") or 0)
    if tx > 0:
        cmds.append(["iw", "dev", iface, "set", "txpower", "fixed", str(tx)])
    return cmds


def apply_runtime(dev, dry_run=False):
    cmds = runtime_commands(dev)
    results = []
    if not cmds:
        return True, results
    if dry_run:
        for argv in cmds:
            results.append(("dry-run", " ".join(argv)))
        return True, results
    if not shutil.which("iw"):
        results.append(("fail", "iw missing"))
        return False, results
    if profile_state(dev.get("iface", "")) == "absent":
        results.append(("skip", "iface absent"))
        return False, results
    ok = True
    for argv in cmds:
        rc, out, err = iw(*argv[1:])
        detail = " ".join(argv)
        critical = "bitrates" in argv
        status = "ok"
        if rc != 0:
            status = "fail" if critical else "warn"
            if critical:
                ok = False
            detail += " rc=%d %s" % (rc, (err or out).strip()[:200])
        results.append((status, detail))
    return ok, results


def sync_db(db, dry_run=False):
    settings = read_settings(db)
    ssid = settings.get("wifi.ssid", "belkin2")
    bssid = norm_mac(settings.get("wifi.bssid", "24:f3:e3:52:1a:06"))
    band = settings.get("wifi.band", "bg")
    powersave = settings.get("wifi.powersave", "off")
    if powersave not in POWERSAVE_VALUES:
        powersave = "off"
    try:
        base_metric = int(settings.get("wifi.metric_base") or 50)
        step_metric = int(settings.get("wifi.metric_step") or 50)
    except ValueError:
        base_metric, step_metric = 50, 50
    profiles = list_profiles()
    existing = {d["permanent_mac"]: d for d in all_devices(db)}
    discovered = discover_devices()
    changes = []
    for found in sorted(discovered, key=lambda d: (1 if d["kind"] == "usb" else 0,
                                                    d["permanent_mac"])):
        mac = found["permanent_mac"]
        old = existing.get(mac)
        if old:
            updates = {}
            for key in ("iface", "kind", "driver", "vendor", "product", "last_state"):
                val = found["state"] if key == "last_state" else found[key]
                if val and old.get(key) != val:
                    updates[key] = val
            if old.get("host") != found["host"]:
                updates["host"] = found["host"]
            updates["last_seen"] = now_ts()
            if updates:
                changes.append((mac, found["iface"], "updated"))
                if not dry_run:
                    update_device(db, mac, **updates)
                    record_event(db, mac, found["iface"], "sync", "updated",
                                 ",".join(sorted(updates)))
            else:
                changes.append((mac, found["iface"], "unchanged"))
            continue
        role = "primary" if not any(d.get("role") == "primary" for d in existing.values()) else "secondary"
        count = len(existing)
        prof, how = find_profile_for_device(
            {"permanent_mac": mac, "iface": found["iface"], "profile": ""}, profiles)
        new = {
            "permanent_mac": mac,
            "host": found["host"],
            "iface": found["iface"],
            "kind": found["kind"],
            "driver": found["driver"],
            "vendor": found["vendor"],
            "product": found["product"],
            "profile": prof["name"] if prof else "",
            "ssid": ssid,
            "role": role,
            "metric": base_metric + step_metric * count,
            "rate_max_mbps": 0,
            "txpower_mbm": 0,
            "powersave": powersave,
            "band": band,
            "bssid": bssid,
            "autoconnect": 1,
            "enabled": 1,
            "recover_methods": (DEFAULT_RECOVER_USB if found["kind"] == "usb"
                                else DEFAULT_RECOVER_PCI),
            "xhci_pci": "",
            "last_state": found["state"],
            "last_action": "sync",
            "last_error": "",
            "last_seen": now_ts(),
            "updated": now_ts(),
        }
        existing[mac] = new
        changes.append((mac, found["iface"], "inserted"))
        if not dry_run:
            cols = ",".join(DEVICE_FIELDS)
            marks = ",".join("?" for _ in DEVICE_FIELDS)
            db.execute("INSERT INTO devices(%s) VALUES(%s)" % (cols, marks),
                       [new[k] for k in DEVICE_FIELDS])
            db.commit()
            record_event(db, mac, found["iface"], "sync", "inserted",
                         "role=%s profile=%s match=%s" % (role, new["profile"], how))
    return discovered, changes


def detect_host_key(requested):
    value = (requested or "auto").strip().lower()
    if value in SEEDS:
        return value
    hostname = os.uname().nodename.lower()
    if hostname == "42c32dc78b02" or "lighthouse" in hostname:
        return "lighthouse"
    if hostname in ("ws24",) or "laptop" in hostname:
        return "laptop"
    if os.path.isdir("/sys/class/net/wlp2s0b1") or os.path.isdir("/sys/class/net/wlp0s20u1"):
        return "lighthouse"
    if os.path.isdir("/sys/class/net/wlp5s0") or os.path.isdir("/sys/class/net/wlp0s16f0u1"):
        return "laptop"
    return ""


def seed_db(db, requested_host="auto", dry_run=False):
    key = detect_host_key(requested_host)
    if not key:
        say("seed: cannot determine host; pass --host laptop|lighthouse")
        return 1
    result = []
    hostname = os.uname().nodename
    for seed in SEEDS[key]:
        mac = norm_mac(seed["permanent_mac"])
        old = get_device(db, mac)
        if old:
            result.append((mac, "exists"))
            continue
        row = dict(seed)
        row["permanent_mac"] = mac
        row["host"] = hostname
        row["last_state"] = ""
        row["last_action"] = "seed"
        row["last_error"] = ""
        row["last_seen"] = ""
        row["updated"] = now_ts()
        result.append((mac, "inserted"))
        if not dry_run:
            cols = ",".join(DEVICE_FIELDS)
            marks = ",".join("?" for _ in DEVICE_FIELDS)
            db.execute("INSERT INTO devices(%s) VALUES(%s)" % (cols, marks),
                       [row.get(k, "") for k in DEVICE_FIELDS])
            db.commit()
            record_event(db, mac, row.get("iface", ""), "seed", "inserted",
                         "host=%s profile=%s role=%s rate_max=%s"
                         % (key, row.get("profile"), row.get("role"),
                            row.get("rate_max_mbps")))
    say("seed host=%s rows=%d" % (key, len(result)))
    for mac, status in result:
        say("  %s %s" % (mac, status))
    return 0


def ensure_profile(dev, profiles, settings, dry_run=False):
    prof, how = find_profile_for_device(dev, profiles)
    if prof:
        return prof, how
    ssid = dev.get("ssid") or settings.get("wifi.ssid", "belkin2")
    template = find_template(profiles, settings, ssid)
    if not template:
        return None, "no-template"
    target = dev.get("profile") or unique_profile_name(profiles, ssid, dev["permanent_mac"])
    if dry_run:
        return {"uuid": "", "name": target, "mac": "", "ssid": ssid,
                "ifname": "", "_clone_from": template["uuid"]}, "clone"
    rc, out, err = nmcli("connection", "clone", template["uuid"], target)
    if rc != 0:
        return None, "clone-failed: %s" % (err or out).strip()[:200]
    fresh = list_profiles()
    for candidate in fresh:
        if candidate.get("name") == target:
            dev["profile"] = target
            return candidate, "cloned"
    prof, how = find_profile_for_device(dev, fresh)
    return prof, ("cloned" if prof else "clone-missing")


def configure_profile(dev, db, dry_run=False):
    settings = read_settings(db)
    profiles = list_profiles()
    prof, how = ensure_profile(dev, profiles, settings, dry_run=dry_run)
    if not prof:
        return False, ["profile match=%s" % how], None
    desired = desired_profile_fields(dev)
    messages = ["profile=%s match=%s" % (prof["name"], how)]
    if prof.get("uuid"):
        changes = diff_profile(prof["uuid"], desired)
    else:
        changes = list(desired.items())
    if changes:
        messages.append("changes=" + ",".join("%s=%s" % (k, ("<clear>" if v == "" else v))
                                               for k, v in changes))
        if dry_run:
            if prof.get("_clone_from"):
                messages.append("would clone %s -> %s" % (prof["_clone_from"], prof["name"]))
        else:
            flat = []
            for key, val in changes:
                flat.extend([key, val])
            rc, out, err = nmcli("connection", "modify", prof["uuid"], *flat)
            if rc != 0:
                messages.append("modify failed: %s" % (err or out).strip()[:200])
                return False, messages, prof
            messages.append("modified")
    else:
        messages.append("profile unchanged")
    if prof.get("name") and dev.get("profile") != prof["name"]:
        dev["profile"] = prof["name"]
        if not dry_run:
            update_device(db, dev["permanent_mac"], profile=prof["name"])
    return True, messages, prof


def optimize_device(dev, db, dry_run=False):
    ok, messages, prof = configure_profile(dev, db, dry_run=dry_run)
    if not ok:
        return False, messages
    rt_ok, rt_results = apply_runtime(dev, dry_run=dry_run)
    for status, detail in rt_results:
        messages.append("runtime %s: %s" % (status, detail))
    if not rt_results:
        messages.append("runtime: no runtime settings")
    return rt_ok, messages


def refresh_device_from_discovery(dev, db=None, dry_run=False):
    for found in discover_devices():
        if found["permanent_mac"] == dev["permanent_mac"]:
            for key in ("iface", "kind", "driver", "vendor", "product"):
                if found.get(key):
                    dev[key] = found[key]
            dev["_found"] = found
            if not dry_run and db is not None and dev.get("iface"):
                update_device(db, dev["permanent_mac"], iface=found["iface"],
                              last_state=found["state"], last_seen=now_ts())
            return found
    dev["_found"] = None
    return None


def connect_device(dev, prof, timeout=CONNECT_TIMEOUT_SECONDS):
    iface = dev.get("iface") or ""
    if not iface or not os.path.isdir("/sys/class/net/%s" % iface):
        return False, "iface absent"
    if prof is None and not dev.get("profile"):
        return False, "profile missing"
    if prof and prof.get("uuid"):
        argv = ["nmcli", "--wait", str(timeout), "connection", "up", prof["uuid"],
                "ifname", iface]
    else:
        argv = ["nmcli", "--wait", str(timeout), "device", "connect", iface]
    say("  connect %s profile=%s status=connecting timeout=%ds"
        % (iface, prof["name"] if prof else "-", timeout))
    rc, out, err = run(argv, timeout=timeout + 5)
    if rc == 0 and profile_state(iface).startswith("connected"):
        return True, "nmcli rc=0 state=connected"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if profile_state(iface).startswith("connected"):
            return True, "connected"
        time.sleep(0.5)
    detail = (err or out).strip()[:200]
    if rc == 124:
        detail = "timeout %ds" % timeout
    return False, detail or "state=%s" % profile_state(iface)


def disconnect_device(dev):
    iface = dev.get("iface") or ""
    if not iface or not os.path.isdir("/sys/class/net/%s" % iface):
        return True, "iface absent"
    say("  disconnect %s" % iface)
    rc, out, err = nmcli("device", "disconnect", iface, timeout=8)
    return rc == 0, (err or out).strip()[:200] or "rc=%d" % rc


def find_usb_sysfs(vendor, product, root="/sys/bus/usb/devices"):
    vendor = (vendor or "").lower()
    product = (product or "").lower()
    if not vendor or not product or not os.path.isdir(root):
        return ""
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if read_text(os.path.join(path, "idVendor")).lower() != vendor:
            continue
        if read_text(os.path.join(path, "idProduct")).lower() != product:
            continue
        return path
    return ""


def reset_usb_device(dev):
    if (dev.get("kind") or "") != "usb":
        return False, "not a USB device"
    sysfs = find_usb_sysfs(dev.get("vendor", ""), dev.get("product", ""))
    if not sysfs:
        return False, "USB %s:%s not enumerated" % (dev.get("vendor", ""), dev.get("product", ""))
    bus = read_text(os.path.join(sysfs, "busnum"))
    num = read_text(os.path.join(sysfs, "devnum"))
    if not bus or not num:
        return False, "cannot derive USB node from %s" % sysfs
    node = "/dev/bus/usb/%03d/%03d" % (int(bus), int(num))
    if shutil.which("usbreset"):
        rc, out, err = run(["usbreset", node], timeout=10)
        detail = "usbreset %s rc=%d %s" % (node, rc, (err or out).strip()[:120])
        return rc == 0, detail
    try:
        import fcntl
        fd = os.open(node, os.O_WRONLY)
        try:
            fcntl.ioctl(fd, 0x5514)
        finally:
            os.close(fd)
        return True, "ioctl USBDEVFS_RESET %s" % node
    except OSError as exc:
        return False, "usbreset missing and ioctl failed: %s" % exc


def reload_driver(driver):
    if not driver:
        return False, "driver empty"
    if not shutil.which("modprobe"):
        return False, "modprobe missing"
    rc, out, err = run(["modprobe", "-r", driver], timeout=20)
    if rc != 0:
        return False, "modprobe -r %s rc=%d %s" % (driver, rc, (err or out).strip()[:120])
    rc2, out2, err2 = run(["modprobe", driver], timeout=20)
    if rc2 != 0:
        return False, "modprobe %s rc=%d %s" % (driver, rc2, (err2 or out2).strip()[:120])
    return True, "reloaded %s" % driver


def reset_xhci(dev):
    controller = (dev.get("xhci_pci") or os.environ.get("DEVICE_MANAGER_XHCI_PCI") or "").strip()
    base = "/sys/bus/pci/drivers/xhci_hcd"
    if not os.path.isdir(base):
        return False, "xhci_hcd driver directory absent"
    if not controller:
        candidates = []
        for name in sorted(os.listdir(base)):
            path = os.path.join(base, name)
            if os.path.islink(path) and re.match(r"^\d{4}:\d{2}:\d{2}\.\d$", name):
                candidates.append(name)
        if len(candidates) != 1:
            return False, "xhci_pci not configured and %d xhci controllers found" % len(candidates)
        controller = candidates[0]
    if not os.path.exists(os.path.join(base, controller)):
        return False, "xhci controller %s not bound" % controller
    if os.geteuid() != 0:
        return False, "xhci reset requires root"
    buses = []
    usb_root = "/sys/bus/usb/devices"
    if os.path.isdir(usb_root):
        for name in sorted(os.listdir(usb_root)):
            if not name.startswith("usb"):
                continue
            real = os.path.realpath(os.path.join(usb_root, name))
            if controller not in real:
                continue
            bus = read_text(os.path.join(usb_root, name, "busnum"))
            if bus:
                buses.append(bus)
    if not buses:
        return False, "no USB root hubs mapped to %s" % controller
    if os.path.isdir(usb_root):
        for name in sorted(os.listdir(usb_root)):
            for bus in buses:
                if name.startswith(bus + "-") and not name.startswith(bus + "-0:"):
                    return False, "refusing xhci reset: other USB device %s present" % name
    say("  xhci reset %s buses=%s status=unbinding" % (controller, ",".join(buses)))
    try:
        write_text(os.path.join(base, "unbind"), controller + "\n")
        time.sleep(2)
        write_text(os.path.join(base, "bind"), controller + "\n")
        time.sleep(4)
    except OSError as exc:
        return False, "xhci bind/unbind failed: %s" % exc
    return True, "reset %s" % controller


def apply_hardware_method(dev, method):
    if method == "usbreset":
        return reset_usb_device(dev)
    if method == "driver_reload":
        return reload_driver(dev.get("driver", ""))
    if method == "xhci_reset":
        return reset_xhci(dev)
    return False, "unknown method %s" % method


def recover_device(dev, db, dry_run=False, reset_first=False, action="recover"):
    mac = dev["permanent_mac"]
    methods = recover_methods(dev)
    if not methods:
        methods = [m.strip() for m in (DEFAULT_RECOVER_USB if dev.get("kind") == "usb"
                                       else DEFAULT_RECOVER_PCI).split(",")]
    if dry_run:
        say("  dry-run %s iface=%s methods=%s reset_first=%s"
            % (action, dev.get("iface"), ",".join(methods), reset_first))
        return True, "dry-run"
    tried = set()
    found = refresh_device_from_discovery(dev, db=db)
    if reset_first:
        disconnect_device(dev)
        for method in methods:
            if method not in HARDWARE_METHODS:
                continue
            tried.add(method)
            say("  reset method=%s" % method)
            ok, detail = apply_hardware_method(dev, method)
            record_event(db, mac, dev.get("iface", ""), method,
                         "ok" if ok else "fail", detail)
            say("    %s: %s" % ("ok" if ok else "fail", detail))
            found = refresh_device_from_discovery(dev, db=db)
            if found:
                break
        if not found:
            msg = "device absent after reset methods %s" % ",".join(sorted(tried))
            update_device(db, mac, last_state="absent", last_action=action,
                          last_error=msg, last_seen=now_ts())
            record_event(db, mac, dev.get("iface", ""), action, "fail", msg)
            say("  FAIL %s %s" % (mac, msg))
            return False, msg
    state = profile_state(dev.get("iface", ""))
    if state_is_in_progress(state):
        say("  defer %s iface=%s state=%s in-progress"
            % (mac, dev.get("iface"), state))
        changed = (dev.get("last_state") != state or dev.get("last_action") != action or
                   bool(dev.get("last_error")))
        update_device(db, mac, last_state=state, last_action=action,
                      last_error="", last_seen=now_ts())
        if changed:
            record_event(db, mac, dev.get("iface", ""), action, "ok",
                         "in-progress: state=%s" % state)
        return True, "in-progress: state=%s" % state
    path_attached_dead = False
    if found and state_is_connected(state):
        if path_supervision_applies(dev):
            probe = gateway_probe(dev.get("iface", ""))
            if probe["ok"]:
                record_path_probe_ok_if_was_failing(db, mac, dev.get("iface", ""), probe)
            else:
                streak = record_path_probe_failure(db, mac, dev.get("iface", ""), probe)
                if streak < PATH_FAILURE_THRESHOLD:
                    msg = ("attached_no_path gateway=%s loss=%.0f%% streak=%d/%d; "
                           "deferring reconnect"
                           % (probe.get("gateway") or "-",
                              float(probe.get("loss_pct") or 100.0),
                              streak, PATH_FAILURE_THRESHOLD))
                    update_device(db, mac, last_state="attached_no_path",
                                  last_action=action, last_error=msg, last_seen=now_ts())
                    say("  defer %s iface=%s state=attached_no_path %s"
                        % (mac, dev.get("iface"), msg))
                    return True, msg
                path_attached_dead = True
                say("  attached_no_path %s iface=%s gateway=%s loss=%.0f%% streak=%d; "
                    "disconnecting"
                    % (mac, dev.get("iface"), probe.get("gateway") or "-",
                       float(probe.get("loss_pct") or 100.0), streak))
                disconnect_device(dev)
                state = "attached_no_path"
        if not path_attached_dead:
            rt_ok, rt = apply_runtime(dev)
            prof_ok, prof_msg, prof = configure_profile(dev, db)
            for msg in prof_msg:
                say("  %s" % msg)
            detail = "already connected"
            if not prof_ok:
                detail += "; profile=" + "; ".join(prof_msg)
            if not rt_ok:
                detail += "; runtime=" + "; ".join("%s:%s" % (s, d) for s, d in rt)
            profile_changed = any("modified" in m or "changes=" in m for m in prof_msg)
            changed = (dev.get("last_state") != state or
                       dev.get("last_action") != action or not rt_ok or
                       not prof_ok or profile_changed or bool(dev.get("last_error")))
            update_device(db, mac, last_state=state, last_action=action,
                          last_error="" if (rt_ok and prof_ok) else detail,
                          last_seen=now_ts())
            if changed:
                record_event(db, mac, dev.get("iface", ""), action,
                             "ok" if (rt_ok and prof_ok) else "warn", detail)
            say("  ok %s iface=%s %s" % (mac, dev.get("iface"), detail))
            return True, detail
    failures = consecutive_recover_failures(db, mac, action)
    cooldown = recent_hardware_action(db, mac)
    hardware_due = (not reset_first and cooldown is None and
                    failures >= HARDWARE_FAILURE_THRESHOLD - 1)
    last_detail = "device absent"
    if hardware_due:
        if found:
            say("  hardware recovery after %d consecutive failure(s) iface=%s state=%s"
                % (failures + 1, dev.get("iface"), state))
        for method in methods:
            if method not in HARDWARE_METHODS or method in tried:
                continue
            tried.add(method)
            say("  recover method=%s" % method)
            ok, detail = apply_hardware_method(dev, method)
            last_detail = detail
            record_event(db, mac, dev.get("iface", ""), method,
                         "ok" if ok else "fail", detail)
            say("    %s: %s" % ("ok" if ok else "fail", detail))
            found = refresh_device_from_discovery(dev, db=db)
            if not found:
                continue
            prof_ok, prof_msg, prof = configure_profile(dev, db)
            if not prof_ok:
                last_detail = "; ".join(prof_msg)
                continue
            ok, detail = connect_device(dev, prof)
            if ok:
                rt_ok, rt = apply_runtime(dev)
                detail += "; runtime=" + ("ok" if rt_ok else "warn")
                update_device(db, mac, last_state="connected", last_action=action,
                              last_error="", last_seen=now_ts())
                record_event(db, mac, dev.get("iface", ""), action, "ok", detail)
                record_path_probe_reset_if_failing(db, mac, dev.get("iface", ""))
                say("  ok %s iface=%s %s" % (mac, dev.get("iface"), detail))
                return True, detail
            last_detail = detail
            say("    connect failed: %s" % detail)
    else:
        if cooldown is not None:
            last_detail += "; hardware cooldown %s age=%.0fs" % (cooldown[0], cooldown[1])
        elif not reset_first:
            last_detail += "; hardware deferred until %d failed cycle(s)" % HARDWARE_FAILURE_THRESHOLD
        if found:
            prof_ok, prof_msg, prof = configure_profile(dev, db)
            for msg in prof_msg:
                say("  %s" % msg)
            if prof_ok:
                ok, detail = connect_device(dev, prof)
                if ok:
                    rt_ok, rt = apply_runtime(dev)
                    detail += "; runtime=" + ("ok" if rt_ok else "warn")
                    update_device(db, mac, last_state="connected", last_action=action,
                                  last_error="", last_seen=now_ts())
                    record_event(db, mac, dev.get("iface", ""), action, "ok", detail)
                    record_path_probe_reset_if_failing(db, mac, dev.get("iface", ""))
                    say("  ok %s iface=%s %s" % (mac, dev.get("iface"), detail))
                    return True, detail
                last_detail = detail
                say("    connect failed: %s" % detail)
            else:
                last_detail = "; ".join(prof_msg)
    state = profile_state(dev.get("iface", ""))
    msg = "recovery failed: %s" % last_detail
    update_device(db, mac, last_state=state, last_action=action,
                  last_error=msg, last_seen=now_ts())
    record_event(db, mac, dev.get("iface", ""), action, "fail", msg)
    say("  FAIL %s iface=%s state=%s %s" % (mac, dev.get("iface"), state, last_detail))
    return False, msg


def parse_bool(value):
    v = str(value).strip().lower()
    if v in ("1", "true", "yes", "on"):
        return 1
    if v in ("0", "false", "no", "off"):
        return 0
    raise ValueError("expected 0/1 got %r" % value)


def apply_set_assignments(db, mac, assignments, dry_run=False):
    dev = get_device(db, mac)
    if not dev:
        raise ValueError("unknown device %s" % norm_mac(mac))
    updates = {}
    for item in assignments:
        if "=" not in item:
            raise ValueError("expected field=value: %s" % item)
        field, raw = item.split("=", 1)
        field = field.strip()
        if field not in EDITABLE_FIELDS:
            raise ValueError("unknown field %s" % field)
        value = raw.strip()
        try:
            if field in BOOL_FIELDS:
                value = parse_bool(value)
            elif field in INT_FIELDS:
                value = int(value)
            elif field in FLOAT_FIELDS:
                value = float(value)
        except ValueError as exc:
            raise ValueError("%s: %s" % (field, exc))
        if field == "role" and value not in ROLE_VALUES:
            raise ValueError("role must be primary or secondary")
        if field == "powersave" and value not in POWERSAVE_VALUES:
            raise ValueError("powersave must be off or on")
        if field == "bssid":
            value = norm_mac(value)
            if not value:
                raise ValueError("invalid bssid")
        if field == "recover_methods":
            allowed = {"connect"} | set(HARDWARE_METHODS)
            parts = [p.strip() for p in value.split(",") if p.strip()]
            if not parts or any(p not in allowed for p in parts):
                raise ValueError("recover_methods must use %s" % ",".join(sorted(allowed)))
            value = ",".join(parts)
        updates[field] = value
    if not dry_run:
        update_device(db, dev["permanent_mac"], **updates)
        update_device(db, dev["permanent_mac"], last_action="set", last_error="")
        record_event(db, dev["permanent_mac"], dev.get("iface", ""), "set", "ok",
                     ",".join("%s=%s" % (k, v) for k, v in sorted(updates.items())))
    return get_device(db, dev["permanent_mac"]), updates


def selected_devices(db, mac_filter):
    if mac_filter:
        dev = get_device(db, mac_filter)
        if not dev:
            say("device not found: %s" % norm_mac(mac_filter))
            return None
        return [dev]
    return all_devices(db)


def cmd_sync(args, db):
    found, changes = sync_db(db, dry_run=args.dry_run)
    say("mode=sync db=%s discovered=%d changes=%d" % (args.db_path, len(found), len(changes)))
    for mac, iface, status in changes:
        say("  %s %s %s" % (mac, iface, status))
    return 0


def cmd_seed(args, db):
    return seed_db(db, args.host, dry_run=args.dry_run)


def cmd_list(args, db):
    rows = all_devices(db)
    if args.json:
        say(json.dumps(rows, indent=2, sort_keys=True))
        return 0
    say("db=%s devices=%d" % (args.db_path, len(rows)))
    for d in rows:
        say("%s iface=%s kind=%s role=%s metric=%s profile=%s rate_max=%s ps=%s ac=%s en=%s state=%s"
            % (d["permanent_mac"], d.get("iface") or "-", d.get("kind") or "-",
               d.get("role") or "-", d.get("metric"), d.get("profile") or "-",
               format_num(d.get("rate_max_mbps") or 0), d.get("powersave") or "-",
               d.get("autoconnect"), d.get("enabled"), d.get("last_state") or "-"))
    return 0


def cmd_get(args, db):
    dev = get_device(db, args.mac)
    if not dev:
        say("device not found: %s" % norm_mac(args.mac))
        return 1
    for key in DEVICE_FIELDS:
        say("%s=%s" % (key, dev.get(key, "")))
    rows = db.execute(
        "SELECT ts,action,result,detail FROM device_events WHERE permanent_mac=? ORDER BY id DESC LIMIT 10",
        (dev["permanent_mac"],)).fetchall()
    say("events=%d" % len(rows))
    for row in rows:
        say("  %s %s %s %s" % (row["ts"], row["action"], row["result"], row["detail"]))
    return 0


def cmd_set(args, db):
    try:
        dev, updates = apply_set_assignments(db, args.mac, args.assignments,
                                             dry_run=args.dry_run)
    except ValueError as exc:
        say("FAIL set: %s" % exc)
        return 2
    say("mode=set db=%s mac=%s fields=%s" % (args.db_path, dev["permanent_mac"],
                                            ",".join(sorted(updates))))
    for key in sorted(updates):
        say("  %s=%s" % (key, dev.get(key)))
    return 0


def cmd_optimize(args, db):
    devs = selected_devices(db, args.mac)
    if devs is None:
        return 1
    say("mode=optimize db=%s devices=%d dry_run=%s" % (args.db_path, len(devs), args.dry_run))
    rc_all = 0
    for dev in devs:
        if not int(dev.get("enabled") or 0):
            say("  skip %s disabled" % dev["permanent_mac"])
            continue
        refresh_device_from_discovery(dev, db=db, dry_run=args.dry_run)
        say("device %s iface=%s role=%s metric=%s profile=%s state=%s"
            % (dev["permanent_mac"], dev.get("iface") or "-", dev.get("role"),
               dev.get("metric"), dev.get("profile") or "-",
               profile_state(dev.get("iface", ""))))
        ok, messages = optimize_device(dev, db, dry_run=args.dry_run)
        for msg in messages:
            say("  %s" % msg)
        if not ok:
            rc_all = 1
        if not args.dry_run:
            state = profile_state(dev.get("iface", ""))
            update_device(db, dev["permanent_mac"], last_state=state,
                          last_action="optimize", last_error="" if ok else "; ".join(messages),
                          last_seen=now_ts())
            record_event(db, dev["permanent_mac"], dev.get("iface", ""), "optimize",
                         "ok" if ok else "fail", "; ".join(messages))
    return rc_all


def cmd_recover(args, db, reset_first=False):
    devs = selected_devices(db, args.mac)
    if devs is None:
        return 1
    action = "reset" if reset_first else "recover"
    lock = None
    if not args.dry_run:
        lock = acquire_overlap_lock()
        if lock is None:
            say("mode=%s db=%s skip: another recovery is already running"
                % (action, args.db_path))
            return 0
    try:
        say("mode=%s db=%s devices=%d dry_run=%s"
            % (action, args.db_path, len(devs), args.dry_run))
        rc_all = 0
        for dev in devs:
            if not int(dev.get("enabled") or 0):
                say("  skip %s disabled" % dev["permanent_mac"])
                continue
            refresh_device_from_discovery(dev, db=db, dry_run=args.dry_run)
            say("device %s iface=%s role=%s state=%s methods=%s"
                % (dev["permanent_mac"], dev.get("iface") or "-", dev.get("role"),
                   profile_state(dev.get("iface", "")), dev.get("recover_methods")))
            ok, detail = recover_device(dev, db, dry_run=args.dry_run,
                                        reset_first=reset_first, action=action)
            if not ok:
                rc_all = 1
        return rc_all
    finally:
        release_overlap_lock(lock)


def restore_all(db, dry_run=False, mac_filter=""):
    if not dry_run:
        sync_db(db, dry_run=False)
    devs = selected_devices(db, mac_filter)
    if devs is None:
        return 1
    say("mode=restore db=%s devices=%d dry_run=%s" % (db_path_from_conn(db), len(devs), dry_run))
    rc_all = 0
    for dev in devs:
        if not int(dev.get("enabled") or 0):
            say("  skip %s disabled" % dev["permanent_mac"])
            continue
        refresh_device_from_discovery(dev, db=db, dry_run=dry_run)
        say("device %s iface=%s role=%s profile=%s state=%s"
            % (dev["permanent_mac"], dev.get("iface") or "-", dev.get("role"),
               dev.get("profile") or "-", profile_state(dev.get("iface", ""))))
        ok, messages = optimize_device(dev, db, dry_run=dry_run)
        for msg in messages:
            say("  %s" % msg)
        state = profile_state(dev.get("iface", ""))
        if not dry_run and not state.startswith("connected"):
            ok, detail = recover_device(dev, db, dry_run=False, action="restore")
            message = "; ".join(messages + [detail])
        elif not ok:
            rc_all = 1
            message = "; ".join(messages)
        else:
            message = "; ".join(messages)
        if not ok and not dry_run and not state.startswith("connected"):
            rc_all = 1
        if not dry_run:
            state = profile_state(dev.get("iface", ""))
            update_device(db, dev["permanent_mac"], last_state=state,
                          last_action="restore", last_error="" if ok else message,
                          last_seen=now_ts())
            record_event(db, dev["permanent_mac"], dev.get("iface", ""), "restore",
                         "ok" if ok else "fail", message)
    return rc_all


def db_path_from_conn(db):
    try:
        row = db.execute("PRAGMA database_list").fetchone()
        return row["file"] if row and row["file"] else ""
    except sqlite3.Error:
        return ""


def cmd_restore(args, db):
    return restore_all(db, dry_run=args.dry_run, mac_filter=args.mac)


def cmd_dispatcher(args, db):
    iface = args.iface
    action = args.action.lower()
    dev = get_device_by_iface(db, iface)
    if not dev:
        for found in discover_devices():
            if found["iface"] == iface:
                sync_db(db, dry_run=False)
                break
        dev = get_device_by_iface(db, iface)
    if not dev:
        say("dispatcher iface=%s action=%s unmanaged" % (iface, action))
        return 0
    mac = dev["permanent_mac"]
    refresh_device_from_discovery(dev, db=db, dry_run=False)
    if action == "up":
        ok, results = apply_runtime(dev)
        detail = "; ".join("%s:%s" % (s, d) for s, d in results) or "no runtime settings"
        state = profile_state(dev.get("iface", ""))
        update_device(db, mac, last_state=state, last_action="dispatcher_up",
                      last_error="" if ok else detail, last_seen=now_ts())
        record_event(db, mac, dev.get("iface", ""), "dispatcher", "up:" + ("ok" if ok else "warn"),
                     detail)
        say("dispatcher iface=%s action=up mac=%s %s" % (iface, mac, detail))
    elif action == "down":
        state = profile_state(dev.get("iface", ""))
        update_device(db, mac, last_state=state, last_action="dispatcher_down",
                      last_seen=now_ts())
        record_event(db, mac, dev.get("iface", ""), "dispatcher", "down", "state=%s" % state)
        if shutil.which("systemctl"):
            run(["systemctl", "--no-block", "start", "device-manager-recover.service"],
                timeout=5)
        say("dispatcher iface=%s action=down mac=%s state=%s recover=queued" % (iface, mac, state))
    else:
        record_event(db, mac, dev.get("iface", ""), "dispatcher", action, "ignored")
        say("dispatcher iface=%s action=%s mac=%s ignored" % (iface, action, mac))
    return 0


def systemd_units(script_path, db_path, python_path):
    service = (
        "[Unit]\n"
        "Description=Recover database-managed network devices\n"
        "After=NetworkManager.service\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "Nice=10\n"
        "TimeoutStartSec=90\n"
        "ExecStart=%s %s --db %s recover\n" % (python_path, script_path, db_path)
    )
    timer = (
        "[Unit]\n"
        "Description=Run database-managed device recovery every %ds\n\n"
        "[Timer]\n"
        "OnBootSec=%ds\n"
        "OnUnitActiveSec=%ds\n"
        "AccuracySec=5s\n"
        "Persistent=false\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
        % (TIMER_INTERVAL_SECONDS, TIMER_INTERVAL_SECONDS, TIMER_INTERVAL_SECONDS)
    )
    return service, timer


def dispatcher_content(script_path, db_path, python_path):
    return (
        "#!/bin/sh\n"
        "exec %s %s --db %s dispatcher \"$1\" \"$2\"\n"
        % (shlex.quote(python_path), shlex.quote(script_path), shlex.quote(db_path))
    )


def install_system(args, db):
    db_path = os.path.abspath(args.db_path or db_path_from_conn(db))
    host_key = detect_host_key(args.host) or args.host
    script_dest = "/usr/local/sbin/device-manager.py"
    dispatcher_path = "/etc/NetworkManager/dispatcher.d/90-device-manager"
    legacy_dispatcher = "/etc/NetworkManager/dispatcher.d/90-accton-ratecap"
    retired_dir = "/var/lib/device-manager/retired"
    service_path = "/etc/systemd/system/device-manager-recover.service"
    timer_path = "/etc/systemd/system/device-manager-recover.timer"
    python_path = shutil.which("python3") or sys.executable or "/usr/bin/python3"
    if args.dry_run:
        say("install-system dry-run db=%s host=%s script=%s dispatcher=%s units=%s,%s"
            % (db_path, host_key, script_dest, dispatcher_path, service_path, timer_path))
        seed_db(db, host_key, dry_run=True)
        found, changes = sync_db(db, dry_run=True)
        say("  discovered=%d changes=%d" % (len(found), len(changes)))
        say("  legacy_dispatcher=%s present=%s" % (legacy_dispatcher, os.path.exists(legacy_dispatcher)))
        return 0
    if os.geteuid() != 0:
        say("FAIL install-system: run as root")
        return 2
    src = os.path.realpath(__file__)
    os.makedirs(os.path.dirname(script_dest), exist_ok=True)
    if src != os.path.realpath(script_dest):
        shutil.copyfile(src, script_dest)
    os.chmod(script_dest, 0o755)
    say("installed %s" % script_dest)
    os.makedirs(os.path.dirname(dispatcher_path), exist_ok=True)
    if os.path.exists(legacy_dispatcher):
        os.makedirs(retired_dir, exist_ok=True)
        backup = os.path.join(retired_dir, "90-accton-ratecap.%d" % int(time.time()))
        shutil.move(legacy_dispatcher, backup)
        say("retired legacy dispatcher -> %s" % backup)
    write_text(dispatcher_path, dispatcher_content(script_dest, db_path, python_path))
    os.chmod(dispatcher_path, 0o755)
    say("installed dispatcher %s" % dispatcher_path)
    service, timer = systemd_units(script_dest, db_path, python_path)
    os.makedirs(os.path.dirname(service_path), exist_ok=True)
    write_text(service_path, service)
    write_text(timer_path, timer)
    os.chmod(service_path, 0o644)
    os.chmod(timer_path, 0o644)
    say("installed units %s %s" % (service_path, timer_path))
    if os.path.exists("/etc/systemd/system/accton-recover.timer"):
        rc, out, err = run(["systemctl", "disable", "--now", "accton-recover.timer"], timeout=15)
        say("legacy accton-recover.timer disable rc=%d" % rc)
    sudo_user = os.environ.get("SUDO_USER", "")
    if sudo_user and sudo_user != "root" and shutil.which("runuser"):
        try:
            info = pwd.getpwnam(sudo_user)
            legacy_user_timer = os.path.join(info.pw_dir, ".config/systemd/user/wifi-reconcile.timer")
            if os.path.exists(legacy_user_timer):
                rc, out, err = run(
                    ["runuser", "-u", sudo_user, "--", "env",
                     "XDG_RUNTIME_DIR=/run/user/%d" % info.pw_uid,
                     "systemctl", "--user", "disable", "--now", "wifi-reconcile.timer"],
                    timeout=15)
                say("legacy user wifi-reconcile.timer disable rc=%d" % rc)
        except KeyError:
            pass
    seed_db(db, host_key, dry_run=False)
    sync_db(db, dry_run=False)
    if shutil.which("systemctl"):
        rc, out, err = run(["systemctl", "daemon-reload"], timeout=15)
        if rc != 0:
            say("FAIL daemon-reload: %s" % (err or out).strip()[:200])
            return 1
        rc, out, err = run(["systemctl", "enable", "--now", "device-manager-recover.timer"],
                           timeout=20)
        if rc != 0:
            say("FAIL enable timer: %s" % (err or out).strip()[:200])
            return 1
        rc2, active, err2 = run(["systemctl", "is-active", "device-manager-recover.timer"],
                                timeout=10)
        active = active.strip()
        say("timer active=%s" % (active or "unknown"))
    else:
        active = "unknown"
    restore_rc = restore_all(db, dry_run=False)
    say("install-system db=%s host=%s restore_rc=%d timer=%s"
        % (db_path, host_key, restore_rc, active or "unknown"))
    return 0 if restore_rc == 0 and active == "active" else 1


def uninstall_system(args, db):
    if args.dry_run:
        say("uninstall-system dry-run")
        return 0
    if os.geteuid() != 0:
        say("FAIL uninstall-system: run as root")
        return 2
    if shutil.which("systemctl"):
        run(["systemctl", "disable", "--now", "device-manager-recover.timer"], timeout=20)
    for path in (
        "/etc/systemd/system/device-manager-recover.service",
        "/etc/systemd/system/device-manager-recover.timer",
        "/etc/NetworkManager/dispatcher.d/90-device-manager",
    ):
        if os.path.exists(path):
            os.unlink(path)
            say("removed %s" % path)
    if shutil.which("systemctl"):
        run(["systemctl", "daemon-reload"], timeout=15)
    say("uninstall-system complete (legacy dispatcher backup retained)")
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            say("PASS %s" % name)
        else:
            say("FAIL %s" % name)
            fails += 1

    check("norm_mac", norm_mac("48-D2-24-81-F8-AA") == "48:d2:24:81:f8:aa")
    perm, cur = parse_link_output(
        "3: wlp5s0: <UP> link/ether 52:fe:f4:4d:d3:18 permaddr 48:d2:24:81:f8:aa")
    check("parse permaddr", perm == "48:d2:24:81:f8:aa" and cur == "52:fe:f4:4d:d3:18")
    perm2, cur2 = parse_link_output("4: wlp0s16f0u1: <UP> link/ether 00:6d:0e:02:7e:46")
    check("parse link fallback", perm2 == "00:6d:0e:02:7e:46" and cur2 == perm2)
    check("rate limit 12", parse_rate_limit(12) == ["1", "2", "5.5", "11", "6", "9", "12"])
    check("rate limit 0", parse_rate_limit(0) == [])
    check("bool parse", parse_bool("yes") == 1 and parse_bool("0") == 0)
    check("host keys", detect_host_key("laptop") == "laptop" and
          detect_host_key("lighthouse") == "lighthouse")
    w = tempfile.mkdtemp(prefix="devmgr.")
    try:
        dbp = os.path.join(w, "device.db")
        db = connect_db(dbp)
        row = dict(SEEDS["lighthouse"][1])
        row.update({"host": "test", "permanent_mac": "00:13:f7:e9:50:e8",
                    "last_state": "", "last_action": "", "last_error": "",
                    "last_seen": "", "updated": now_ts()})
        cols = ",".join(DEVICE_FIELDS)
        marks = ",".join("?" for _ in DEVICE_FIELDS)
        db.execute("INSERT INTO devices(%s) VALUES(%s)" % (cols, marks),
                   [row.get(k, "") for k in DEVICE_FIELDS])
        db.commit()
        loaded = get_device(db, "00:13:F7:E9:50:E8")
        check("db get normalized mac", loaded is not None and loaded["metric"] == 100)
        updated, changes = apply_set_assignments(
            db, loaded["permanent_mac"],
            ["rate_max_mbps=12", "powersave=off", "enabled=1", "autoconnect=0"])
        check("db set fields", updated["rate_max_mbps"] == 12 and
              updated["powersave"] == "off" and updated["enabled"] == 1)
        check("db events", db.execute("SELECT COUNT(*) FROM device_events").fetchone()[0] >= 1)
        cmds = runtime_commands(updated)
        rate_cmd = [c for c in cmds if "bitrates" in c]
        check("runtime rate cap", bool(rate_cmd) and "legacy-2.4" in rate_cmd[0] and
              "12" in rate_cmd[0] and "18" not in rate_cmd[0])
        desired = desired_profile_fields(updated)
        check("desired fields", desired["ipv4.route-metric"] == "100" and
              desired["802-11-wireless.powersave"] == "2" and
              desired["connection.autoconnect"] == "no" and
              desired["802-11-wireless.bssid"] == "24:F3:E3:52:1A:06")
        profiles = [
            {"uuid": "u1", "name": "belkin2 1", "mac": "00:13:f7:e9:50:e8",
             "ssid": "belkin2", "ifname": ""},
            {"uuid": "u2", "name": "belkin2", "mac": "20:c9:d0:d9:d8:51",
             "ssid": "belkin2", "ifname": ""},
        ]
        probe = dict(updated)
        probe["profile"] = ""
        prof, how = find_profile_for_device(probe, profiles)
        check("profile match by mac", prof is not None and prof["name"] == "belkin2 1" and
              how == "mac")
        check("unique profile name", unique_profile_name(profiles, "belkin2",
                                                         "aa:bb:cc:dd:ee:ff") ==
              "belkin2-eeff")
        check("recover methods", recover_methods(updated) ==
              ["connect", "usbreset", "driver_reload", "xhci_reset"])
        check("state helpers", state_is_connected("connected") and
              state_is_in_progress("connecting (configuring)") and
              not state_is_in_progress("disconnected"))
        check("connect timeout", CONNECT_TIMEOUT_SECONDS >= 45)
        routes = parse_default_routes(
            "default via 192.168.4.1 dev wlp5s0 proto dhcp src 192.168.4.50 metric 50\n"
            "default via 10.0.0.1 dev wlp0s16f0u1 proto dhcp metric 600\n")
        check("parse default routes", len(routes) == 2 and
              routes[0]["dev"] == "wlp5s0" and routes[0]["gw"] == "192.168.4.1" and
              routes[0]["metric"] == 50)
        dead_ping = parse_ping_output(
            "2 packets transmitted, 0 received, 100% packet loss, time 1001ms\n", 1)
        check("ping parse loss", not dead_ping["ok"] and dead_ping["loss_pct"] == 100.0)
        live_ping = parse_ping_output(
            "2 packets transmitted, 2 received, 0% packet loss, time 300ms\n"
            "rtt min/avg/max/mdev = 1.234/1.700/2.100/0.300 ms\n", 0)
        check("ping parse healthy", live_ping["ok"] and live_ping["healthy"] and
              live_ping["loss_pct"] == 0.0 and live_ping["rtt_ms"] == 1.7)
        gp_ok = gateway_probe(
            "wlp5s0", routes=routes,
            ping_fn=lambda i, g: {"ok": True, "healthy": True, "loss_pct": 0.0, "rtt_ms": 1.7})
        gp_dead = gateway_probe(
            "wlp5s0", routes=routes,
            ping_fn=lambda i, g: {"ok": False, "healthy": False, "loss_pct": 100.0,
                                  "rtt_ms": None})
        gp_absent = gateway_probe("wlp9s0", routes=routes, ping_fn=lambda i, g: {})
        check("gateway probe ok", gp_ok["ok"] and gp_ok["has_default"] and
              gp_ok["gateway"] == "192.168.4.1")
        check("gateway probe dead", not gp_dead["ok"] and gp_dead["has_default"] and
              gp_dead["loss_pct"] == 100.0 and gp_dead["reason"] == "gateway ping failed")
        check("gateway probe no route", not gp_absent["ok"] and
              not gp_absent["has_default"] and gp_absent["reason"] == "no default route")
        check("path supervision primary only",
              path_supervision_applies({"role": "primary"}) and
              not path_supervision_applies({"role": "secondary"}) and
              not path_supervision_applies({}))
        fake_mac = "aa:bb:cc:dd:ee:01"
        record_path_probe_failure(db, fake_mac, "wlp", gp_dead)
        record_path_probe_failure(db, fake_mac, "wlp", gp_dead)
        check("path probe hysteresis",
              consecutive_recover_failures(db, fake_mac, "path_probe") == 2 and
              PATH_FAILURE_THRESHOLD == 2)
        record_path_probe_ok_if_was_failing(db, fake_mac, "wlp", gp_ok)
        record_path_probe_ok_if_was_failing(db, fake_mac, "wlp", gp_ok)
        probe_rows = db.execute(
            "SELECT COUNT(*) FROM device_events WHERE permanent_mac=? AND action='path_probe'",
            (fake_mac,)).fetchone()[0]
        check("path probe reset no spam",
              consecutive_recover_failures(db, fake_mac, "path_probe") == 0 and
              probe_rows == 3)
        record_path_probe_failure(db, fake_mac, "wlp", gp_dead)
        record_path_probe_reset_if_failing(db, fake_mac, "wlp")
        record_path_probe_reset_if_failing(db, fake_mac, "wlp")
        check("path probe reconnect reset",
              consecutive_recover_failures(db, fake_mac, "path_probe") == 0 and
              latest_path_probe_event(db, fake_mac)["result"] == "reset")
        record_event(db, loaded["permanent_mac"], "wlp", "recover", "fail",
                     "recovery failed: test")
        record_event(db, loaded["permanent_mac"], "wlp", "recover", "fail",
                     "recovery failed: test")
        check("consecutive failures",
              consecutive_recover_failures(db, loaded["permanent_mac"], "recover") == 2)
        record_event(db, loaded["permanent_mac"], "wlp", "driver_reload", "ok",
                     "reloaded test")
        check("hardware cooldown",
              recent_hardware_action(db, loaded["permanent_mac"], 300) is not None)
        db.execute("DELETE FROM device_events WHERE permanent_mac=?",
                   (loaded["permanent_mac"],))
        old_ts = (datetime.now().astimezone() - timedelta(seconds=400)).isoformat(
            timespec="seconds")
        db.execute(
            "INSERT INTO device_events(ts,permanent_mac,iface,action,result,detail) "
            "VALUES(?,?,?,?,?,?)",
            (old_ts, loaded["permanent_mac"], "wlp", "driver_reload", "ok", "old"))
        db.commit()
        check("hardware cooldown expiry",
              recent_hardware_action(db, loaded["permanent_mac"], 300) is None)
        lock_file = os.path.join(w, "recover.lock")
        lock_a = acquire_overlap_lock(lock_file)
        lock_b = acquire_overlap_lock(lock_file)
        check("overlap lock", lock_a is not None and lock_b is None)
        release_overlap_lock(lock_a)
        lock_c = acquire_overlap_lock(lock_file)
        check("overlap release", lock_c is not None)
        release_overlap_lock(lock_c)
        usb = os.path.join(w, "usb", "2-1")
        os.makedirs(usb, exist_ok=True)
        write_text(os.path.join(usb, "idVendor"), "083a\n")
        write_text(os.path.join(usb, "idProduct"), "4505\n")
        check("usb sysfs lookup", find_usb_sysfs("083a", "4505", os.path.join(w, "usb")) == usb)
        service, timer = systemd_units("/usr/local/sbin/device-manager.py", dbp, "/usr/bin/python3")
        disp = dispatcher_content("/usr/local/sbin/device-manager.py", dbp, "/usr/bin/python3")
        check("unit content", "recover" in service and "OnUnitActiveSec=60s" in timer)
        check("dispatcher content", "dispatcher" in disp and dbp in disp)
        db.close()
    finally:
        shutil.rmtree(w, ignore_errors=True)
    say("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def build_parser():
    ap = argparse.ArgumentParser(description="SQLite-managed network device lifecycle manager")
    ap.add_argument("--db", dest="db_path", default="", help="SQLite database path")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("sync")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("seed")
    p.add_argument("--host", default="auto")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("list")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("get")
    p.add_argument("mac")
    p = sub.add_parser("set")
    p.add_argument("mac")
    p.add_argument("assignments", nargs="+")
    p.add_argument("--dry-run", action="store_true")
    for name in ("optimize", "recover", "reset", "restore"):
        p = sub.add_parser(name)
        p.add_argument("--mac", default="")
        p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("dispatcher")
    p.add_argument("iface")
    p.add_argument("action")
    p = sub.add_parser("install-system")
    p.add_argument("--host", default="auto")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("uninstall-system")
    p.add_argument("--dry-run", action="store_true")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.cmd:
        ap.print_help()
        return 2
    db_path = args.db_path or default_db()
    args.db_path = db_path
    db = connect_db(db_path)
    try:
        if args.cmd == "sync":
            return cmd_sync(args, db)
        if args.cmd == "seed":
            return cmd_seed(args, db)
        if args.cmd == "list":
            return cmd_list(args, db)
        if args.cmd == "get":
            return cmd_get(args, db)
        if args.cmd == "set":
            return cmd_set(args, db)
        if args.cmd == "optimize":
            return cmd_optimize(args, db)
        if args.cmd == "recover":
            return cmd_recover(args, db, reset_first=False)
        if args.cmd == "reset":
            return cmd_recover(args, db, reset_first=True)
        if args.cmd == "restore":
            return cmd_restore(args, db)
        if args.cmd == "dispatcher":
            return cmd_dispatcher(args, db)
        if args.cmd == "install-system":
            return install_system(args, db)
        if args.cmd == "uninstall-system":
            return uninstall_system(args, db)
        say("unknown command: %s" % args.cmd)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
