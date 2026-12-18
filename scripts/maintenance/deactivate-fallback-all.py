#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""deactivate-fallback-all.py — stop fallback/open AP and disable between incidents."""

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DH = "owner@10.100.0.25"
LH = "owner@10.100.0.1"
LOG = REPO / "data/observability/fallback-deactivate.log"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[deactivate] " + msg, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run(argv, timeout=120):
    p = subprocess.Popen(argv)
    try:
        return p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except Exception:
            pass
        return 124


def ssh(host, cmd, tty=False, timeout=120):
    args = ["ssh", "-o", "ConnectTimeout=6"]
    if tty:
        args.append("-t")
    args += [host, cmd]
    return run(args, timeout=timeout)


def ssh_capture(host, cmd, timeout=20):
    p = subprocess.Popen(["ssh", "-o", "ConnectTimeout=6", host, cmd],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        return 124, "timeout"
    return p.returncode, out


def main(argv=None):
    only_lh = "--lighthouse-only" in (argv or sys.argv[1:])
    ok = True
    if not only_lh:
        rc = run(["sudo", "python3", str(Path.home() / ".local/bin/mesh-fallback.py"), "--deactivate"], timeout=120)
        log("ws24 deactivate rc=%s" % rc)
        ok = ok and rc == 0
        rc = ssh(DH, "sudo python3 ~/.local/bin/mesh-fallback.py --deactivate", tty=True, timeout=120)
        log("Darkhouse deactivate rc=%s" % rc)
        ok = ok and rc == 0
    rc = ssh(LH, "sudo -n python3 ~/.local/bin/mesh-fallback.py --deactivate", timeout=90)
    log("Lighthouse deactivate rc=%s" % rc)
    ok = ok and rc == 0
    time.sleep(2)
    for label, host in (("ws24", None), ("Lighthouse", LH), ("Darkhouse", DH)):
        if host is None:
            p = subprocess.Popen(["systemctl", "is-active", "mesh-fallback.timer"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = p.communicate(timeout=15)
            log("%s fallback timer=%s" % (label, out.strip()))
        else:
            code, text = ssh_capture(host, "systemctl is-active mesh-fallback.timer")
            log("%s fallback timer=%s" % (label, text.strip()))
    log("RESULT=%s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
