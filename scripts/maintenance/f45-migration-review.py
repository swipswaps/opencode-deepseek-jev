#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-migration-review.py — read-only content review of >10 GiB F43 folders.

Mounts /dev/sdb3 read-only and inspects the large candidates from the deep
preflight report:

  Documents/{69f7..., 058b..., jose}, Downloads, .cache, backups,
  /var/lib/docker (including its volumes)

Writes a report under /mnt/nvme/ws24-logs/f45-migration-review-<ts>.md and
unmounts. No copy, delete, or writes to the rollback disk.

Usage:
  python3 scripts/maintenance/f45-migration-review.py --plan
  sudo python3 scripts/maintenance/f45-migration-review.py --apply
  python3 scripts/maintenance/f45-migration-review.py --self-test
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
LOG_DIR = Path("/mnt/nvme/ws24-logs")
HOME_BASE = "/mnt/f43-home/owner"
TARGETS = [
    HOME_BASE + "/Documents/69f7bcc6-1f68-83ea-b9b2-95a4db8629ac",
    HOME_BASE + "/Documents/058b61d871e126f2",
    HOME_BASE + "/Documents/jose",
    HOME_BASE + "/Downloads",
    HOME_BASE + "/.cache",
    HOME_BASE + "/backups",
    "/mnt/f43-ro/var/lib/docker",
]
DOCKER_VOLUMES = "/mnt/f43-ro/var/lib/docker/volumes"
DEEP_TARGETS = [
    HOME_BASE + "/Documents/69f7bcc6-1f68-83ea-b9b2-95a4db8629ac/notes",
    HOME_BASE + "/Documents/69f7bcc6-1f68-83ea-b9b2-95a4db8629ac/parachute-cfd-game_0074",
    HOME_BASE + "/Documents/69f7bcc6-1f68-83ea-b9b2-95a4db8629ac/parachute-cfd-game",
    HOME_BASE + "/Documents/058b61d871e126f2/parachute-cfd-game_0074",
    HOME_BASE + "/Documents/058b61d871e126f2/repo",
    HOME_BASE + "/Documents/058b61d871e126f2/repo.bak.20260903_122806",
    HOME_BASE + "/Documents/jose/nvme_firefox_backup",
    HOME_BASE + "/backups/m2-20261208",
    "/mnt/f43-ro/var/lib/docker/volumes/repo_postgres_data",
    "/mnt/f43-ro/var/lib/docker/volumes/receipts-ocr_postgres_data",
]


def say(msg):
    print("[f45-migration-review] " + msg, flush=True)


def run(argv, timeout=60, heartbeat=0):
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
                if heartbeat:
                    time.sleep(1)
                    now = time.monotonic()
                    if now - last >= heartbeat:
                        say("running %ds: %s" % (int(now - start), " ".join(argv)))
                        last = now
                else:
                    time.sleep(0.1)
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
    rc, out, _ = run(["findmnt", "-no", "TARGET", str(target)], timeout=6)
    return rc == 0 and out.strip() == str(target)


def mount_ro(dev, target, opts):
    if is_mounted(target):
        return False
    target.mkdir(parents=True, exist_ok=True)
    rc, _, _ = run(["mount", "-o", "ro," + opts, str(dev), str(target)], timeout=30)
    return rc == 0


def unmount(target, was_mounted):
    if was_mounted:
        rc, _, _ = run(["umount", str(target)], timeout=20)
        say("umount %s rc=%s" % (target, rc))


def measure(label, argv, timeout=1800):
    say("measure start: %s" % label)
    rc, out, err = run(argv, timeout=timeout, heartbeat=3)
    say("measure done rc=%s: %s" % (rc, label))
    return {"label": label, "cmd": argv, "rc": rc, "out": out.strip(), "err": err.strip()[:300]}


def git_info(path):
    info = []
    if not Path(path, ".git").exists():
        return info
    for argv in (["git", "-C", path, "log", "-1", "--oneline"],
                 ["git", "-C", path, "remote", "-v"]):
        rc, out, err = run(argv, timeout=20)
        if rc == 0 and out.strip():
            info.append("$ " + " ".join(argv))
            info.append(out.strip()[:1200])
    return info


def inventory():
    return {
        "host": os.uname().nodename,
        "rollback_dev": ROLLBACK_DEV.exists(),
        "rollback_root_mounted": is_mounted(ROLLBACK_ROOT),
        "rollback_home_mounted": is_mounted(ROLLBACK_HOME),
        "log_dir": LOG_DIR.is_dir(),
    }


def print_plan(deep=False):
    print("[plan] %s" % inventory())
    print("[plan] targets: %s" % ", ".join(TARGETS))
    if deep:
        print("[plan] deep targets: %s" % ", ".join(DEEP_TARGETS))
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-migration-review.py --apply%s" % (" --deep" if deep else ""))
    return 0


def apply(deep=False):
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on ws24: sudo python3 scripts/maintenance/f45-migration-review.py --apply")
        return 2
    if not ROLLBACK_DEV.exists():
        print("BLOCKER=wrong_host")
        return 2
    mounted_root = mount_ro(ROLLBACK_DEV, ROLLBACK_ROOT, "subvol=root")
    mounted_home = mount_ro(ROLLBACK_DEV, ROLLBACK_HOME, "subvol=home")
    results = []
    try:
        say("mount root=%s home=%s" % (mounted_root, mounted_home))
        for target in TARGETS:
            if not Path(target).exists():
                results.append({"label": "absent " + target, "cmd": [], "rc": 0, "out": "(absent)", "err": ""})
                continue
            results.append(measure("du " + target, ["du", "-x", "-k", "-a", "--max-depth=1", target], timeout=1800))
            if target == "/mnt/f43-ro/var/lib/docker" and Path(DOCKER_VOLUMES).is_dir():
                results.append(measure("du " + DOCKER_VOLUMES,
                                       ["du", "-x", "-k", "-a", "--max-depth=1", DOCKER_VOLUMES], timeout=600))
        if deep:
            for target in DEEP_TARGETS:
                if not Path(target).exists():
                    results.append({"label": "absent " + target, "cmd": [], "rc": 0, "out": "(absent)", "err": ""})
                    continue
                results.append(measure("du " + target, ["du", "-x", "-k", "-a", "--max-depth=1", target], timeout=1800))
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        report = LOG_DIR / ("f45-migration-review%s-%s.md" % ("-deep" if deep else "", ts))
        lines = [
            "# Fedora 43 -> 45 large-folder review (%s)" % ts,
            "",
            "Plain terms: read-only inspection of every folder over 10 GiB from",
            "the deep preflight report. Nothing was copied or deleted.",
            "",
        ]
        for item in results:
            lines.extend([
                "### %s" % item["label"],
                "",
                "```",
                "$ " + " ".join(item["cmd"]),
                "exit=%s" % item["rc"],
                item["out"][:30000],
                item["err"],
                "```",
                "",
            ])
            base = item["label"][3:] if item["label"].startswith("du ") else ""
            if base:
                info = git_info(base)
                if info:
                    lines.extend(["```"] + info + ["```", ""])
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        say("report=%s" % report)
        partial = any(item.get("rc") == 124 for item in results)
        print("result: %s" % ("PARTIAL" if partial else "PASS"))
        return 1 if partial else 0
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

    check("rollback device", str(ROLLBACK_DEV) == "/dev/sdb3")
    check("targets include the three large Documents folders", all(any(x in t for t in TARGETS) for x in (
        "Documents/69f7bcc6", "Documents/058b61d871e126f2", "Documents/jose")))
    check("targets include Downloads/.cache/backups/docker", all(any(x in t for t in TARGETS) for x in (
        "/Downloads", "/.cache", "/backups", "/var/lib/docker")))
    check("docker volumes target present", "volumes" in DOCKER_VOLUMES)
    check("deep targets include notes/parachute/repo/browser backup",
          all(any(x in t for t in DEEP_TARGETS) for x in (
              "/notes", "parachute-cfd-game_0074", "/repo", "nvme_firefox_backup")))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply:
        return apply(deep=args.deep)
    return print_plan(deep=args.deep)


if __name__ == "__main__":
    sys.exit(main())
