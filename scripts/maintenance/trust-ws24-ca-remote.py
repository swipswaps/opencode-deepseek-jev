#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""trust-ws24-ca-remote.py — trust the ws24 dashboard CA on mesh peer browsers.

Each mesh node has historically minted its own local CA with the same subject
CN=opencode-local-ca but a different key. A browser on Lighthouse or Darkhouse
that trusts its own CA therefore reports SEC_ERROR_BAD_SIGNATURE when it opens
the ws24 dashboard at https://10.100.0.24:5099/. This helper distributes the
ws24 CA to peers under a unique nickname/anchor name so it can coexist with
their existing local CA:

  * system trust anchor: /etc/pki/ca-trust/source/anchors/opencode-local-ca-ws24.crt
    (requires passwordless sudo on the peer; otherwise the exact command is printed)
  * Firefox profiles under ~/.mozilla/firefox and ~/.config/mozilla/firefox
    (certutil nickname opencode-local-ca-ws24)
  * Chromium shared NSS DB ~/.pki/nssdb

Usage:
  python3 scripts/maintenance/trust-ws24-ca-remote.py --plan
  python3 scripts/maintenance/trust-ws24-ca-remote.py --apply
  python3 scripts/maintenance/trust-ws24-ca-remote.py --self-test
"""

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CA_PATH = REPO / "docker/certs/ca.crt"
PEERS = ["10.100.0.1", "10.100.0.25"]
REMOTE_CA = "/tmp/opencode-local-ca-ws24.crt"
ANCHOR_NAME = "opencode-local-ca-ws24.crt"
ANCHOR_PATH = "/etc/pki/ca-trust/source/anchors/" + ANCHOR_NAME
NICKNAME = "opencode-local-ca-ws24"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]


def say(msg):
    print("[trust-ws24-ca] " + msg, flush=True)


def run_ssh(host, command, input_text=None, timeout=40):
    p = None
    try:
        p = subprocess.Popen(
            ["ssh", *SSH_OPTS, "owner@" + host, command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(input=input_text, timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def remote_script():
    return r'''
set -u
CA="%s"
ANCHOR="%s"
NICK="%s"
if [ -f "$CA" ]; then
  if sudo -n true >/dev/null; then
    if sudo -n install -m 0644 "$CA" "$ANCHOR" && sudo -n update-ca-trust; then
      echo "system_trust=installed"
    else
      echo "system_trust=install_failed"
    fi
  else
    echo "system_trust=blocker_sudo_password_required"
    echo "system_trust_command=sudo install -m 0644 $CA $ANCHOR && sudo update-ca-trust"
  fi
  if command -v certutil >/dev/null; then
    for base in "$HOME/.mozilla/firefox" "$HOME/.config/mozilla/firefox"; do
      for prof in "$base"/*.default*; do
        [ -d "$prof" ] || continue
        [ -f "$prof/cert9.db" ] || continue
        if certutil -A -d "sql:$prof" -t "C,," -n "$NICK" -i "$CA"; then
          echo "firefox_trusted=$prof"
        else
          echo "firefox_failed=$prof"
        fi
      done
    done
    nssdb="$HOME/.pki/nssdb"
    mkdir -p "$nssdb"
    if [ ! -f "$nssdb/cert9.db" ]; then
      certutil -N -d "sql:$nssdb" --empty-password || true
    fi
    if certutil -A -d "sql:$nssdb" -t "C,," -n "$NICK" -i "$CA"; then
      echo "chromium_trusted=yes"
    else
      echo "chromium_trusted=no"
    fi
  else
    echo "certutil=missing"
  fi
  curl -s -o /dev/null -w "strict_curl_http=%%{http_code} verify=%%{ssl_verify_result}\n" --max-time 8 https://10.100.0.24:5099/api/health
else
  echo "ca_missing=$CA"
fi
''' % (REMOTE_CA, ANCHOR_PATH, NICKNAME)


def upload_ca(host, data):
    rc, out, err = run_ssh(host, "cat > " + REMOTE_CA, input_text=data.decode("utf-8"))
    if rc != 0:
        return False, (err or out).strip()[:160]
    rc, out, err = run_ssh(host, "sha256sum " + REMOTE_CA)
    remote = (out or "").split()[0] if out.split() else ""
    if rc != 0 or remote != hashlib.sha256(data).hexdigest():
        return False, "remote sha256 mismatch: %s" % remote
    return True, "uploaded"


def apply_peer(host, data):
    say("== %s ==" % host)
    ok, detail = upload_ca(host, data)
    say("upload: %s (%s)" % ("ok" if ok else "FAILED", detail))
    if not ok:
        return False
    rc, out, err = run_ssh(host, remote_script(), timeout=90)
    for line in out.splitlines():
        say("  " + line)
    if err.strip():
        say("  stderr: " + err.strip()[:240])
    return rc == 0


def plan_peer(host):
    rc, out, err = run_ssh(host, "hostname; command -v certutil; test -f " + ANCHOR_PATH + " && echo ws24_anchor=present || echo ws24_anchor=missing")
    state = (out or err).strip().replace("\n", " | ")[:200]
    print("[plan] %s: %s" % (host, state))
    print("[plan]   action: upload CA, install system anchor (if sudo -n), import into Firefox/Chromium NSS")
    return rc == 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("CA file exists", CA_PATH.is_file())
    text = remote_script()
    check("remote script names unique anchor", ANCHOR_PATH in text and ANCHOR_NAME in text)
    check("remote script uses unique nickname", NICKNAME in text)
    check("remote script probes strict curl", "ssl_verify_result" in text)
    check("peer list includes lighthouse and darkhouse",
          PEERS == ["10.100.0.1", "10.100.0.25"])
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
    if not CA_PATH.is_file():
        say("missing CA: %s" % CA_PATH)
        return 2
    data = CA_PATH.read_bytes()
    if args.apply:
        ok = True
        for host in PEERS:
            if not apply_peer(host, data):
                ok = False
        print("result: %s" % ("PASS" if ok else "PARTIAL"))
        return 0 if ok else 1
    for host in PEERS:
        plan_peer(host)
    print("[plan] apply command: python3 scripts/maintenance/trust-ws24-ca-remote.py --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
