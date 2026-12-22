#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""lighthouse-wl-migrate.py — bounded BCM4331 b43 -> vendor wl migration.

Controller/root modes:
  python3 scripts/maintenance/lighthouse-wl-migrate.py --apply
  python3 scripts/maintenance/lighthouse-wl-migrate.py --status
  python3 scripts/maintenance/lighthouse-wl-migrate.py --rollback
  python3 scripts/maintenance/lighthouse-wl-migrate.py --self-test
Root-only internal modes (run by systemd on Lighthouse):
  --apply-root   move conflicting configs, build initramfs, hot-switch to wl,
                 and automatically restore b43 if Wi-Fi or L3 fails
  --rollback-root
  --boot-guard   verify wl after boot; timed rollback to b43 if it fails

Never prints Wi-Fi secrets; config backups live in /var/lib/wl-migration/backup.
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

REMOTE = os.environ.get("WL_MIGRATE_HOST", "10.100.0.1")
REMOTE_USER = os.environ.get("WL_MIGRATE_USER", "owner")
REMOTE_PATH = "/usr/local/sbin/lighthouse-wl-migrate.py"
HOST = os.environ.get("WL_MIGRATE_LOCAL_HOST", "10.100.0.1")
STATE_DIR = Path("/var/lib/wl-migration")
BACKUP_DIR = STATE_DIR / "backup"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = Path("/var/log/wl-migration.log")
APPLY_UNIT = Path("/etc/systemd/system/wl-migration-apply.service")
GUARD_UNIT = Path("/etc/systemd/system/wl-migration-guard.service")
CONFLICT_FILES = [
    Path("/etc/modprobe.d/bcm4331-autofix.conf"),
    Path("/etc/modprobe.d/broadcom-bcm4331.conf"),
    Path("/etc/modprobe.d/99-b43-tune.conf"),
    Path("/etc/modprobe.d/99-wifi-durable-b43.conf"),
    Path("/etc/dracut.conf.d/b43-firmware.conf"),
    Path("/etc/dracut.conf.d/99-wifi-durable.conf"),
    Path("/etc/modules-load.d/wifi-durable-wl.conf"),
]
NEW_MODPROBE = Path("/etc/modprobe.d/99-wl-migration.conf")
NEW_MODLOAD = Path("/etc/modules-load.d/wl-migration.conf")
NEW_DRACUT = Path("/etc/dracut.conf.d/99-wl-migration.conf")
MODPROBE_TEXT = """# Managed by lighthouse-wl-migrate.py: keep vendor wl on BCM4331.
blacklist b43
blacklist b43legacy
blacklist bcma
blacklist ssb
blacklist brcmsmac
blacklist brcmfmac
install b43 /bin/false
install b43legacy /bin/false
install bcma /bin/false
install ssb /bin/false
install brcmsmac /bin/false
install brcmfmac /bin/false
"""
DRACUT_TEXT = '''force_drivers+=" wl "
omit_drivers+=" b43 b43legacy bcma ssb brcmsmac brcmfmac "
'''
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run(argv, timeout=20, input_text=None):
    import subprocess
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[wl-migrate] " + msg, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def write_state(phase, extra=None):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    doc = {"phase": phase, "ts": now_iso()}
    if extra:
        doc.update(extra)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


def read_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def normalize_mac(value):
    return re.sub(r"\\(.)", r"\1", (value or "").strip()).strip().lower()


def parse_wifi_devices():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=8)
    rows = []
    for raw in out.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) < 4:
            continue
        iface, typ, state, conn = [p.replace("\\:", ":").strip() for p in parts[:4]]
        if typ != "wifi":
            continue
        rows.append({"iface": iface, "state": state, "connection": "" if conn in ("--", "") else conn})
    return rows


def driver_of(iface):
    try:
        link = Path("/sys/class/net") / iface / "device" / "driver"
        return Path(os.path.realpath(str(link))).name if link.exists() else ""
    except OSError:
        return ""


def iw_link(iface):
    rc, out, err = run(["iw", "dev", iface, "link"], timeout=5)
    return out if rc == 0 else ""


def station_metrics(iface):
    rc, out, err = run(["iw", "dev", iface, "station", "dump"], timeout=5)
    vals = {}
    for line in (out if rc == 0 else "").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower().replace(" ", "_")
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        if m and key in ("signal", "signal_avg", "tx_packets", "tx_retries", "tx_failed",
                         "beacon_loss", "beacon_rx", "tx_bitrate"):
            vals[key] = float(m.group(0))
    retries = vals.get("tx_retries")
    packets = vals.get("tx_packets")
    if retries is not None and packets:
        vals["retry_ratio"] = round(retries / packets, 3)
    return vals


def default_gateway():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    if rc != 0:
        return "", ""
    for line in out.splitlines():
        parts = line.split()
        gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
        dev = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        if gw and dev:
            return gw, dev
    return "", ""


def gateway_ok(gw, iface=""):
    if not gw:
        return False
    argv = ["ping", "-n", "-c", "3", "-i", "0.2", "-W", "1"]
    if iface:
        argv += ["-I", iface]
    argv.append(gw)
    rc, out, err = run(argv, timeout=6)
    return rc == 0 and "0% packet loss" in out.lower()


def health_snapshot():
    devs = parse_wifi_devices()
    gw, gwdev = default_gateway()
    snap = {"ts": now_iso(), "gateway": gw, "gateway_iface": gwdev, "devices": [], "healthy": False}
    for d in devs:
        iface = d["iface"]
        info = dict(d)
        info["driver"] = driver_of(iface)
        info["link"] = " ".join(iw_link(iface).split())[:220]
        info["metrics"] = station_metrics(iface)
        if d["state"].startswith("connected") and iface == gwdev and gateway_ok(gw, iface):
            snap["healthy"] = True
            snap["iface"] = iface
            snap["connection"] = d["connection"]
        snap["devices"].append(info)
    return snap


def try_profile_up(iface):
    rc, out, err = run(["nmcli", "--wait", "20", "connection", "up", "belkin2", "ifname", iface], timeout=35)
    log("nmcli up belkin2 on %s rc=%s detail=%s" % (iface, rc, " ".join((err or out).split())[:180]))
    return rc == 0


def wait_health(timeout_s, require_driver=None):
    deadline = time.time() + timeout_s
    attempted = set()
    last = {}
    while time.time() < deadline:
        last = health_snapshot()
        if last.get("healthy"):
            iface = last.get("iface") or ""
            drv = driver_of(iface)
            if not require_driver or drv == require_driver:
                return True, last
        for d in last.get("devices") or []:
            iface = d.get("iface")
            if require_driver and driver_of(iface) != require_driver:
                continue
            if iface and iface not in attempted and d.get("state", "").split()[0] != "unavailable":
                attempted.add(iface)
                try_profile_up(iface)
        time.sleep(4)
    return False, last


def backup_conflicts():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []
    for path in CONFLICT_FILES:
        if not path.exists():
            continue
        dst = BACKUP_DIR / path.name
        if not dst.exists():
            shutil.copy2(str(path), str(dst))
        if path.is_file():
            path.unlink()
        manifest.append(str(path))
    (STATE_DIR / "restore_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def restore_conflicts():
    for path in (NEW_MODPROBE, NEW_MODLOAD, NEW_DRACUT):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
    manifest_path = STATE_DIR / "restore_manifest.json"
    try:
        paths = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        paths = [str(p) for p in CONFLICT_FILES if (BACKUP_DIR / p.name).exists()]
    restored = []
    for raw in paths:
        path = Path(raw)
        src = BACKUP_DIR / path.name
        if src.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(path))
            restored.append(str(path))
    return restored


def write_wl_configs():
    NEW_MODPROBE.write_text(MODPROBE_TEXT, encoding="utf-8")
    NEW_MODLOAD.parent.mkdir(parents=True, exist_ok=True)
    NEW_MODLOAD.write_text("wl\n", encoding="utf-8")
    NEW_DRACUT.write_text(DRACUT_TEXT, encoding="utf-8")
    for p in (NEW_MODPROBE, NEW_MODLOAD, NEW_DRACUT):
        os.chmod(p, 0o644)


def dracut_rebuild():
    log("rebuilding initramfs with dracut -f")
    rc, out, err = run(["dracut", "-f"], timeout=240)
    log("dracut rc=%s detail=%s" % (rc, " ".join((err or out).split())[-180:]))
    return rc == 0


def restore_profile_mac():
    orig_file = BACKUP_DIR / "belkin2.mac.orig"
    if not orig_file.exists():
        return
    orig = normalize_mac(orig_file.read_text(encoding="utf-8"))
    if orig:
        rc, out, err = run(["nmcli", "connection", "modify", "belkin2",
                            "802-11-wireless.mac-address", orig], timeout=15)
        log("restored belkin2 MAC pin rc=%s detail=%s" % (rc, " ".join((err or out).split())[:160]))


def save_profile_mac():
    orig_file = BACKUP_DIR / "belkin2.mac.orig"
    if orig_file.exists():
        return
    rc, out, err = run(["nmcli", "-g", "802-11-wireless.mac-address", "connection", "show", "belkin2"], timeout=10)
    if rc == 0:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        orig_file.write_text(normalize_mac(out) + "\n", encoding="utf-8")


def find_wl_iface():
    for d in parse_wifi_devices():
        if driver_of(d.get("iface", "")) == "wl":
            return d["iface"]
    try:
        for child in Path("/sys/class/net").iterdir():
            if driver_of(child.name) == "wl":
                return child.name
    except OSError:
        pass
    return ""


def wait_wl_iface(timeout_s=20):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        iface = find_wl_iface()
        if iface:
            return iface
        time.sleep(1)
    return ""


def maybe_pin_wl_mac(iface):
    if not iface:
        return
    rc, out, err = run(["nmcli", "-g", "802-11-wireless.mac-address", "connection", "show", "belkin2"], timeout=10)
    pinned = normalize_mac(out)
    try:
        mac = normalize_mac((Path("/sys/class/net") / iface / "address").read_text(encoding="utf-8"))
    except OSError:
        return
    if pinned and mac and mac != pinned:
        log("wl interface %s MAC %s differs from profile pin %s; updating pin during test" % (iface, mac, pinned))
        rc2, o2, e2 = run(["nmcli", "connection", "modify", "belkin2",
                           "802-11-wireless.mac-address", mac], timeout=15)
        log("profile MAC update rc=%s" % rc2)


def write_boot_guard():
    unit = """[Unit]
Description=Timed auto-rollback guard for Lighthouse BCM4331 wl migration
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %s --boot-guard
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
""" % REMOTE_PATH
    GUARD_UNIT.write_text(unit, encoding="utf-8")
    os.chmod(GUARD_UNIT, 0o644)
    run(["systemctl", "daemon-reload"], timeout=30)
    rc, out, err = run(["systemctl", "enable", "wl-migration-guard.service"], timeout=30)
    log("installed/enabled wl-migration-guard.service rc=%s" % rc)
    run(["systemctl", "disable", "wifi-durable-guard.service"], timeout=20)


def watchdog_stop():
    for unit in ("node-net-watchdog.timer", "node-net-watchdog.service"):
        rc, out, err = run(["systemctl", "stop", unit], timeout=25)
        log("stop %s rc=%s" % (unit, rc))
    time.sleep(1)


def watchdog_start():
    rc, out, err = run(["systemctl", "start", "node-net-watchdog.timer"], timeout=20)
    log("start node-net-watchdog.timer rc=%s" % rc)
    rc2, out2, err2 = run(["systemctl", "start", "--no-block", "node-net-watchdog.service"], timeout=20)
    log("start node-net-watchdog.service rc=%s" % rc2)


def disconnect_secondaries(keep_driver=None, keep_iface=None):
    for d in parse_wifi_devices():
        iface = d.get("iface")
        if not iface:
            continue
        if keep_iface and iface == keep_iface:
            continue
        if keep_driver and driver_of(iface) == keep_driver:
            continue
        if d.get("state", "").startswith("disconnected"):
            continue
        rc, out, err = run(["nmcli", "device", "disconnect", iface], timeout=15)
        log("park secondary %s (driver=%s) rc=%s" % (iface, driver_of(iface), rc))


def rollback_root(reason, reboot_if_failed=True):
    write_state("rolling-back", {"reason": reason})
    log("ROLLBACK start: %s" % reason)
    watchdog_stop()
    run(["systemctl", "disable", "wl-migration-guard.service"], timeout=20)
    run(["systemctl", "stop", "wl-migration-guard.service"], timeout=20)
    run(["modprobe", "-r", "wl"], timeout=20)
    restore_profile_mac()
    restored = restore_conflicts()
    log("restored configs: %s" % ", ".join(restored))
    dracut_rebuild()
    run(["modprobe", "-r", "bcma"], timeout=20)
    run(["modprobe", "-r", "ssb"], timeout=20)
    rc, out, err = run(["modprobe", "b43"], timeout=30)
    log("modprobe b43 rollback rc=%s detail=%s" % (rc, " ".join((err or out).split())[:180]))
    disconnect_secondaries(keep_driver="b43")
    ok, snap = wait_health(45, require_driver="b43")
    if not ok:
        b43_ifaces = []
        try:
            for child in Path("/sys/class/net").iterdir():
                if driver_of(child.name) == "b43":
                    b43_ifaces.append(child.name)
        except OSError:
            pass
        for bi in b43_ifaces:
            try_profile_up(bi)
        ok, snap = wait_health(60, require_driver="b43")
    if ok:
        write_state("rolled-back", {"reason": reason, "iface": snap.get("iface"),
                                    "driver": driver_of(snap.get("iface", "")),
                                    "retry_ratio": (snap.get("devices") or [{}])[0].get("metrics", {}).get("retry_ratio")})
        log("ROLLBACK complete: b43 path healthy iface=%s" % snap.get("iface"))
        watchdog_start()
        return True
    write_state("rollback-failed", {"reason": reason, "last": snap})
    log("ROLLBACK FAILED to restore L3")
    if reboot_if_failed:
        log("requesting reboot to known-good restored b43 boot config")
        run(["systemctl", "reboot"], timeout=10)
    return False


def apply_root():
    if os.geteuid() != 0:
        log("root required for --apply-root")
        return 2
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log("starting Lighthouse BCM4331 b43->wl hot migration test")
    before = health_snapshot()
    (STATE_DIR / "baseline.json").write_text(json.dumps(before, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    log("baseline healthy=%s iface=%s metrics=%s" % (
        before.get("healthy"), before.get("iface"),
        json.dumps((before.get("devices") or [{}])[0].get("metrics", {}), sort_keys=True)))
    write_state("preparing", {"baseline_iface": before.get("iface")})
    save_profile_mac()
    watchdog_stop()
    disconnect_secondaries(keep_iface=before.get("iface"))
    backup_conflicts()
    write_wl_configs()
    if not dracut_rebuild():
        rollback_root("dracut failed")
        return 1
    log("hot switch: unload b43/bcma/ssb, load wl")
    for mod in ("b43", "bcma", "ssb", "brcmsmac", "brcmfmac"):
        rc, out, err = run(["modprobe", "-r", mod], timeout=20)
        log("modprobe -r %s rc=%s %s" % (mod, rc, " ".join((err or out).split())[:140]))
    rc, out, err = run(["modprobe", "wl"], timeout=40)
    log("modprobe wl rc=%s %s" % (rc, " ".join((err or out).split())[:180]))
    if rc != 0:
        rollback_root("modprobe wl failed")
        return 1
    write_state("testing-wl")
    wl_iface = wait_wl_iface(20)
    log("wl interface discovery: %s" % (wl_iface or "none"))
    maybe_pin_wl_mac(wl_iface)
    ok, snap = wait_health(100, require_driver="wl")
    if not ok:
        rollback_root("wl no healthy L3 within timeout")
        return 1
    iface = snap.get("iface") or ""
    driver = driver_of(iface)
    if driver != "wl":
        log("health came up on driver=%s not wl; rolling back" % driver)
        rollback_root("not running wl")
        return 1
    write_boot_guard()
    write_state("wl-live-ok", {"iface": iface, "connection": snap.get("connection"),
                               "driver": driver, "metrics": (snap.get("devices") or [{}])[0].get("metrics", {})})
    log("SUCCESS: wl live healthy iface=%s connection=%s metrics=%s" % (
        iface, snap.get("connection"),
        json.dumps((snap.get("devices") or [{}])[0].get("metrics", {}), sort_keys=True)))
    watchdog_start()
    return 0


def boot_guard():
    state = read_state()
    phase = state.get("phase")
    log("boot guard phase=%s" % phase)
    if phase not in ("wl-live-ok", "wl-boot-ok"):
        return 0
    ok, snap = wait_health(150)
    if ok and driver_of(snap.get("iface") or "") == "wl":
        write_state("wl-boot-ok", {"iface": snap.get("iface"),
                                   "driver": driver_of(snap.get("iface") or "")})
        log("boot guard: wl healthy iface=%s" % snap.get("iface"))
        return 0
    rollback_root("boot guard: wl failed after reboot")
    return 1


def remote_run(argv, timeout=20, input_text=None):
    return run(["ssh"] + SSH_OPTS + ["%s@%s" % (REMOTE_USER, REMOTE)] + argv,
               timeout=timeout, input_text=input_text)


def remote_sudo_write(path, content):
    return remote_run(["sudo -n /usr/bin/tee %s" % path], timeout=20, input_text=content)


def install_remote_script():
    text = Path(__file__).read_text(encoding="utf-8")
    rc, out, err = remote_sudo_write(REMOTE_PATH, text)
    if rc != 0:
        log("remote script install failed rc=%s %s" % (rc, " ".join((err or out).split())[:180]))
        return False
    unit = """[Unit]
Description=Run Lighthouse BCM4331 b43->wl bounded hot migration
After=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %s --apply-root
TimeoutStartSec=900
""" % REMOTE_PATH
    rc2, out2, err2 = remote_sudo_write(str(APPLY_UNIT), unit)
    if rc2 != 0:
        log("apply unit write failed rc=%s %s" % (rc2, " ".join((err2 or out2).split())[:180]))
        return False
    rc3, out3, err3 = remote_run(["sudo -n /usr/bin/systemctl daemon-reload"], timeout=25)
    if rc3 != 0:
        log("daemon-reload failed rc=%s %s" % (rc3, " ".join((err3 or out3).split())[:180]))
        return False
    return True


def remote_status():
    rc, out, err = remote_run(["/usr/bin/python3", REMOTE_PATH, "--status-json"], timeout=20)
    if rc != 0:
        return {"reachable": False, "detail": " ".join((err or out).split())[:180]}
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                doc = json.loads(line)
                doc["reachable"] = True
                return doc
            except ValueError:
                pass
    return {"reachable": True, "raw": out.strip()[-240:]}


def status_local(json_out=False):
    state = read_state()
    snap = health_snapshot()
    doc = {"ts": now_iso(), "state": state, "health": snap,
           "files": {str(p): p.exists() for p in [NEW_MODPROBE, NEW_MODLOAD, NEW_DRACUT, GUARD_UNIT]},
           "modprobe": " ".join(run(["modprobe", "--showconfig"], timeout=8)[1].splitlines())[:500]}
    if json_out:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print("phase=%s" % state.get("phase"))
        print("healthy=%s iface=%s driver=%s gateway=%s" % (
            snap.get("healthy"), snap.get("iface"), driver_of(snap.get("iface") or ""), snap.get("gateway")))
        for p, exists in doc["files"].items():
            print("  %s=%s" % (p, "present" if exists else "absent"))
    return 0


def controller_apply():
    log("controller: uploading bounded migration to %s" % REMOTE)
    if not install_remote_script():
        return 2
    rc, out, err = remote_run(["sudo -n /usr/bin/systemctl start --no-block wl-migration-apply.service"], timeout=25)
    log("started wl-migration-apply.service rc=%s %s" % (rc, " ".join((err or out).split())[:180]))
    return 0 if rc == 0 else 2


def controller_rollback():
    text = Path(__file__).read_text(encoding="utf-8")
    remote_sudo_write(REMOTE_PATH, text)
    rc, out, err = remote_run(["sudo -n /usr/bin/python3 %s --rollback-root" % REMOTE_PATH], timeout=300)
    log("remote rollback rc=%s %s" % (rc, " ".join((out or err).split())[-240:]))
    return rc


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("blacklists b43 and blocks b43 load", "blacklist b43" in MODPROBE_TEXT and "install b43 /bin/false" in MODPROBE_TEXT)
    check("does not blacklist wl", "blacklist wl" not in MODPROBE_TEXT)
    check("dracut forces wl and omits b43", "force_drivers" in DRACUT_TEXT and "omit_drivers" in DRACUT_TEXT and "wl" in DRACUT_TEXT)
    rows = parse_wifi_devices()
    check("wifi parser shape", isinstance(rows, list))
    log_line = "Connection 'belkin2' successfully deactivated (D-Bus active path: /org/test)"
    check("no secret output in sample log", "psk" not in log_line.lower() and "password" not in log_line.lower())
    check("normalize escaped mac", normalize_mac("20\\:C9\\:D0\\:D9\\:D8\\:51") == "20:c9:d0:d9:d8:51")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--apply-root", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--rollback-root", action="store_true")
    parser.add_argument("--boot-guard", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--status-json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply_root:
        return apply_root()
    if args.rollback_root:
        return 0 if rollback_root("manual rollback") else 1
    if args.boot_guard:
        return boot_guard()
    if args.status_json:
        return status_local(json_out=True)
    if args.status:
        return status_local()
    if args.apply:
        return controller_apply()
    if args.rollback:
        return controller_rollback()
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
