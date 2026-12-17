#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""rustdesk-rollout.py — provision RustDesk mesh desktop access on mesh peers.

Loads the mesh peer list from /mnt/nvme/syswatch/topology-peers.json (fallback:
Lighthouse 10.100.0.1 and Darkhouse 10.100.0.25), skips the local node and
unreachable peers, and runs the existing provision kit update path on each
reachable peer. The kit now carries rustdesk-mesh.py, rustdesk-update.py and
the public-key rustdesk-bootstrap.json, so existing nodes update/repair and a
fresh node installs the verified latest RPM and creates owner+root configs.

New devices provisioned with onboard-client.py get the same RustDesk step
automatically through provision-fedora-client.py.

Usage:
  python3 scripts/maintenance/rustdesk-rollout.py --dry-run
  python3 scripts/maintenance/rustdesk-rollout.py --apply
  python3 scripts/maintenance/rustdesk-rollout.py --apply --target 10.100.0.1
  python3 scripts/maintenance/rustdesk-rollout.py --self-test
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/maintenance"))
import device_transfer

PEERS_PATH = Path("/mnt/nvme/syswatch/topology-peers.json")
DEFAULT_PEERS = [
    {"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
    {"name": "Darkhouse", "mesh_ip": "10.100.0.25"},
]
PORT = 21120


def say(msg):
    print("[rustdesk-rollout] " + msg, flush=True)


def local_mesh_ip():
    try:
        proc = subprocess.Popen(["ip", "-4", "-brief", "addr", "show", "nebula0"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=5)
        if proc.returncode != 0:
            return ""
        for token in out.split():
            if token.startswith("10.100.0.") and "/" in token:
                return token.split("/")[0]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def load_peers(path, targets=None, local_ip=""):
    raw = []
    if targets:
        for target in targets:
            raw.append({"name": target, "mesh_ip": target})
    else:
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(doc, list):
                raw = [p for p in doc if isinstance(p, dict) and p.get("mesh_ip")]
        except (OSError, ValueError):
            raw = []
        if not raw:
            raw = list(DEFAULT_PEERS)
    peers = []
    seen = set()
    for peer in raw:
        ip = str(peer.get("mesh_ip") or "").strip()
        if not ip or ip == local_ip or ip in seen:
            continue
        seen.add(ip)
        peers.append({
            "name": str(peer.get("name") or ip),
            "mesh_ip": ip,
            "user": str(peer.get("user") or ""),
        })
    return peers


def probe_port(ip, port=PORT, timeout=1.5):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def update_peer(peer, ssh_user, dry_run):
    name = peer["name"]
    ip = peer["mesh_ip"]
    user = ssh_user or peer.get("user") or "owner"
    rc, out, err = 124, "", "not checked"
    for attempt in (1, 2):
        rc, out, err = device_transfer.ssh_batch("%s@%s" % (user, ip), "hostname", timeout=8)
        if rc == 0:
            break
        if attempt == 1:
            say("%s (%s): ssh probe failed (%s); retrying in 2s" % (
                name, ip, (err or out).strip()[-100:] or "connection failed"))
            time.sleep(2)
    if rc != 0:
        say("skip %s (%s): ssh unreachable: %s" % (
            name, ip, (err or out).strip()[-140:] or "connection failed"))
        return {"name": name, "mesh_ip": ip, "status": "unreachable"}
    if dry_run:
        say("would provision %s (%s) via %s@%s: verified RustDesk update + mesh config + service listener tcp/%d" % (
            name, ip, user, ip, PORT))
        return {"name": name, "mesh_ip": ip, "status": "planned", "hostname": out.strip()}
    say("provisioning %s (%s) via %s@%s (remote sudo may prompt)..." % (name, ip, user, ip))
    args = argparse.Namespace(target=ip, ssh_user=user)
    last_error = ""
    rc = 1
    for attempt in (1, 2):
        try:
            rc = device_transfer.update_remote_client(args, ip, user)
            if rc == 0:
                last_error = ""
                break
            last_error = "remote provisioning rc=%d" % rc
        except Exception as exc:  # noqa: BLE001 - mesh can drop mid-transfer; retry once
            rc = 1
            last_error = str(exc)
        if attempt == 1:
            say("transient provisioning error for %s (%s): %s; retrying in 3s" % (name, ip, last_error))
            time.sleep(3)
    if rc != 0:
        say("FAIL %s (%s): %s" % (name, ip, last_error or ("rc=%d" % rc)))
        return {"name": name, "mesh_ip": ip, "status": "failed", "rc": rc, "error": last_error}
    reachable = probe_port(ip)
    say("verify rustdesk %s:%d reachable=%s" % (ip, PORT, reachable))
    return {"name": name, "mesh_ip": ip, "status": "pass" if reachable else "listener_unreachable",
            "reachable": reachable}


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    with tempfile.TemporaryDirectory(prefix="rustdesk-rollout-selftest.") as tmp:
        pf = Path(tmp) / "peers.json"
        pf.write_text(json.dumps([
            {"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
            {"name": "Local", "mesh_ip": "10.100.0.24"},
            {"name": "Darkhouse", "mesh_ip": "10.100.0.25"},
        ]), encoding="utf-8")
        peers = load_peers(pf, local_ip="10.100.0.24")
        check("peer load excludes local", [p["mesh_ip"] for p in peers] == ["10.100.0.1", "10.100.0.25"])
    check("kit includes rustdesk updater", "scripts/maintenance/rustdesk-update.py" in device_transfer.KIT_FILES)
    check("kit includes rustdesk mesh config", "scripts/maintenance/rustdesk-mesh.py" in device_transfer.KIT_FILES)
    check("kit includes rustdesk bootstrap", "scripts/maintenance/rustdesk-bootstrap.json" in device_transfer.KIT_FILES)
    boot_path = REPO / "scripts/maintenance/rustdesk-bootstrap.json"
    try:
        boot = json.loads(boot_path.read_text(encoding="utf-8"))
        check("bootstrap has server + public key", bool(boot.get("server")) and bool(boot.get("key")))
        check("bootstrap has no private secret fields", not any("private" in k.lower() for k in boot))
    except (OSError, ValueError):
        check("bootstrap readable", False)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--target", action="append", default=[], help="specific peer mesh IP (repeatable)")
    ap.add_argument("--peer-file", default=str(PEERS_PATH))
    ap.add_argument("--ssh-user", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    dry_run = not args.apply or args.dry_run
    peers = load_peers(args.peer_file, args.target, local_mesh_ip())
    if not peers:
        say("no remote peers to process")
        return 0
    say("targets=%d dry_run=%s" % (len(peers), dry_run))
    results = []
    for peer in peers:
        results.append(update_peer(peer, args.ssh_user, dry_run))
    for item in results:
        say("  %-14s %-14s %s" % (item["name"], item["mesh_ip"], item["status"]))
    if dry_run:
        say("result: DRY-RUN OK")
        return 0
    failed = [r for r in results if r["status"] not in ("pass", "unreachable")]
    if failed:
        say("result: FAIL (%d failed)" % len(failed))
        return 1
    say("result: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
