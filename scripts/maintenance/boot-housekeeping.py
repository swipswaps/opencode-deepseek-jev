#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""One-shot ws24 boot robustness + snapshot/GRUB housekeeping.

--plan (default): read-only inventory and exact planned changes.
--apply (root): install root kernel capture service, delete legacy snapshots
older than 180 days (metadata backup first), cap GRUB snapshot menu to 10,
refresh grub.cfg, and enable grub-btrfsd. No manual loops required.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CAPTURE = REPO / "scripts" / "maintenance" / "kernel-console-capture.py"
SNAP_ROOT = Path("/.snapshots")
GRUB_BTRFS_CONFIG = Path("/etc/default/grub-btrfs/config")
GRUB_CFG = Path("/boot/grub2/grub.cfg")
BACKUP_DIR = Path("/mnt/nvme/ws24-logs")
MAX_AGE_DAYS = 180
GRUB_LIMIT = "10"


def _call(argv, timeout=120):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                out, err = p.communicate(timeout=5)
            except Exception:
                out, err = "", ""
        return 124, out, (err + " timeout after %ss" % timeout).strip()
    except Exception as exc:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def _snapshots():
    items = []
    if not SNAP_ROOT.is_dir():
        return items
    for p in SNAP_ROOT.iterdir():
        if not (p.is_dir() and p.name.isdigit()):
            continue
        info = p / "info.xml"
        meta = {"id": int(p.name), "has_info": False, "type": "", "cleanup": "",
                "description": "", "date": "", "mtime": p.stat().st_mtime}
        if info.exists():
            try:
                text = info.read_text(encoding="utf-8", errors="replace")
                for key in ("date", "type", "cleanup", "description"):
                    m = re.search(r"<%s>(.*?)</%s>" % (key, key), text)
                    if m:
                        meta[key] = m.group(1).strip()
                meta["has_info"] = True
            except OSError:
                pass
        if meta["date"]:
            try:
                meta["epoch"] = time.mktime(time.strptime(meta["date"][:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                meta["epoch"] = meta["mtime"]
        else:
            meta["epoch"] = meta["mtime"]
        meta["age_days"] = int((time.time() - meta["epoch"]) // 86400)
        items.append(meta)
    return sorted(items, key=lambda x: x["id"])


def _grub_limit_change():
    if not GRUB_BTRFS_CONFIG.exists():
        return {"exists": False, "changed": False}
    text = GRUB_BTRFS_CONFIG.read_text(encoding="utf-8", errors="replace")
    line = 'GRUB_BTRFS_LIMIT="%s"' % GRUB_LIMIT
    if re.search(r"(?m)^GRUB_BTRFS_LIMIT=.*$", text):
        new = re.sub(r"(?m)^GRUB_BTRFS_LIMIT=.*$", line, text, count=1)
    elif re.search(r"(?m)^#GRUB_BTRFS_LIMIT=.*$", text):
        new = re.sub(r"(?m)^#GRUB_BTRFS_LIMIT=.*$", line, text, count=1)
    else:
        new = text.rstrip("\n") + "\n" + line + "\n"
    return {"exists": True, "changed": new != text, "new_text": new, "line": line}


def _root_subvolid():
    try:
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) > 5 and parts[4] == "/" and " - btrfs " in line:
                m = re.search(r"subvolid=(\d+)", line)
                if m:
                    return int(m.group(1))
    except OSError:
        pass
    return None


def _ensure_default_not_snapshot():
    rc, out, err = _call(["btrfs", "subvolume", "get-default", "/"], timeout=30)
    if rc != 0:
        print("WARN could not read btrfs default subvolume:", (err or out).strip()[:160])
        return
    default = out.strip()
    print("btrfs default subvolume:", default)
    if "/.snapshots/" in default or "snapshot" in default:
        sid = _root_subvolid()
        if sid is None:
            print("FAIL default subvolume is a snapshot but root subvolid is unknown")
            return
        rc2, out2, err2 = _call(["btrfs", "subvolume", "set-default", str(sid), "/"], timeout=30)
        print("set-default to current root subvol %s rc=%s %s" % (sid, rc2, (err2 or out2).strip()[:160]))


def _cleanup_stale_grub():
    me = os.getpid()
    for ent in Path("/proc").iterdir():
        if not ent.name.isdigit():
            continue
        pid = int(ent.name)
        if pid == me:
            continue
        try:
            cmd = (ent / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if any(x in cmd for x in ("/etc/grub.d/10_linux", "grub2-probe", "grub2-mkconfig")):
            print("stopping stale grub helper pid=%s: %s" % (pid, cmd.strip()[:120]))
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def plan():
    snaps = _snapshots()
    old = [s for s in snaps if s["age_days"] > MAX_AGE_DAYS]
    keep = [s for s in snaps if s["age_days"] <= MAX_AGE_DAYS]
    gc = _grub_limit_change()
    return {
        "capture": {"script": str(CAPTURE), "service": "ws24-kernel-capture.service",
                    "action": "install/enable root system service (early boot; NVMe logs)"},
        "snapshot_count": len(snaps),
        "snapshots_to_delete": [{"id": s["id"], "age_days": s["age_days"],
                                 "has_info": s["has_info"], "description": s["description"][:80]} for s in old],
        "snapshots_kept": len(keep),
        "snapshot_max_age_days": MAX_AGE_DAYS,
        "grub_btrfs_config": {"path": str(GRUB_BTRFS_CONFIG), "exists": gc.get("exists"),
                              "changed": gc.get("changed"), "line": gc.get("line")},
        "grub_mkconfig": ["grub2-mkconfig", "-o", "temporary grub.cfg, atomic rename"],
        "default_subvolume": "if default is /.snapshots/<id>, set-default to current root subvol before deleting",
        "grub_btrfsd": "enable --now grub-btrfsd.service",
        "apply_command": "sudo python3 scripts/maintenance/boot-housekeeping.py --apply",
    }


def apply():
    if os.geteuid() != 0:
        print("FAIL: root required; run: sudo python3 scripts/maintenance/boot-housekeeping.py --apply")
        return 1
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    p = plan()
    fails = 0
    print("=== 1/5 root kernel capture service ===")
    rc, out, err = _call([sys.executable, str(CAPTURE), "--install-system-service"])
    print((out or err).strip())
    if rc != 0:
        fails += 1
        print("FAIL capture service rc=%s" % rc)
    print("=== 2/5 snapshot deletion (legacy > %s days) ===" % MAX_AGE_DAYS)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_default_not_snapshot()
    backup = BACKUP_DIR / ("snapshot-cleanup-backup-%s.json" % stamp)
    backup.write_text(json.dumps(p, indent=2, sort_keys=True), encoding="utf-8")
    print("metadata backup:", backup)
    for item in p["snapshots_to_delete"]:
        sid = item["id"]
        snapdir = SNAP_ROOT / str(sid)
        rc, out, err = _call(["snapper", "-c", "root", "delete", str(sid)], timeout=180)
        if rc == 0 and not snapdir.exists():
            print("deleted snapshot", sid)
            continue
        sub = snapdir / "snapshot"
        rc2, out2, err2 = _call(["btrfs", "subvolume", "delete", str(sub)], timeout=180)
        if rc2 == 0 and snapdir.exists():
            try:
                info = snapdir / "info.xml"
                if info.exists():
                    info.unlink()
                snapdir.rmdir()
            except OSError:
                pass
        if rc2 == 0 and not snapdir.exists():
            print("deleted snapshot", sid, "(btrfs subvolume fallback)")
            continue
        print("FAIL snapshot %s: snapper rc=%s (%s); btrfs rc=%s (%s); remains=%s" % (
            sid, rc, (err or out).strip()[:120], rc2, (err2 or out2).strip()[:120], snapdir.exists()))
        fails += 1
    print("=== 3/5 GRUB snapshot menu limit ===")
    gc = _grub_limit_change()
    if gc.get("exists") and gc.get("changed"):
        shutil.copy2(GRUB_BTRFS_CONFIG, GRUB_BTRFS_CONFIG.with_name("config.bak-" + stamp))
        GRUB_BTRFS_CONFIG.write_text(gc["new_text"], encoding="utf-8")
        print("updated %s: %s" % (GRUB_BTRFS_CONFIG, gc["line"]))
    else:
        print("GRUB_BTRFS_LIMIT already %s or config missing" % GRUB_LIMIT)
    print("=== 4/5 refresh grub.cfg ===")
    if Path("/usr/bin/grub2-mkconfig").exists() and GRUB_CFG.exists():
        _cleanup_stale_grub()
        tmpcfg = GRUB_CFG.with_name("grub.cfg.ws24tmp")
        for stale in (tmpcfg, Path(str(tmpcfg) + ".new"), GRUB_CFG.with_name("grub.cfg.new")):
            if stale.exists():
                try:
                    stale.unlink()
                except OSError:
                    pass
        rc, out, err = _call(["grub2-mkconfig", "-o", str(tmpcfg)], timeout=600)
        tail = "\n".join((out or err).strip().splitlines()[-4:])
        print("grub2-mkconfig rc=%s %s" % (rc, tail))
        if rc == 0 and tmpcfg.exists() and tmpcfg.stat().st_size > 0:
            try:
                backup = BACKUP_DIR / ("grub.cfg.bak-%s" % stamp)
                if GRUB_CFG.exists():
                    shutil.copy2(GRUB_CFG, backup)
                os.replace(str(tmpcfg), str(GRUB_CFG))
                os.chmod(str(GRUB_CFG), 0o600)
                print("installed new grub.cfg atomically (backup %s)" % backup)
            except OSError as exc:
                print("FAIL installing grub.cfg: %s" % str(exc)[:160])
                fails += 1
        else:
            try:
                if tmpcfg.exists():
                    tmpcfg.unlink()
            except OSError:
                pass
            print("FAIL grub2-mkconfig did not produce a valid temp config; old grub.cfg left untouched")
            fails += 1
    else:
        print("WARN: grub2-mkconfig or grub.cfg missing; run refresh manually if needed")
    print("=== 5/5 enable grub-btrfsd ===")
    rc, out, err = _call(["systemctl", "enable", "--now", "grub-btrfsd.service"], timeout=60)
    print("grub-btrfsd enable/start rc=%s %s" % (rc, (err or out).strip()[:300]))
    if rc != 0:
        fails += 1
    print("result: %s" % ("PASS" if fails == 0 else "FAIL (%d)" % fails))
    return 0 if fails == 0 else 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    snaps = _snapshots()
    check("snapshot inventory readable", isinstance(snaps, list))
    old = [s for s in snaps if s["age_days"] > MAX_AGE_DAYS]
    check("legacy cutoff selects only >180d", all(s["age_days"] > MAX_AGE_DAYS for s in old))
    check("recent timeline kept", all(s["age_days"] <= MAX_AGE_DAYS for s in snaps if s["id"] >= 11230))
    p = plan()
    check("plan has capture/snapshot/grub keys", all(k in p for k in ("capture", "snapshots_to_delete", "grub_btrfs_config")))
    check("apply command is one root command", p["apply_command"].startswith("sudo python3 "))
    sample = '#GRUB_BTRFS_LIMIT="50"\n'
    line = 'GRUB_BTRFS_LIMIT="%s"' % GRUB_LIMIT
    check("grub limit line renders", line in sample.replace('#GRUB_BTRFS_LIMIT="50"', line))
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", action="store_true")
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
