#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""selfheal-peer-access.py — make Darkhouse/Lighthouse able to SSH back to ws24.

Darkhouse has no owner SSH identity keys, so reverse SSH from Darkhouse to
ws24 fails with Permission denied (publickey). This helper:

  * checks/creates an ed25519 owner key on the peer (non-interactive, no passphrase)
  * appends its public key to ws24's /home/owner/.ssh/authorized_keys once
  * verifies reverse SSH from the peer to ws24

Lighthouse already works and is verified read-only.

Usage:
  python3 scripts/maintenance/selfheal-peer-access.py --plan
  python3 scripts/maintenance/selfheal-peer-access.py --apply
  python3 scripts/maintenance/selfheal-peer-access.py --self-test
"""

import argparse
import os
import pwd
import subprocess
import sys
from pathlib import Path

OWNER_HOME = Path("/home/owner")
AUTH_KEYS = OWNER_HOME / ".ssh/authorized_keys"
REMOTE = "10.100.0.25"
REMOTE_HOME = "/home/owner"
REMOTE_KEY = "/home/owner/.ssh/id_ed25519"
REMOTE_PUB = REMOTE_KEY + ".pub"
KEY_COMMENT = "owner@darkhouse-selfheal"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]


def say(msg):
    print("[selfheal-peer-access] " + msg, flush=True)


def run(argv, input_text=None, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(input=input_text, timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def ssh_remote(host, command, timeout=20):
    return run(["ssh", *SSH_OPTS, "owner@" + host, command], timeout=timeout)


def key_body(pub_line):
    parts = pub_line.strip().split()
    if len(parts) < 2:
        return ""
    return parts[0] + " " + parts[1]


def ensure_remote_key(host):
    rc, out, err = ssh_remote(host, "test -f " + REMOTE_KEY)
    if rc == 0:
        say("remote identity exists: %s" % REMOTE_KEY)
        return True
    say("creating ed25519 identity on %s" % host)
    cmd = ("mkdir -p %s/.ssh && chmod 700 %s/.ssh && "
           "ssh-keygen -q -t ed25519 -N '' -C %s -f %s && "
           "chmod 600 %s && chmod 644 %s" % (
               REMOTE_HOME, REMOTE_HOME, KEY_COMMENT, REMOTE_KEY, REMOTE_KEY, REMOTE_PUB))
    rc, out, err = ssh_remote(host, cmd, timeout=30)
    if rc != 0:
        say("keygen failed rc=%s %s" % (rc, (err or out).strip()[:160]))
        return False
    say("remote identity created")
    return True


def fetch_pubkey(host):
    rc, out, err = ssh_remote(host, "cat " + REMOTE_PUB)
    if rc != 0 or not out.strip():
        say("could not read remote public key: %s" % (err or out).strip()[:160])
        return ""
    return out.strip().splitlines()[0]


def authorize_local(pub_line):
    if not key_body(pub_line):
        say("invalid public key line")
        return False
    AUTH_KEYS.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(AUTH_KEYS.parent, 0o700)
    except OSError:
        pass
    existing = ""
    if AUTH_KEYS.is_file():
        existing = AUTH_KEYS.read_text(encoding="utf-8", errors="replace")
    body = key_body(pub_line)
    for line in existing.splitlines():
        if key_body(line) == body:
            say("ws24 authorized_keys already contains the Darkhouse key")
            return False
    addition = "" if (not existing or existing.endswith("\n")) else "\n"
    addition += pub_line.strip() + "\n"
    with AUTH_KEYS.open("a", encoding="utf-8") as fh:
        fh.write(addition)
    os.chmod(AUTH_KEYS, 0o600)
    try:
        pw = pwd.getpwnam("owner")
        os.chown(AUTH_KEYS, pw.pw_uid, pw.pw_gid)
    except (KeyError, OSError):
        pass
    say("authorized Darkhouse key in %s" % AUTH_KEYS)
    return True


def verify_reverse(host):
    rc, out, err = ssh_remote(host, "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes owner@10.100.0.24 hostname", timeout=20)
    value = (out or err).strip().splitlines()[-1] if (out or err).strip() else ""
    ok = rc == 0 and value == os.uname().nodename
    say("reverse SSH %s -> ws24: %s (%s)" % (host, "OK" if ok else "FAIL", value[:120]))
    return ok


def plan():
    for host in ("10.100.0.1", REMOTE):
        rc, out, err = ssh_remote(host, "test -f " + REMOTE_KEY + " && echo key_present || echo key_missing")
        state = (out or err).strip().replace("\n", " | ")[:160]
        print("[plan] %s identity: %s" % (host, state))
        print("[plan] reverse verify: %s" % ("OK" if verify_reverse(host) else "needs fix"))
    print("[plan] apply command: python3 scripts/maintenance/selfheal-peer-access.py --apply")


def apply():
    rc, out, err = ssh_remote(REMOTE, "true")
    if rc != 0:
        say("BLOCKER=unreachable %s %s" % (REMOTE, (err or out).strip()[:120]))
        return 3
    if not ensure_remote_key(REMOTE):
        return 1
    pub = fetch_pubkey(REMOTE)
    if not pub:
        return 1
    authorize_local(pub)
    ok_dh = verify_reverse(REMOTE)
    ok_lh = verify_reverse("10.100.0.1")
    print("result: %s" % ("PASS" if ok_dh and ok_lh else "PARTIAL"))
    return 0 if (ok_dh and ok_lh) else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    line = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey " + KEY_COMMENT
    check("key_body extracts algorithm and key", key_body(line) == "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey")
    check("key_body rejects short line", key_body("ssh-ed25519") == "")
    check("key body ignores comment", key_body(line + " extra") == key_body(line))
    check("remote target is darkhouse", REMOTE == "10.100.0.25")
    check("authorized_keys path is owner", str(AUTH_KEYS) == "/home/owner/.ssh/authorized_keys")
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
    plan()
    return 0


if __name__ == "__main__":
    sys.exit(main())
