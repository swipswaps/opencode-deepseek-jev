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
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def tool(name):
    local = HERE / name
    return local if local.is_file() else REPO / "scripts/maintenance" / name


BC = tool("wifi-backchannel.py")
WD = tool("node-net-watchdog.py")
USB = tool("wifi-usb-recover.sh")
SSID = "opencode-backchannel"
ADDRESS = "10.42.78.124/24"
CHANNEL = "6"


def resolve_home(sudo_user, lookup, fallback):
    if sudo_user and sudo_user != "root":
        home = lookup(sudo_user)
        if home:
            return Path(home)
    return Path(fallback)


def owner_home():
    def lookup(name):
        try:
            import pwd
            return pwd.getpwnam(name).pw_dir
        except (KeyError, OSError):
            return ""
    return resolve_home(os.environ.get("SUDO_USER") or "", lookup, str(Path.home()))


def psk_path():
    return owner_home() / ".config/wifi-backchannel.psk"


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


def parse_defaults(text):
    rows = []
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts or parts[0] != "default":
            continue
        iface = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
        metric = 0
        if "metric" in parts and parts.index("metric") + 1 < len(parts):
            try:
                metric = int(parts[parts.index("metric") + 1])
            except ValueError:
                metric = 0
        if iface:
            rows.append({"iface": iface, "gw": gw, "metric": metric})
    rows.sort(key=lambda r: r["metric"])
    return rows


def default_rows():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    return parse_defaults(out) if rc == 0 else []


def default_route():
    rows = default_rows()
    return (rows[0]["iface"], rows[0]["gw"]) if rows else ("", "")


def parse_iface_addr(text):
    for line in (text or "").splitlines():
        parts = line.split()
        if "inet" in parts and parts.index("inet") + 1 < len(parts):
            return parts[parts.index("inet") + 1].split("/")[0]
    return ""


def iface_addr(iface):
    rc, out, err = run(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=5)
    return parse_iface_addr(out) if rc == 0 else ""


def gateway_ok(iface, gw):
    if not iface or not gw:
        return False
    bind = iface_addr(iface) or iface
    rc, out, err = run(["ping", "-n", "-c", "2", "-i", "0.2", "-W", "1", "-I", bind, gw], timeout=8)
    return rc == 0


def pick_primary(rows, joined_state, override=""):
    if override:
        for row in rows:
            if row["iface"] == override:
                return override, row["gw"], "override"
        return override, "", "override"
    if joined_state and joined_state.get("primary_if"):
        return joined_state["primary_if"], joined_state.get("primary_gw") or "", "backchannel-state"
    if rows:
        return rows[0]["iface"], rows[0]["gw"], "default-route"
    return "", "", "unknown"


def recovered_now(primary_iface):
    iface, gw = default_route()
    if primary_iface:
        return iface == primary_iface and gateway_ok(iface, gw)
    return bool(iface) and gateway_ok(iface, gw)


def probe_state(rows, client, override, ping):
    iface, gw, source = pick_primary(rows, client, override)
    joined = bool(client)
    if joined and iface and iface == client.get("iface"):
        iface, gw, source = "", "", "backchannel-only"
    up = bool(iface) and bool(gw) and ping(iface, gw)
    return {"iface": iface, "gw": gw, "up": up, "source": source, "joined": joined}


def probe(primary_iface=""):
    doc = probe_state(default_rows(), bc_status().get("client_state") or {}, primary_iface, gateway_ok)
    doc["addr"] = iface_addr(doc["iface"]) if doc["iface"] else ""
    print(json.dumps(doc, sort_keys=True))
    return 0 if doc["up"] else 1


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
    script = HERE / "ledger.py"
    if not script.is_file():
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

    rows = parse_defaults("default via 192.168.4.1 dev wlp0s16f0u2 metric 100\n"
                          "default via 192.168.4.1 dev wlp5s0 metric 50\n")
    check("parse default routes ordered",
          [(r["iface"], r["metric"]) for r in rows] == [("wlp5s0", 50), ("wlp0s16f0u2", 100)])
    check("parse no default", parse_defaults("192.168.4.0/24 dev wlp5s0\n") == [])
    check("parse iface address",
          parse_iface_addr("3: wlp5s0    inet 192.168.4.21/22 brd 192.168.7.255 scope global") == "192.168.4.21")
    check("pick primary lowest metric", pick_primary(rows, {}) == ("wlp5s0", "192.168.4.1", "default-route"))
    check("pick primary from backchannel state",
          pick_primary(rows, {"primary_if": "wlpX", "primary_gw": "g"}) == ("wlpX", "g", "backchannel-state"))
    check("pick primary override", pick_primary(rows, {"primary_if": "wlpX"}, "wlpY")[0] == "wlpY")
    check("pick primary override keeps gateway",
          pick_primary(rows, {}, "wlp5s0") == ("wlp5s0", "192.168.4.1", "override"))
    check("owner home under sudo", resolve_home("owner", lambda n: "/home/owner", "/root") == Path("/home/owner"))
    check("owner home for root", resolve_home("root", lambda n: "/home/root", "/root") == Path("/root"))
    check("owner home fallback", resolve_home("", lambda n: "", "/root") == Path("/root"))
    names = [s[0] for s in ladder("wlp5s0", True)]
    check("ladder order usb", names == ["nmcli-connect", "watchdog-recover", "usb-recover", "rfkill-unblock"])
    names = [s[0] for s in ladder("", False)]
    check("ladder without primary", names == ["watchdog-recover", "rfkill-unblock"])
    doc = probe_state(rows, {}, "", lambda i, g: True)
    check("probe up via lowest metric", doc["up"] and doc["iface"] == "wlp5s0" and doc["source"] == "default-route")
    doc = probe_state(rows, {}, "", lambda i, g: False)
    check("probe down when ping fails", not doc["up"])
    doc = probe_state([], {"iface": "wlp0s16f0u2", "primary_if": "wlp0s16f0u2"}, "", lambda i, g: True)
    check("probe backchannel-only", not doc["up"] and doc["source"] == "backchannel-only" and doc["joined"])
    print("backchannel-failover: self-test " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--simulate-primary-down", action="store_true")
    ap.add_argument("--primary-iface", default="")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.probe:
        return probe(args.primary_iface)
    if not args.plan and not args.apply:
        args.plan = True
    if args.simulate_primary_down and args.apply and not args.dry_run:
        say("refusing --simulate-primary-down with a real --apply")
        return 2

    st = bc_status()
    client = st.get("client_state") or {}
    joined = bool(client)
    iface, gw, source = pick_primary(default_rows(), client, args.primary_iface)
    if joined and iface and iface == client.get("iface"):
        iface, gw, source = "", "", "backchannel-only"
    up = bool(iface) and gateway_ok(iface, gw)
    if args.simulate_primary_down:
        up, reason = False, " (simulated, source=%s)" % source
    else:
        reason = " (source=%s)" % source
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
        psk = psk_path()
        if not psk.is_file():
            say("BLOCKED: missing %s (run the backchannel e2e once to create keys)" % psk)
            return 1
        rc, out, err = run([sys.executable, BC, "--join", "--iface", spare, "--ssid", SSID,
                            "--address", ADDRESS, "--channel", CHANNEL,
                            "--wifi-psk-file", psk, "--allow-open-link"], timeout=150)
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
            if recovered_now(iface):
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
