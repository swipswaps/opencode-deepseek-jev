#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""Break the firewalld <-> docker ordering cycle that starts dockerd before containerd.

Fedora's docker.service is After=containerd.service/firewalld.service. The local
drop-in /etc/systemd/system/firewalld.service.d/after-docker.conf adds
After=docker.service + Wants=docker.service, creating a cycle. systemd then
deletes containerd.service/start and firewalld.service/start; dockerd starts
without containerd, fails to restore running containers, and leaves them
"Running" with no containerd Task. This script backs up and removes the
docker-ordering lines from that drop-in, reloads systemd, and verifies.

  python3 scripts/maintenance/docker-order-guard.py --plan
  sudo python3 scripts/maintenance/docker-order-guard.py --apply
  python3 scripts/maintenance/docker-order-guard.py --self-test
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

DROPIN = Path("/etc/systemd/system/firewalld.service.d/after-docker.conf")
BACKUP_DIR = Path("/mnt/nvme/ws24-logs")


def _clean(text):
    keep = []
    removed = []
    for line in text.splitlines():
        s = line.strip()
        if s in ("After=docker.service", "Wants=docker.service"):
            removed.append(s)
        else:
            keep.append(line)
    # Drop a [Unit] header if no non-comment settings remain.
    has_setting = any(x.strip() and not x.strip().startswith("#") and not x.strip().startswith("[") for x in keep)
    if not has_setting:
        keep = []
    return "\n".join(keep).strip() + ("\n" if keep else ""), removed


def _call(argv, timeout=30):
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


def plan():
    exists = DROPIN.exists()
    text = DROPIN.read_text(encoding="utf-8", errors="replace") if exists else ""
    new_text, removed = _clean(text) if exists else ("", [])
    return {"dropin": str(DROPIN), "exists": exists, "removed_lines": removed,
            "action": ("backup and remove drop-in" if exists and not new_text else
                       "backup and rewrite drop-in without docker ordering" if removed else
                       "no change (drop-in absent or clean)"),
            "apply_command": "sudo python3 scripts/maintenance/docker-order-guard.py --apply"}


def apply():
    if os.geteuid() != 0:
        print("FAIL: root required; run: sudo python3 scripts/maintenance/docker-order-guard.py --apply")
        return 1
    p = plan()
    if not p["removed_lines"] and not DROPIN.exists():
        print("already clean: drop-in absent")
    else:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup = BACKUP_DIR / ("firewalld-after-docker.conf.bak-" + stamp)
        if DROPIN.exists():
            shutil.copy2(DROPIN, backup)
            new_text, _removed = _clean(DROPIN.read_text(encoding="utf-8", errors="replace"))
            if new_text:
                DROPIN.write_text(new_text, encoding="utf-8")
                print("rewrote", DROPIN)
            else:
                DROPIN.unlink()
                print("removed", DROPIN, "backup", backup)
        else:
            print("no drop-in; backup", backup)
    rc, out, err = _call(["systemctl", "daemon-reload"])
    print("daemon-reload rc=%s %s" % (rc, (err or out).strip()[:160]))
    _, fw_out, _ = _call(["systemctl", "show", "firewalld.service", "-p", "After", "-p", "Before"])
    _, dk_out, _ = _call(["systemctl", "show", "docker.service", "-p", "After", "-p", "Before"])
    fw_order = " ".join(l for l in (fw_out + dk_out).splitlines() if l.startswith(("After=", "Before=")))
    ok = not re.search(r"firewalld\.service\.?[^\n]*docker|docker\.service[^\n]*firewalld|After=.*docker\.service.*\n.*Before=.*firewalld", fw_out)
    # Strong checks: firewalld no longer After docker; docker no longer Before firewalld.
    firewalld_after = [l for l in fw_out.splitlines() if l.startswith("After=")]
    docker_before = [l for l in dk_out.splitlines() if l.startswith("Before=")]
    ok = not any("docker.service" in l for l in firewalld_after) and not any("firewalld.service" in l for l in docker_before)
    print("ordering clean:", ok)
    print(fw_out.strip())
    print(dk_out.strip())
    return 0 if rc == 0 and ok else 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    out, removed = _clean("[Unit]\nAfter=docker.service\nWants=docker.service\n")
    check("removes docker ordering", out == "" and len(removed) == 2)
    out2, _ = _clean("[Unit]\nAfter=docker.service\nDescription=keep\n")
    check("preserves unrelated settings", "Description=keep" in out2 and "docker.service" not in out2)
    p = plan()
    check("plan shape", "dropin" in p and "apply_command" in p)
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
    import json
    print(json.dumps(plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
