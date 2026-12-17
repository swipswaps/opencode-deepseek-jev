#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""wan-mtu-audit.py — per-node gateway/WAN DF-MTU verification.

Runs unprivileged PMTU probes on the local node and mesh peers:
  gateway 192.168.4.1 and WAN 1.1.1.1 with ping -M do at 1500..1280 bytes.
Writes sanitized evidence to data/observability/wan-mtu.json, installs a
5-minute user timer, and surfaces any sub-1500 path MTU for the recovery panel.

Usage:
  python3 scripts/maintenance/wan-mtu-audit.py --once [--json] [--no-write]
  python3 scripts/maintenance/wan-mtu-audit.py --status [--json]
  python3 scripts/maintenance/wan-mtu-audit.py --install-user-timer
  python3 scripts/maintenance/wan-mtu-audit.py --self-test
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT_PATH = REPO / "data/observability/wan-mtu.json"
DEFAULT_PEERS = [
    {"name": "Lighthouse", "mesh_ip": "10.100.0.1", "user": "owner"},
    {"name": "Darkhouse", "mesh_ip": "10.100.0.25", "user": "owner"},
]
SIZES = [1500, 1492, 1476, 1460, 1450, 1420, 1400, 1360, 1280]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]
PROBE_SNIPPET = r'''
import json, os, subprocess, socket
from pathlib import Path

def run(argv, timeout=8):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try: p.kill()
            except Exception: pass
        return 124, "", str(exc)

def ping_df(iface, target, mtu):
    argv = ["ping", "-n", "-M", "do", "-s", str(mtu - 28), "-c", "3", "-i", "0.2", "-W", "1"]
    if iface:
        argv += ["-I", iface]
    argv.append(target)
    rc, out, err = run(argv, timeout=8)
    blob = ((out or "") + "\n" + (err or "")).lower()
    if "frag needed" in blob or "message too long" in blob or "packet too big" in blob:
        return "too_big"
    if "0% packet loss" in blob and "bytes from" in blob:
        return "ok"
    if "100% packet loss" in blob:
        return "no_reply"
    return "fail" if rc else "unknown"

def probe(iface, target):
    tests = {}
    for mtu in (1500, 1492, 1476, 1460, 1450, 1420, 1400, 1360, 1280):
        r = "unknown"
        for attempt in range(4):
            r = ping_df(iface, target, mtu)
            if r == "ok":
                tests[str(mtu)] = r
                return {"ok": True, "mtu": mtu, "tests": tests}
        tests[str(mtu)] = r
        if r != "too_big":
            # Packet loss/timeouts are inconclusive, not an MTU ceiling.
            return {"ok": False, "mtu": 0, "tests": tests,
                    "reason": "inconclusive packet loss at %d (not too_big)" % mtu}
    return {"ok": False, "mtu": 0, "tests": tests, "reason": "no successful DF size"}

def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=4)
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split()
        if "dev" not in parts:
            continue
        dev = parts[parts.index("dev") + 1] if parts.index("dev") + 1 < len(parts) else ""
        gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
        if dev:
            return dev, gw
    return "", ""

iface, gw = default_route()
doc = {"host": os.uname().nodename, "iface": iface, "gateway_ip": gw,
       "interface_mtu": None, "gateway": {"ok": False, "mtu": 0}, "wan": {"ok": False, "mtu": 0}}
if iface:
    try:
        doc["interface_mtu"] = int((Path("/sys/class/net") / iface / "mtu").read_text().strip())
    except (OSError, ValueError):
        pass
if gw:
    doc["gateway"] = probe(iface, gw)
doc["wan"] = probe(iface, "1.1.1.1")
print(json.dumps(doc, sort_keys=True))
'''


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[wan-mtu] " + msg, flush=True)


def run(argv, timeout=25, input_text=None):
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(input=input_text, timeout=timeout)
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def local_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=4)
    if rc != 0:
        return ""
    for tok in out.split():
        if tok.startswith("10.100.0.") and "/" in tok:
            return tok.split("/", 1)[0]
    return ""


def load_peers():
    path = Path("/mnt/nvme/syswatch/topology-peers.json")
    peers = []
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(doc, list):
                peers = [p for p in doc if isinstance(p, dict) and p.get("mesh_ip") and not p.get("planned")]
        except (OSError, ValueError):
            peers = []
    if not peers:
        peers = list(DEFAULT_PEERS)
    local_ip = local_mesh_ip()
    out = []
    seen = set()
    for p in peers:
        ip = str(p.get("mesh_ip", "")).strip()
        if not ip or ip == local_ip or ip in seen:
            continue
        seen.add(ip)
        out.append({"name": str(p.get("name") or ip), "mesh_ip": ip,
                    "user": str(p.get("user") or "owner")})
    return out


def parse_probe_output(out):
    for line in reversed((out or "").splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return json.loads(s)
            except ValueError:
                continue
    return None


def probe_local():
    rc, out, err = run(["python3", "-"], timeout=35, input_text=PROBE_SNIPPET)
    doc = parse_probe_output(out)
    if not doc:
        return {"host": os.uname().nodename, "error": (err or out).strip()[-160:] or ("rc=%d" % rc)}
    return doc


def probe_remote(peer):
    target = "%s@%s" % (peer["user"], peer["mesh_ip"])
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, "python3 -"], timeout=35, input_text=PROBE_SNIPPET)
    doc = parse_probe_output(out)
    if not doc:
        return {"host": peer["name"], "mesh_ip": peer["mesh_ip"],
                "error": (err or out).strip()[-160:] or ("ssh rc=%d" % rc)}
    doc["mesh_ip"] = peer["mesh_ip"]
    doc["name"] = peer["name"]
    return doc


def summarize(doc):
    issues = []
    for n in doc.get("nodes", []):
        name = n.get("name") or n.get("mesh_ip") or n.get("host") or "?"
        if n.get("error"):
            issues.append("%s unreachable/error: %s" % (name, n["error"]))
            continue
        gw = n.get("gateway") or {}
        wan = n.get("wan") or {}
        # WAN 1.1.1.1 is authoritative when it responds; a sub-1500 gateway reading
        # can be a transient loss on a high-retry Wi-Fi link even though WAN 1500 works.
        if wan.get("ok") and int(wan.get("mtu") or 0) < 1500:
            issues.append("%s WAN path MTU %s < 1500" % (name, wan.get("mtu")))
        elif (not wan.get("ok")) and gw.get("ok") and int(gw.get("mtu") or 0) < 1500:
            issues.append("%s gateway path MTU %s < 1500 (WAN probe inconclusive)" % (name, gw.get("mtu")))
    return issues


def collect(write=True):
    local = probe_local()
    local["name"] = "ws24"
    local["local"] = True
    nodes = [local]
    for peer in load_peers():
        nodes.append(probe_remote(peer))
    doc = {"ts": now_iso(), "ts_ms": int(time.time() * 1000),
           "source": "wan-mtu-audit.py", "nodes": nodes}
    doc["issues"] = summarize(doc)
    doc["ok"] = not doc["issues"]
    if write:
        OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, OUT_PATH)
    return doc


def print_summary(doc):
    print("wan-mtu ts=%s ok=%s issues=%s" % (doc.get("ts"), doc.get("ok"), len(doc.get("issues") or [])))
    for n in doc.get("nodes", []):
        if n.get("error"):
            print("  %-12s ERROR %s" % (n.get("name") or n.get("host"), n["error"]))
            continue
        gw = n.get("gateway") or {}
        wan = n.get("wan") or {}
        print("  %-12s iface=%-10s if_mtu=%-5s gateway=%s/%s wan=%s/%s" % (
            n.get("name") or n.get("host"), n.get("iface") or "-", n.get("interface_mtu"),
            gw.get("mtu"), "ok" if gw.get("ok") else "fail/blocked",
            wan.get("mtu"), "ok" if wan.get("ok") else "fail/blocked"))
    for i in doc.get("issues") or []:
        print("  ISSUE " + i)


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    service = (
        "[Unit]\nDescription=Per-node gateway/WAN DF-MTU audit\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nTimeoutStartSec=60\n\n[Install]\nWantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\nDescription=Refresh gateway/WAN MTU audit every 5 minutes\n\n"
        "[Timer]\nOnBootSec=90s\nOnUnitActiveSec=300s\nAccuracySec=10s\n"
        "Unit=wan-mtu-audit.service\n\n[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "wan-mtu-audit.service").write_text(service, encoding="utf-8")
    (unit_dir / "wan-mtu-audit.timer").write_text(timer, encoding="utf-8")
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "wan-mtu-audit.timer"],
                 ["--user", "start", "wan-mtu-audit.service"]):
        rc, out, err = run(["systemctl"] + args, timeout=30)
        if rc != 0:
            say("timer step failed %s: %s" % (" ".join(args), (err or out).strip()[:160]))
            return 1
    say("installed user timer wan-mtu-audit.timer (5m)")
    return 0


def parse_ping_state(out, err, rc):
    blob = ((out or "") + "\n" + (err or "")).lower()
    if any(x in blob for x in ("frag needed", "message too long", "packet too big")):
        return "too_big"
    if "0% packet loss" in blob and "bytes from" in blob:
        return "ok"
    if "100% packet loss" in blob:
        return "no_reply"
    return "fail" if rc else "unknown"


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("DF success parse", parse_ping_state("3 packets, 0% packet loss\n64 bytes from 1.1.1.1", "", 0) == "ok")
    check("DF too-big parse", parse_ping_state("", "ping: local error: message too long, mtu=1400", 1) == "too_big")
    check("DF no-reply parse", parse_ping_state("3 packets transmitted, 0 received, 100% packet loss", "", 1) == "no_reply")
    issues = summarize({"nodes": [{"name": "x", "gateway": {"ok": True, "mtu": 1400},
                                   "wan": {"ok": True, "mtu": 1400}}]})
    check("sub-1500 WAN flagged", len(issues) == 1 and "1400" in issues[0])
    issues_gw_loss = summarize({"nodes": [{"name": "x", "gateway": {"ok": True, "mtu": 1492},
                                           "wan": {"ok": True, "mtu": 1500}}]})
    check("gateway Wi-Fi loss ignored when WAN 1500 ok", not issues_gw_loss)
    issues2 = summarize({"nodes": [{"name": "x", "gateway": {"ok": True, "mtu": 1500},
                                    "wan": {"ok": True, "mtu": 1500}}]})
    check("1500 clean", not issues2)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--install-user-timer", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--self-test", action="store_true")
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
            print_summary(doc)
        return 0
    doc = collect(write=not args.no_write)
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print_summary(doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
