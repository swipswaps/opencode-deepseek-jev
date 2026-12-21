#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-user-parity.py — restore ws24 Fedora 45 user-level n8n state from rollback.

The fresh Fedora 45 home lacks the Fedora 43 user-level n8n configuration and
binary. Their data already exists on /mnt/nvme (n8n-data/database.sqlite and
observability-data hot databases). This helper restores only user-level
files/state from the read-only Fedora 43 rollback disk, preserving symlinks and
never overwriting the Fedora 45 recovery units:

  * /home/owner/.n8n (config, keys, nodes, database symlink)
  * n8n binary and node_modules (home ~/.local prefix or /usr/local prefix)
  * source files from /dev/sdb3 are mounted read-only only during --apply

After --apply, the repo's user-level installers create/start the services and
timers (n8n-observability.py --up, n8n-editor-proxy.py --install-service,
observability-cycle.py --install-service, observability-extras.py
--install-user-timer, recovery watchdog installers).

Usage:
  python3 scripts/maintenance/f45-user-parity.py --plan
  sudo python3 scripts/maintenance/f45-user-parity.py --apply
  python3 scripts/maintenance/f45-user-parity.py --self-test
"""

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OWNER_HOME = Path("/home/owner")
ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
STATE_PATH = Path("/mnt/nvme/syswatch/f45-user-parity.json")
FALLBACK_STATE = Path("/var/lib/syswatch/f45-user-parity.json")
N8N_HOME = OWNER_HOME / ".n8n"
N8N_BIN = OWNER_HOME / ".local/bin/n8n"
HOME_NODE_MODULES = OWNER_HOME / ".local/lib/node_modules/n8n"
HOME_HOISTED_MODULES = OWNER_HOME / ".local/node_modules"
SYS_BIN = Path("/usr/local/bin/n8n")
SYS_NODE_MODULES = Path("/usr/local/lib/node_modules/n8n")
USER_UNIT_DIR = OWNER_HOME / ".config/systemd/user"
USER_UNITS = (
    "n8n-metrics.service",
    "n8n-editor-proxy.service",
    "observability-cycle.timer",
    "observability-extras.timer",
    "recovery-panel.timer",
    "host-autoheal.timer",
    "opencode-web-health.timer",
    "opencode-tui-watchdog.timer",
)


_SYNC_STATS = {"files": 0, "last": 0.0}


def say(msg):
    print("[f45-user-parity] " + msg, flush=True)


def rsync_tree(src, dst):
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_dir():
        return None
    if not shutil.which("rsync"):
        return None
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    say("rsync start: %s -> %s" % (src_p, dst_p))
    p = None
    try:
        p = subprocess.Popen(["rsync", "-a", str(src_p) + "/", str(dst_p) + "/"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        start = time.monotonic()
        last = start
        while p.poll() is None:
            time.sleep(1)
            now = time.monotonic()
            if now - last >= 3:
                say("rsync running %ds: %s -> %s" % (int(now - start), src_p, dst_p))
                last = now
        out, err = p.communicate()
        elapsed = int(time.monotonic() - start)
        say("rsync done rc=%s in %ds: %s -> %s %s" % (
            p.returncode, elapsed, src_p, dst_p, (err or out).strip()[:120]))
        return p.returncode == 0
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        say("rsync failed: %s" % str(exc)[:160])
        return False


def run(argv, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def entry_exists(path):
    p = Path(path)
    return p.exists() or p.is_symlink()


def is_mounted(target):
    rc, out, _ = run(["findmnt", "-no", "TARGET", str(target)], timeout=6)
    return rc == 0 and out.strip() == str(target)


def mount_rollback():
    mounted_root = False
    mounted_home = False
    if not ROLLBACK_DEV.exists():
        say("rollback device missing: %s" % ROLLBACK_DEV)
        return False, False
    if not is_mounted(ROLLBACK_ROOT):
        ROLLBACK_ROOT.mkdir(parents=True, exist_ok=True)
        for opt in ("ro,subvol=root", "ro,subvol=/root", "ro"):
            rc, out, err = run(["mount", "-o", opt, str(ROLLBACK_DEV), str(ROLLBACK_ROOT)], timeout=30)
            if rc == 0:
                mounted_root = True
                say("mounted %s on %s (%s)" % (ROLLBACK_DEV, ROLLBACK_ROOT, opt))
                break
        if not mounted_root:
            say("could not mount rollback root: %s" % (err or out).strip()[:160])
    else:
        say("rollback root already mounted at %s" % ROLLBACK_ROOT)
    if not is_mounted(ROLLBACK_HOME):
        ROLLBACK_HOME.mkdir(parents=True, exist_ok=True)
        for opt in ("ro,subvol=home", "ro,subvol=/home"):
            rc, _, _ = run(["mount", "-o", opt, str(ROLLBACK_DEV), str(ROLLBACK_HOME)], timeout=30)
            if rc == 0:
                mounted_home = True
                say("mounted %s on %s (%s)" % (ROLLBACK_DEV, ROLLBACK_HOME, opt))
                break
    else:
        say("rollback home already mounted at %s" % ROLLBACK_HOME)
    return mounted_root, mounted_home


def unmount_rollback(mounted_root, mounted_home):
    if mounted_home:
        run(["umount", str(ROLLBACK_HOME)], timeout=20)
    if mounted_root:
        run(["umount", str(ROLLBACK_ROOT)], timeout=20)


def backup_path(dst, ts):
    return Path(str(dst) + ".f45-orig-" + ts)


def sync_entry(src, dst, ts):
    src_p, dst_p = Path(src), Path(dst)
    if src_p.is_symlink():
        target = os.readlink(src_p)
        if dst_p.is_symlink():
            try:
                if os.readlink(dst_p) == target:
                    return False
            except OSError:
                pass
        if entry_exists(dst_p):
            backup = backup_path(dst_p, ts)
            if not entry_exists(backup):
                if dst_p.is_symlink():
                    os.symlink(os.readlink(dst_p), backup)
                elif dst_p.is_file():
                    shutil.copy2(dst_p, backup)
            if dst_p.is_symlink() or dst_p.is_file():
                dst_p.unlink()
            else:
                return False
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, dst_p)
        return True
    if src_p.is_dir():
        changed = False
        if not dst_p.is_dir():
            dst_p.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copystat(src_p, dst_p)
            except OSError:
                pass
            changed = True
        for child in sorted(src_p.iterdir(), key=lambda p: p.name):
            if sync_entry(child, dst_p / child.name, ts):
                changed = True
        return changed
    if not src_p.is_file():
        return False
    try:
        if dst_p.is_file() and not dst_p.is_symlink():
            ss = src_p.stat()
            ds = dst_p.stat()
            if ss.st_size == ds.st_size and int(ss.st_mtime_ns) == int(ds.st_mtime_ns):
                return False
            if ss.st_size == ds.st_size and src_p.read_bytes() == dst_p.read_bytes():
                return False
    except OSError:
        pass
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if entry_exists(dst_p):
        backup = backup_path(dst_p, ts)
        if not entry_exists(backup):
            if dst_p.is_symlink():
                os.symlink(os.readlink(dst_p), backup)
            else:
                shutil.copy2(dst_p, backup)
        if dst_p.is_symlink() or dst_p.is_file():
            dst_p.unlink()
        else:
            return False
    shutil.copy2(src_p, dst_p)
    _SYNC_STATS["files"] += 1
    now = time.monotonic()
    if now - _SYNC_STATS["last"] >= 3:
        _SYNC_STATS["last"] = now
        say("sync progress: %d file(s) copied so far (current: %s)" % (
            _SYNC_STATS["files"], dst_p.name))
    return True


def chown_tree_owner(path):
    try:
        pw = pwd.getpwnam("owner")
    except KeyError:
        return
    p = Path(path)
    if not entry_exists(p):
        return
    if p.is_symlink():
        try:
            os.lchown(p, pw.pw_uid, pw.pw_gid)
        except OSError:
            pass
        return
    if p.is_file():
        try:
            os.chown(p, pw.pw_uid, pw.pw_gid)
        except OSError:
            pass
        return
    for root, dirs, files in os.walk(p):
        try:
            os.chown(root, pw.pw_uid, pw.pw_gid)
        except OSError:
            pass
        for name in dirs + files:
            q = Path(root) / name
            try:
                if q.is_symlink():
                    os.lchown(q, pw.pw_uid, pw.pw_gid)
                else:
                    os.chown(q, pw.pw_uid, pw.pw_gid)
            except OSError:
                pass


def n8n_binary_path():
    for p in (N8N_BIN, SYS_BIN, Path("/usr/bin/n8n")):
        if entry_exists(p) and (p.exists()):
            return str(p)
    return ""


def user_unit_state(name):
    rc_a, out_a, _ = run(["systemctl", "--user", "is-active", name], timeout=8)
    rc_e, out_e, _ = run(["systemctl", "--user", "is-enabled", name], timeout=8)
    return {
        "file": (USER_UNIT_DIR / name).exists(),
        "active": (out_a.strip() or ("active" if rc_a == 0 else "inactive")),
        "enabled": (out_e.strip() or ("enabled" if rc_e == 0 else "disabled")),
    }


def inventory():
    units = {name: user_unit_state(name) for name in USER_UNITS}
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "n8n_binary": n8n_binary_path(),
        "n8n_home": N8N_HOME.is_dir(),
        "n8n_database": entry_exists(N8N_HOME / "database.sqlite"),
        "home_node_modules": (HOME_NODE_MODULES.is_dir() or
                              (HOME_HOISTED_MODULES / "n8n").is_dir()),
        "home_hoisted_modules": HOME_HOISTED_MODULES.is_dir(),
        "system_node_modules": SYS_NODE_MODULES.is_dir(),
        "system_bin": entry_exists(SYS_BIN),
        "units": units,
        "rollback_dev": ROLLBACK_DEV.exists(),
    }


def planned_actions(inv):
    actions = []
    if not inv["n8n_home"]:
        actions.append("restore /home/owner/.n8n from rollback home (config, keys, nodes, database link)")
    if not inv["n8n_binary"]:
        actions.append("restore n8n binary/node_modules from rollback home or /usr/local prefix")
    missing = [u for u, s in inv["units"].items() if not s["file"]]
    if missing:
        actions.append("install user units via repo installers: " + ", ".join(missing))
    if not actions:
        actions.append("user-level n8n files present; verify services with n8n-observability.py --status")
    return actions


def print_plan(inv):
    print(json.dumps(inv, indent=2, sort_keys=True))
    print("--- planned actions ---")
    for a in planned_actions(inv):
        print("[plan] " + a)
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-user-parity.py --apply")


def link_target_source(rb_home_bin, rb_home, rb_root):
    if not Path(rb_home_bin).is_symlink():
        return None
    try:
        target = os.readlink(rb_home_bin)
    except OSError:
        return None
    if target.startswith("/"):
        t = Path(target)
        try:
            rel = t.relative_to(OWNER_HOME)
            return Path(rb_home) / "owner" / rel
        except ValueError:
            return Path(rb_root) / str(t).lstrip("/")
    return Path(os.path.normpath(str(Path(rb_home_bin).parent) + "/" + target))


def package_from_target(src_resolved):
    if src_resolved is None:
        return None
    p = Path(src_resolved)
    if p.is_file() or p.is_symlink() or p.name.endswith(".js"):
        p = p.parent
    for _ in range(10):
        if p.name == "n8n" and p.parent.name == "node_modules":
            return p
        if p.parent == p:
            break
        p = p.parent
    return None


def map_package_dest(src_pkg, rb_home, rb_root):
    s = str(src_pkg)
    home_owner = str(Path(rb_home) / "owner")
    for base, dest in ((home_owner, OWNER_HOME), (str(rb_root), Path("/"))):
        if s == base or s.startswith(base + "/"):
            rel = Path(s).relative_to(base)
            return dest / rel
    return None


def symlink_target_in_rollback(link_path, rb_home, rb_root):
    target = os.readlink(link_path)
    if target.startswith("/"):
        if target.startswith(str(OWNER_HOME)):
            rel = target[len(str(OWNER_HOME)):].lstrip("/")
            mapped = Path(rb_home) / "owner" / rel
        else:
            mapped = Path(rb_root) / target.lstrip("/")
        return target, mapped, Path(target)
    mapped = Path(os.path.normpath(str(Path(link_path).parent) + "/" + target))
    return target, mapped, None


def restore_hoisted_modules(rb_home, rb_root, ts):
    rb_local_nm = Path(rb_home) / "owner/.local/node_modules"
    if not entry_exists(rb_local_nm):
        say("rollback probe ~/.local/node_modules: missing")
        return 0
    if rb_local_nm.is_symlink():
        target, mapped, host = symlink_target_in_rollback(rb_local_nm, rb_home, rb_root)
        say("rollback ~/.local/node_modules symlink target: %s" % target)
        if host is not None and host.is_dir():
            say("target exists on Fedora 45 at %s; restoring symlink only" % host)
        elif mapped.is_dir():
            dest = map_package_dest(mapped, rb_home, rb_root)
            if dest is not None:
                ok = rsync_tree(mapped, dest)
                if ok is None:
                    ok = sync_entry(mapped, dest, ts)
                say("restored resolved node_modules target: %s -> %s (ok=%s)" % (
                    mapped, dest, bool(ok)))
        else:
            say("rollback node_modules target not found: %s" % mapped)
        n = 1 if sync_entry(rb_local_nm, HOME_HOISTED_MODULES, ts) else 0
        say("restored ~/.local/node_modules symlink (changed=%s)" % bool(n))
        return n
    if rb_local_nm.is_dir():
        ok = rsync_tree(rb_local_nm, HOME_HOISTED_MODULES)
        if ok is None:
            n = 1 if sync_entry(rb_local_nm, HOME_HOISTED_MODULES, ts) else 0
        else:
            n = 1 if ok else 0
        say("restored ~/.local/node_modules directory (ok=%s)" % bool(n))
        return n
    say("rollback probe ~/.local/node_modules: not a directory or symlink")
    return 0


def restore_n8n_from_rollback(rollback_root, rollback_home, ts):
    results = {"n8n_home": 0, "package": 0, "home_bin": 0, "system_bin": 0,
               "home_link": 0, "package_source": ""}
    rb_n8n = Path(rollback_home) / "owner/.n8n"
    if rb_n8n.is_dir():
        n = 1 if sync_entry(rb_n8n, N8N_HOME, ts) else 0
        results["n8n_home"] = n
        say("restored ~/.n8n from rollback home (changed=%s)" % bool(n))
    results["package"] = restore_hoisted_modules(rollback_home, rollback_root, ts)
    rb_home_bin = Path(rollback_home) / "owner/.local/bin/n8n"
    if entry_exists(rb_home_bin):
        if rb_home_bin.is_symlink():
            say("rollback home n8n symlink target: %s" % os.readlink(rb_home_bin))
        results["home_bin"] = 1 if sync_entry(rb_home_bin, N8N_BIN, ts) else 0
        say("restored home n8n binary/symlink (changed=%s)" % bool(results["home_bin"]))
    if not n8n_binary_path():
        pkg_src = package_from_target(link_target_source(rb_home_bin, rollback_home, rollback_root))
        if pkg_src is None or not pkg_src.is_dir():
            pkg_src = None
            candidates = [
                (Path(rollback_home) / "owner/.local/node_modules", HOME_HOISTED_MODULES),
                (Path(rollback_home) / "owner/.local/lib/node_modules/n8n", HOME_NODE_MODULES),
                (Path(rollback_home) / "owner/.npm-global/lib/node_modules/n8n",
                 OWNER_HOME / ".npm-global/lib/node_modules/n8n"),
                (Path(rollback_root) / "usr/local/lib/node_modules/n8n", SYS_NODE_MODULES),
                (Path(rollback_root) / "usr/lib/node_modules/n8n", Path("/usr/lib/node_modules/n8n")),
                (Path(rollback_root) / "usr/share/nodejs/n8n", Path("/usr/share/nodejs/n8n")),
            ]
            candidates.extend((p, map_package_dest(p, rollback_home, rollback_root))
                              for p in sorted(Path(rollback_home).glob("owner/.nvm/versions/node/*/lib/node_modules/n8n")))
            for src, _dst in candidates:
                if src.is_dir():
                    pkg_src = src
                    break
        if pkg_src is not None and pkg_src.is_dir():
            pkg_dst = map_package_dest(pkg_src, rollback_home, rollback_root)
            if pkg_dst is not None:
                results["package_source"] = str(pkg_src)
                ok = rsync_tree(pkg_src, pkg_dst)
                if ok is None:
                    ok = sync_entry(pkg_src, pkg_dst, ts)
                results["package"] = 1 if ok else 0
                say("restored n8n package: %s -> %s (ok=%s)" % (
                    pkg_src, pkg_dst, bool(ok)))
    for src, dst in (
        (Path(rollback_root) / "usr/local/bin/n8n", SYS_BIN),
        (Path(rollback_root) / "usr/bin/n8n", Path("/usr/bin/n8n")),
    ):
        if entry_exists(src) and not entry_exists(dst):
            results["system_bin"] = 1 if sync_entry(src, dst, ts) else 0
            say("restored system n8n binary: %s (changed=%s)" % (dst, bool(results["system_bin"])))
    fallback = next((c for c in (SYS_BIN, Path("/usr/bin/n8n")) if c.exists()), None)
    if N8N_BIN.is_symlink() and not N8N_BIN.exists() and fallback is not None:
        try:
            N8N_BIN.unlink()
        except OSError:
            pass
    if not entry_exists(N8N_BIN) and fallback is not None:
        N8N_BIN.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(fallback), N8N_BIN)
        results["home_link"] = 1
        say("linked %s -> %s" % (N8N_BIN, fallback))
    if N8N_BIN.is_symlink() and not N8N_BIN.exists():
        say("home n8n symlink target still missing: %s" % os.readlink(N8N_BIN))
    return results


def apply():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on this node: sudo python3 scripts/maintenance/f45-user-parity.py --apply")
        return 2
    if not ROLLBACK_DEV.exists():
        print("BLOCKER=wrong_host")
        print("this script restores ws24 user state from /dev/sdb3; run it on ws24, not Lighthouse or Darkhouse")
        print("for peer work use: scripts/remote-run.sh --host HOST --script PATH -- --plan")
        return 2
    mounted_root, mounted_home = mount_rollback()
    try:
        restored_root = ROLLBACK_ROOT if is_mounted(ROLLBACK_ROOT) else Path("/nonexistent")
        restored_home = ROLLBACK_HOME if is_mounted(ROLLBACK_HOME) else Path("/nonexistent")
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        results = restore_n8n_from_rollback(restored_root, restored_home, ts)
        for p in (N8N_HOME, N8N_BIN, OWNER_HOME / ".local/lib/node_modules/n8n",
                  HOME_HOISTED_MODULES, OWNER_HOME / ".npm-global"):
            chown_tree_owner(p)
        inv = inventory()
        state = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "results": results, "inventory": inv}
        path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as exc:
            say("could not write state %s: %s" % (path, exc))
        ok = bool(inv["n8n_binary"] and inv["n8n_home"])
        print("[verify] n8n_binary=%s n8n_home=%s n8n_database=%s" % (
            inv["n8n_binary"], inv["n8n_home"], inv["n8n_database"]))
        print("[verify] home_node_modules=%s home_hoisted_modules=%s system_node_modules=%s system_bin=%s" % (
            inv["home_node_modules"], inv["home_hoisted_modules"],
            inv["system_node_modules"], inv["system_bin"]))
        print("[verify] units_present=%d/%d" % (
            sum(1 for u in inv["units"].values() if u["file"]), len(inv["units"])))
        print("result: %s" % ("PASS" if ok else "PARTIAL"))
        say("next: python3 scripts/maintenance/migrate-observability-storage.py --plan")
        say("next: python3 scripts/maintenance/n8n-observability.py --up")
        say("next: python3 scripts/maintenance/n8n-editor-proxy.py --install-service")
        say("next: python3 scripts/maintenance/observability-cycle.py --install-service")
        say("next: python3 scripts/maintenance/observability-extras.py --install-user-timer")
        return 0 if ok else 1
    finally:
        unmount_rollback(mounted_root, mounted_home)


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        src = base / "src"
        dst = base / "dst"
        (src / "nodes").mkdir(parents=True)
        (src / "config").write_text("encryptionKey=test\n", encoding="utf-8")
        (src / "nodes" / "pkg.json").write_text("{\"name\":\"pkg\"}\n", encoding="utf-8")
        os.symlink("/mnt/nvme/n8n-data/database.sqlite", src / "database.sqlite")
        check("first sync changes tree", sync_entry(src, dst, "T1"))
        check("config copied", (dst / "config").read_text() == "encryptionKey=test\n")
        check("nested file copied", (dst / "nodes" / "pkg.json").is_file())
        check("symlink preserved", (dst / "database.sqlite").is_symlink() and
              os.readlink(dst / "database.sqlite") == "/mnt/nvme/n8n-data/database.sqlite")
        check("second sync is idempotent", not sync_entry(src, dst, "T2"))
        (src / "config").write_text("encryptionKey=changed\n", encoding="utf-8")
        check("changed file syncs", sync_entry(src, dst, "T3"))
        backup = backup_path(dst / "config", "T3")
        check("changed file backup kept", backup.is_file() and
              "encryptionKey=test" in backup.read_text())
        check("changed content applied", (dst / "config").read_text() == "encryptionKey=changed\n")
        if shutil.which("rsync"):
            rsrc = base / "rsrc"
            rdst = base / "rdst"
            (rsrc / "pkg" / "bin").mkdir(parents=True)
            (rsrc / "pkg" / "bin" / "cli.js").write_text("#!/usr/bin/env node\n", encoding="utf-8")
            os.symlink("cli.js", rsrc / "pkg" / "bin" / "link.js")
            check("rsync tree restore works", rsync_tree(rsrc, rdst) is True)
            check("rsync preserves nested file", (rdst / "pkg" / "bin" / "cli.js").is_file())
            check("rsync preserves symlink", (rdst / "pkg" / "bin" / "link.js").is_symlink())
    inv = {"n8n_home": False, "n8n_binary": "", "units": {u: {"file": False} for u in USER_UNITS}}
    acts = planned_actions(inv)
    check("plan lists n8n home/binary restore",
          any(".n8n" in a for a in acts) and any("n8n binary" in a for a in acts))
    check("package_from_target finds nested package",
          package_from_target(Path("/x/node_modules/n8n/bin/n8n")) == Path("/x/node_modules/n8n"))
    inv2 = {"n8n_home": True, "n8n_binary": "/usr/bin/n8n",
            "units": {u: {"file": True} for u in USER_UNITS}}
    check("complete inventory plans no restore", planned_actions(inv2) == [
        "user-level n8n files present; verify services with n8n-observability.py --status"])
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
    print_plan(inventory())
    return 0


if __name__ == "__main__":
    sys.exit(main())
