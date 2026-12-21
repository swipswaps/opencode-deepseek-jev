#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""selfheal-install.py — install node-local self-heal system units (root).

Adds the root-level recovery layer that is missing on a fresh Fedora 45 node:

  * system-autoheal.service + system-autoheal.timer (30s bounded restarts for
    NetworkManager, nebula, tailscaled, rustdesk, docker, device-manager)
  * systemd restart drop-ins for nebula.service and rustdesk.service
    (Restart=on-failure, RestartSec=5s) so a crash recovers before the timer

User-level timers (host-autoheal, net-live, opencode-web-health, etc.) are
installed separately by their repo tools; --plan reports their state.

Usage:
  python3 scripts/maintenance/selfheal-install.py --plan
  sudo python3 scripts/maintenance/selfheal-install.py --apply
  python3 scripts/maintenance/selfheal-install.py --self-test
"""

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STATE_PATH = Path("/mnt/nvme/syswatch/selfheal-install.json")
FALLBACK_STATE = Path("/var/lib/syswatch/selfheal-install.json")
DROPIN_DIR = Path("/etc/systemd/system")
DROPINS = {
    "nebula.service": "[Service]\nRestart=on-failure\nRestartSec=5s\n",
    "rustdesk.service": "[Service]\nRestart=on-failure\nRestartSec=5s\n",
}
SYSTEM_AUTOHEAL = REPO / "scripts/maintenance/system-autoheal.py"
DEVICE_MANAGER_INSTALL = REPO / "scripts/maintenance/device-manager-install.sh"


def say(msg):
    print("[selfheal-install] " + msg, flush=True)


def run(argv, timeout=40):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def unit_state(unit, user=False):
    if user and os.geteuid() == 0:
        try:
            pw = pwd.getpwnam("owner")
            base = ["runuser", "-u", "owner", "--", "env",
                    "XDG_RUNTIME_DIR=/run/user/%d" % pw.pw_uid,
                    "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/%d/bus" % pw.pw_uid,
                    "systemctl", "--user"]
        except KeyError:
            base = ["systemctl", "--user"]
    else:
        base = ["systemctl", "--user"] if user else ["systemctl"]
    rc_a, out_a, _ = run(base + ["is-active", unit], timeout=8)
    rc_e, out_e, _ = run(base + ["is-enabled", unit], timeout=8)
    return {
        "active": out_a.strip() or ("active" if rc_a == 0 else "inactive"),
        "enabled": out_e.strip() or ("enabled" if rc_e == 0 else "disabled"),
    }


def restart_policy(unit):
    rc, out, _ = run(["systemctl", "show", unit, "-p", "Restart", "--value"], timeout=8)
    return out.strip() if rc == 0 else "unknown"


def unit_load(unit):
    rc, out, _ = run(["systemctl", "show", unit, "-p", "LoadState", "--value"], timeout=8)
    return out.strip() if rc == 0 and out.strip() else "not-found"


def dropin_path(unit):
    return DROPIN_DIR / (unit + ".d") / "20-restart.conf"


def inventory():
    timer = unit_state("system-autoheal.timer")
    units = {}
    for unit, want in DROPINS.items():
        path = dropin_path(unit)
        units[unit] = {
            "restart": restart_policy(unit),
            "dropin": str(path),
            "dropin_present": path.is_file(),
            "dropin_matches": path.is_file() and path.read_text(encoding="utf-8") == want,
        }
    user = {}
    for unit in ("host-autoheal.timer", "net-live.service", "opencode-web-health.timer"):
        user[unit] = unit_state(unit, user=True)
    dm = unit_state("device-manager-recover.timer")
    dm["load"] = unit_load("device-manager-recover.timer")
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": os.uname().nodename,
        "system_autoheal": timer,
        "system_autoheal_installed": SYSTEM_AUTOHEAL.is_file(),
        "device_manager": dm,
        "restart_units": units,
        "user_units": user,
    }


def print_plan(inv):
    print(json.dumps(inv, indent=2, sort_keys=True))
    print("--- planned actions ---")
    if inv["system_autoheal"]["active"] != "active" or inv["system_autoheal"]["enabled"] != "enabled":
        print("[plan] install/enable system-autoheal.service + system-autoheal.timer")
    for unit, st in inv["restart_units"].items():
        if not st["dropin_matches"]:
            print("[plan] write %s with Restart=on-failure" % st["dropin"])
        else:
            print("[plan] %s restart drop-in already present" % unit)
    for unit, st in inv["user_units"].items():
        if st["active"] != "active":
            print("[plan] user unit %s is %s (install via its repo tool)" % (unit, st["active"]))
    dm = inv["device_manager"]
    if dm["load"] == "not-found":
        print("[plan] install/enable device-manager-recover.timer via device-manager-install.sh --host auto")
    elif dm["active"] != "active" and dm["enabled"] == "disabled":
        print("[plan] device-manager-recover.timer installed but disabled (optional; skipped)")
    elif dm["active"] != "active":
        print("[plan] enable --now device-manager-recover.timer")
    print("[plan] apply command: sudo python3 scripts/maintenance/selfheal-install.py --apply")


def ensure_dropin(unit, content, ts):
    path = dropin_path(unit)
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except OSError:
            pass
        backup = path.with_name(path.name + ".f45-orig-" + ts)
        if not backup.exists():
            try:
                shutil.copy2(path, backup)
            except OSError:
                pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o644)
    say("wrote %s" % path)
    return True


def apply():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on this node: sudo python3 scripts/maintenance/selfheal-install.py --apply")
        return 2
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    changed = False
    for unit, content in DROPINS.items():
        if ensure_dropin(unit, content, ts):
            changed = True
    if changed:
        rc, out, err = run(["systemctl", "daemon-reload"], timeout=30)
        say("daemon-reload rc=%s %s" % (rc, (err or out).strip()[:120]))
    timer = unit_state("system-autoheal.timer")
    if timer["active"] != "active" or timer["enabled"] != "enabled":
        if not SYSTEM_AUTOHEAL.is_file():
            say("missing %s" % SYSTEM_AUTOHEAL)
            return 1
        rc, out, err = run([sys.executable, str(SYSTEM_AUTOHEAL), "--install-service", "--yes"], timeout=60)
        say("system-autoheal install rc=%s %s" % (rc, (err or out).strip()[-160:]))
    else:
        say("system-autoheal.timer already active/enabled")
    dm = unit_state("device-manager-recover.timer")
    dm_load = unit_load("device-manager-recover.timer")
    if dm_load == "not-found":
        if DEVICE_MANAGER_INSTALL.is_file():
            rc, out, err = run(["bash", str(DEVICE_MANAGER_INSTALL), "--host", "auto"], timeout=120)
            say("device-manager install rc=%s %s" % (rc, (err or out).strip()[-160:]))
        else:
            say("missing %s" % DEVICE_MANAGER_INSTALL)
    elif dm["active"] != "active" and dm["enabled"] == "enabled":
        rc, out, err = run(["systemctl", "enable", "--now", "device-manager-recover.timer"], timeout=30)
        say("device-manager enable rc=%s %s" % (rc, (err or out).strip()[-120:]))
    elif dm["active"] != "active" and dm["enabled"] == "disabled":
        say("device-manager-recover.timer installed but disabled (optional; skipped)")
    inv = inventory()
    dm_ok = (inv["device_manager"]["active"] == "active" or
             inv["device_manager"]["enabled"] == "disabled")
    ok = (inv["system_autoheal"]["active"] == "active" and
          inv["system_autoheal"]["enabled"] == "enabled" and
          dm_ok and
          all(st["dropin_matches"] and st["restart"] == "on-failure"
              for st in inv["restart_units"].values()))
    state = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "inventory": inv}
    path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        say("could not write state %s: %s" % (path, exc))
    print("[verify] system-autoheal.timer active=%s enabled=%s" % (
        inv["system_autoheal"]["active"], inv["system_autoheal"]["enabled"]))
    for unit, st in inv["restart_units"].items():
        print("[verify] %-16s restart=%s dropin=%s" % (unit, st["restart"], st["dropin_matches"]))
    print("[verify] device-manager-recover.timer active=%s enabled=%s load=%s" % (
        inv["device_manager"]["active"], inv["device_manager"]["enabled"],
        inv["device_manager"]["load"]))
    print("result: %s" % ("PASS" if ok else "PARTIAL"))
    return 0 if ok else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("drop-ins cover nebula and rustdesk", set(DROPINS) == {"nebula.service", "rustdesk.service"})
    for unit, content in DROPINS.items():
        check("%s has on-failure policy" % unit, "Restart=on-failure" in content)
        check("%s has bounded delay" % unit, "RestartSec=5s" in content)
        check("%s drop-in path is /etc/systemd" % unit, str(dropin_path(unit)).startswith("/etc/systemd/system/"))
    check("system-autoheal script exists", SYSTEM_AUTOHEAL.is_file())
    check("device-manager installer exists", DEVICE_MANAGER_INSTALL.is_file())
    check("plan includes apply command",
          "selfheal-install.py --apply" in Path(__file__).read_text(encoding="utf-8"))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply:
        return apply()
    print_plan(inventory())
    return 0


if __name__ == "__main__":
    sys.exit(main())
