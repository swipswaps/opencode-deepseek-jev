#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""harden-mesh-fleet.py — one-command local + peer mesh hardening and verification.

Self-elevates on ws24, applies the local hardening bundle, stages and runs the
same bundle on every reachable non-planned mesh peer through a detached
systemd-run unit (so a Nebula/firewall restart cannot kill the remote job),
polls results, verifies status on every node, and prints a unified report.

Usage:
  python3 scripts/harden-mesh-fleet.py --plan
  python3 scripts/harden-mesh-fleet.py --apply
  python3 scripts/harden-mesh-fleet.py --self-test
"""

import argparse
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent
HERE = SCRIPT_DIR / "maintenance"
PEERS_PATH = Path("/mnt/nvme/syswatch/topology-peers.json")
STAGE_FILES = [
    "apply-mesh-hardening.py",
    "nebula-transport.py",
    "mesh-firewall.py",
    "docker-port-policy.sh",
    "peer-health.py",
    "ssh-harden.py",
    "remote-hardening-entry.sh",
    "nebula-lighthouse-endpoints.py",
    "node-net-watchdog.py",
]
DEFAULT_PEERS = [
    {"name": "Lighthouse", "mesh_ip": "10.100.0.1", "user": "owner"},
    {"name": "Darkhouse", "mesh_ip": "10.100.0.25", "user": "owner"},
]


def say(msg):
    print("[fleet-hardening] " + msg, flush=True)


def run(argv, capture=True, timeout=60):
    try:
        if capture:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = proc.communicate(timeout=timeout)
            return proc.returncode, out, err
        proc = subprocess.Popen(argv)
        return proc.wait(timeout=timeout), "", ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def operator_prefix():
    if os.geteuid() != 0:
        return []
    user = os.environ.get("SUDO_USER") or "owner"
    try:
        home = pwd.getpwnam(user).pw_dir
    except KeyError:
        user = "owner"
        home = "/home/owner"
    runuser = shutil.which("runuser") or "/usr/sbin/runuser"
    return [runuser, "-u", user, "--", "env", "HOME=" + home, "USER=" + user, "LOGNAME=" + user]


def local_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=5)
    if rc != 0:
        return ""
    for token in out.split():
        if token.startswith("10.100.0.") and "/" in token:
            return token.split("/")[0]
    return ""


def load_peers(path=PEERS_PATH):
    local_ip = local_mesh_ip()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(doc, list):
            doc = []
    except (OSError, ValueError):
        doc = []
    if not doc:
        doc = list(DEFAULT_PEERS)
    peers = []
    seen = set()
    for peer in doc:
        if not isinstance(peer, dict) or not peer.get("mesh_ip") or peer.get("planned"):
            continue
        ip = str(peer["mesh_ip"]).strip()
        if not ip or ip == local_ip or ip in seen:
            continue
        seen.add(ip)
        peers.append({"name": str(peer.get("name") or ip), "mesh_ip": ip,
                      "user": str(peer.get("user") or "owner"),
                      "fallback_ips": [str(x) for x in (peer.get("fallback_ips") or []) if x]})
    return peers


def remote_target(peer):
    ip = peer.get("_ssh_ip") or peer["mesh_ip"]
    target = "%s@%s" % (peer["user"], ip)
    opts = []
    alias = peer.get("_host_alias")
    if alias:
        opts = ["-o", "HostKeyAlias=" + alias]
    return target, opts


def discover_lighthouse_endpoints(peers):
    lighthouse = None
    for peer in peers:
        if peer.get("mesh_ip") == "10.100.0.1" or str(peer.get("name", "")).lower() == "lighthouse":
            lighthouse = peer
            break
    if lighthouse is None:
        return []
    endpoints = []
    candidates = (lighthouse.get("fallback_ips") or []) + [lighthouse["mesh_ip"]]
    for ip in candidates:
        alias = lighthouse["mesh_ip"] if ip != lighthouse["mesh_ip"] else None
        opts = ["-o", "HostKeyAlias=" + alias] if alias else []
        target = "%s@%s" % (lighthouse["user"], ip)
        rc, out, err = run(operator_prefix() + ["ssh"] + opts +
                           ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", target,
                            "ip -4 -brief addr show"], timeout=12)
        if rc != 0:
            continue
        for line in out.splitlines():
            parts = line.split()
            if not parts:
                continue
            iface = parts[0]
            if not iface.startswith(("wlp", "enp", "eth", "tailscale")):
                continue
            for token in parts[2:]:
                addr = token.split("/")[0]
                if "." in addr and not addr.startswith(("127.", "10.100.")):
                    ep = addr + ":4242"
                    if ep not in endpoints:
                        endpoints.append(ep)
        if ip != "10.100.0.1" and "." in ip and not ip.startswith("10.100."):
            ep = ip + ":4242"
            if ep not in endpoints:
                endpoints.append(ep)
        if endpoints:
            break
    return endpoints


def ensure_root(mode):
    if os.geteuid() == 0:
        return True
    if sys.stdin.isatty() and sys.stdout.isatty():
        say("root privileges required; re-running with sudo...")
        os.execvp("sudo", ["sudo", sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
    say("root privileges required")
    say("run in your terminal: sudo python3 %s %s" % (os.path.abspath(__file__), " ".join(sys.argv[1:])))
    return False


def local_apply(mode, run_id):
    env = dict(os.environ)
    env["MESH_HARDENING_RUN_ID"] = run_id
    script = HERE / "apply-mesh-hardening.py"
    argv = [sys.executable, str(script), "--plan" if mode == "plan" else "--apply"]
    say("local %s: %s" % (mode, " ".join(argv)))
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    out, err = proc.communicate(timeout=420)
    for line in (out or "").strip().splitlines()[-24:]:
        say("  " + line)
    if err.strip():
        say("  stderr: " + err.strip()[-300:])
    return proc.returncode


def stage_remote(peer, prefer_fallback=False):
    pref = operator_prefix()
    chosen = None
    last_err = ""
    fallbacks = list(peer.get("fallback_ips") or [])
    candidates = (fallbacks + [peer["mesh_ip"]]) if prefer_fallback else ([peer["mesh_ip"]] + fallbacks)
    for ip in candidates:
        alias = peer["mesh_ip"] if ip != peer["mesh_ip"] else None
        opts = ["-o", "HostKeyAlias=" + alias] if alias else []
        target = "%s@%s" % (peer["user"], ip)
        rc, out, err = 124, "", "not checked"
        for attempt in (1, 2):
            rc, out, err = run(pref + ["ssh"] + opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", target, "hostname"], timeout=12)
            if rc == 0:
                break
            if attempt == 1:
                say("%s (%s): ssh probe failed (%s); retrying in 2s" % (
                    peer["name"], ip, (err or out).strip()[-100:] or "connection failed"))
                time.sleep(2)
        if rc == 0:
            chosen = (ip, alias, target, opts)
            break
        last_err = (err or out).strip()[-140:]
    if chosen is None:
        say("skip %s (%s): ssh unreachable: %s" % (peer["name"], peer["mesh_ip"], last_err or "failed"))
        return False, "unreachable"
    peer["_ssh_ip"], peer["_host_alias"] = chosen[0], chosen[1]
    target, host_opts = remote_target(peer)
    say("%s (%s): using %s%s" % (peer["name"], peer["mesh_ip"], chosen[0],
                                  " (fallback)" if chosen[0] != peer["mesh_ip"] else ""))
    rc, out, err = run(pref + ["ssh"] + host_opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", target,
                               "mkdir -p /tmp/mesh-hardening"], timeout=15)
    if rc != 0:
        say("FAIL %s: mkdir /tmp/mesh-hardening: %s" % (peer["name"], (err or out).strip()[-120:]))
        return False, "stage_failed"
    files = [str(HERE / name) for name in STAGE_FILES if (HERE / name).is_file()]
    rc, out, err = run(pref + ["scp", "-q"] + host_opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"] + files +
                       ["%s:/tmp/mesh-hardening/" % target], timeout=60)
    if rc != 0:
        say("FAIL %s: scp stage: %s" % (peer["name"], (err or out).strip()[-160:]))
        return False, "scp_failed"
    return True, "staged"


def remote_plan(peer):
    ok, status = stage_remote(peer)
    if not ok:
        return 1
    target, host_opts = remote_target(peer)
    say("planning %s (%s)..." % (peer["name"], peer["mesh_ip"]))
    rc, out, err = run(operator_prefix() + ["ssh", "-t"] + host_opts + ["-o", "ConnectTimeout=6", target,
                        "sudo /usr/bin/python3 /tmp/mesh-hardening/apply-mesh-hardening.py --plan"],
                       capture=False, timeout=180)
    say("%s plan rc=%d" % (peer["name"], rc))
    return rc


def poll_remote_result(peer, run_id, timeout=360):
    target, host_opts = remote_target(peer)
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        rc, out, err = run(operator_prefix() + ["ssh"] + host_opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=4", target,
                            "if [ -f /tmp/mesh-hardening/result.json ]; then cat /tmp/mesh-hardening/result.json; fi"],
                           timeout=12)
        if rc == 0 and out.strip():
            try:
                doc = json.loads(out)
            except ValueError:
                doc = None
            if isinstance(doc, dict) and doc.get("run_id") == run_id:
                return doc
            last = out.strip()[-160:]
        else:
            last = (err or out).strip()[-160:]
        time.sleep(4)
    say("TIMEOUT waiting for %s result; last=%s" % (peer["name"], last))
    return None


def remote_apply(peer, run_id, lighthouse_endpoints=None):
    ok, status = stage_remote(peer, prefer_fallback=True)
    if not ok:
        return {"name": peer["name"], "mesh_ip": peer["mesh_ip"],
                "status": status, "ok": False}, False
    target, host_opts = remote_target(peer)
    if peer.get("_ssh_ip") != peer["mesh_ip"]:
        say("applying %s (%s) synchronously over out-of-band %s (enter sudo password if prompted)..." % (
            peer["name"], peer["mesh_ip"], peer.get("_ssh_ip")))
        ep_env = (" LIGHTHOUSE_ENDPOINTS=" + ",".join(lighthouse_endpoints)) if lighthouse_endpoints else ""
        cmd = (
            "sudo env MESH_HARDENING_RUN_ID=%s HARDENING_STATE=/var/lib/syswatch/hardening.json"
            "%s /usr/bin/bash /tmp/mesh-hardening/remote-hardening-entry.sh --apply"
        ) % (run_id, ep_env)
        rc, out, err = run(operator_prefix() + ["ssh", "-t"] + host_opts +
                           ["-o", "ConnectTimeout=6", target, cmd], capture=False, timeout=480)
        details = verify_remote(peer)
        if details:
            say("verify-%s %s" % (peer["name"], details.replace("\n", " | ")))
        ok2 = rc == 0
        return {"name": peer["name"], "mesh_ip": peer["mesh_ip"],
                "status": "applied" if ok2 else "failed", "ok": ok2, "rc": rc}, ok2
    unit = "mesh-hardening-%s-%s" % (run_id, peer["mesh_ip"].replace(".", "-"))
    ep_opt = (" --setenv=LIGHTHOUSE_ENDPOINTS=" + ",".join(lighthouse_endpoints)) if lighthouse_endpoints else ""
    cmd = (
        "sudo systemd-run --unit=%s --collect --property=StandardOutput=journal "
        "--property=StandardError=journal --setenv=MESH_HARDENING_RUN_ID=%s "
        "--setenv=HARDENING_STATE=/tmp/mesh-hardening/result.json%s "
        "/usr/bin/bash /tmp/mesh-hardening/remote-hardening-entry.sh --apply"
    ) % (unit, run_id, ep_opt)
    say("applying %s (%s) in detached unit %s (enter sudo password if prompted)..." % (
        peer["name"], peer["mesh_ip"], unit))
    rc, out, err = run(operator_prefix() + ["ssh", "-t"] + host_opts + ["-o", "ConnectTimeout=6", target, cmd], capture=False, timeout=90)
    if rc != 0:
        say("FAIL %s: detached launch rc=%d" % (peer["name"], rc))
        return {"name": peer["name"], "mesh_ip": peer["mesh_ip"], "status": "launch_failed", "rc": rc,
                "ok": False}, False
    doc = poll_remote_result(peer, run_id)
    if doc is None:
        run(operator_prefix() + ["ssh"] + host_opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=4", target,
             "journalctl -u %s -n 30 --no-pager" % unit], capture=False, timeout=20)
        return {"name": peer["name"], "mesh_ip": peer["mesh_ip"], "status": "timeout",
                "ok": False}, False
    return {"name": peer["name"], "mesh_ip": peer["mesh_ip"], "status": "applied",
            "ok": bool(doc.get("ok")), "state": doc}, bool(doc.get("ok"))


def verify_local():
    lines = []
    for cmd in (["ip", "-4", "-brief", "addr", "show", "nebula0"],
                ["systemctl", "is-active", "firewalld", "nebula", "rustdesk.service",
                 "system-autoheal.timer", "peer-health.timer"],
                ["firewall-cmd", "--get-active-zones"]):
        rc, out, err = run(cmd, timeout=10)
        lines.append("$ %s\n%s%s" % (" ".join(cmd), (out or "").strip(), ("\n" + err.strip()) if err.strip() else ""))
    for path in ("/mnt/nvme/syswatch/hardening.json", "/mnt/nvme/syswatch/mesh-firewall.json",
                 "/mnt/nvme/syswatch/peer-health.json"):
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
            lines.append("%s: ok=%s ts=%s" % (path, doc.get("ok"), doc.get("ts")))
        except (OSError, ValueError) as exc:
            lines.append("%s: %s" % (path, exc))
    return lines


def verify_remote(peer):
    target, host_opts = remote_target(peer)
    cmd = (
        "printf 'nebula0 '; ip -4 -brief addr show nebula0; "
        "printf 'services '; systemctl is-active firewalld nebula rustdesk.service "
        "system-autoheal.timer peer-health.timer; "
        "printf 'zones '; firewall-cmd --get-active-zones"
    )
    rc, out, err = run(operator_prefix() + ["ssh"] + host_opts + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", target, cmd], timeout=15)
    return (out or err).strip()


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    for name in STAGE_FILES:
        check("exists " + name, (HERE / name).is_file())
    with tempfile.TemporaryDirectory(prefix="harden-fleet-selftest.") as tmp:
        pf = Path(tmp) / "peers.json"
        pf.write_text(json.dumps([
            {"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
            {"name": "Planned", "mesh_ip": "10.100.0.26", "planned": True},
            {"name": "Darkhouse", "mesh_ip": "10.100.0.25"},
        ]), encoding="utf-8")
        peers = load_peers(pf)
        check("planned peer excluded", [p["mesh_ip"] for p in peers] == ["10.100.0.1", "10.100.0.25"])
    for script in ("nebula-transport.py", "mesh-firewall.py", "peer-health.py", "ssh-harden.py", "apply-mesh-hardening.py"):
        rc, out, err = run([sys.executable, str(HERE / script), "--self-test"], timeout=40)
        check("self-test " + script, rc == 0)
    rc, out, err = run(["bash", "-n", str(HERE / "docker-port-policy.sh")], timeout=10)
    check("docker-port-policy syntax", rc == 0)
    rc, out, err = run(["bash", "-n", str(HERE / "remote-hardening-entry.sh")], timeout=10)
    check("remote-entry syntax", rc == 0)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    mode = "apply" if args.apply else "plan"
    if not ensure_root(mode):
        return 2
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + str(os.getpid())
    peers = load_peers()
    say("mode=%s host=%s local_mesh_ip=%s peers=%s run_id=%s" % (
        mode, socket.gethostname(), local_mesh_ip() or "none",
        ",".join("%s=%s" % (p["name"], p["mesh_ip"]) for p in peers) or "none", run_id))
    if mode == "plan":
        rc = local_apply("plan", run_id)
        failures = 1 if rc != 0 else 0
        for peer in peers:
            if remote_plan(peer) != 0:
                failures += 1
        say("result: %s" % ("PASS" if failures == 0 else "FAIL"))
        return 0 if failures == 0 else 1
    if not peers:
        say("WARN no active peers discovered from %s" % PEERS_PATH)
    rc = local_apply("apply", run_id)
    if rc != 0:
        say("FAIL local apply rc=%d" % rc)
        return 1
    for line in verify_local():
        say("verify-local " + line.replace("\n", " | "))
    lh_endpoints = discover_lighthouse_endpoints(peers)
    say("lighthouse_endpoints=%s" % (",".join(lh_endpoints) or "none"))
    results = []
    failures = 0
    for peer in peers:
        result, ok = remote_apply(peer, run_id, lh_endpoints)
        results.append(result)
        if not ok:
            failures += 1
            say("peer %s (%s): FAIL status=%s" % (peer["name"], peer["mesh_ip"], result.get("status")))
        else:
            say("peer %s (%s): %s" % (peer["name"], peer["mesh_ip"],
                                      "PASS" if result.get("ok") else result.get("status")))
            details = verify_remote(peer)
            if details:
                say("verify-%s %s" % (peer["name"], details.replace("\n", " | ")))
    if peers:
        time.sleep(2)
        for peer in peers:
            rc, out, err = run(["ping", "-c", "1", "-W", "2", peer["mesh_ip"]], timeout=6)
            ok = rc == 0
            say("verify-mesh %s (%s): %s" % (
                peer["name"], peer["mesh_ip"],
                "reachable" if ok else ((err or out).strip()[-120:] or "unreachable")))
            if not ok:
                failures += 1
    summary = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": socket.gethostname(),
               "run_id": run_id, "mode": "apply", "peers": results, "failures": failures,
               "ok": failures == 0}
    try:
        path = Path("/mnt/nvme/syswatch/hardening-fleet.json")
        if not path.parent.is_dir():
            path = Path("/var/lib/syswatch/hardening-fleet.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(path, 0o644)
        say("state=%s" % path)
    except OSError as exc:
        say("WARN could not write fleet state: %s" % exc)
    say("result: %s failures=%d" % ("PASS" if failures == 0 else "FAIL", failures))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
