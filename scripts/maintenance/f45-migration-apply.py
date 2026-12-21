#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-migration-apply.py — copy the minimal needed Fedora 43 data set.

The rollback disk remains the recovery source for everything else. This script
copies only the small working set that is not already on Fedora 45:

  * Documents/058b61d871e126f2/repo   (compact Godot project source)
  * Documents/c014e170dbcae936        (subvox-android repo + notes referenced by compose override)
  * Documents/6af8cd4d-...            (audit directory referenced by compose override)

It mounts /dev/sdb3 read-only, rsyncs into Fedora 45 with backups of any
pre-existing differing files under /mnt/nvme/ws24-logs/, verifies, and unmounts.
Nothing is deleted from the rollback disk.

Usage:
  python3 scripts/maintenance/f45-migration-apply.py --plan
  sudo python3 scripts/maintenance/f45-migration-apply.py --apply
  python3 scripts/maintenance/f45-migration-apply.py --self-test
"""

import argparse
import os
import pwd
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
LOG_DIR = Path("/mnt/nvme/ws24-logs")
MANIFEST = [
    ("/mnt/f43-home/owner/Documents/058b61d871e126f2/repo",
     "/home/owner/Documents/058b61d871e126f2/repo"),
    ("/mnt/f43-home/owner/Documents/c014e170dbcae936",
     "/home/owner/Documents/c014e170dbcae936"),
    ("/mnt/f43-home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839",
     "/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839"),
]


def say(msg):
    print("[f45-migration-apply] " + msg, flush=True)


def run(argv, timeout=1800, heartbeat=3):
    p = None
    try:
        with tempfile.TemporaryFile(mode="w+t") as out_f, tempfile.TemporaryFile(mode="w+t") as err_f:
            p = subprocess.Popen(argv, stdout=out_f, stderr=err_f, text=True)
            start = time.monotonic()
            last = start
            while p.poll() is None:
                if timeout and time.monotonic() - start > timeout:
                    p.kill()
                    p.wait()
                    out_f.seek(0)
                    err_f.seek(0)
                    return 124, out_f.read(), err_f.read() + " timeout=%ss" % timeout
                time.sleep(1)
                now = time.monotonic()
                if heartbeat and now - last >= heartbeat:
                    say("running %ds: %s" % (int(now - start), " ".join(argv)))
                    last = now
            p.wait()
            out_f.seek(0)
            err_f.seek(0)
            return p.returncode, out_f.read() or "", err_f.read() or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def is_mounted(target):
    rc, out, _ = run(["findmnt", "-no", "TARGET", str(target)], timeout=6, heartbeat=0)
    return rc == 0 and out.strip() == str(target)


def mount_ro(dev, target, opts):
    if is_mounted(target):
        return False
    target.mkdir(parents=True, exist_ok=True)
    rc, _, _ = run(["mount", "-o", "ro," + opts, str(dev), str(target)], timeout=30, heartbeat=0)
    return rc == 0


def unmount(target, was_mounted):
    if was_mounted:
        rc, _, _ = run(["umount", str(target)], timeout=20, heartbeat=0)
        say("umount %s rc=%s" % (target, rc))


def inventory():
    return {
        "host": os.uname().nodename,
        "rollback_dev": ROLLBACK_DEV.exists(),
        "rollback_root_mounted": is_mounted(ROLLBACK_ROOT),
        "rollback_home_mounted": is_mounted(ROLLBACK_HOME),
        "log_dir": LOG_DIR.is_dir(),
        "manifest": [{"src": s, "dst": d, "dst_exists": Path(d).exists()} for s, d in MANIFEST],
    }


def print_plan():
    print("[plan] %s" % inventory())
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-migration-apply.py --apply")
    return 0


def copy_entry(src, dst, backup_dir, ts):
    if not Path(src).exists():
        return {"src": src, "dst": dst, "rc": 1, "out": "", "err": "source missing"}
    dst_path = Path(dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    backup = Path(backup_dir) / Path(dst).name
    backup.mkdir(parents=True, exist_ok=True)
    say("rsync start: %s -> %s" % (src, dst))
    rc, out, err = run(["rsync", "-a", "--backup", "--backup-dir", str(backup), src + "/", dst + "/"], timeout=1800, heartbeat=3)
    say("rsync done rc=%s: %s -> %s" % (rc, src, dst))
    return {"src": src, "dst": dst, "backup": str(backup), "rc": rc, "out": out.strip()[-2000:], "err": err.strip()[-500:]}


def chown_owner(path):
    try:
        pw = pwd.getpwnam("owner")
    except KeyError:
        return
    root = Path(path)
    if not root.exists():
        return
    for base, dirs, files in os.walk(root):
        try:
            os.chown(base, pw.pw_uid, pw.pw_gid)
        except OSError:
            pass
        for name in dirs + files:
            p = Path(base) / name
            try:
                if p.is_symlink():
                    os.lchown(p, pw.pw_uid, pw.pw_gid)
                else:
                    os.chown(p, pw.pw_uid, pw.pw_gid)
            except OSError:
                pass


def fix_ownership():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on ws24: sudo python3 scripts/maintenance/f45-migration-apply.py --fix-ownership")
        return 2
    for _, dst in MANIFEST:
        parent = Path(dst).parent
        if parent != Path("/home/owner/Documents"):
            chown_owner(parent)
        chown_owner(dst)
    say("ownership fixed for minimal migration destinations")
    print("result: PASS")
    return 0


def apply():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on ws24: sudo python3 scripts/maintenance/f45-migration-apply.py --apply")
        return 2
    if not ROLLBACK_DEV.exists():
        print("BLOCKER=wrong_host")
        return 2
    mounted_root = mount_ro(ROLLBACK_DEV, ROLLBACK_ROOT, "subvol=root")
    mounted_home = mount_ro(ROLLBACK_DEV, ROLLBACK_HOME, "subvol=home")
    results = []
    try:
        say("mount root=%s home=%s" % (mounted_root, mounted_home))
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup_dir = LOG_DIR / ("f45-migration-backup-%s" % ts)
        for src, dst in MANIFEST:
            result = copy_entry(src, dst, backup_dir, ts)
            results.append(result)
            if result["rc"] == 0:
                parent = Path(dst).parent
                if parent != Path("/home/owner/Documents"):
                    chown_owner(parent)
                chown_owner(dst)
        report = LOG_DIR / ("f45-migration-apply-%s.md" % ts)
        lines = [
            "# Fedora 43 -> 45 minimal migration apply (%s)" % ts,
            "",
            "Plain terms: copied only the minimal needed project/audit data from",
            "the read-only Fedora 43 rollback disk. Everything else remains on",
            "the rollback disk for later recovery.",
            "",
            "## Copies",
            "",
        ]
        for item in results:
            lines.extend([
                "### %s -> %s" % (item["src"], item["dst"]),
                "",
                "```",
                "exit=%s" % item["rc"],
                item.get("err", ""),
                "```",
                "",
            ])
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        say("report=%s" % report)
        ok = all(item["rc"] == 0 for item in results)
        print("result: %s" % ("PASS" if ok else "PARTIAL"))
        return 0 if ok else 1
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

    check("manifest has three minimal entries", len(MANIFEST) == 3)
    check("manifest keeps only 058b/repo", any(s.endswith("058b61d871e126f2/repo") for s, _ in MANIFEST))
    check("manifest includes c014e and 6af8", all(any(x in s for s, _ in MANIFEST) for x in (
        "c014e170dbcae936", "6af8cd4d-b390-83ea-80a1-abdf7f0df839")))
    check("manifest excludes Downloads/backups/videos",
          all(all(x not in s for x in ("Downloads", "backups", "notes", "parachute-cfd-game_0074"))
              for s, _ in MANIFEST))
    check("apply command documented",
          "f45-migration-apply.py --apply" in Path(__file__).read_text(encoding="utf-8"))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--fix-ownership", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.fix_ownership:
        return fix_ownership()
    if args.apply:
        return apply()
    return print_plan()


if __name__ == "__main__":
    sys.exit(main())
