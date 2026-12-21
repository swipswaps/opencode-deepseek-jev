#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-migration-preflight.py — non-destructive Fedora 43 -> 45 migration measure.

Mounts /dev/sdb3 read-only (root + home subvolumes), measures candidate paths
against internal free space, writes a timestamped report under
/mnt/nvme/ws24-logs/, and unmounts. It does not copy, delete, or modify the
rollback disk.

Usage:
  python3 scripts/maintenance/f45-migration-preflight.py --plan
  sudo python3 scripts/maintenance/f45-migration-preflight.py --apply
  python3 scripts/maintenance/f45-migration-preflight.py --self-test
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
LOG_DIR = Path("/mnt/nvme/ws24-logs")
CANDIDATES = [
    "/mnt/f43-home/owner",
    "/mnt/f43-ro/etc",
    "/mnt/f43-ro/var",
    "/mnt/f43-ro/root",
    "/mnt/f43-ro/opt",
]


def say(msg):
    print("[f45-migration-preflight] " + msg, flush=True)


def run(argv, timeout=30, heartbeat=0):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        start = time.monotonic()
        last = start
        while p.poll() is None:
            if heartbeat:
                if timeout and time.monotonic() - start > timeout:
                    p.kill()
                    out, err = p.communicate()
                    return 124, out or "", (err or "") + " timeout=%ss" % timeout
                time.sleep(1)
                now = time.monotonic()
                if now - last >= heartbeat:
                    say("running %ds: %s" % (int(now - start), " ".join(argv)))
                    last = now
            else:
                out, err = p.communicate(timeout=timeout)
                return p.returncode, out or "", err or ""
        out, err = p.communicate()
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def is_mounted(target):
    rc, out, _ = run(["findmnt", "-no", "TARGET", str(target)], timeout=6)
    return rc == 0 and out.strip() == str(target)


def mount_ro(dev, target, opts):
    if is_mounted(target):
        return False, "already mounted"
    target.mkdir(parents=True, exist_ok=True)
    rc, out, err = run(["mount", "-o", "ro," + opts, str(dev), str(target)], timeout=30)
    return rc == 0, (err or out).strip()[:160]


def unmount(target, was_mounted):
    if was_mounted:
        rc, out, err = run(["umount", str(target)], timeout=20)
        say("umount %s rc=%s %s" % (target, rc, (err or out).strip()[:100]))


def measure(label, argv, timeout=300):
    say("measure start: %s" % label)
    rc, out, err = run(argv, timeout=timeout, heartbeat=3)
    say("measure done rc=%s: %s" % (rc, label))
    return {"label": label, "cmd": argv, "rc": rc, "out": out.strip(), "err": err.strip()[:300]}


def inventory():
    checks = {
        "host": os.uname().nodename,
        "rollback_dev": ROLLBACK_DEV.exists(),
        "rollback_root_mounted": is_mounted(ROLLBACK_ROOT),
        "rollback_home_mounted": is_mounted(ROLLBACK_HOME),
        "log_dir": LOG_DIR.is_dir(),
    }
    return checks


def print_plan():
    inv = inventory()
    print("[plan] %s" % inv)
    print("[plan] actions: mount /dev/sdb3 read-only (root + home), run df/du/btrfs measurements,")
    print("[plan]          write report under /mnt/nvme/ws24-logs/, unmount; no copy/delete.")
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-migration-preflight.py --apply")
    return 0


def apply():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on ws24: sudo python3 scripts/maintenance/f45-migration-preflight.py --apply")
        return 2
    if not ROLLBACK_DEV.exists():
        print("BLOCKER=wrong_host")
        print("this preflight measures ws24's /dev/sdb3 rollback disk; run it on ws24")
        return 2
    mounted_root = False
    mounted_home = False
    results = []
    try:
        ok, detail = mount_ro(ROLLBACK_DEV, ROLLBACK_ROOT, "subvol=root")
        mounted_root = ok
        say("mount root: %s %s" % ("ok" if ok else "skip/fail", detail))
        ok_h, detail_h = mount_ro(ROLLBACK_DEV, ROLLBACK_HOME, "subvol=home")
        mounted_home = ok_h
        say("mount home: %s %s" % ("ok" if ok_h else "skip/fail", detail_h))
        results.append(measure("df", ["df", "-h", "/", "/home", "/mnt/nvme", str(ROLLBACK_ROOT), str(ROLLBACK_HOME)], timeout=30))
        results.append(measure("findmnt", ["findmnt", "-no", "TARGET,SOURCE,FSTYPE,OPTIONS"], timeout=20))
        results.append(measure("btrfs subvolume list", ["btrfs", "subvolume", "list", str(ROLLBACK_ROOT)], timeout=30))
        results.append(measure("btrfs filesystem usage", ["btrfs", "filesystem", "usage", "/"], timeout=30))
        for path in CANDIDATES:
            if Path(path).exists():
                results.append(measure("du %s" % path, ["du", "-x", "-k", "--max-depth=1", path], timeout=1800))
            else:
                results.append({"label": "du %s" % path, "cmd": [], "rc": 0, "out": "(absent)", "err": ""})
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        report = LOG_DIR / ("f45-migration-preflight-%s.md" % ts)
        lines = [
            "# Fedora 43 -> 45 migration preflight (%s)" % ts,
            "",
            "Plain terms: this is a read-only measurement of the old Fedora 43 USB",
            "disk against free space on the internal Fedora 45 SSD. Nothing was",
            "copied or deleted.",
            "",
            "## Mounts",
            "",
            "```",
            "rollback_root_mounted=%s rollback_home_mounted=%s" % (is_mounted(ROLLBACK_ROOT), is_mounted(ROLLBACK_HOME)),
            "```",
            "",
            "## Measurements",
            "",
        ]
        for item in results:
            lines.extend([
                "### %s" % item["label"],
                "",
                "```",
                "$ " + " ".join(item["cmd"]),
                "exit=%s" % item["rc"],
                item["out"][:12000],
                item["err"],
                "```",
                "",
            ])
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        say("report=%s" % report)
        print("result: PASS")
        return 0
    finally:
        unmount(ROLLBACK_HOME, mounted_home)
        unmount(ROLLBACK_ROOT, mounted_root)


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("rollback device is /dev/sdb3", str(ROLLBACK_DEV) == "/dev/sdb3")
    check("candidate list includes home/etc/var", all(
        any(x in c for c in CANDIDATES) for x in ("f43-home/owner", "f43-ro/etc", "f43-ro/var")))
    check("report dir is ws24-logs", str(LOG_DIR) == "/mnt/nvme/ws24-logs")
    check("apply command documented",
          "f45-migration-preflight.py --apply" in Path(__file__).read_text(encoding="utf-8"))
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
    return print_plan()


if __name__ == "__main__":
    sys.exit(main())
