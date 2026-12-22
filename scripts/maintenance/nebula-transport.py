#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""nebula-transport.py — make Nebula's underlay policy explicit IPv4-only.

Nebula 1.9.x with `listen.host: 0.0.0.0` still advertises IPv6 underlay
addresses from Wi-Fi interfaces; peers then try IPv6 handshakes from an IPv4
socket and log "Listener is IPv4, but writing to IPv6 remote". This script adds
the documented IPv4-only allow lists under `lighthouse:`:

  local_allow_list:
    "0.0.0.0/0": true
    "::/0": false
  remote_allow_list:
    "0.0.0.0/0": true
    "::/0": false

`--apply` backs up the config, validates with `nebula -test`, restarts
nebula.service, verifies nebula0 still has the 10.100.x address, and restores
the backup if validation or restart fails. Host IPv6 stays enabled for other
services.

Usage:
  sudo python3 scripts/maintenance/nebula-transport.py --plan
  sudo python3 scripts/maintenance/nebula-transport.py --apply
  sudo python3 scripts/maintenance/nebula-transport.py --apply --no-restart
  sudo python3 scripts/maintenance/nebula-transport.py --rollback PATH
  python3 scripts/maintenance/nebula-transport.py --self-test
"""

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_CONFIG = Path("/etc/nebula/config.yml")
STATE_PATH = Path("/mnt/nvme/syswatch/nebula-transport.json")
FALLBACK_STATE = Path("/var/lib/syswatch/nebula-transport.json")


def say(msg):
    print("[nebula-transport] " + msg, flush=True)


def run(argv, timeout=20):
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def lighthouse_block(lines):
    start = None
    base_indent = 0
    for i, line in enumerate(lines):
        if line.rstrip() == "lighthouse:":
            start = i
            base_indent = len(line) - len(line.lstrip(" "))
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= base_indent:
            end = j
            break
    return start, end, base_indent


def listen_block(lines):
    start = None
    base_indent = 0
    for i, line in enumerate(lines):
        if line.rstrip() == "listen:":
            start = i
            base_indent = len(line) - len(line.lstrip(" "))
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= base_indent:
            end = j
            break
    return start, end, base_indent


def analyze(text):
    lines = text.splitlines()
    block = lighthouse_block(lines)
    info = {
        "has_lighthouse": block is not None,
        "has_local_allow_list": False,
        "has_remote_allow_list": False,
        "listen_host_ipv4": False,
        "listen_port": "",
        "needs_apply": False,
    }
    current_section = ""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("listen:"):
            current_section = "listen"
            continue
        if stripped.startswith("lighthouse:"):
            current_section = "lighthouse"
            continue
        if not line.startswith(" "):
            current_section = ""
        if stripped.startswith("local_allow_list:") and current_section == "lighthouse":
            info["has_local_allow_list"] = True
        if stripped.startswith("remote_allow_list:") and current_section == "lighthouse":
            info["has_remote_allow_list"] = True
        if stripped.startswith("host:") and current_section == "listen":
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            info["listen_host_ipv4"] = value == "0.0.0.0"
        if stripped.startswith("port:") and current_section == "listen":
            info["listen_port"] = stripped.split(":", 1)[1].strip().strip('"').strip("'")
    info["needs_apply"] = bool(
        info["has_lighthouse"] and (
            not info["has_local_allow_list"] or not info["has_remote_allow_list"] or
            info["listen_port"] != "4242"
        )
    )
    return info


def add_ipv4_allow_lists(text, listen_port=4242):
    info = analyze(text)
    if not info["has_lighthouse"]:
        raise ValueError("no top-level lighthouse: block found")
    lines = text.splitlines()
    if not info["has_local_allow_list"] or not info["has_remote_allow_list"]:
        start, end, base_indent = lighthouse_block(lines)
        child = " " * (base_indent + 2)
        value = " " * (base_indent + 4)
        insert = []
        if not info["has_local_allow_list"]:
            insert.extend([
                child + "local_allow_list:",
                value + '"0.0.0.0/0": true',
                value + '"::/0": false',
            ])
        if not info["has_remote_allow_list"]:
            insert.extend([
                child + "remote_allow_list:",
                value + '"0.0.0.0/0": true',
                value + '"::/0": false',
            ])
        lines[end:end] = insert
    listen = listen_block(lines)
    if listen is None:
        raise ValueError("no top-level listen: block found")
    start, end, base_indent = listen
    found = False
    for i in range(start + 1, end):
        if lines[i].strip().startswith("port:"):
            lines[i] = " " * (base_indent + 2) + "port: %d" % int(listen_port)
            found = True
            break
    if not found:
        lines.insert(end, " " * (base_indent + 2) + "port: %d" % int(listen_port))
    return "\n".join(lines) + "\n"


def atomic_write(path, text):
    path = Path(path)
    stat0 = path.stat() if path.exists() else None
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, stat.S_IMODE(stat0.st_mode) if stat0 else 0o600)
        if stat0 is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, stat0.st_uid, stat0.st_gid)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_state(doc):
    path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.tmp.%d" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return str(path)


def nebula_has_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=5)
    return rc == 0 and "10.100.0." in out


def nebula_validate(path):
    rc, out, err = run(["nebula", "-test", "-config", str(path)], timeout=30)
    return rc == 0, (err or out).strip()[-300:]


def apply_config(config_path, restart=True, listen_port=4242):
    if os.geteuid() != 0:
        say("root privileges required for --apply")
        say("run in your terminal: sudo python3 %s --apply" % os.path.abspath(__file__))
        return 2
    config_path = Path(config_path)
    if not config_path.exists():
        say("FAIL config missing: %s" % config_path)
        return 1
    original = config_path.read_text(encoding="utf-8")
    before = analyze(original)
    if not before["has_lighthouse"]:
        say("FAIL no lighthouse: block in %s" % config_path)
        return 1
    if not before["needs_apply"]:
        say("already configured: local_allow_list=%s remote_allow_list=%s listen_port=%s" % (
            before["has_local_allow_list"], before["has_remote_allow_list"], before["listen_port"]))
        return 0
    try:
        updated = add_ipv4_allow_lists(original, listen_port=listen_port)
    except ValueError as exc:
        say("FAIL: %s" % exc)
        return 1
    backup = config_path.with_name(config_path.name + ".bak-transport-" +
                                   time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    shutil.copy2(config_path, backup)
    os.chmod(backup, 0o600)
    if os.geteuid() == 0:
        try:
            st0 = config_path.stat()
            os.chown(backup, st0.st_uid, st0.st_gid)
        except OSError:
            pass
    atomic_write(config_path, updated)
    ok, detail = nebula_validate(config_path)
    if not ok:
        shutil.copy2(backup, config_path)
        say("FAIL nebula -test rejected config; restored %s: %s" % (config_path, detail))
        return 1
    say("applied IPv4-only allow lists and listen.port=%s; backup=%s" % (listen_port, backup))
    result = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "config": str(config_path),
              "backup": str(backup), "applied": True, "restarted": False, "ok": True}
    if restart:
        rc, out, err = run(["systemctl", "restart", "nebula.service"], timeout=30)
        if rc != 0:
            shutil.copy2(backup, config_path)
            run(["systemctl", "restart", "nebula.service"], timeout=30)
            say("FAIL restart; restored backup: %s" % ((err or out).strip()[-200:] or rc))
            return 1
        time.sleep(2.0)
        rc, out, err = run(["systemctl", "is-active", "nebula.service"], timeout=5)
        active = out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown")
        has_ip = nebula_has_mesh_ip()
        result.update({"restarted": True, "active": active, "mesh_ip_present": has_ip})
        if active != "active" or not has_ip:
            shutil.copy2(backup, config_path)
            run(["systemctl", "restart", "nebula.service"], timeout=30)
            say("FAIL post-restart active=%s mesh_ip=%s; restored backup" % (active, has_ip))
            return 1
        say("nebula.service active=%s mesh_ip_present=%s" % (active, has_ip))
    result["state_path"] = write_state(result)
    say("result: PASS state=%s" % result["state_path"])
    return 0


def rollback(backup_path, config_path=DEFAULT_CONFIG, restart=True):
    if os.geteuid() != 0:
        say("root privileges required for --rollback; run with sudo")
        return 2
    backup_path = Path(backup_path)
    if not backup_path.is_file():
        say("FAIL backup missing: %s" % backup_path)
        return 1
    shutil.copy2(backup_path, config_path)
    say("restored %s from %s" % (config_path, backup_path))
    if restart:
        rc, out, err = run(["systemctl", "restart", "nebula.service"], timeout=30)
        say("restart rc=%d active=%s" % (rc, run(["systemctl", "is-active", "nebula.service"], timeout=5)[1].strip()))
        return 0 if rc == 0 else 1
    return 0


def plan(config_path):
    try:
        text = Path(config_path).read_text(encoding="utf-8")
    except OSError as exc:
        say("unreadable %s: %s (run with sudo/root)" % (config_path, exc))
        return 2
    info = analyze(text)
    info["config"] = str(config_path)
    info["action"] = "add IPv4-only local_allow_list + remote_allow_list" if info["needs_apply"] else "none"
    say("config=%s has_lighthouse=%s listen_host_ipv4=%s listen_port=%s local_allow_list=%s remote_allow_list=%s needs_apply=%s" % (
        config_path, info["has_lighthouse"], info["listen_host_ipv4"], info["listen_port"] or "unset",
        info["has_local_allow_list"], info["has_remote_allow_list"], info["needs_apply"]))
    if info["needs_apply"]:
        say("underlay policy: IPv4 only (local + remote allow lists) + fixed listen port 4242; host IPv6 remains enabled")
    return 0 if info["has_lighthouse"] else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    sample = "firewall:\n  inbound: []\nlighthouse:\n  am_lighthouse: true\n  interval: 10\nlisten:\n  host: 0.0.0.0\n  port: 0\ntun:\n  dev: nebula0\n"
    before = analyze(sample)
    check("detects missing allow lists and dynamic port",
          before["has_lighthouse"] and not before["has_local_allow_list"] and
          before["listen_port"] == "0" and before["needs_apply"])
    updated = add_ipv4_allow_lists(sample)
    after = analyze(updated)
    check("adds local_allow_list", after["has_local_allow_list"])
    check("adds remote_allow_list", after["has_remote_allow_list"])
    check("sets fixed listen port 4242", after["listen_port"] == "4242")
    check("keeps listen host detection", after["listen_host_ipv4"])
    check("inserted before next top-level key",
          updated.index("remote_allow_list:") < updated.index("listen:"))
    check("denies IPv6 explicitly", updated.count('"::/0": false') == 2)
    check("allows IPv4 explicitly", updated.count('"0.0.0.0/0": true') == 2)
    again = add_ipv4_allow_lists(updated)
    after2 = analyze(again)
    check("idempotent config", not after2["needs_apply"] and again == updated)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--rollback", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.rollback:
        return rollback(args.rollback, args.config, restart=not args.no_restart)
    if args.apply:
        return apply_config(args.config, restart=not args.no_restart)
    return plan(args.config)


if __name__ == "__main__":
    sys.exit(main())
