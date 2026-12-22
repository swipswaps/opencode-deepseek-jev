#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""backchannel-failover.py - keep a path via the spare-radio backchannel, then recover the primary.

When the primary IPv4 path is dead (no default route or gateway unreachable),
join the encrypted backchannel on a spare Wi-Fi radio, run a bounded and
reversible recovery ladder on the primary, and leave the backchannel once the
primary answers again. If recovery fails the backchannel stays up as the path.

Usage:
  python3 scripts/maintenance/backchannel-failover.py --plan
  python3 scripts/maintenance/backchannel-failover.py --plan --simulate-primary-down
  python3 scripts/maintenance/backchannel-failover.py --apply --dry-run
  sudo python3 scripts/maintenance/backchannel-failover.py --apply
  python3 scripts/maintenance/backchannel-failover.py --self-test

Exit: 0 primary healthy or recovered, 3 failover active (backchannel is the
path), 1 failed (no path), 2 usage.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BC = REPO / "scripts/maintenance/wifi-backchannel.py"
WD = REPO / "scripts/maintenance/node-net-watchdog.py"
USB = REPO / "scripts/maintenance/wifi-usb-recover.sh"
PSK = Path.home() / ".config/wifi-backchannel.psk"
SSID = "opencode-backchannel"
ADDRESS = "10.42.78.124/24"
CHANNEL = "6"


def run(argv, timeout=60, capture=True):
    try:
        p = subprocess.Popen([str(a) for a in argv], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, "", type(exc).__name__ + ": " + str(exc)


def say(msg):
    print("[failover] " + msg, flush=True)


def parse_default(text):
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts or parts[0] != "default":
            continue
        iface = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
        if iface:
            return iface, gw
    return "", ""


def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    return parse_default(out) if rc == 0 else ("", "")


def gateway_ok(iface, gw):
    if not iface or not gw:
        return False
    rc, out, err = run(["ping", "-n", "-c", "2", "-i", "0.2", "-W", "1", "-I", iface, gw], timeout=8)
    return rc == 0


def primary_ok():
    iface, gw = default_route()
    return iface, gw, bool(iface) and gateway_ok(iface, gw)


def spare_iface():
    rc, out, err = run([sys.executable, BC, "--spare-iface"], timeout=15)
    name = (out or "").strip().splitlines()[-1].split()[-1] if rc == 0 and (out or "").strip() else ""
    return name if name and Path("/sys/class/net/%s/wireless" % name).is_dir() else ""


def bc_status():
    rc, out, err = run([sys.executable, BC, "--status"], timeout=15)
    try:
        return json.loads(out) if rc == 0 else {}
    except ValueError:
        return {}


def is_usb(iface):
    try:
        return "usb" in os.path.realpath("/sys/class/net/%s/device" % iface)
    except OSError:
        return False


def ladder(iface, usb):
    steps = []
    if iface:
        steps.append(("nmcli-connect", ["nmcli", "device", "connect", iface], 30))
    steps.append(("watchdog-recover", [sys.executable, WD, "--once", "--recover"], 180))
    if usb:
        steps.append(("usb-recover", ["bash", USB, "--recover"], 180))
    steps.append(("rfkill-unblock", ["rfkill", "unblock", "wifi"], 15))
    return steps


def ledger(resource, verdict, detail):
    script = REPO / "scripts/ledger.py"
    if not script.is_file():
        return
    try:
        run([sys.executable, script, "record", "--type", "RECOVERY", "--actor", "backchannel-failover",
             "--tool", "backchannel-failover", "--resource", resource, "--verdict", verdict,
             "--detail", detail[:300], "--source", "backchannel-failover",
             "--key", "failover-%s-%s" % (resource, int(time.time()))], timeout=15)
    except Exception:
        return


def show_plan(iface, gw, up, spare, joined, reason):
    say("primary iface=%s gw=%s state=%s%s" % (iface or "-", gw or "-", "up" if up else "down", reason))
    say("spare radio=%s backchannel=%s" % (spare or "none", "joined" if joined else "not joined"))
    if up:
        say("plan: PRIMARY_OK - leave the backchannel if joined; no recovery needed")
        return
    if not spare:
        say("plan: BLOCKED - no spare Wi-Fi radio (connect one or pass --ws24-iface to the e2e)")
        return
    if not joined:
        say("plan: join %s on %s (%s)" % (SSID, spare, ADDRESS))
    for name, argv, timeout in ladder(iface, is_usb(iface)):
        say("plan: %-18s %s" % (name, " ".join(str(a) for a in argv)))
    say("plan: after each step re-probe the gateway; on success leave the backchannel, else keep it")


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("parse default route", parse_default(
        "default via 192.168.4.1 dev wlp5s0 proto dhcp metric 50\n") == ("wlp5s0", "192.168.4.1"))
    check("parse no default", parse_default("192.168.4.0/24 dev wlp5s0\n") == ("", ""))
    names = [s[0] for s in ladder("wlp5s0", True)]
    check("ladder order usb", names == ["nmcli-connect", "watchdog-recover", "usb-recover", "rfkill-unblock"])
    names = [s[0] for s in ladder("", False)]
    check("ladder without primary", names == ["watchdog-recover", "rfkill-unblock"])
    print("backchannel-failover: self-test " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--simulate-primary-down", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.plan and not args.apply:
        args.plan = True
    if args.simulate_primary_down and args.apply and not args.dry_run:
        say("refusing --simulate-primary-down with a real --apply")
        return 2

    iface, gw, up = primary_ok()
    if args.simulate_primary_down:
        up, reason = False, " (simulated)"
    else:
        reason = ""
    st = bc_status()
    joined = bool(st.get("client_state"))
    spare = spare_iface()
    show_plan(iface, gw, up, spare, joined, reason)
    if args.plan:
        return 0

    if args.dry_run:
        say("dry-run: no command executed")
        return 0
    if os.geteuid() != 0:
        say("--apply needs root (join/leave and the recovery ladder)")
        return 2
    if up:
        if joined:
            rc, out, err = run([sys.executable, BC, "--leave"], timeout=30)
            say("leave backchannel rc=%s" % rc)
        return 0
    if not spare:
        say("BLOCKED: no spare Wi-Fi radio")
        return 1
    if not joined:
        if not PSK.is_file():
            say("BLOCKED: missing %s (run the backchannel e2e once to create keys)" % PSK)
            return 1
        rc, out, err = run([sys.executable, BC, "--join", "--iface", spare, "--ssid", SSID,
                            "--address", ADDRESS, "--channel", CHANNEL,
                            "--wifi-psk-file", PSK, "--allow-open-link"], timeout=150)
        say("backchannel join rc=%s %s" % (rc, (err or out).strip().splitlines()[-1][:160] if (err or out).strip() else ""))
        ledger("backchannel/join", "ok" if rc == 0 else "fail", "iface=" + spare)
        if rc != 0:
            return 1
    recovered = False
    for name, argv, timeout in ladder(iface, is_usb(iface)):
        rc, out, err = run(argv, timeout=timeout)
        say("%-18s rc=%s" % (name, rc))
        ledger("primary/" + name, "ok" if rc == 0 else "fail", "rc=%s" % rc)
        for _ in range(3):
            if gateway_ok(*default_route()):
                recovered = True
                break
            time.sleep(2)
        if recovered:
            break
    if recovered:
        run([sys.executable, BC, "--leave"], timeout=30)
        say("RECOVERED: primary gateway answers; backchannel left")
        return 0
    say("FAILOVER_ACTIVE: keeping the backchannel path; primary not recovered")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
