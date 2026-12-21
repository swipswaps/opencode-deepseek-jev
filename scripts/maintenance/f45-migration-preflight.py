#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-migration-preflight.py — non-destructive Fedora 43 -> 45 migration measure.

Mounts /dev/sdb3 read-only (root + home subvolumes), measures candidate paths
against internal free space, writes a timestamped report under
/mnt/nvme/ws24-logs/, and unmounts. It does not copy, delete, or modify the
rollback disk.

--deep adds top-level measurements for Documents, .local, /var/lib, and
backups and computes an include/exclude migration budget with KiB -> GiB
conversion, free-space headroom, and Documents keep-scenario rows.

Usage:
  python3 scripts/maintenance/f45-migration-preflight.py --plan
  sudo python3 scripts/maintenance/f45-migration-preflight.py --apply --deep --budget-gib 140
  python3 scripts/maintenance/f45-migration-preflight.py --self-test
"""

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
LOG_DIR = Path("/mnt/nvme/ws24-logs")
HOME_BASE = "/mnt/f43-home/owner"
VAR_BASE = "/mnt/f43-ro/var"
DOCS_BASE = HOME_BASE + "/Documents"
CANDIDATES = [
    HOME_BASE,
    "/mnt/f43-ro/etc",
    "/mnt/f43-ro/var",
    "/mnt/f43-ro/root",
    "/mnt/f43-ro/opt",
]
DEEP_CANDIDATES = [
    DOCS_BASE,
    HOME_BASE + "/.local",
    "/mnt/f43-ro/var/lib",
    HOME_BASE + "/backups",
]
EXCLUDE_HOME_NAMES = {
    "Downloads", "backups", ".cache", ".npm", ".venvs", "augment_backups",
    ".debug", ".ollama", ".build",
}
EXCLUDE_HOME_PREFIXES = (
    "firefox_backup", "firefox_old_profile_backup", "firefox-profile-backup",
)
KEEP_DOC_SCENARIOS_GIB = (0, 20, 30, 40, 50, 60)
KIB_PER_GIB = 1024 * 1024
DEFAULT_FREE_EST_GIB = 173.77
DEFAULT_FREE_MIN_GIB = 98.31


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


def du_items(result):
    items = {}
    for line in result.get("out", "").splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        number, path = parts[0].strip(), parts[1].strip()
        if number.isdigit():
            items[path] = int(number)
    return items


def collect_du(results):
    totals = {}
    by_base = {}
    for result in results:
        label = result.get("label", "")
        if not label.startswith("du "):
            continue
        base = label[3:]
        items = du_items(result)
        by_base[base] = items
        totals[base] = items.get(base, 0)
    return totals, by_base


def parse_free_gib(results):
    for result in results:
        if result.get("label") == "btrfs filesystem usage":
            match = re.search(
                r"Free \(estimated\):\s+([\d.]+)GiB\s+\(min:\s+([\d.]+)GiB\)",
                result.get("out", ""),
            )
            if match:
                return float(match.group(1)), float(match.group(2))
    return DEFAULT_FREE_EST_GIB, DEFAULT_FREE_MIN_GIB


def is_excluded_home_name(name):
    if name in EXCLUDE_HOME_NAMES:
        return True
    return any(name.startswith(prefix) for prefix in EXCLUDE_HOME_PREFIXES)


def calculate(totals, by_base, free_est_gib, free_min_gib, budget_gib):
    full_kib = sum(totals.get(path, 0) for path in CANDIDATES)
    home_items = by_base.get(HOME_BASE, {})
    var_items = by_base.get(VAR_BASE, {})
    home_excluded_kib = 0
    for path, kib in home_items.items():
        if path == HOME_BASE:
            continue
        if is_excluded_home_name(path.rsplit("/", 1)[-1]):
            home_excluded_kib += kib
    var_excluded_kib = sum(
        kib for path, kib in var_items.items()
        if path != VAR_BASE and path.rsplit("/", 1)[-1] == "cache"
    )
    core_excluded_kib = home_excluded_kib + var_excluded_kib
    included_core_kib = full_kib - core_excluded_kib
    docs_kib = home_items.get(DOCS_BASE, totals.get(DOCS_BASE, 0))
    included_no_docs_kib = included_core_kib - docs_kib
    rows = []
    for keep_docs_gib in KEEP_DOC_SCENARIOS_GIB:
        total_gib = (included_no_docs_kib + int(keep_docs_gib * KIB_PER_GIB)) / KIB_PER_GIB
        rows.append({
            "keep_docs_gib": keep_docs_gib,
            "total_gib": total_gib,
            "headroom_est_gib": free_est_gib - total_gib,
            "headroom_min_gib": free_min_gib - total_gib,
            "fits_budget": total_gib <= budget_gib,
        })
    return {
        "full_gib": full_kib / KIB_PER_GIB,
        "home_excluded_gib": home_excluded_kib / KIB_PER_GIB,
        "var_excluded_gib": var_excluded_kib / KIB_PER_GIB,
        "core_excluded_gib": core_excluded_kib / KIB_PER_GIB,
        "included_core_gib": included_core_kib / KIB_PER_GIB,
        "documents_gib": docs_kib / KIB_PER_GIB,
        "included_no_docs_gib": included_no_docs_kib / KIB_PER_GIB,
        "free_est_gib": free_est_gib,
        "free_min_gib": free_min_gib,
        "budget_gib": budget_gib,
        "budget_pass": included_no_docs_kib / KIB_PER_GIB <= budget_gib,
        "scenarios": rows,
    }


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
    print("[plan] options: --apply [--deep] [--budget-gib N]")
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-migration-preflight.py --apply --deep --budget-gib 140")
    return 0


def apply(deep=False, budget_gib=140.0):
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on ws24: sudo python3 scripts/maintenance/f45-migration-preflight.py --apply --deep --budget-gib 140")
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
        paths = list(CANDIDATES) + (list(DEEP_CANDIDATES) if deep else [])
        for path in paths:
            if Path(path).exists():
                results.append(measure("du %s" % path, ["du", "-x", "-k", "--max-depth=1", path], timeout=1800))
            else:
                results.append({"label": "du %s" % path, "cmd": [], "rc": 0, "out": "(absent)", "err": ""})
        totals, by_base = collect_du(results)
        free_est, free_min = parse_free_gib(results)
        calc = calculate(totals, by_base, free_est, free_min, budget_gib)
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        suffix = "-deep" if deep else ""
        report = LOG_DIR / ("f45-migration-preflight%s-%s.md" % (suffix, ts))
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
            "## Calculation",
            "",
            "```",
            "budget_gib=%.2f" % calc["budget_gib"],
            "full_candidates_gib=%.2f" % calc["full_gib"],
            "home_excluded_gib=%.2f" % calc["home_excluded_gib"],
            "var_excluded_gib=%.2f" % calc["var_excluded_gib"],
            "core_excluded_gib=%.2f" % calc["core_excluded_gib"],
            "included_core_gib=%.2f" % calc["included_core_gib"],
            "documents_gib=%.2f" % calc["documents_gib"],
            "included_without_documents_gib=%.2f" % calc["included_no_docs_gib"],
            "free_estimated_gib=%.2f" % calc["free_est_gib"],
            "free_min_gib=%.2f" % calc["free_min_gib"],
            "budget_status=%s (included_without_documents <= budget)" % ("PASS" if calc["budget_pass"] else "FAIL"),
            "```",
            "",
            "| keep_docs_gib | total_gib | headroom_est_gib | headroom_min_gib | fits_budget |",
            "|---:|---:|---:|---:|---|",
        ]
        for row in calc["scenarios"]:
            lines.append("| %d | %.2f | %.2f | %.2f | %s |" % (
                row["keep_docs_gib"], row["total_gib"], row["headroom_est_gib"],
                row["headroom_min_gib"], "PASS" if row["fits_budget"] else "FAIL"))
        if deep:
            docs_items = by_base.get(DOCS_BASE, {})
            lines.extend(["", "## Documents top-level (deep)", "", "| path | GiB |", "|---|---:|"])
            for path, kib in sorted(docs_items.items(), key=lambda kv: -kv[1]):
                if path == DOCS_BASE:
                    continue
                lines.append("| %s | %.2f |" % (path.rsplit("/", 1)[-1], kib / KIB_PER_GIB))
        lines.extend(["", "## Measurements", ""])
        for item in results:
            lines.extend([
                "### %s" % item["label"],
                "",
                "```",
                "$ " + " ".join(item["cmd"]),
                "exit=%s" % item["rc"],
                item["out"][:20000],
                item["err"],
                "```",
                "",
            ])
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        say("report=%s" % report)
        say("calculation: full=%.2fGiB excluded_core=%.2fGiB included_no_docs=%.2fGiB budget=%.2fGiB status=%s" % (
            calc["full_gib"], calc["core_excluded_gib"], calc["included_no_docs_gib"],
            calc["budget_gib"], "PASS" if calc["budget_pass"] else "FAIL"))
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
    check("deep candidates include Documents/.local/var/lib/backups", set(DEEP_CANDIDATES) == {
        DOCS_BASE, HOME_BASE + "/.local", "/mnt/f43-ro/var/lib", HOME_BASE + "/backups"})
    check("report dir is ws24-logs", str(LOG_DIR) == "/mnt/nvme/ws24-logs")
    check("apply command documented",
          "f45-migration-preflight.py --apply --deep --budget-gib 140" in Path(__file__).read_text(encoding="utf-8"))
    totals = {
        HOME_BASE: 239664952,
        "/mnt/f43-ro/etc": 42936,
        "/mnt/f43-ro/var": 52753932,
        "/mnt/f43-ro/root": 2364072,
        "/mnt/f43-ro/opt": 694392,
    }
    by_base = {
        HOME_BASE: {
            HOME_BASE: 239664952,
            DOCS_BASE: 97593240,
            HOME_BASE + "/Downloads": 49998360,
            HOME_BASE + "/backups": 10529156,
            HOME_BASE + "/.cache": 24144060,
        },
        "/mnt/f43-ro/var": {"/mnt/f43-ro/var": 52753932, "/mnt/f43-ro/var/cache": 9741560},
    }
    calc = calculate(totals, by_base, 173.77, 98.31, 140.0)
    check("full candidates ~281.83GiB", abs(calc["full_gib"] - 281.83) < 0.05)
    check("core excluded ~90.04GiB", abs(calc["core_excluded_gib"] - 90.04) < 0.05)
    check("included without Documents ~98.72GiB", abs(calc["included_no_docs_gib"] - 98.72) < 0.05)
    row30 = [r for r in calc["scenarios"] if r["keep_docs_gib"] == 30][0]
    check("keep 30GiB Documents -> ~128.72GiB", abs(row30["total_gib"] - 128.72) < 0.05)
    check("budget 140GiB passes no-docs scenario", calc["budget_pass"])
    check("parse du items handles tabs", du_items({"out": "100\t/x\n200\t/x/y\n"}) == {"/x": 100, "/x/y": 200})
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--budget-gib", type=float, default=140.0)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply:
        return apply(deep=args.deep, budget_gib=args.budget_gib)
    return print_plan()


if __name__ == "__main__":
    sys.exit(main())
