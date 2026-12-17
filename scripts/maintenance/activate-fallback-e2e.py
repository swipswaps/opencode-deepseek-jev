#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""activate-fallback-e2e.py — operator-run D activation + end-to-end test.

Run through the asciinema wrapper (one command, sudo prompts are interactive):
  python3 scripts/maintenance/run-recorded-operator.py --name fallback-e2e -- \
      python3 scripts/maintenance/activate-fallback-e2e.py

Steps:
  1. Activate mesh-fallback on ws24, Darkhouse, Lighthouse with --allow-open
     (A_PASS used open isolation).
  2. Wait for Darkhouse's spare rt73usb radio to start the bounded fallback AP.
  3. Simulate ws24 primary failure locally via /run/mesh-fallback-force-down;
     verify automatic join, static 10.42.77.124/24, ping host, TCP 22.
  4. Remove the trigger; verify client leaves, USB is parked, watchdog resumes,
     host AP remains ready.
  5. Refresh soak report/recovery status (C).
Pass leaves D enabled; failure removes the trigger and deactivates fallback.
"""

import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOG = REPO / "data/observability/fallback-e2e.log"
DH = "owner@10.100.0.25"
LH = "owner@10.100.0.1"
HOME = "/home/owner"
FORCE = "/run/mesh-fallback-force-down"
IFACE_JOIN = "wlp0s16f0u1"
IFACE_HOST = "wlp0s18u1u1"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[fallback-e2e] " + msg, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run(argv, timeout=120, capture=False):
    try:
        if capture:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = p.communicate(timeout=timeout)
            return p.returncode, out, err
        p = subprocess.Popen(argv)
        return p.wait(timeout=timeout), "", ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, "", str(exc)


def ssh(host, cmd, timeout=120, tty=False):
    args = ["ssh", "-o", "ConnectTimeout=6"]
    if tty:
        args += ["-t"]
    args += [host, cmd]
    return run(args, timeout=timeout, capture=not tty)


def local_nm():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                        "device", "status"], capture=True, timeout=15)
    rows = []
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split(":", 3)
        if len(parts) == 4 and parts[1] == "wifi":
            rows.append({"iface": parts[0], "state": parts[2], "connection": parts[3]})
    return rows


def local_ipv4(iface):
    rc, out, err = run(["ip", "-4", "-o", "addr", "show", "dev", iface], capture=True, timeout=10)
    for line in (out if rc == 0 else "").splitlines():
        if "inet " in line:
            return line.split("inet ", 1)[1].split()[0]
    return ""


def tcp_ok(host="10.42.77.1", port=22):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def host_ap_state():
    rc, out, err = ssh(DH, "nmcli -t -f NAME,TYPE,DEVICE connection show; iw dev %s info" % IFACE_HOST,
                       timeout=25)
    if rc != 0:
        return False, "ssh/query rc=%s %s" % (rc, (err or out).strip()[:140])
    prof = [l for l in out.splitlines() if l.startswith("mesh-direct-host-")]
    ap = "type AP" in out
    return bool(prof and ap), (prof[-1] if prof else "no profile") + ("/AP" if ap else "/not-AP")


def wait_host_ap(seconds=150):
    deadline = time.time() + seconds
    last = ""
    while time.time() < deadline:
        ok, detail = host_ap_state()
        if detail != last:
            log("host AP state: ok=%s %s" % (ok, detail))
            last = detail
        if ok:
            return True
        time.sleep(5)
    return False


def wait_client_join(seconds=100):
    deadline = time.time() + seconds
    last = ""
    while time.time() < deadline:
        rows = local_nm()
        row = next((r for r in rows if r["iface"] == IFACE_JOIN), None)
        addr = local_ipv4(IFACE_JOIN)
        joined = bool(row and row["state"].startswith("connected") and "mesh-direct-join" in row["connection"])
        ping_ok = False
        if joined and addr:
            rc, out, err = run(["ping", "-n", "-c", "3", "-W", "1", "-I", IFACE_JOIN, "10.42.77.1"],
                               timeout=15, capture=True)
            ping_ok = rc == 0 and "0% packet loss" in out.lower()
        detail = "iface=%s state=%s conn=%s addr=%s ping=%s tcp22=%s" % (
            IFACE_JOIN, (row or {}).get("state"), (row or {}).get("connection"), addr or "-",
            ping_ok, tcp_ok() if joined else False)
        if detail != last:
            log("client state: " + detail)
            last = detail
        if joined and addr.startswith("10.42.77.") and ping_ok and tcp_ok():
            return True, addr
        time.sleep(4)
    return False, ""


def wait_client_leave(seconds=80):
    deadline = time.time() + seconds
    last = ""
    while time.time() < deadline:
        rows = local_nm()
        row = next((r for r in rows if r["iface"] == IFACE_JOIN), None)
        rc, out, err = run(["systemctl", "is-active", "node-net-watchdog.timer"], capture=True, timeout=10)
        wd = out.strip() if rc == 0 else "unknown"
        rc2, out2, err2 = run(["nmcli", "-t", "-f", "NAME", "connection", "show"], capture=True, timeout=10)
        joins = [l for l in out2.splitlines() if l.startswith("mesh-direct-join-")]
        detail = "iface_state=%s conn=%s join_profiles=%s watchdog=%s" % (
            (row or {}).get("state"), (row or {}).get("connection"), joins, wd)
        if detail != last:
            log("leave state: " + detail)
            last = detail
        if row and row["state"].startswith("disconnected") and not joins and wd == "active":
            return True
        time.sleep(4)
    return False


def deactivate_all(reason):
    log("cleanup/deactivate: %s" % reason)
    run(["sudo", "rm", "-f", FORCE], timeout=20)
    run(["sudo", "python3", str(Path.home() / ".local/bin/mesh-fallback.py"), "--deactivate"], timeout=90)
    ssh(DH, "sudo python3 ~/.local/bin/mesh-fallback.py --deactivate", timeout=90, tty=True)
    ssh(LH, "sudo -n python3 ~/.local/bin/mesh-fallback.py --deactivate", timeout=60)


def rollout_watchdog():
    script = str(REPO / "scripts/maintenance/node-net-watchdog.py")
    log("rollout updated node-net-watchdog on all nodes")
    rc, out, err = run(["sudo", "python3", script, "--install-service"], timeout=180)
    log("watchdog ws24 rc=%s" % rc)
    if rc != 0:
        return False
    rc, out, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        script, DH + ":/tmp/node-net-watchdog.py"], timeout=45)
    log("watchdog Darkhouse scp rc=%s" % rc)
    if rc != 0:
        return False
    rc, out, err = ssh(DH, "sudo python3 /tmp/node-net-watchdog.py --install-service", timeout=180, tty=True)
    log("watchdog Darkhouse rc=%s" % rc)
    if rc != 0:
        return False
    rc, out, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        script, LH + ":/tmp/node-net-watchdog.py"], timeout=45)
    log("watchdog Lighthouse scp rc=%s" % rc)
    if rc != 0:
        return False
    rc, out, err = ssh(LH, "sudo -n python3 /tmp/node-net-watchdog.py --install-service", timeout=180)
    log("watchdog Lighthouse rc=%s" % rc)
    return rc == 0


def main():
    log("starting D activation + end-to-end validation (recorded run)")
    ok = False
    try:
        if not rollout_watchdog():
            log("D_FAIL: watchdog rollout failed")
            return 1
        rc, out, err = run(["sudo", "python3", str(Path.home() / ".local/bin/mesh-fallback.py"),
                            "--activate", "--allow-open"], timeout=120)
        log("activate ws24 rc=%s" % rc)
        if rc != 0:
            return 1
        rc, out, err = ssh(DH, "sudo python3 ~/.local/bin/mesh-fallback.py --activate --allow-open",
                           timeout=120, tty=True)
        log("activate Darkhouse rc=%s" % rc)
        if rc != 0:
            return 1
        rc, out, err = ssh(LH, "sudo -n python3 ~/.local/bin/mesh-fallback.py --activate --allow-open",
                           timeout=90)
        log("activate Lighthouse rc=%s" % rc)
        if rc != 0:
            return 1
        for label, cmd in (("ws24", ["systemctl", "is-active", "mesh-fallback.timer"]),
                           ("Darkhouse", None), ("Lighthouse", None)):
            if label == "ws24":
                rc, out, err = run(cmd, capture=True, timeout=15)
                log("mesh-fallback.timer %s=%s" % (label, out.strip()))
            else:
                host = DH if label == "Darkhouse" else LH
                rc, out, err = ssh(host, "systemctl is-active mesh-fallback.timer", timeout=20)
                log("mesh-fallback.timer %s=%s" % (label, out.strip()))
        if not wait_host_ap(150):
            log("D_FAIL: host fallback AP did not become active")
            return 1
        rc, out, err = run(["sudo", "touch", FORCE], timeout=20)
        if rc != 0:
            log("D_FAIL: could not create force-down trigger: %s" % (err or out).strip()[:160])
            return 1
        log("created %s to simulate ws24 primary failure" % FORCE)
        joined, addr = wait_client_join(110)
        if not joined:
            log("D_FAIL: ws24 did not join fallback on simulated primary failure")
            return 1
        log("D_JOIN_PASS addr=%s ping_host=True tcp22=True" % addr)
        rc, out, err = run(["systemctl", "list-timers", "--all", "--no-pager"], capture=True, timeout=15)
        exp = [l for l in out.splitlines() if "mesh-direct-expire-" in l]
        log("direct-link expire timer visible=%s" % bool(exp))
        rc, out, err = run(["sudo", "rm", "-f", FORCE], timeout=20)
        log("removed %s; waiting for client leave and watchdog resume" % FORCE)
        if not wait_client_leave(90):
            log("D_FAIL: ws24 did not leave/recover cleanly")
            return 1
        ok, detail = host_ap_state()
        log("after client leave host_ap_ready=%s %s" % (ok, detail))
        if not ok:
            log("D_FAIL: host fallback AP not ready after client leave")
            return 1
        rc, out, err = run(["python3", str(REPO / "scripts/maintenance/mesh-soak-report.py"), "--once"],
                           timeout=90, capture=True)
        log("soak refresh rc=%s" % rc)
        if rc == 0:
            for line in out.splitlines()[-9:]:
                print("  " + line, flush=True)
        rc2, out2, err2 = run(["bash", str(REPO / "scripts/recovery-status.sh"), "--write"],
                              timeout=45, capture=True)
        log("recovery-status refresh rc=%s" % rc2)
        log("D_E2E_PASS: fallback enabled, host AP ready, client join/leave verified, watchdog active")
        ok = True
        return 0
    finally:
        if not ok:
            try:
                if Path("/run/mesh-fallback-force-down").exists():
                    run(["sudo", "rm", "-f", FORCE], timeout=20)
                deactivate_all("e2e failed")
            except Exception as exc:
                log("cleanup error: %s" % str(exc)[:160])


if __name__ == "__main__":
    sys.exit(main())
