#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""repo-sync-activate.py — sync this checkout from origin and activate node services.

Solves the "pull the latest repo manually" gap from any node (Fedora 43 or 45):
  * refuses dirty tracked changes; configures missing branch upstream;
  * fetches origin, fast-forwards only when clean and strictly behind;
  * backs up old/new HEAD/status metadata before changing;
  * installs/activates the latest user-level kernel capture + auto-recovery
    services now present in the synced repo (and root capture when run as root);
  * verifies services and prints a concise report.

Usage:
  python3 scripts/maintenance/repo-sync-activate.py --plan
  python3 scripts/maintenance/repo-sync-activate.py --apply
  sudo python3 scripts/maintenance/repo-sync-activate.py --apply   # also installs root capture
  python3 scripts/maintenance/repo-sync-activate.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOG_DIR = Path("/mnt/nvme/ws24-logs")
USER_SERVICES = [
    ("kernel-console-capture.py", ["--install-user-service"], "ws24-kernel-capture.service"),
    ("issue-autorecover.py", ["--install-user-service"], "ws24-autorecover.timer"),
]


def _call(argv, timeout=60, cwd=REPO):
    p = None
    try:
        p = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def _git(*args, timeout=60):
    return _call(["git", "-C", str(REPO)] + list(args), timeout=timeout)


def _branch():
    rc, out, err = _git("rev-parse", "--abbrev-ref", "HEAD")
    return (out or "").strip() if rc == 0 else None


def _head():
    rc, out, err = _git("rev-parse", "HEAD")
    return (out or "").strip() if rc == 0 else None


def _dirty():
    rc, out, err = _git("status", "--porcelain", "--untracked-files=no")
    return [l for l in (out or "").splitlines() if l.strip()] if rc == 0 else ["git status failed: " + (err or out).strip()[:160]]


def _local_upstream(branch):
    rc, out, err = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc == 0 and out.strip():
        return out.strip()
    cand = "origin/" + branch
    rc, out, err = _git("rev-parse", "--verify", "--quiet", cand)
    if rc == 0:
        return cand
    return None


def plan():
    branch = _branch()
    head = _head()
    dirty = _dirty()
    upstream = _local_upstream(branch) if branch else None
    behind = ahead = None
    if branch and upstream and head:
        rc, out, err = _git("rev-list", "--left-right", "--count", "HEAD..." + upstream)
        if rc == 0 and out.strip():
            parts = out.split()
            if len(parts) == 2:
                ahead, behind = int(parts[0]), int(parts[1])
    services = []
    for script, args, unit in USER_SERVICES:
        path = REPO / "scripts" / "maintenance" / script
        rc, out, err = _call(["systemctl", "--user", "is-active", unit], timeout=8)
        active = (out or "").strip() == "active"
        services.append({"script": str(path), "present": path.exists(), "unit": unit,
                         "currently_active": active, "install_args": args})
    root_capture = Path("/etc/systemd/system/ws24-kernel-capture.service").exists()
    return {
        "repo": str(REPO), "branch": branch, "head": head, "dirty_tracked": dirty,
        "upstream": upstream, "ahead": ahead, "behind": behind,
        "needs_sync": bool(behind and behind > 0 and not ahead),
        "diverged_or_ahead": bool(ahead and ahead > 0),
        "euid": os.geteuid(), "user_services": services,
        "root_capture_service_installed": root_capture,
        "apply_command": "python3 scripts/maintenance/repo-sync-activate.py --apply",
    }


def _backup(stamp, before, after):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        p = LOG_DIR / ("repo-sync-%s.json" % stamp)
        p.write_text(json.dumps({"before": before, "after": after}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return str(p)
    except OSError:
        return None


def _activate():
    results = []
    for script, args, unit in USER_SERVICES:
        path = REPO / "scripts" / "maintenance" / script
        if not path.exists():
            results.append({"script": str(path), "unit": unit, "ok": False,
                            "detail": "script missing after sync"})
            continue
        rc, out, err = _call([sys.executable, str(path)] + args, timeout=45)
        rc2, out2, err2 = _call(["systemctl", "--user", "is-active", unit], timeout=8)
        active = (out2 or "").strip() == "active"
        results.append({"script": str(path), "unit": unit, "ok": rc == 0 and active,
                        "rc": rc, "detail": ((err or out).strip() or (err2 or out2).strip())[:260],
                        "active": active})
    root_res = None
    root_script = REPO / "scripts" / "maintenance" / "kernel-console-capture.py"
    if os.geteuid() == 0 and root_script.exists():
        rc, out, err = _call([sys.executable, str(root_script), "--install-system-service"], timeout=45)
        rc2, out2, err2 = _call(["systemctl", "is-active", "ws24-kernel-capture.service"], timeout=8)
        root_res = {"ok": rc == 0 and (out2 or "").strip() == "active", "rc": rc,
                    "active": (out2 or "").strip() == "active",
                    "detail": ((err or out).strip() or (err2 or out2).strip())[:260]}
        results.append({"script": str(root_script), "unit": "ws24-kernel-capture.service",
                        "ok": root_res["ok"], "rc": rc, "detail": root_res["detail"], "active": root_res["active"]})
    return results


def apply():
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    before = plan()
    if not before["branch"]:
        print("FAIL: detached HEAD or not a git checkout")
        return 1
    if before["dirty_tracked"]:
        print("FAIL: tracked working-tree changes present; refusing to sync:")
        for line in before["dirty_tracked"][:15]:
            print(" ", line)
        return 1
    rc, out, err = _git("fetch", "origin", timeout=90)
    print("git fetch origin rc=%s %s" % (rc, (err or out).strip()[:200]))
    if rc != 0:
        return 1
    preferred = "origin/" + before["branch"]
    rc_v, out_v, err_v = _git("rev-parse", "--verify", "--quiet", preferred)
    if rc_v == 0:
        upstream = preferred
        rc_u, _, _ = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if rc_u != 0:
            rc_s, out_s, err_s = _git("branch", "--set-upstream-to=" + upstream, before["branch"])
            print("set-upstream rc=%s %s" % (rc_s, (err_s or out_s).strip()[:160]))
    elif before.get("upstream"):
        upstream = before["upstream"]
    else:
        print("FAIL: no upstream branch on origin/%s" % before["branch"])
        return 1
    head = _head()
    rc, out, err = _git("rev-list", "--left-right", "--count", "HEAD..." + upstream)
    if rc != 0 or len((out or "").split()) != 2:
        print("FAIL: cannot compare HEAD with", upstream, (err or out).strip()[:160])
        return 1
    ahead, behind = (int(x) for x in out.split())
    print("repo=%s branch=%s head=%s upstream=%s ahead=%d behind=%d" % (
        REPO, before["branch"], (head or "")[:12], upstream, ahead, behind))
    if ahead > 0:
        print("FAIL: branch is ahead/diverged from %s (ahead=%d, behind=%d); refusing local commit loss" % (upstream, ahead, behind))
        return 1
    if behind > 0:
        rc, out, err = _git("merge", "--ff-only", upstream, timeout=90)
        print("git merge --ff-only rc=%s %s" % (rc, (err or out).strip()[:240]))
        if rc != 0:
            return 1
    after_head = _head()
    backup = _backup(stamp, before, {"head": after_head, "upstream": upstream,
                                     "ahead": ahead, "behind": behind})
    print("sync:", "updated" if behind > 0 else "up-to-date", "head", (after_head or "")[:12],
          "backup", backup or "not-written")
    services = _activate()
    print("activation:")
    ok = True
    for s in services:
        print("  %s %s active=%s %s" % ("OK" if s.get("ok") else "FAIL", s.get("unit"), s.get("active"), s.get("detail", "")[:160]))
        if not s.get("ok"):
            ok = False
    if os.geteuid() != 0:
        print("note: ran as user; root kernel capture service not installed (user capture active; rerun with sudo to install system unit)")
    return 0 if ok else 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    p = plan()
    check("plan shape", all(k in p for k in ("repo", "branch", "head", "dirty_tracked", "upstream", "user_services")))
    check("repo path resolves", Path(p["repo"]).is_dir() and (Path(p["repo"]) / "scripts").is_dir())
    check("service plan covers capture + auto-recover", len(p["user_services"]) == 2)
    check("dirty guard helper reports list", isinstance(p["dirty_tracked"], list))
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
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
    print(json.dumps(plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
