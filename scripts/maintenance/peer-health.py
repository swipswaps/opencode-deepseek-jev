#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""peer-health.py — hysteresis monitor, alerts, and rate-limited self-heal.

Probes each non-planned mesh peer with ICMP ping and TCP 21120 (RustDesk direct),
smooths RTT with an EWMA, and uses failure/recovery thresholds (a deadband) so
single probes do not flap status or trigger restarts. State and transition
alerts are stored in /mnt/nvme/syswatch/peer-health.json for the dashboard.

Self-heal (`--self-heal`, root) restarts local nebula.service only when every
active peer is down, with a persisted circuit breaker (3 restarts per 30 min,
then a 10-minute cooldown).

Usage:
  python3 scripts/maintenance/peer-health.py --once
  sudo python3 scripts/maintenance/peer-health.py --once --self-heal
  python3 scripts/maintenance/peer-health.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PEERS_PATH = Path("/mnt/nvme/syswatch/topology-peers.json")
DEFAULT_STATE = Path("/mnt/nvme/syswatch/peer-health.json")
FALLBACK_STATE = Path("/var/lib/syswatch/peer-health.json")
PORT = 21120
INSTALL_PATH = Path("/usr/local/sbin/peer-health.py")
SERVICE_PATH = Path("/etc/systemd/system/peer-health.service")
TIMER_PATH = Path("/etc/systemd/system/peer-health.timer")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[peer-health] " + msg, flush=True)


def run(argv, timeout=5):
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


def state_path():
    env = os.environ.get("PEER_HEALTH_STATE")
    if env:
        return Path(env)
    if DEFAULT_STATE.parent.is_dir() and os.access(DEFAULT_STATE.parent, os.W_OK):
        return DEFAULT_STATE
    return FALLBACK_STATE


def load_peers(path=PEERS_PATH):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    peers = []
    for peer in doc:
        if not isinstance(peer, dict) or not peer.get("mesh_ip") or peer.get("planned"):
            continue
        peers.append({"name": peer.get("name") or peer["mesh_ip"], "mesh_ip": peer["mesh_ip"]})
    return peers


def load_state(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"peers": {}, "alerts": [], "history": [], "actions": {"times": [], "circuit_until": 0}}


def save_state(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.tmp.%d" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def probe(peer):
    rc, out, err = run(["ping", "-c", "1", "-W", "2", peer["mesh_ip"]], timeout=5)
    ping_ok = rc == 0
    rtt_ms = None
    if ping_ok:
        match = re.search(r"time=([0-9.]+)\s*ms", out)
        if match:
            rtt_ms = float(match.group(1))
    tcp_ok = False
    tcp_ms = None
    started = time.time()
    try:
        with socket.create_connection((peer["mesh_ip"], PORT), timeout=1.5):
            tcp_ok = True
            tcp_ms = round((time.time() - started) * 1000, 1)
    except OSError:
        tcp_ok = False
    return {
        "ping_ok": ping_ok,
        "rtt_ms": rtt_ms,
        "tcp_21120_ok": tcp_ok,
        "tcp_ms": tcp_ms,
        "ok": ping_ok and tcp_ok,
    }


def next_peer_state(peer, observation, previous, now, fail_threshold=3, recover_threshold=2, ewma_alpha=0.3):
    prev = previous or {}
    status = prev.get("status", "unknown")
    fail_streak = int(prev.get("fail_streak") or 0)
    ok_streak = int(prev.get("ok_streak") or 0)
    ewma = prev.get("ewma_rtt_ms")
    if observation["rtt_ms"] is not None:
        ewma = observation["rtt_ms"] if ewma is None else round((1 - ewma_alpha) * float(ewma) + ewma_alpha * observation["rtt_ms"], 2)
    if observation["ok"]:
        fail_streak = 0
        ok_streak += 1
        if status in ("down", "degraded") and ok_streak < recover_threshold:
            new_status = "degraded"
        else:
            new_status = "healthy"
    else:
        ok_streak = 0
        fail_streak += 1
        new_status = "down" if fail_streak >= fail_threshold else "degraded"
    out = dict(prev)
    out.update({
        "name": peer["name"],
        "mesh_ip": peer["mesh_ip"],
        "status": new_status,
        "previous_status": status,
        "ping_ok": observation["ping_ok"],
        "tcp_21120_ok": observation["tcp_21120_ok"],
        "rtt_ms": observation["rtt_ms"],
        "tcp_ms": observation["tcp_ms"],
        "ewma_rtt_ms": ewma,
        "fail_streak": fail_streak,
        "ok_streak": ok_streak,
        "last_ok": now if observation["ok"] else prev.get("last_ok"),
        "last_fail": now if not observation["ok"] else prev.get("last_fail"),
        "checked_at": now,
    })
    return out


def allow_heal(state, now, max_actions=3, window_s=1800, cooldown_s=600):
    actions = state.setdefault("actions", {"times": [], "circuit_until": 0})
    if now < float(actions.get("circuit_until") or 0):
        return False, "circuit_open"
    times = [float(t) for t in actions.get("times", []) if now - float(t) < window_s]
    if len(times) >= max_actions:
        actions["times"] = times
        actions["circuit_until"] = now + cooldown_s
        actions["last_result"] = "circuit_opened"
        return False, "circuit_opened"
    actions["times"] = times
    return True, "ok"


def maybe_self_heal(state, peer_states, now, enabled):
    if not enabled:
        return None
    active = [s for s in peer_states.values() if s.get("status") != "unknown"]
    if not active:
        return None
    down = [s for s in active if s.get("status") == "down"]
    if len(down) != len(active):
        return None
    if os.geteuid() != 0:
        return {"action": "skipped", "reason": "root_required", "at": now_iso()}
    actions = state.setdefault("actions", {"times": [], "circuit_until": 0})
    last_action = float(actions.get("last_action_at") or 0)
    if last_action and now - last_action < 600:
        actions["last_result"] = "min_interval"
        return {"action": "skipped", "reason": "min_interval", "at": now_iso()}
    allowed, why = allow_heal(state, now)
    if not allowed:
        actions["last_result"] = why
        return {"action": "skipped", "reason": why, "at": now_iso()}
    rc, out, err = run(["systemctl", "restart", "nebula.service"], timeout=30)
    actions["times"] = list(actions.get("times", [])) + [now]
    actions["last_result"] = "restart_ok" if rc == 0 else ("restart_failed:rc=%d" % rc)
    actions["last_at"] = now_iso()
    actions["last_action_at"] = now
    return {"action": "restart_nebula", "rc": rc, "result": actions["last_result"], "at": now_iso()}


def check_once(peers, path, fail_threshold=3, recover_threshold=2, self_heal=False, now=None):
    now = time.time() if now is None else float(now)
    state = load_state(path)
    states = state.setdefault("peers", {})
    alerts = state.setdefault("alerts", [])
    history = state.setdefault("history", [])
    out = {}
    for peer in peers:
        key = peer["mesh_ip"]
        obs = probe(peer)
        new = next_peer_state(peer, obs, states.get(key), now, fail_threshold, recover_threshold)
        old_status = states.get(key, {}).get("status", "unknown")
        states[key] = new
        out[key] = new
        if new["status"] != old_status:
            alert = {
                "ts": now_iso(),
                "peer": peer["name"],
                "mesh_ip": key,
                "from": old_status,
                "to": new["status"],
                "fail_streak": new["fail_streak"],
                "rtt_ms": new["rtt_ms"],
                "tcp_21120_ok": new["tcp_21120_ok"],
            }
            alerts.append(alert)
            say("ALERT %s %s -> %s (fail_streak=%d rtt=%s tcp21120=%s)" % (
                peer["name"], old_status, new["status"], new["fail_streak"],
                new["rtt_ms"], new["tcp_21120_ok"]))
    heal = maybe_self_heal(state, states, now, self_heal)
    if heal:
        say("self-heal: %s" % json.dumps(heal, sort_keys=True))
    state["actions"] = state.get("actions", {})
    state["alerts"] = alerts[-80:]
    history.append({"ts": now_iso(), "statuses": {k: v.get("status") for k, v in states.items()}})
    state["history"] = history[-120:]
    state["ts"] = now_iso()
    state["ts_ms"] = int(now * 1000)
    state["host"] = os.uname().nodename
    state["heal"] = heal
    state["peers"] = states
    save_state(path, state)
    return state


def render_units(python_path, script_path):
    service = (
        "[Unit]\n"
        "Description=Peer health monitor and rate-limited Nebula self-heal\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "User=root\n"
        "ExecStart=%s %s --once --self-heal\n"
        "Nice=5\n"
        "TimeoutStartSec=120\n"
    ) % (python_path, script_path)
    timer = (
        "[Unit]\n"
        "Description=Run peer-health every 30s\n\n"
        "[Timer]\n"
        "OnBootSec=60s\n"
        "OnUnitActiveSec=30s\n"
        "AccuracySec=5s\n"
        "RandomizedDelaySec=7s\n"
        "Persistent=true\n"
        "Unit=peer-health.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, timer


def install_service(yes=False):
    if os.geteuid() != 0:
        print("[peer-health] root privileges required for --install-service", flush=True)
        print("[peer-health] run in your terminal: sudo python3 %s --install-service --yes" % os.path.abspath(__file__), flush=True)
        return 2
    if not yes and sys.stdin.isatty():
        answer = input("Install peer-health root timer and enable Nebula self-heal? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("[peer-health] cancelled", flush=True)
            return 0
    source = Path(os.path.abspath(__file__))
    if source.resolve() != INSTALL_PATH.resolve():
        INSTALL_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, INSTALL_PATH)
        os.chmod(INSTALL_PATH, 0o755)
    python_path = shutil.which("python3") or sys.executable
    service, timer = render_units(python_path, str(INSTALL_PATH))
    for path, text in ((SERVICE_PATH, service), (TIMER_PATH, timer)):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_text(encoding="utf-8") != text:
            backup = path.with_name(path.name + ".bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
            shutil.copy2(path, backup)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o644)
    rc, out, err = run(["systemctl", "daemon-reload"], timeout=15)
    if rc != 0:
        print("[peer-health] daemon-reload failed: %s" % ((err or out).strip()[:200]), flush=True)
        return 1
    rc, out, err = run(["systemctl", "enable", "--now", "peer-health.timer"], timeout=20)
    if rc != 0:
        print("[peer-health] enable failed: %s" % ((err or out).strip()[:200]), flush=True)
        return 1
    run(["systemctl", "start", "peer-health.service"], timeout=60)
    rc, out, err = run(["systemctl", "is-active", "peer-health.timer"], timeout=5)
    active = out.strip().splitlines()[0] if out.strip() else "unknown"
    print("[peer-health] installed %s" % INSTALL_PATH, flush=True)
    print("[peer-health] timer active=%s state=%s" % (active, state_path()), flush=True)
    return 0 if active == "active" else 1


def uninstall_service():
    if os.geteuid() != 0:
        print("[peer-health] root privileges required for --uninstall-service", flush=True)
        return 2
    run(["systemctl", "disable", "--now", "peer-health.timer"], timeout=20)
    for path in (TIMER_PATH, SERVICE_PATH, INSTALL_PATH):
        try:
            path.unlink()
        except OSError:
            pass
    run(["systemctl", "daemon-reload"], timeout=15)
    print("[peer-health] removed peer-health service/timer (state retained at %s)" % state_path(), flush=True)
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1

    ok = {"ping_ok": True, "tcp_21120_ok": True, "ok": True, "rtt_ms": 10.0, "tcp_ms": 4.0}
    bad = {"ping_ok": False, "tcp_21120_ok": False, "ok": False, "rtt_ms": None, "tcp_ms": None}
    peer = {"name": "Lighthouse", "mesh_ip": "10.100.0.1"}
    s = next_peer_state(peer, ok, None, 1000.0)
    check("first ok healthy", s["status"] == "healthy")
    s = next_peer_state(peer, bad, s, 1030.0)
    check("single failure degraded", s["status"] == "degraded" and s["fail_streak"] == 1)
    s = next_peer_state(peer, bad, s, 1060.0, fail_threshold=3)
    check("second failure still degraded", s["status"] == "degraded")
    s = next_peer_state(peer, bad, s, 1090.0, fail_threshold=3)
    check("third failure down", s["status"] == "down")
    s = next_peer_state(peer, ok, s, 1120.0, recover_threshold=2)
    check("first recovery degraded", s["status"] == "degraded")
    s = next_peer_state(peer, ok, s, 1150.0, recover_threshold=2)
    check("second recovery healthy", s["status"] == "healthy")
    check("ewma smoothed", s["ewma_rtt_ms"] is not None)

    state = {"actions": {"times": [], "circuit_until": 0}}
    allowed, why = allow_heal(state, 1000.0)
    check("heal first allowed", allowed and why == "ok")
    state["actions"]["times"].append(1000.0)
    allowed, why = allow_heal(state, 1500.0)
    check("heal second allowed", allowed)
    state["actions"]["times"].append(1500.0)
    allowed, why = allow_heal(state, 2000.0)
    check("heal third allowed", allowed)
    state["actions"]["times"].append(2000.0)
    allowed, why = allow_heal(state, 2100.0)
    check("heal fourth opens circuit", not allowed and why == "circuit_opened")
    allowed, why = allow_heal(state, 2200.0)
    check("heal circuit blocks", not allowed and why == "circuit_open")
    allowed, why = allow_heal(state, 3000.0)
    check("heal after cooldown allowed", allowed)

    peers = [
        {"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
        {"name": "Planned", "mesh_ip": "10.100.0.26"},
    ]
    import tempfile
    with tempfile.TemporaryDirectory(prefix="peer-health-selftest.") as tmp:
        pf = Path(tmp) / "peers.json"
        pf.write_text(json.dumps([{"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
                                  {"name": "Planned", "mesh_ip": "10.100.0.26", "planned": True}]),
                      encoding="utf-8")
        loaded = load_peers(pf)
        check("planned peers skipped", len(loaded) == 1 and loaded[0]["name"] == "Lighthouse")
        sp = Path(tmp) / "state.json"
        save_state(sp, {"peers": {}, "alerts": [], "history": [], "actions": {"times": [], "circuit_until": 0}})
        check("state roundtrip", load_state(sp).get("peers") == {})
    svc, tmr = render_units("/usr/bin/python3", "/usr/local/sbin/peer-health.py")
    check("service runs root once with self-heal", "ExecStart=/usr/bin/python3 /usr/local/sbin/peer-health.py --once --self-heal" in svc)
    check("timer is 30s", "OnUnitActiveSec=30s" in tmr and "Unit=peer-health.service" in tmr)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--self-heal", action="store_true")
    ap.add_argument("--peer-file", default=str(PEERS_PATH))
    ap.add_argument("--state", default="")
    ap.add_argument("--fail-threshold", type=int, default=3)
    ap.add_argument("--recover-threshold", type=int, default=2)
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service(yes=args.yes)
    if args.uninstall_service:
        return uninstall_service()
    peers = load_peers(args.peer_file)
    path = Path(args.state) if args.state else state_path()
    if not peers:
        say("no active peers in %s" % args.peer_file)
        return 0
    state = check_once(peers, path, args.fail_threshold, args.recover_threshold, args.self_heal)
    if args.json:
        print(json.dumps(state, indent=2, sort_keys=True))
    else:
        for key, item in sorted(state["peers"].items()):
            say("%-14s %-14s status=%-8s rtt=%s ewma=%s fail=%d ok=%d tcp21120=%s" % (
                item.get("name", key), key, item.get("status"), item.get("rtt_ms"),
                item.get("ewma_rtt_ms"), item.get("fail_streak", 0), item.get("ok_streak", 0),
                item.get("tcp_21120_ok")))
        say("state=%s" % path)
        if state.get("heal"):
            say("self-heal=%s" % json.dumps(state["heal"], sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
