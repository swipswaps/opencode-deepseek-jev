#!/usr/bin/env python3
"""wifi-reconcile.py — discover Wi-Fi radios and reconcile NetworkManager profiles.

Settings come from the shared SQLite settings table (network-settings.py):
  wifi.ssid, wifi.bssid, wifi.band, wifi.powersave,
  wifi.metric_base, wifi.metric_step, wifi.template_profile

Profiles are bound by the adapter's permanent MAC (802-11-wireless.mac-address),
not by interface name, so the same adapter works in any port/host. Radios are
ranked non-USB first then USB, by permanent MAC, and assigned metrics
base + step * rank.

Usage:
  python3 scripts/maintenance/wifi-reconcile.py --plan [--db PATH]
  python3 scripts/maintenance/wifi-reconcile.py --apply [--db PATH]
  python3 scripts/maintenance/wifi-reconcile.py --install-timer
  python3 scripts/maintenance/wifi-reconcile.py --uninstall-timer
  python3 scripts/maintenance/wifi-reconcile.py --self-test

Exit: 0 ok, 1 failure, 2 usage/environment.
No subprocess.run; stdlib only; never prints secrets.
"""

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

DEFAULTS = {
    "wifi.ssid": "belkin2",
    "wifi.bssid": "24:F3:E3:52:1A:06",
    "wifi.band": "bg",
    "wifi.powersave": "off",
    "wifi.metric_base": "50",
    "wifi.metric_step": "50",
    "wifi.template_profile": "belkin2",
}
MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")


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


def get_setting(db_path, key, default=None):
    if not os.path.exists(db_path):
        return DEFAULTS.get(key, default)
    try:
        db = sqlite3.connect("file:%s?mode=ro&immutable=1" % db_path, uri=True)
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        db.close()
    except sqlite3.Error:
        return DEFAULTS.get(key, default)
    if row is not None and row[0] is not None:
        return row[0]
    return DEFAULTS.get(key, default)


def run(argv, timeout=60):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def nmcli(*args):
    return run(["nmcli", *args])


def unescape_value(raw):
    s = (raw or "").strip()
    if s == "--":
        return ""
    return s.replace("\\:", ":")


def parse_perm_mac(line):
    m = re.search(r"\bpermaddr\s+" + MAC_RE.pattern, line)
    if not m:
        m = re.search(r"\blink/ether\s+" + MAC_RE.pattern, line)
    return m.group(1).lower() if m else ""


def device_kind(iface):
    dev = "/sys/class/net/%s/device" % iface
    real = os.path.realpath(dev)
    return "usb" if "/usb" in real or "/usb" in dev else "pci"


def rank_devices(devices, base, step):
    ordered = sorted(devices, key=lambda d: (d["group"], d["mac"], d["iface"]))
    out = []
    for idx, d in enumerate(ordered):
        item = dict(d)
        item["metric"] = base + step * idx
        out.append(item)
    return out


def choose_profile(dev, profiles, ssid):
    mac = dev["mac"].lower()
    by_mac = [p for p in profiles
              if p.get("mac", "").lower() == mac and (not p.get("ssid") or p["ssid"] == ssid)]
    if by_mac:
        by_mac.sort(key=lambda p: p.get("name", ""))
        return by_mac[0], "mac"
    by_if = [p for p in profiles
             if p.get("ifname") == dev["iface"] and (not p.get("ssid") or p["ssid"] == ssid)]
    if by_if:
        by_if.sort(key=lambda p: p.get("name", ""))
        return by_if[0], "interface-name"
    return None, "clone"


def find_template(profiles, template_name, ssid):
    for p in profiles:
        if p.get("name") == template_name:
            return p
    for p in profiles:
        if p.get("ssid") == ssid:
            return p
    return None


def list_devices():
    devices = []
    base_dir = "/sys/class/net"
    if not os.path.isdir(base_dir):
        return devices
    for iface in sorted(os.listdir(base_dir)):
        path = os.path.join(base_dir, iface)
        if not (os.path.exists(os.path.join(path, "wireless")) or
                os.path.exists(os.path.join(path, "phy80211"))):
            continue
        if not os.path.exists(os.path.join(path, "device")):
            continue
        rc, out, err = run(["ip", "-o", "link", "show", "dev", iface])
        if rc != 0:
            continue
        mac = parse_perm_mac(out)
        if not mac:
            continue
        kind = device_kind(iface)
        devices.append({"iface": iface, "mac": mac, "kind": kind,
                        "group": 1 if kind == "usb" else 0})
    return devices


def nm_get(uuid, field):
    rc, out, err = nmcli("-g", field, "connection", "show", uuid)
    if rc != 0:
        return ""
    return out.strip()


def parse_fields(text):
    fields = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        fields[key.strip()] = unescape_value(val.strip())
    return fields


def list_profiles():
    rc, out, err = nmcli("-t", "-f", "UUID,TYPE", "connection", "show")
    if rc != 0:
        return []
    profiles = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        uuid, typ = line.split(":", 1)
        if typ != "802-11-wireless":
            continue
        rc2, out2, err2 = nmcli(
            "-f",
            "connection.id,802-11-wireless.mac-address,802-11-wireless.ssid,connection.interface-name",
            "connection", "show", uuid)
        if rc2 != 0:
            continue
        fields = parse_fields(out2)
        profiles.append({"uuid": uuid, "name": fields.get("connection.id", ""),
                         "mac": fields.get("802-11-wireless.mac-address", "").lower(),
                         "ssid": fields.get("802-11-wireless.ssid", ""),
                         "ifname": fields.get("connection.interface-name", "")})
    return profiles


def active_uuids():
    rc, out, err = nmcli("-t", "-f", "UUID,DEVICE", "connection", "show", "--active")
    if rc != 0:
        return {}
    mapping = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        uuid, dev = line.split(":", 1)
        mapping[dev] = uuid
    return mapping


def powersave_mod(ps_setting):
    return "2" if ps_setting != "on" else "3"


def powersave_norm(ps_setting):
    return "disable" if ps_setting != "on" else "enable"


def desired_values(dev, metric, ssid, bssid, band, ps_setting):
    desired = {
        "connection.interface-name": "",
        "802-11-wireless.mac-address": dev["mac"].upper(),
        "802-11-wireless.cloned-mac-address": "permanent",
        "connection.autoconnect": "yes",
        "connection.autoconnect-retries": "0",
        "ipv4.never-default": "no",
        "ipv6.never-default": "no",
        "ipv4.route-metric": str(metric),
        "ipv6.route-metric": str(metric),
    }
    if band:
        desired["802-11-wireless.band"] = band
    if bssid:
        desired["802-11-wireless.bssid"] = bssid.upper()
    return desired


def normalize_for_compare(field, value):
    v = unescape_value(value)
    if " (" in v:
        v = v.split(" (", 1)[0]
    if field in ("802-11-wireless.mac-address", "802-11-wireless.bssid"):
        return v.lower()
    if field == "802-11-wireless.powersave":
        if v in ("disable", "2"):
            return "disable"
        if v in ("enable", "3"):
            return "enable"
        return v
    return v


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


def diff_profile(uuid, desired, ps_setting):
    rc, out, err = nmcli("-f", ",".join(DIFF_FIELDS), "connection", "show", uuid)
    if rc != 0:
        return [("connection.id", "unreadable")]
    fields = parse_fields(out)
    changes = []
    for field, want in desired.items():
        if field == "802-11-wireless.powersave":
            continue
        have = normalize_for_compare(field, fields.get(field, ""))
        target = normalize_for_compare(field, want)
        if have != target:
            changes.append((field, want))
    ps_have = normalize_for_compare("802-11-wireless.powersave",
                                    fields.get("802-11-wireless.powersave", ""))
    if ps_have != powersave_norm(ps_setting):
        changes.append(("802-11-wireless.powersave", powersave_mod(ps_setting)))
    return changes


def unique_name(profiles, ssid, mac):
    suffix = re.sub(r"[^0-9a-f]", "", mac)[-4:] or "wifi"
    base = "%s-%s" % (ssid, suffix)
    names = {p.get("name") for p in profiles}
    if base not in names:
        return base
    n = 2
    while "%s-%d" % (base, n) in names:
        n += 1
    return "%s-%d" % (base, n)


def settings_snapshot(db_path):
    return {k: get_setting(db_path, k, v) for k, v in DEFAULTS.items()}


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("parse permaddr", parse_perm_mac(
        "3: wlp5s0: <UP> link/ether 52:fe:f4:4d:d3:18 permaddr 48:d2:24:81:f8:aa") == "48:d2:24:81:f8:aa")
    check("parse link/ether fallback", parse_perm_mac(
        "4: wlp0s16f0u2: <UP> link/ether 00:6d:0e:02:7e:46") == "00:6d:0e:02:7e:46")
    check("unescape colon", unescape_value("48\\:D2\\:24\\:81\\:F8\\:AA") == "48:D2:24:81:F8:AA")
    devices = [
        {"iface": "wlp0s16f0u2", "mac": "00:6d:0e:02:7e:46", "kind": "usb", "group": 1},
        {"iface": "wlp5s0", "mac": "48:d2:24:81:f8:aa", "kind": "pci", "group": 0},
    ]
    ranked = rank_devices(devices, 50, 50)
    check("rank pci before usb", ranked[0]["iface"] == "wlp5s0" and ranked[1]["iface"] == "wlp0s16f0u2")
    check("metrics 50/100", [d["metric"] for d in ranked] == [50, 100])
    profiles = [
        {"uuid": "u1", "name": "belkin2 1", "mac": "48:d2:24:81:f8:aa", "ssid": "belkin2", "ifname": ""},
        {"uuid": "u2", "name": "belkin2 2", "mac": "00:6d:0e:02:7e:46", "ssid": "belkin2", "ifname": ""},
    ]
    p, how = choose_profile(ranked[0], profiles, "belkin2")
    check("match by mac", p["name"] == "belkin2 1" and how == "mac")
    mig = [{"uuid": "u3", "name": "belkin2", "mac": "", "ssid": "belkin2", "ifname": "wlp5s0"}]
    p2, how2 = choose_profile(ranked[0], mig, "belkin2")
    check("match by interface-name for migration", p2["name"] == "belkin2" and how2 == "interface-name")
    newp, how3 = choose_profile({"iface": "wlxnew", "mac": "aa:bb:cc:dd:ee:ff"},
                               profiles, "belkin2")
    check("clone when no profile", newp is None and how3 == "clone")
    check("unique name", unique_name(profiles, "belkin2", "aa:bb:cc:dd:ee:ff") == "belkin2-eeff")
    check("powersave norm", powersave_norm("off") == "disable" and powersave_norm("on") == "enable")
    w = tempfile.mkdtemp(prefix="wifirec.")
    try:
        dbp = os.path.join(w, "syswatch.db")
        db = sqlite3.connect(dbp)
        db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated TEXT)")
        db.execute("INSERT INTO settings(key,value,updated) VALUES('wifi.bssid','AA:BB:CC:DD:EE:FF','x')")
        db.commit()
        db.close()
        check("db override", get_setting(dbp, "wifi.bssid") == "AA:BB:CC:DD:EE:FF")
        check("db default fallback", get_setting(dbp, "wifi.ssid") == "belkin2")
        check("missing db default", get_setting(os.path.join(w, "none.db"), "wifi.band") == "bg")
    finally:
        shutil.rmtree(w, ignore_errors=True)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def install_timer():
    script = os.path.abspath(__file__)
    unit_dir = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(unit_dir, exist_ok=True)
    service = (
        "[Unit]\n"
        "Description=Reconcile Wi-Fi radios by permanent MAC\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "Nice=10\n"
        "IOSchedulingClass=idle\n"
        "ExecStart=%s %s --apply\n" % (sys.executable, script)
    )
    timer = (
        "[Unit]\n"
        "Description=Run Wi-Fi reconcile every 30s\n\n"
        "[Timer]\n"
        "OnBootSec=20s\n"
        "OnUnitActiveSec=30s\n"
        "AccuracySec=1s\n"
        "RandomizedDelaySec=7s\n"
        "Persistent=false\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    svc = os.path.join(unit_dir, "wifi-reconcile.service")
    tmr = os.path.join(unit_dir, "wifi-reconcile.timer")
    with open(svc, "w", encoding="utf-8") as f:
        f.write(service)
    with open(tmr, "w", encoding="utf-8") as f:
        f.write(timer)
    rc, out, err = run(["systemctl", "--user", "daemon-reload"])
    rc2, out2, err2 = run(["systemctl", "--user", "enable", "--now", "wifi-reconcile.timer"])
    rc3, out3, err3 = run(["systemctl", "--user", "is-active", "wifi-reconcile.timer"])
    print("service=%s" % svc)
    print("timer=%s" % tmr)
    print("enabled=%s active=%s" % ("yes" if rc == 0 and rc2 == 0 else "no", out3.strip() or "unknown"))
    return 0 if rc == 0 and rc2 == 0 and out3.strip() == "active" else 1


def uninstall_timer():
    run(["systemctl", "--user", "disable", "--now", "wifi-reconcile.timer"])
    unit_dir = os.path.expanduser("~/.config/systemd/user")
    for name in ("wifi-reconcile.service", "wifi-reconcile.timer"):
        path = os.path.join(unit_dir, name)
        try:
            os.unlink(path)
        except OSError:
            pass
    run(["systemctl", "--user", "daemon-reload"])
    print("wifi-reconcile user timer removed")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--install-timer", action="store_true")
    ap.add_argument("--uninstall-timer", action="store_true")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.install_timer:
        return install_timer()
    if args.uninstall_timer:
        return uninstall_timer()
    mode = "apply" if args.apply else "plan"
    db_path = args.db or default_db()
    cfg = settings_snapshot(db_path)
    ssid = cfg["wifi.ssid"] or "belkin2"
    bssid = cfg["wifi.bssid"] or ""
    band = cfg["wifi.band"] or ""
    ps_setting = cfg["wifi.powersave"] if cfg["wifi.powersave"] in ("off", "on") else "off"
    try:
        base = int(cfg["wifi.metric_base"] or 50)
        step = int(cfg["wifi.metric_step"] or 50)
    except ValueError:
        base, step = 50, 50
    template_name = cfg["wifi.template_profile"] or ""

    if run(["nmcli", "--version"])[0] != 0:
        print("wifi-reconcile: nmcli not found", file=sys.stderr)
        return 2

    raw_devs = list_devices()
    devices = rank_devices(raw_devs, base, step)
    profiles = list_profiles()
    active = active_uuids()
    template = find_template(profiles, template_name, ssid)

    print("mode=%s db=%s" % (mode, db_path))
    print("settings ssid=%s bssid=%s band=%s powersave=%s metrics=%d+%d*n template=%s"
          % (ssid, bssid or "-", band or "-", ps_setting, base, step,
             template["name"] if template else "MISSING"))
    print("devices=%d profiles=%d" % (len(devices), len(profiles)))
    if not devices:
        print("no Wi-Fi radios discovered")
        return 0
    if mode == "apply" and not template and any(choose_profile(d, profiles, ssid)[1] == "clone" for d in devices):
        print("wifi-reconcile: no template profile with ssid %s; create/connect once or set wifi.template_profile" % ssid,
              file=sys.stderr)
        return 1

    rc_all = 0
    for dev in devices:
        prof, how = choose_profile(dev, profiles, ssid)
        desired = desired_values(dev, dev["metric"], ssid, bssid, band, ps_setting)
        print("device %s mac=%s kind=%s metric=%d match=%s%s"
              % (dev["iface"], dev["mac"], dev["kind"], dev["metric"], how,
                 (" profile=" + prof["name"]) if prof else ""))
        if prof is None:
            if mode == "plan":
                if template is None:
                    print("  plan: cannot clone (no template profile)")
                else:
                    print("  plan: clone %s -> %s and configure, activate on %s"
                          % (template["name"], unique_name(profiles, ssid, dev["mac"]), dev["iface"]))
                continue
            newname = unique_name(profiles, ssid, dev["mac"])
            rc, out, err = nmcli("connection", "clone", template["uuid"], newname)
            if rc != 0:
                print("  FAIL clone %s: %s" % (newname, (err or out).strip()[:200]))
                rc_all = 1
                continue
            profiles = list_profiles()
            prof = next((p for p in profiles if p["name"] == newname), None)
            if prof is None:
                print("  FAIL cloned profile %s not found" % newname)
                rc_all = 1
                continue
            print("  cloned %s -> %s" % (template["name"], newname))
            how = "cloned"
        changes = diff_profile(prof["uuid"], desired, ps_setting)
        if changes:
            print("  changes: " + ", ".join("%s=%s" % (k, ("<clear>" if v == "" else v))
                                            for k, v in changes))
            if mode == "apply":
                flat = []
                for k, v in changes:
                    flat.extend([k, v])
                rc, out, err = nmcli("connection", "modify", prof["uuid"], *flat)
                if rc != 0:
                    print("  FAIL modify %s: %s" % (prof["name"], (err or out).strip()[:200]))
                    rc_all = 1
                    continue
                print("  modified %s" % prof["name"])
        else:
            print("  no profile changes")
        is_active = active.get(dev["iface"]) == prof["uuid"]
        need_up = (not is_active) or bool(changes)
        if need_up:
            print("  activate %s on %s" % (prof["name"], dev["iface"]))
            if mode == "apply":
                rc, out, err = nmcli("connection", "up", prof["uuid"], "ifname", dev["iface"])
                if rc != 0:
                    print("  FAIL activate %s: %s" % (prof["name"], (err or out).strip()[:200]))
                    rc_all = 1
                else:
                    print("  activated %s" % prof["name"])
        else:
            print("  already active")
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
