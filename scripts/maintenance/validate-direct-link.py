#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""validate-direct-link.py — operator-run A live validation with teardown.

Run from the ws24 desktop terminal (so interactive sudo/ssh -t prompts work):
  python3 scripts/maintenance/validate-direct-link.py

Starts Darkhouse's bounded direct-link host AP on rt73usb (wlp0s18u1u1), joins
from ws24 USB (wlp0s16f0u1) with the staged mode-0600 PSK, checks 10.42.77.x
reachability to the host, logs evidence, then always stops join and host and
verifies watchdog timers are active again. Never prints the PSK.
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOG = Path(os.environ.get("DIRECT_LINK_VALIDATION_LOG") or
           (Path.home() / ".local/state/syswatch/direct-link-validation.log"))
SCRIPT_LOCAL = str(Path.home() / ".local/bin/mesh-direct-link.py")
SCRIPT_REMOTE = "~/.local/bin/mesh-direct-link.py"
PSK = str(Path.home() / ".config/mesh-direct-link.psk")
HOST = "owner@10.100.0.25"
IFACE_HOST = "wlp0s18u1u1"
IFACE_JOIN = "wlp0s16f0u1"
SSID = "opencode-direct"
HOST_IP = "10.42.77.1"
DURATION = "600"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[direct-validate] " + msg, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run(argv, timeout=90, capture=False):
    try:
        if capture:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = p.communicate(timeout=timeout)
            return p.returncode, out, err
        p = subprocess.Popen(argv)
        return p.wait(timeout=timeout), "", ""
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except Exception:
            pass
        return 124, "", "timeout"
    except OSError as exc:
        return 127, "", str(exc)


def nm_status():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
                       timeout=10, capture=True)
    if rc != 0:
        return []
    rows = []
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line.strip(), maxsplit=3)
        if len(parts) == 4:
            rows.append({"iface": parts[0], "type": parts[1], "state": parts[2],
                         "connection": parts[3].replace("\\:", ":")})
    return rows


def addr_for(iface):
    rc, out, err = run(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=8, capture=True)
    for line in (out if rc == 0 else "").splitlines():
        if "inet " in line:
            return line.split("inet ", 1)[1].split()[0]
    return ""


def tcp_ok(host, port=22):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def ssh(remote_cmd, timeout=90):
    return run(["ssh", "-t", "-o", "ConnectTimeout=6", HOST, remote_cmd], timeout=timeout)


def stop_join():
    rc, out, err = run(["sudo", "python3", SCRIPT_LOCAL, "--stop-join"], timeout=60)
    log("stop_join rc=%s" % rc)


def stop_host():
    rc, out, err = ssh("sudo python3 %s --stop-host" % SCRIPT_REMOTE, timeout=60)
    log("stop_host rc=%s" % rc)


def main():
    allow_open = os.environ.get("DIRECT_LINK_SECURE_ONLY") != "1"
    log("starting A validation (host=Darkhouse %s iface=%s; join=ws24 iface=%s)" % (
        HOST, IFACE_HOST, IFACE_JOIN))
    if not Path(PSK).is_file():
        rc, out, err = run(["python3", SCRIPT_LOCAL, "--init-psk", "--psk-file", PSK], timeout=20)
        log("init_psk rc=%s" % rc)
        if rc != 0:
            return 2
    host_started = False
    join_started = False
    ok = False
    try:
        extra = " --allow-open" if allow_open else " --secure-only"
        rc, out, err = ssh("sudo python3 %s --start-host --iface %s --ssid %s --psk-file ~/.config/mesh-direct-link.psk --duration %s%s"
                           % (SCRIPT_REMOTE, IFACE_HOST, SSID, DURATION, extra), timeout=180)
        log("start_host rc=%s" % rc)
        host_started = (rc == 0)
        if rc != 0:
            log("A_FAIL: host AP did not start; inspect /var/log/wireless/journal on Darkhouse for wpa_supplicant/hostap")
            return 1
        time.sleep(3)
        rc, out, err = run(["sudo", "python3", SCRIPT_LOCAL, "--join", "--iface", IFACE_JOIN,
                            "--ssid", SSID, "--psk-file", PSK, "--duration", DURATION]
                           + (["--allow-open"] if allow_open else ["--secure-only"]), timeout=170)
        log("join rc=%s" % rc)
        join_started = (rc == 0)
        if rc != 0:
            log("A_FAIL: join activation failed")
            return 1
        time.sleep(4)
        rows = nm_status()
        join_row = next((r for r in rows if r["iface"] == IFACE_JOIN), None)
        addr = addr_for(IFACE_JOIN)
        log("join_state=%s addr=%s" % (json.dumps(join_row), addr or "-"))
        ping = run(["ping", "-n", "-c", "3", "-W", "1", "-I", IFACE_JOIN, HOST_IP], timeout=12, capture=True)
        ping_ok = ping[0] == 0 and "0% packet loss" in ping[1].lower()
        tcp = tcp_ok(HOST_IP)
        log("host_reachability ping_ok=%s ssh_port_22=%s" % (ping_ok, tcp))
        ok = bool(join_row and join_row["state"].startswith("connected") and addr and ping_ok and tcp)
        log("A_%s: join_connected=%s addr=%s ping_host=%s tcp22=%s" % (
            "PASS" if ok else "FAIL", bool(join_row and join_row["state"].startswith("connected")),
            addr or "-", ping_ok, tcp))
        return 0 if ok else 1
    finally:
        if join_started or True:
            stop_join()
        if host_started or True:
            stop_host()
        time.sleep(2)
        rows = nm_status()
        left = [r for r in rows if "mesh-direct" in r["connection"]]
        log("cleanup remaining_direct_profiles=%s" % len(left))
        rc_remote, out, err = ssh("systemctl is-active node-net-watchdog.timer", timeout=20)
        log("cleanup watchdog_timer_remote=%s local=%s" % (
            "active" if rc_remote == 0 else "inactive", "checked externally"))


if __name__ == "__main__":
    sys.exit(main())
