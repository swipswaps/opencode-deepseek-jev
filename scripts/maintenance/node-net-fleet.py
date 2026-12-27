#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""node-net-fleet.py — deploy and collect per-node network truth watchdogs.

Modes:
  python3 scripts/maintenance/node-net-fleet.py --once
  python3 scripts/maintenance/node-net-fleet.py --json
  python3 scripts/maintenance/node-net-fleet.py --deploy
  python3 scripts/maintenance/node-net-fleet.py --install-user-timer
  python3 scripts/maintenance/node-net-fleet.py --self-test

`--once` reads each node's state/event log over SSH (and local files), writes
data/observability/node-networks.json for the recovery panel, and prints a
summary. `--deploy` stages node-net-watchdog.py on every mesh node; it installs
the root timer where root or passwordless sudo tee/systemctl is available, and
otherwise installs a user-level observer timer and records the root blocker.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parents[1]
SCRIPT = SCRIPT_DIR / "node-net-watchdog.py"
FLEET_SCRIPT = Path(__file__).resolve()
DEFAULT_PEERS = Path("/mnt/nvme/syswatch/topology-peers.json")
OUT_PATH = REPO / "data/observability/node-networks.json"
SHARED_OUT = Path("/mnt/nvme/syswatch/node-networks.json")
DEFAULT_PEER_LIST = [
    {"name": "Lighthouse", "mesh_ip": "10.100.0.1", "user": "owner"},
    {"name": "Darkhouse", "mesh_ip": "10.100.0.25", "user": "owner"},
]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]
LEGACY_CONFLICT_UNITS = (
    "wifi-monitor.service",
    "device-manager-recover.timer",
    "device-manager-recover.service",
    "wifi-prefer.timer",
    "wifi-selfheal.service",
)
STATUS_SNIPPET = r'''
import json, os, sys, time
from pathlib import Path
home = Path.home()
candidates = [
    (Path("/mnt/nvme/syswatch"), "shared"),
    (Path("/var/lib/syswatch"), "system"),
    (home / ".local/state/syswatch", "user"),
]
state_files = []
for d, mode in candidates:
    p = d / "node-network-watchdog.json"
    if p.is_file():
        try:
            state_files.append((p.stat().st_mtime, p, mode))
        except OSError:
            pass
state = None
mode = "none"
state_path = ""
state_mtime = 0
if state_files:
    now = time.time()
    recent = [x for x in state_files if now - x[0] < 900]
    pool = recent or state_files
    prio = {"system": 0, "shared": 1, "user": 2}
    state_mtime, p, mode = sorted(pool, key=lambda x: (-x[0], prio.get(x[2], 9)))[0]
    state_path = str(p)
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
events = []
event_path = ""
if state_path:
    ep = Path(state_path).with_name("node-network-events.jsonl")
    event_path = str(ep)
    try:
        lines = ep.read_text(encoding="utf-8").splitlines()
        for line in lines[-12:]:
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
print(json.dumps({"host": os.uname().nodename, "mode": mode, "state_path": state_path,
                  "event_path": event_path, "state_mtime": state_mtime, "state": state,
                  "events_tail": events}, sort_keys=True))
'''


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[node-net-fleet] " + msg, flush=True)


def run(argv, timeout=20, input_text=None):
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def local_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=4)
    if rc != 0:
        return ""
    for token in out.split():
        if token.startswith("10.100.0.") and "/" in token:
            return token.split("/", 1)[0]
    return ""


def import_local_node():
    py = str(SCRIPT)
    code = (
        "import importlib.util, json, sys; "
        "spec=importlib.util.spec_from_file_location('nnw', sys.argv[1]); "
        "m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
        "print(json.dumps({'state_dir': str(m.state_dir()), 'paths': [str(x) for x in m.state_paths()]}))"
    )
    rc, out, err = run([sys.executable, "-c", code, py], timeout=10)
    if rc == 0 and out.strip():
        try:
            return json.loads(out.strip())
        except ValueError:
            pass
    return {}


def load_peers(path=DEFAULT_PEERS):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(doc, list):
            doc = []
    except (OSError, ValueError):
        doc = []
    if not doc:
        doc = list(DEFAULT_PEER_LIST)
    local_ip = local_mesh_ip()
    peers = []
    seen = set()
    for p in doc:
        if not isinstance(p, dict) or not p.get("mesh_ip") or p.get("planned"):
            continue
        ip = str(p["mesh_ip"]).strip()
        if not ip or ip == local_ip or ip in seen:
            continue
        seen.add(ip)
        peers.append({"name": str(p.get("name") or ip), "mesh_ip": ip,
                      "user": str(p.get("user") or "owner")})
    return peers


def local_node():
    ip = local_mesh_ip()
    return {"name": "ws24" if os.uname().nodename == "ws24" else os.uname().nodename,
            "mesh_ip": ip or "10.100.0.24", "user": "owner", "local": True}


def parse_status_output(out):
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def collect_local():
    rc, out, err = run(["python3", "-"], timeout=10, input_text=STATUS_SNIPPET)
    doc = parse_status_output(out)
    if not doc:
        doc = {"host": os.uname().nodename, "mode": "none", "state": None,
               "events_tail": [], "error": (err or out).strip()[-180:] or ("rc=%d" % rc)}
    return doc


def collect_remote(peer):
    target = "%s@%s" % (peer.get("user", "owner"), peer["mesh_ip"])
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, "python3 -"], timeout=15,
                       input_text=STATUS_SNIPPET)
    if rc != 0:
        return {"host": "", "mode": "unreachable", "state": None, "events_tail": [],
                "error": (err or out).strip()[-200:] or ("ssh rc=%d" % rc)}
    doc = parse_status_output(out)
    if not doc:
        return {"host": "", "mode": "unknown", "state": None, "events_tail": [],
                "error": "unparseable status payload"}
    return doc


def summarize_node(meta, collected):
    state = collected.get("state") or {}
    overall = state.get("overall") or "unknown"
    why = state.get("why") or []
    last_incident = state.get("last_incident")
    return {
        "name": meta.get("name"),
        "mesh_ip": meta.get("mesh_ip"),
        "local": bool(meta.get("local")),
        "hostname": collected.get("host") or state.get("host") or "",
        "online": bool(collected.get("mode") != "unreachable" and not collected.get("error")),
        "mode": collected.get("mode") or "none",
        "overall": overall,
        "primary_if": state.get("primary_if") or "",
        "state_path": collected.get("state_path") or "",
        "event_path": collected.get("event_path") or "",
        "ts": state.get("ts") or "",
        "why": why[:8],
        "radios": {k: {"state": v.get("state"), "nm_state": v.get("nm_state"),
                       "driver": v.get("driver"), "signal_dbm": v.get("signal_dbm"),
                       "connection": v.get("connection"), "ipv4": v.get("ipv4"),
                       "has_default": v.get("has_default"), "gateway_ok": v.get("gateway_ok"),
                       "loss_pct": v.get("loss_pct"), "beacon_loss": v.get("beacon_loss"),
                       "beacon_rx": v.get("beacon_rx"), "retry_ratio": v.get("retry_ratio"),
                       "rf_warnings": v.get("rf_warnings") or []}
                   for k, v in (state.get("radios") or {}).items()},
        "recovery": state.get("recovery") or {},
        "recovery_enabled": bool((state.get("recovery") or {}).get("enabled")),
        "mtu_probe": state.get("mtu_probe") or {},
        "last_incident": last_incident,
        "events_tail": collected.get("events_tail") or [],
        "error": collected.get("error") or "",
    }


def write_doc(doc):
    for path in (OUT_PATH, SHARED_OUT):
        try:
            if path.parent.is_dir() and os.access(str(path.parent), os.W_OK):
                tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
                tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                os.chmod(tmp, 0o644)
                os.replace(tmp, path)
                if path == OUT_PATH:
                    say("wrote %s" % path)
        except OSError:
            pass


def collect(write=True):
    local_meta = local_node()
    local_collected = collect_local()
    nodes = [summarize_node(local_meta, local_collected)]
    for peer in load_peers():
        nodes.append(summarize_node(peer, collect_remote(peer)))
    doc = {
        "ts": now_iso(),
        "ts_ms": int(time.time() * 1000),
        "source": "node-net-fleet.py",
        "local_mesh_ip": local_mesh_ip(),
        "node_count": len(nodes),
        "nodes": nodes,
    }
    if write:
        write_doc(doc)
    return doc


def print_summary(doc):
    for n in doc.get("nodes", []):
        print("%-12s %-12s mode=%-10s online=%-5s overall=%-16s primary=%-10s %s" % (
            n.get("name") or "?", n.get("mesh_ip") or "-", n.get("mode"), n.get("online"),
            n.get("overall"), n.get("primary_if") or "-",
            "; ".join((n.get("why") or [])[:2])[:220]))
        inc = n.get("last_incident")
        if inc:
            print("  last_incident ts=%s overall=%s recovered=%s why=%s" % (
                inc.get("ts"), inc.get("overall"), inc.get("recovered"),
                "; ".join((inc.get("why") or [])[:1])[:180]))
        if n.get("error"):
            print("  error: " + str(n.get("error"))[:220])


def render_root_unit():
    rc, out, err = run([sys.executable, str(SCRIPT), "--render-service", "root"], timeout=10)
    if rc != 0:
        raise RuntimeError((err or out).strip()[:200] or "render failed")
    return json.loads(out)


def remote_root_capable(target):
    code = (
        "if [ \"$(id -u)\" -eq 0 ]; then echo direct; "
        "elif sudo -n /usr/bin/tee --version >/dev/null && "
        "sudo -n /usr/bin/systemctl --version >/dev/null; then echo sudo_nopasswd; "
        "else echo none; fi"
    )
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, code], timeout=12)
    if rc != 0:
        return "none"
    val = (out.strip().splitlines() or ["none"])[-1].strip()
    return val if val in ("direct", "sudo_nopasswd", "none") else "none"


def remote_sudo_write(target, path, content):
    cmd = "sudo -n /usr/bin/tee %s" % path
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, cmd], timeout=20, input_text=content)
    return rc == 0, (err or out).strip()[-180:]


def remote_root_install(target, unit):
    script_text = SCRIPT.read_text(encoding="utf-8")
    ok, msg = remote_sudo_write(target, unit["install_path"], script_text)
    if not ok:
        return False, "write script failed: " + msg
    for key in ("service", "timer"):
        ok, msg = remote_sudo_write(target, unit[key + "_path"], unit[key])
        if not ok:
            return False, "write %s failed: %s" % (key, msg)
    rc_d, disp, err_d = run(["ssh"] + SSH_OPTS + [target,
        "cat /etc/NetworkManager/dispatcher.d/90-device-manager 2>&1"], timeout=10)
    if rc_d == 0 and "device-manager.py" in disp:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        remote_sudo_write(target, "/etc/NetworkManager/dispatcher.d/90-device-manager.disabled-" + stamp, disp)
        remote_sudo_write(target, "/etc/NetworkManager/dispatcher.d/90-device-manager",
                          "#!/bin/sh\n# disabled by node-net-watchdog; old dispatcher re-queued recovery on every down\n:\n")
    steps = [
        "sudo -n /usr/bin/systemctl daemon-reload",
        "sudo -n /usr/bin/systemctl enable --now node-net-watchdog.timer",
        "sudo -n /usr/bin/systemctl start node-net-watchdog.service",
    ]
    for unit in LEGACY_CONFLICT_UNITS:
        rc_a, out_a, err_a = run(
            ["ssh"] + SSH_OPTS + [target, "sudo -n /usr/bin/systemctl is-active %s" % unit],
            timeout=12)
        rc_e, out_e, err_e = run(
            ["ssh"] + SSH_OPTS + [target, "sudo -n /usr/bin/systemctl is-enabled %s" % unit],
            timeout=12)
        active = (out_a or err_a).strip().splitlines()[-1] if (out_a or err_a).strip() else "unknown"
        enabled = (out_e or err_e).strip().splitlines()[-1] if (out_e or err_e).strip() else "unknown"
        if active == "active" or enabled == "enabled":
            run(["ssh"] + SSH_OPTS + [target,
                "sudo -n /usr/bin/systemctl disable --now %s" % unit], timeout=20)
            run(["ssh"] + SSH_OPTS + [target,
                "sudo -n /usr/bin/systemctl stop %s" % unit], timeout=15)
            rc_a2, out_a2, err_a2 = run(
                ["ssh"] + SSH_OPTS + [target, "sudo -n /usr/bin/systemctl is-active %s" % unit],
                timeout=12)
            rc_e2, out_e2, err_e2 = run(
                ["ssh"] + SSH_OPTS + [target, "sudo -n /usr/bin/systemctl is-enabled %s" % unit],
                timeout=12)
            active2 = (out_a2 or err_a2).strip().splitlines()[-1] if (out_a2 or err_a2).strip() else "unknown"
            enabled2 = (out_e2 or err_e2).strip().splitlines()[-1] if (out_e2 or err_e2).strip() else "unknown"
            if active2 == "active" or enabled2 == "enabled":
                return False, "legacy conflict %s still active=%s enabled=%s" % (
                    unit, active2, enabled2)
    for cmd in steps:
        rc, out, err = run(["ssh"] + SSH_OPTS + [target, cmd], timeout=50)
        if rc != 0 and ("node-net-watchdog.timer" in cmd or "node-net-watchdog.service" in cmd):
            return False, "root step failed rc=%s: %s" % (rc, (err or out).strip()[:180])
    return True, "root service installed; legacy conflicts verified inactive"


def deploy_local():
    rc, out, err = run([sys.executable, str(SCRIPT), "--self-test"], timeout=40)
    if rc != 0:
        return {"name": "ws24", "mesh_ip": local_mesh_ip(), "mode": "failed",
                "ok": False, "detail": "self-test failed: " + (err or out).strip()[-160:]}
    if os.geteuid() == 0:
        rc, out, err = run([sys.executable, str(SCRIPT), "--install-service"], timeout=90)
        return {"name": "ws24", "mesh_ip": local_mesh_ip(), "mode": "root", "ok": rc == 0,
                "detail": (err or out).strip()[-220:]}
    rc_sys, out_sys, err_sys = run(["systemctl", "is-active", "node-net-watchdog.timer"], timeout=10)
    if out_sys.strip() == "active":
        return {"name": "ws24", "mesh_ip": local_mesh_ip(), "mode": "root-required",
                "ok": False,
                "detail": "system node-net-watchdog.timer active; run sudo installer to update"}
    rc, out, err = run([sys.executable, str(SCRIPT), "--install-user-service"], timeout=60)
    return {"name": "ws24", "mesh_ip": local_mesh_ip(), "mode": "observer", "ok": rc == 0,
            "detail": ((err or out).strip()[-220:] or "root_required; user observer installed")}


def deploy_remote(peer):
    target = "%s@%s" % (peer.get("user", "owner"), peer["mesh_ip"])
    script_text = SCRIPT.read_text(encoding="utf-8")
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, "cat > /tmp/node-net-watchdog.py && chmod 755 /tmp/node-net-watchdog.py"],
                       timeout=20, input_text=script_text)
    if rc != 0:
        return {"name": peer.get("name"), "mesh_ip": peer.get("mesh_ip"),
                "mode": "unreachable", "ok": False, "detail": (err or out).strip()[-200:]}
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, "python3 /tmp/node-net-watchdog.py --self-test"], timeout=40)
    if rc != 0:
        return {"name": peer.get("name"), "mesh_ip": peer.get("mesh_ip"),
                "mode": "failed", "ok": False, "detail": "self-test failed: " + (err or out).strip()[-180:]}
    cap = remote_root_capable(target)
    if cap in ("direct", "sudo_nopasswd"):
        unit = render_root_unit()
        if cap == "direct":
            rc, out, err = run(["ssh"] + SSH_OPTS + [target,
                "python3 /tmp/node-net-watchdog.py --install-service"], timeout=90)
            ok = rc == 0
            detail = (err or out).strip()[-220:]
        else:
            ok, detail = remote_root_install(target, unit)
        if ok:
            run(["ssh"] + SSH_OPTS + [target, "systemctl --user disable --now node-net-watchdog.timer"], timeout=10)
            return {"name": peer.get("name"), "mesh_ip": peer.get("mesh_ip"),
                    "mode": "root", "ok": True, "detail": detail}
        say("%s: root install failed (%s); falling back to user observer" % (peer.get("name"), detail))
    rc_t, out_t, err_t = run(
        ["ssh"] + SSH_OPTS + [target, "systemctl is-active node-net-watchdog.timer"], timeout=10)
    if out_t.strip() == "active":
        return {"name": peer.get("name"), "mesh_ip": peer.get("mesh_ip"),
                "mode": "root-required", "ok": False,
                "detail": "root node-net-watchdog.timer active; passwordless sudo unavailable for update"}
    rc, out, err = run(["ssh"] + SSH_OPTS + [target, "python3 /tmp/node-net-watchdog.py --install-user-service"], timeout=60)
    return {"name": peer.get("name"), "mesh_ip": peer.get("mesh_ip"), "mode": "observer",
            "ok": rc == 0,
            "detail": ((err or out).strip()[-220:] or "root_required; user observer installed")}


def deploy(only=None):
    results = []
    local_name = os.uname().nodename
    local_ip = local_mesh_ip()
    if not only or only in (local_name, local_ip, "ws24", "10.100.0.24"):
        results.append(deploy_local())
    for peer in load_peers():
        if only and only not in (peer.get("name"), peer.get("mesh_ip")):
            continue
        results.append(deploy_remote(peer))
    for r in results:
        say("deploy %-10s %-12s mode=%-10s ok=%s %s" % (
            r.get("name") or "?", r.get("mesh_ip") or "-", r.get("mode"), r.get("ok"),
            r.get("detail") or ""))
    doc = collect(write=True)
    print_summary(doc)
    return 0 if all(r.get("ok") for r in results) else 1


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    service = (
        "[Unit]\nDescription=Collect per-node network truth for recovery panel\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nIOSchedulingClass=idle\nTimeoutStartSec=30\n\n[Install]\nWantedBy=default.target\n" % FLEET_SCRIPT
    )
    timer = (
        "[Unit]\nDescription=Refresh per-node network truth every 30s\n\n"
        "[Timer]\nOnBootSec=20s\nOnUnitActiveSec=30s\nAccuracySec=5s\n"
        "RandomizedDelaySec=9s\n"
        "Unit=node-net-fleet.service\n\n[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "node-net-fleet.service").write_text(service, encoding="utf-8")
    (unit_dir / "node-net-fleet.timer").write_text(timer, encoding="utf-8")
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "node-net-fleet.timer"],
                 ["--user", "start", "node-net-fleet.service"]):
        rc, out, err = run(["systemctl"] + args, timeout=30)
        if rc != 0:
            say("timer step failed %s: %s" % (" ".join(args), (err or out).strip()[:180]))
            return 1
    say("installed user timer node-net-fleet.timer (30s)")
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    peers = load_peers("/nonexistent/topology-peers.json")
    check("peers fallback", len(peers) >= 2)
    sample = {"host": "lh", "mode": "system", "state_path": "/var/lib/syswatch/node-network-watchdog.json",
              "state": {"ts": "2026-12-16T18:00:00-05:00", "overall": "attached_no_path",
                        "primary_if": "wlp2s0b1", "why": ["gateway unreachable"],
                        "last_incident": {"ts": "2026-12-16T18:00:00-05:00", "overall": "attached_no_path",
                                          "why": ["gateway unreachable"]},
                        "radios": {"wlp2s0b1": {"state": "attached_no_path", "has_default": True}},
                        "recovery": {"action": "pending"}},
              "events_tail": [{"type": "state_change"}]}
    node = summarize_node({"name": "Lighthouse", "mesh_ip": "10.100.0.1"}, sample)
    check("status summary keeps why", node["overall"] == "attached_no_path" and node["why"] == ["gateway unreachable"])
    check("status summary keeps last incident", node["last_incident"]["overall"] == "attached_no_path")
    check("parse status output", parse_status_output("noise\n{\"host\":\"x\"}\n") == {"host": "x"})
    root = render_root_unit()
    check("root unit rendered", root["install_path"] == "/usr/local/sbin/node-net-watchdog.py" and
          "--once --recover" in root["service"])
    check("legacy conflict units guarded",
          "device-manager-recover.timer" in LEGACY_CONFLICT_UNITS and
          "device-manager-recover.service" in LEGACY_CONFLICT_UNITS)
    check("status snippet self parses", parse_status_output("{}\n") == {})
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--deploy", action="store_true")
    parser.add_argument("--only", help="deploy only this node name or mesh IP")
    parser.add_argument("--install-user-timer", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_timer:
        return install_user_timer()
    if args.deploy:
        return deploy(only=args.only)
    doc = collect(write=True)
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print_summary(doc)
    return 0 if all(n.get("online") for n in doc.get("nodes", [])) else 1


if __name__ == "__main__":
    sys.exit(main())
