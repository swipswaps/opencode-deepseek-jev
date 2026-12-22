#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""nebula-lighthouse-endpoints.py — set static_host_map endpoints for the Lighthouse.

Fixes stale DHCP LAN endpoints (e.g. Darkhouse still pointing at Lighthouse
192.168.4.45 after Lighthouse moved to 192.168.4.25). --apply backs up config,
replaces the static_host_map list for the lighthouse Nebula IP with the supplied
comma-separated endpoints, validates with `nebula -test`, restarts nebula, and
restores the backup if validation/restart fails.

Usage:
  sudo python3 scripts/maintenance/nebula-lighthouse-endpoints.py --plan --endpoints 192.168.4.25:4242,100.70.43.78:4242
  sudo python3 scripts/maintenance/nebula-lighthouse-endpoints.py --apply --endpoints 192.168.4.25:4242,100.70.43.78:4242
  python3 scripts/maintenance/nebula-lighthouse-endpoints.py --self-test
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_CONFIG = Path("/etc/nebula/config.yml")


def say(msg):
    print("[lighthouse-endpoints] " + msg, flush=True)


def run(argv, timeout=30):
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


def parse_endpoints(raw):
    out = []
    for item in raw.split(","):
        item = item.strip()
        if item and item not in out:
            out.append(item)
    return out


def replace_endpoints(text, lighthouse_ip, endpoints):
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == "static_host_map:":
            start = i
            break
    if start is None:
        raise ValueError("no top-level static_host_map: block")
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].strip() and not lines[j].startswith(" "):
            end = j
            break
    key_idx = None
    for i in range(start + 1, end):
        if lines[i].strip().rstrip(":") == lighthouse_ip and lines[i].strip().endswith(":"):
            key_idx = i
            break
    if key_idx is None:
        lines[end:end] = ["  %s:" % lighthouse_ip] + ["  - %s" % ep for ep in endpoints]
        return "\n".join(lines) + "\n"
    item_end = key_idx + 1
    while item_end < end and (not lines[item_end].strip() or lines[item_end].strip().startswith("- ")):
        item_end += 1
    new_items = ["  - %s" % ep for ep in endpoints]
    existing = [line.strip()[1:].strip() for line in lines[key_idx + 1:item_end]
                if line.strip().startswith("- ")]
    if existing == endpoints:
        return text
    lines[key_idx + 1:item_end] = new_items
    return "\n".join(lines) + "\n"


def atomic_write(path, text):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        if path.exists() and os.geteuid() == 0:
            st0 = path.stat()
            try:
                os.chown(tmp, st0.st_uid, st0.st_gid)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def validate(path):
    rc, out, err = run(["nebula", "-test", "-config", str(path)], timeout=30)
    return rc == 0, (err or out).strip()[-300:]


def has_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=5)
    return rc == 0 and "10.100.0." in out


def plan(config_path, lighthouse_ip, endpoints):
    try:
        text = Path(config_path).read_text(encoding="utf-8")
    except OSError as exc:
        say("unreadable %s: %s (run with sudo/root)" % (config_path, exc))
        return 2
    updated = replace_endpoints(text, lighthouse_ip, endpoints)
    say("config=%s lighthouse=%s endpoints=%s needs_apply=%s" % (
        config_path, lighthouse_ip, ",".join(endpoints), updated != text))
    return 0


def apply(config_path, lighthouse_ip, endpoints):
    if os.geteuid() != 0:
        say("root privileges required for --apply; run with sudo")
        return 2
    config_path = Path(config_path)
    if not config_path.is_file():
        say("FAIL config missing: %s" % config_path)
        return 1
    original = config_path.read_text(encoding="utf-8")
    try:
        updated = replace_endpoints(original, lighthouse_ip, endpoints)
    except ValueError as exc:
        say("FAIL: %s" % exc)
        return 1
    if updated == original:
        say("already configured lighthouse=%s endpoints=%s" % (lighthouse_ip, ",".join(endpoints)))
        return 0
    backup = config_path.with_name(config_path.name + ".bak-lighthouse-" +
                                   time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    shutil.copy2(config_path, backup)
    os.chmod(backup, 0o600)
    atomic_write(config_path, updated)
    ok, detail = validate(config_path)
    if not ok:
        shutil.copy2(backup, config_path)
        say("FAIL nebula -test rejected config; restored backup: %s" % detail)
        return 1
    rc, out, err = run(["systemctl", "restart", "nebula.service"], timeout=30)
    time.sleep(2.0)
    rc2, out2, err2 = run(["systemctl", "is-active", "nebula.service"], timeout=5)
    active = out2.strip().splitlines()[0] if out2.strip() else (err2.strip()[:80] or "unknown")
    mesh_ok = has_mesh_ip()
    if rc != 0 or active != "active" or not mesh_ok:
        shutil.copy2(backup, config_path)
        run(["systemctl", "restart", "nebula.service"], timeout=30)
        say("FAIL restart active=%s mesh_ip=%s; restored backup" % (active, mesh_ok))
        return 1
    for ep in endpoints:
        host = ep.rsplit(":", 1)[0]
        if host.count(":") == 0:
            run(["ip", "neigh", "flush", "to", host], timeout=5)
    say("applied lighthouse=%s endpoints=%s active=%s mesh_ip=%s backup=%s" % (
        lighthouse_ip, ",".join(endpoints), active, mesh_ok, backup))
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    sample = ("lighthouse:\n  am_lighthouse: false\nstatic_host_map:\n"
              "  10.100.0.1:\n  - 192.168.4.45:4242\ntun:\n  dev: nebula0\n")
    updated = replace_endpoints(sample, "10.100.0.1", ["192.168.4.25:4242", "100.70.43.78:4242"])
    check("replaces stale endpoint", "192.168.4.45:4242" not in updated)
    check("adds both endpoints", "192.168.4.25:4242" in updated and "100.70.43.78:4242" in updated)
    check("keeps tun block", "tun:" in updated and updated.index("100.70.43.78:4242") < updated.index("tun:"))
    same = replace_endpoints(updated, "10.100.0.1", ["192.168.4.25:4242", "100.70.43.78:4242"])
    check("idempotent", same == updated)
    with tempfile.TemporaryDirectory(prefix="lighthouse-endpoints-selftest.") as tmp:
        path = Path(tmp) / "config.yml"
        path.write_text(sample, encoding="utf-8")
        atomic_write(path, updated)
        check("atomic write", path.read_text(encoding="utf-8") == updated)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--lighthouse-ip", default="10.100.0.1")
    ap.add_argument("--endpoints", required=False, default="")
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    endpoints = parse_endpoints(args.endpoints)
    if not endpoints:
        say("FAIL --endpoints is required (comma-separated host:port)")
        return 2
    if args.apply:
        return apply(args.config, args.lighthouse_ip, endpoints)
    return plan(args.config, args.lighthouse_ip, endpoints)


if __name__ == "__main__":
    sys.exit(main())
