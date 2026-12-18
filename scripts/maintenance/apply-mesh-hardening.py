#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""apply-mesh-hardening.py — one-command local hardening bundle.

Runs, in order:
  1. nebula-transport.py --apply      IPv4-only Nebula underlay allow lists
  2. mesh-firewall.py --apply         guarded mesh zone + Docker port policy
  3. peer-health.py --install-service root peer-health timer + self-heal
  4. ssh-harden.py --apply              key-only SSH hardening (keys preserved)

Use --plan (read-only) first. Requires root for --apply. State is written to
/mnt/nvme/syswatch/hardening.json (fallback /var/lib/syswatch).

Usage:
  python3 scripts/maintenance/apply-mesh-hardening.py --plan
  sudo python3 scripts/maintenance/apply-mesh-hardening.py --apply
  python3 scripts/maintenance/apply-mesh-hardening.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable or "/usr/bin/python3"
STATE_PATH = Path("/mnt/nvme/syswatch/hardening.json")
FALLBACK_STATE = Path("/var/lib/syswatch/hardening.json")


def output_state_path():
    override = os.environ.get("HARDENING_STATE")
    if override:
        return Path(override)
    if STATE_PATH.parent.is_dir():
        return STATE_PATH
    return FALLBACK_STATE


def say(msg):
    print("[hardening] " + msg, flush=True)


def run(argv, timeout=180):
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


def steps(args):
    result = []
    if not args.skip_transport:
        result.append(("nebula-transport", [PY, str(HERE / "nebula-transport.py")],
                       [PY, str(HERE / "nebula-transport.py"), "--apply"]))
    if not args.skip_firewall:
        result.append(("mesh-firewall", [PY, str(HERE / "mesh-firewall.py"), "--plan"],
                       [PY, str(HERE / "mesh-firewall.py"), "--apply"]))
    if not args.skip_peer_health:
        result.append(("peer-health-install", [PY, str(HERE / "peer-health.py"), "--self-test"],
                       [PY, str(HERE / "peer-health.py"), "--install-service", "--yes"]))
    if not args.skip_ssh:
        result.append(("ssh-harden", [PY, str(HERE / "ssh-harden.py"), "--plan"],
                       [PY, str(HERE / "ssh-harden.py"), "--apply"]))
    if not args.skip_node_net:
        result.append(("node-net-watchdog-install",
                       [PY, str(HERE / "node-net-watchdog.py"), "--self-test"],
                       [PY, str(HERE / "node-net-watchdog.py"), "--install-service"]))
    return result


def apply_steps(args):
    if os.geteuid() != 0:
        say("root privileges required for --apply")
        say("run in your terminal: sudo python3 %s --apply" % os.path.abspath(__file__))
        return 2
    results = []
    had_peer_timer = run(["systemctl", "is-active", "peer-health.timer"], timeout=5)[1].strip() == "active"
    if had_peer_timer:
        run(["systemctl", "stop", "peer-health.timer"], timeout=10)
    for name, plan_cmd, apply_cmd in steps(args):
        say("step %s starting" % name)
        plan_name = name.split("-install")[0]
        src = HERE / ({"nebula-transport": "nebula-transport.py",
                       "mesh-firewall": "mesh-firewall.py",
                       "peer-health": "peer-health.py",
                       "ssh-harden": "ssh-harden.py",
                       "node-net-watchdog": "node-net-watchdog.py"}.get(plan_name, "system-autoheal.py"))
        if not src.is_file():
            say("FAIL missing %s" % src)
            return 1
        if name == "peer-health-install":
            check_cmd = [PY, str(HERE / "peer-health.py"), "--self-test"]
        else:
            check_cmd = plan_cmd
        rc, out, err = run(check_cmd, timeout=120)
        for line in (out or "").strip().splitlines()[-12:]:
            say("  " + line)
        if rc != 0:
            say("FAIL %s precheck rc=%d %s" % (name, rc, (err or out).strip()[-200:]))
            results.append({"step": name, "ok": False, "phase": "precheck", "rc": rc})
            break
        rc, out, err = run(apply_cmd, timeout=300)
        for line in (out or "").strip().splitlines()[-16:]:
            say("  " + line)
        ok = rc == 0
        results.append({"step": name, "ok": ok, "rc": rc})
        if not ok:
            say("FAIL %s apply rc=%d %s" % (name, rc, (err or out).strip()[-200:]))
            break
        say("step %s PASS" % name)
    if not args.skip_peer_health:
        for state_file in (Path("/mnt/nvme/syswatch/peer-health.json"),
                           Path("/var/lib/syswatch/peer-health.json")):
            if state_file.is_file():
                try:
                    doc_ph = json.loads(state_file.read_text(encoding="utf-8"))
                    doc_ph["actions"] = {"times": [], "circuit_until": 0, "last_result": "reset_by_apply"}
                    tmp_ph = state_file.with_name(state_file.name + ".tmp.%d" % os.getpid())
                    tmp_ph.write_text(json.dumps(doc_ph, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    os.chmod(tmp_ph, 0o644)
                    os.replace(tmp_ph, state_file)
                except (OSError, ValueError):
                    pass
                break
        run(["systemctl", "start", "peer-health.timer"], timeout=10)
    doc = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": os.uname().nodename,
        "run_id": os.environ.get("MESH_HARDENING_RUN_ID", ""),
        "results": results,
        "ok": bool(results) and all(r.get("ok") for r in results) and len(results) == len(steps(args)),
    }
    path = output_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    say("state=%s" % path)
    say("result: %s" % ("PASS" if doc["ok"] else "FAIL"))
    return 0 if doc["ok"] else 1


def plan_steps(args):
    for name, plan_cmd, apply_cmd in steps(args):
        say("plan %s: %s" % (name, " ".join(plan_cmd)))
        rc, out, err = run(plan_cmd, timeout=120)
        for line in (out or "").strip().splitlines()[-20:]:
            say("  " + line)
        if err.strip():
            say("  stderr: " + err.strip()[-300:])
        if rc != 0:
            say("plan %s exited %d (may need root/read access)" % (name, rc))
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

    for name in ("nebula-transport.py", "mesh-firewall.py", "docker-port-policy.sh", "peer-health.py", "ssh-harden.py", "node-net-watchdog.py"):
        check("exists " + name, (HERE / name).is_file())
    for name in ("nebula-transport.py", "mesh-firewall.py", "peer-health.py", "ssh-harden.py", "node-net-watchdog.py"):
        rc, out, err = run([PY, str(HERE / name), "--self-test"], timeout=30)
        check("self-test " + name, rc == 0)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--skip-transport", action="store_true")
    ap.add_argument("--skip-firewall", action="store_true")
    ap.add_argument("--skip-peer-health", action="store_true")
    ap.add_argument("--skip-ssh", action="store_true")
    ap.add_argument("--skip-node-net", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.apply:
        return apply_steps(args)
    return plan_steps(args)


if __name__ == "__main__":
    sys.exit(main())
