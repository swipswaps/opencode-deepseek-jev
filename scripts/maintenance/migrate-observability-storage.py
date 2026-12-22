#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""migrate-observability-storage.py — move hot observability SQLite DBs to /mnt/nvme.

Only host-written hot DBs (lifecycle.db, desktop-forensics.db) are relocated to
/mnt/nvme/observability-data and replaced with symlinks. Dashboard-read DBs and
JSON snapshots stay in the repo path. Uses SQLite backup/integrity checks,
stops the affected user timers briefly, and keeps timestamped backups of the
original files on /home.

Usage:
  python3 scripts/maintenance/migrate-observability-storage.py --plan
  python3 scripts/maintenance/migrate-observability-storage.py --apply
  python3 scripts/maintenance/migrate-observability-storage.py --self-test
"""

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
TARGET_DIR = Path("/mnt/nvme/observability-data")
HOT_DBS = ("lifecycle.db", "desktop-forensics.db")
STOP_TIMERS = ("desktop-forensics.timer", "lifecycle-watch.timer", "opencode-tui-watchdog.timer")
N8N_DIR = Path.home() / ".n8n"
N8N_TARGET_DIR = Path("/mnt/nvme/n8n-data")
N8N_UNIT = "n8n-metrics.service"


def run(argv, timeout=30):
    import subprocess
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def _checkpoint(src):
    con = sqlite3.connect(str(src), timeout=5)
    try:
        con.execute("PRAGMA busy_timeout=5000")
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.DatabaseError:
            pass
    finally:
        con.close()


def migrate_file(name, obs_dir=OBS, target_dir=TARGET_DIR, stamp=None):
    src = Path(obs_dir) / name
    target_dir = Path(target_dir)
    dst = target_dir / name
    stamp = stamp or datetime.now().strftime("%Y%m%dT%H%M%SZ")
    if src.is_symlink():
        if src.resolve() == dst.resolve() and dst.exists():
            return {"name": name, "status": "already_migrated", "target": str(dst), "source": str(src)}
        raise RuntimeError("%s is a symlink to unexpected target %s" % (src, src.resolve()))
    if not src.exists():
        if dst.exists():
            os.symlink(str(dst), str(src))
            return {"name": name, "status": "linked_existing_target", "target": str(dst), "source": str(src)}
        raise RuntimeError("source missing: %s" % src)
    if dst.exists():
        raise RuntimeError("target exists; refusing to overwrite: %s" % dst)
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o700)
    _checkpoint(src)
    tmp = target_dir / (name + ".tmp.%d" % os.getpid())
    src_con = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=5)
    dst_con = sqlite3.connect(str(tmp), timeout=5)
    try:
        src_con.backup(dst_con)
        dst_con.execute("PRAGMA journal_mode=WAL")
        dst_con.execute("PRAGMA busy_timeout=5000")
        ok = dst_con.execute("PRAGMA integrity_check").fetchone()
        if not ok or ok[0] != "ok":
            raise RuntimeError("integrity_check failed for %s: %r" % (name, ok))
    finally:
        dst_con.close()
        src_con.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
    bak = Path(obs_dir) / (name + ".pre-nvme-" + stamp)
    os.replace(src, bak)
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(obs_dir) / (name + suffix)
        if side.exists():
            os.replace(side, Path(obs_dir) / (bak.name + suffix))
    os.symlink(str(dst), str(src))
    check = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=5)
    try:
        check.execute("SELECT 1").fetchone()
    finally:
        check.close()
    return {"name": name, "status": "migrated", "source": str(src), "target": str(dst),
            "backup": str(bak), "size_bytes": dst.stat().st_size}


def active_timers():
    active = []
    for unit in STOP_TIMERS:
        rc, out, err = run(["systemctl", "--user", "is-active", unit], timeout=10)
        if rc == 0 and out.strip() == "active":
            active.append(unit)
    return active


def plan(obs_dir=OBS, target_dir=TARGET_DIR):
    rows = []
    for name in HOT_DBS:
        src = Path(obs_dir) / name
        dst = Path(target_dir) / name
        if src.is_symlink():
            status = "already_migrated" if src.resolve() == dst.resolve() and dst.exists() else "unexpected_symlink"
        elif not src.exists():
            status = "linked_existing_target" if dst.exists() else "missing"
        elif dst.exists():
            status = "target_conflict"
        else:
            status = "migrate"
        rows.append({"name": name, "status": status, "source": str(src), "target": str(dst),
                     "size_bytes": src.stat().st_size if src.exists() and not src.is_symlink() else None})
    try:
        free = shutil.disk_usage(str(target_dir if Path(target_dir).exists() else Path("/mnt/nvme"))).free
    except OSError:
        free = None
    return {"target_dir": str(target_dir), "free_bytes": free, "files": rows,
            "active_timers": active_timers()}


def apply(obs_dir=OBS, target_dir=TARGET_DIR):
    obs_dir = Path(obs_dir)
    target_dir = Path(target_dir)
    if not Path("/mnt/nvme").is_dir():
        raise RuntimeError("/mnt/nvme is not mounted")
    src_total = sum((obs_dir / n).stat().st_size for n in HOT_DBS
                    if (obs_dir / n).exists() and not (obs_dir / n).is_symlink())
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o700)
    free = shutil.disk_usage(str(target_dir)).free
    if free < src_total * 2 + 16 * 1024 * 1024:
        raise RuntimeError("insufficient free space on %s: need ~%d bytes, have %d" % (target_dir, src_total * 2, free))
    active = active_timers()
    for unit in active:
        rc, out, err = run(["systemctl", "--user", "stop", unit], timeout=20)
        if rc != 0:
            raise RuntimeError("could not stop %s: %s" % (unit, (err or out)[:160]))
    results = []
    error = None
    try:
        time.sleep(1)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
        for name in HOT_DBS:
            results.append(migrate_file(name, obs_dir, target_dir, stamp=stamp))
    except Exception as exc:
        error = str(exc)
    finally:
        for unit in active:
            run(["systemctl", "--user", "start", unit], timeout=20)
    if error:
        raise RuntimeError(error)
    return {"target_dir": str(target_dir), "files": results, "restarted_timers": active}


def active_unit(unit):
    rc, out, err = run(["systemctl", "--user", "is-active", unit], timeout=10)
    return rc == 0 and out.strip() == "active"


def plan_n8n():
    src = N8N_DIR / "database.sqlite"
    dst = N8N_TARGET_DIR / "database.sqlite"
    if src.is_symlink():
        status = "already_migrated" if src.resolve() == dst.resolve() and dst.exists() else "unexpected_symlink"
    elif not src.exists():
        status = "linked_existing_target" if dst.exists() else "missing"
    elif dst.exists():
        status = "target_conflict"
    else:
        status = "migrate"
    try:
        free = shutil.disk_usage(str(N8N_TARGET_DIR if N8N_TARGET_DIR.exists() else Path("/mnt/nvme"))).free
    except OSError:
        free = None
    return {"service": N8N_UNIT, "active": active_unit(N8N_UNIT),
            "target_dir": str(N8N_TARGET_DIR), "free_bytes": free,
            "files": [{"name": "database.sqlite", "status": status, "source": str(src),
                       "target": str(dst),
                       "size_bytes": src.stat().st_size if src.exists() and not src.is_symlink() else None}]}


def apply_n8n():
    if not Path("/mnt/nvme").is_dir():
        raise RuntimeError("/mnt/nvme is not mounted")
    src = N8N_DIR / "database.sqlite"
    N8N_TARGET_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(N8N_TARGET_DIR, 0o700)
    need = (src.stat().st_size * 2 + 16 * 1024 * 1024) if src.exists() and not src.is_symlink() else 0
    free = shutil.disk_usage(str(N8N_TARGET_DIR)).free
    if free < need:
        raise RuntimeError("insufficient free space on %s" % N8N_TARGET_DIR)
    was_active = active_unit(N8N_UNIT)
    if was_active:
        rc, out, err = run(["systemctl", "--user", "stop", N8N_UNIT], timeout=30)
        if rc != 0:
            raise RuntimeError("could not stop %s: %s" % (N8N_UNIT, (err or out)[:160]))
        time.sleep(1.5)
    try:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
        result = migrate_file("database.sqlite", N8N_DIR, N8N_TARGET_DIR, stamp=stamp)
    finally:
        if was_active:
            rc, out, err = run(["systemctl", "--user", "start", N8N_UNIT], timeout=45)
            if rc != 0:
                raise RuntimeError("migrated but failed to restart %s: %s" % (N8N_UNIT, (err or out)[:160]))
    result["service_restarted"] = was_active
    result["target_dir"] = str(N8N_TARGET_DIR)
    return result


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    with tempfile.TemporaryDirectory(prefix="obs-storage-migrate.") as td:
        obs = Path(td) / "obs"
        target = Path(td) / "nvme"
        obs.mkdir(); target.mkdir()
        src = obs / "lifecycle.db"
        con = sqlite3.connect(str(src))
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        con.execute("INSERT INTO t VALUES (1, 'ok')")
        con.commit(); con.close()
        p = plan(obs, target)
        check("plan detects migrate", p["files"][0]["status"] == "migrate")
        res = migrate_file("lifecycle.db", obs, target, stamp="test")
        check("migrate creates symlink", src.is_symlink() and res["status"] == "migrated")
        check("target has data", (target / "lifecycle.db").exists())
        check("backup retained", (obs / "lifecycle.db.pre-nvme-test").exists())
        c = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
        check("data readable via symlink", c.execute("SELECT v FROM t").fetchone()[0] == "ok")
        c.close()
        again = migrate_file("lifecycle.db", obs, target, stamp="test2")
        check("idempotent migrate", again["status"] == "already_migrated")
        check("plan reports migrated", plan(obs, target)["files"][0]["status"] == "already_migrated")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan-n8n", action="store_true")
    ap.add_argument("--apply-n8n", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply_n8n:
        try:
            result = apply_n8n()
        except Exception as exc:
            print("FAIL n8n storage migration: %s" % exc)
            return 1
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args.plan_n8n:
        print(json.dumps(plan_n8n(), indent=2, sort_keys=True))
        return 0
    if args.apply:
        try:
            result = apply()
        except Exception as exc:
            print("FAIL storage migration: %s" % exc)
            return 1
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    print(json.dumps(plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
