#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""ssh-harden.py — key-only SSH hardening without disabling public-key auth.

Writes /etc/ssh/sshd_config.d/99-mesh-hardening.conf, backs up any existing
copy, validates with `sshd -t`, reloads sshd, and verifies effective settings
with `sshd -T`. Keeps key authentication enabled; disables password, keyboard-
interactive, and root login; disables X11/agent forwarding; tightens auth tries.

Usage:
  python3 scripts/maintenance/ssh-harden.py --plan
  sudo python3 scripts/maintenance/ssh-harden.py --apply
  sudo python3 scripts/maintenance/ssh-harden.py --rollback /etc/ssh/sshd_config.d/99-mesh-hardening.conf.bak-...
  python3 scripts/maintenance/ssh-harden.py --self-test
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

DROPIN = Path("/etc/ssh/sshd_config.d/99-mesh-hardening.conf")
EXPECTED = {
    "pubkeyauthentication": "yes",
    "passwordauthentication": "no",
    "kbdinteractiveauthentication": "no",
    "permitrootlogin": "no",
    "maxauthtries": "4",
    "logingracetime": "30",
    "x11forwarding": "no",
    "allowagentforwarding": "no",
    "permitemptypasswords": "no",
}
CONFIG_LINES = [
    "# Managed by scripts/maintenance/ssh-harden.py; public-key auth is required.",
    "PubkeyAuthentication yes",
    "PasswordAuthentication no",
    "KbdInteractiveAuthentication no",
    "PermitRootLogin no",
    "PermitEmptyPasswords no",
    "MaxAuthTries 4",
    "LoginGraceTime 30",
    "X11Forwarding no",
    "AllowAgentForwarding no",
]


def say(msg):
    print("[ssh-harden] " + msg, flush=True)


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


def read_effective():
    rc, out, err = run(["sshd", "-T"], timeout=15)
    if rc != 0:
        return None, (err or out).strip()[:240] or ("rc=%d" % rc)
    values = {}
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            values[parts[0].lower()] = parts[1].strip().lower()
    return values, ""


def plan():
    current, err = read_effective()
    if current is None:
        say("cannot read effective sshd config without root: %s" % err)
        say("run with sudo for effective state; target drop-in=%s" % DROPIN)
        return 0
    say("dropin=%s exists=%s" % (DROPIN, DROPIN.exists()))
    for key, want in EXPECTED.items():
        have = current.get(key, "unknown")
        say("%-28s have=%-14s want=%s" % (key, have, want))
    return 0


def apply():
    if os.geteuid() != 0:
        say("root privileges required; run: sudo python3 %s --apply" % os.path.abspath(__file__))
        return 2
    if not Path("/etc/ssh").is_dir():
        say("FAIL /etc/ssh missing")
        return 1
    DROPIN.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if DROPIN.exists():
        backup = DROPIN.with_name(DROPIN.name + ".bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        shutil.copy2(DROPIN, backup)
        os.chmod(backup, 0o600)
    tmp = DROPIN.with_name(DROPIN.name + ".tmp.%d" % os.getpid())
    tmp.write_text("\n".join(CONFIG_LINES) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, DROPIN)
    rc, out, err = run(["sshd", "-t"], timeout=15)
    if rc != 0:
        if backup:
            shutil.copy2(backup, DROPIN)
        else:
            DROPIN.unlink()
        say("FAIL sshd -t rejected config; restored previous state: %s" % ((err or out).strip()[:240] or rc))
        return 1
    rc, out, err = run(["systemctl", "reload", "sshd"], timeout=20)
    if rc != 0:
        if backup:
            shutil.copy2(backup, DROPIN)
        run(["systemctl", "reload", "sshd"], timeout=20)
        say("FAIL reload sshd rc=%d: %s" % (rc, (err or out).strip()[:200] or rc))
        return 1
    effective, eerr = read_effective()
    if effective is None:
        say("FAIL could not verify sshd -T: %s" % eerr)
        return 1
    mismatches = []
    for key, want in EXPECTED.items():
        have = effective.get(key, "unknown")
        if have != want:
            mismatches.append("%s=%s(want %s)" % (key, have, want))
    if mismatches:
        say("FAIL effective config mismatch: %s" % ",".join(mismatches))
        return 1
    say("PASS key-only SSH active: pubkey=yes password=no kbdinteractive=no permitrootlogin=no maxauthtries=4")
    if backup:
        say("backup=%s" % backup)
    return 0


def rollback(backup_path):
    if os.geteuid() != 0:
        say("root privileges required; run with sudo")
        return 2
    backup_path = Path(backup_path)
    if not backup_path.is_file():
        say("FAIL backup missing: %s" % backup_path)
        return 1
    shutil.copy2(backup_path, DROPIN)
    rc, out, err = run(["sshd", "-t"], timeout=15)
    if rc != 0:
        say("FAIL sshd -t after rollback: %s" % ((err or out).strip()[:200] or rc))
        return 1
    rc, out, err = run(["systemctl", "reload", "sshd"], timeout=20)
    say("rollback restored %s; reload rc=%d" % (DROPIN, rc))
    return 0 if rc == 0 else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    expected_map = dict(line.split(None, 1) for line in CONFIG_LINES if line and not line.startswith("#"))
    values = {k.lower(): v.lower() for k, v in expected_map.items()}
    for key, want in EXPECTED.items():
        check("render " + key, values.get(key) == want)
    check("pubkey auth remains enabled", values.get("pubkeyauthentication") == "yes")
    check("password auth disabled", values.get("passwordauthentication") == "no")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.apply:
        return apply()
    if args.rollback:
        return rollback(args.rollback)
    return plan()


if __name__ == "__main__":
    sys.exit(main())
