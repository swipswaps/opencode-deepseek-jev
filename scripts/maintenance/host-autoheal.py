#!/usr/bin/env python3
"""host-autoheal.py — unattended, rate-limited host service self-healing.

Monitors nm-applet, net-live.service, syswatch.timer, live.json freshness,
NetworkManager.service, and device-manager-recover.timer. Rate-limited restart
actions use a persisted circuit breaker. State is written to
/mnt/nvme/syswatch/autoheal.json (fallback ~/.local/state/syswatch/autoheal.json)
and a dashboard request file in data/observability/autoheal-request.json is
consumed when present.

Usage:
  python3 scripts/maintenance/host-autoheal.py --once
  python3 scripts/maintenance/host-autoheal.py --status
  python3 scripts/maintenance/host-autoheal.py --install-service
  python3 scripts/maintenance/host-autoheal.py --uninstall-service
  python3 scripts/maintenance/host-autoheal.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MAX_ACTIONS = 3
WINDOW_S = 600
COOLDOWN_S = 900


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def state_path():
    env = os.environ.get("HOST_AUTOHEAL_STATE")
    if env:
        return Path(env)
    candidate = Path("/mnt/nvme/syswatch/autoheal.json")
    if candidate.parent.is_dir() and os.access(candidate.parent, os.W_OK):
        return candidate
    return Path.home() / ".local/state/syswatch/autoheal.json"


def request_path():
    env = os.environ.get("HOST_AUTOHEAL_REQUEST")
    if env:
        return Path(env)
    return REPO / "data/observability/autoheal-request.json"


def live_path():
    env = os.environ.get("NET_LIVE_OUT")
    if env:
        return Path(env)
    for candidate in (Path("/mnt/nvme/syswatch/live.json"),
                      Path.home() / ".local/state/syswatch/live.json"):
        if candidate.exists() or candidate.parent.is_dir():
            return candidate
    return Path("/mnt/nvme/syswatch/live.json")


def load_state(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"actions": {}, "checks": {}, "history": []}


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.tmp.%d" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def run(argv, timeout=15, env=None):
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def process_running(name):
    if not name:
        return False
    rc, out, err = run(["pgrep", "-x", name], timeout=4)
    return rc == 0 and bool(out.strip())


def unit_loaded(scope, unit):
    cmd = (["systemctl", "--user"] if scope == "user" else ["systemctl"]) + [
        "show", "-p", "LoadState", "--value", unit,
    ]
    rc, out, err = run(cmd, timeout=5)
    return rc == 0 and out.strip() in ("loaded", "masked", "static", "enabled", "linked")


def service_active(scope, unit):
    if scope == "user":
        rc, out, err = run(["systemctl", "--user", "is-active", "--quiet", unit], timeout=5)
    else:
        rc, out, err = run(["systemctl", "is-active", "--quiet", unit], timeout=5)
    return rc == 0


def unit_enabled(scope, unit):
    cmd = (["systemctl", "--user"] if scope == "user" else ["systemctl"]) + [
        "is-enabled", unit,
    ]
    rc, out, err = run(cmd, timeout=5)
    return out.strip() or ("enabled" if rc == 0 else "disabled")


def service_restart(scope, unit):
    cmd = (["systemctl", "--user"] if scope == "user" else ["systemctl"]) + ["restart", unit]
    rc, out, err = run(cmd, timeout=20)
    time.sleep(0.6)
    return rc == 0 and service_active(scope, unit), (err or out).strip()[:160] or "rc=%d" % rc


def allow_action(state, key, now, max_actions=MAX_ACTIONS, window_s=WINDOW_S, cooldown_s=COOLDOWN_S):
    actions = state.setdefault("actions", {})
    rec = actions.setdefault(key, {"times": [], "circuit_until": 0, "last_result": ""})
    if now < float(rec.get("circuit_until") or 0):
        return False, "circuit_open", rec
    times = [float(t) for t in rec.get("times", []) if now - float(t) < window_s]
    if len(times) >= max_actions:
        rec["times"] = times
        rec["circuit_until"] = now + cooldown_s
        rec["last_result"] = "circuit_opened"
        return False, "circuit_opened", rec
    rec["times"] = times
    return True, "ok", rec


def record_action(rec, now, result):
    rec.setdefault("times", []).append(now)
    rec["last_result"] = result
    rec["last_at"] = now


def session_env():
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % env["XDG_RUNTIME_DIR"])
    if env.get("DISPLAY"):
        return env
    rc, out, err = run(["pgrep", "-x", "xfce4-panel"], timeout=4)
    pids = [line.strip() for line in out.splitlines() if line.strip().isdigit()]
    for pid in pids:
        try:
            raw = Path("/proc/%s/environ" % pid).read_bytes()
        except OSError:
            continue
        for pair in raw.split(b"\0"):
            if b"=" not in pair:
                continue
            key, value = pair.split(b"=", 1)
            key_s = key.decode("utf-8", "replace")
            if key_s in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
                env[key_s] = value.decode("utf-8", "replace")
        if env.get("DISPLAY"):
            return env
    env.setdefault("DISPLAY", ":0.0")
    xauth = Path("/run/lightdm/owner/xauthority")
    if xauth.exists():
        env.setdefault("XAUTHORITY", str(xauth))
    return env


def start_nm_applet():
    env = session_env()
    log_path = Path("/tmp/nm-applet-autoheal.log")
    try:
        log = open(log_path, "a", encoding="utf-8")
        proc = subprocess.Popen(["nm-applet"], env=env, stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.2)
        alive = process_running("nm-applet")
        detail = "started pid=%d" % proc.pid if alive else "start attempted but process absent"
        log.write("[%s] %s\n" % (now_iso(), detail))
        log.close()
        return alive, detail
    except OSError as exc:
        return False, "start failed: %s" % exc


def pop_request(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {"action": "check_all"}
    try:
        path.unlink()
    except OSError:
        pass
    if not isinstance(doc, dict):
        return {"action": "check_all"}
    action = str(doc.get("action") or "check_all")
    if action not in ("check_all", "restart_nm_applet", "restart_net_live", "restart_syswatch_timer"):
        action = "check_all"
    return {"action": action, "requested_at": doc.get("requested_at", "")}


def perform(state_file=None, req_file=None, now=None, force_all=False):
    now = time.time() if now is None else float(now)
    state_file = state_path() if state_file is None else Path(state_file)
    req_file = request_path() if req_file is None else Path(req_file)
    state = load_state(state_file)
    request = pop_request(req_file)
    request = request or ({"action": "check_all"} if force_all else {})
    action = request.get("action", "check_all")
    checks = {}

    def want(check):
        return force_all or action in ("check_all", check)

    def handle(key, ok, detail, repair_fn):
        performed = ""
        if not ok and want(key):
            allowed, why, rec = allow_action(state, key, now)
            if allowed:
                repaired, repair_detail = repair_fn()
                record_action(rec, now, "ok" if repaired else "failed")
                ok = repaired
                detail = repair_detail
                performed = "repaired" if repaired else "repair_failed"
            else:
                performed = why
                detail = "%s; %s" % (detail, why)
        rec = state.get("actions", {}).get(key)
        checks[key] = {
            "ok": bool(ok),
            "detail": detail,
            "performed": performed,
            "circuit_until": rec.get("circuit_until", 0) if rec else 0,
            "recent_actions": len(rec.get("times", [])) if rec else 0,
        }

    running = process_running("nm-applet")
    handle("nm-applet", running, "running" if running else "process absent",
           start_nm_applet)

    net_live_loaded = unit_loaded("user", "net-live.service")
    if net_live_loaded:
        active = service_active("user", "net-live.service")
        handle("net-live.service", active, "active" if active else "inactive",
               lambda: service_restart("user", "net-live.service"))
    else:
        checks["net-live.service"] = {
            "ok": False,
            "detail": "not installed (run net-live.py --install-service)",
            "performed": "",
            "circuit_until": 0,
            "recent_actions": 0,
        }

    fresh = False
    age = None
    lp = live_path()
    try:
        age = max(0.0, time.time() - lp.stat().st_mtime)
        fresh = age <= 15.0
    except OSError:
        age = None
    live_detail = ("fresh %.1fs" % age) if fresh else ("stale" if age is not None else "missing")
    if net_live_loaded:
        live_ok = fresh and service_active("user", "net-live.service")
        handle("live.json", live_ok, live_detail,
               lambda: service_restart("user", "net-live.service"))
    else:
        checks["live.json"] = {
            "ok": False,
            "detail": live_detail + "; net-live.service not installed",
            "performed": "",
            "circuit_until": 0,
            "recent_actions": 0,
        }

    if unit_loaded("user", "syswatch.timer"):
        syswatch_active = service_active("user", "syswatch.timer")
        handle("syswatch.timer", syswatch_active, "active" if syswatch_active else "inactive",
               lambda: service_restart("user", "syswatch.timer"))
    else:
        checks["syswatch.timer"] = {"ok": True, "detail": "not installed (skipped)",
                                    "performed": "", "circuit_until": 0, "recent_actions": 0}

    nm_ok = service_active("system", "NetworkManager.service") if unit_loaded("system", "NetworkManager.service") else True
    checks["NetworkManager.service"] = {
        "ok": bool(nm_ok),
        "detail": "active" if nm_ok else "inactive (system unit needs root; no auto restart)",
        "performed": "",
        "circuit_until": 0,
        "recent_actions": 0,
    }
    dm_loaded = unit_loaded("system", "device-manager-recover.timer")
    dm_enabled = unit_enabled("system", "device-manager-recover.timer") if dm_loaded else ""
    dm_ok = service_active("system", "device-manager-recover.timer") if dm_loaded else True
    if dm_loaded and not dm_ok and dm_enabled == "disabled":
        checks["device-manager-recover.timer"] = {
            "ok": True,
            "detail": "installed but disabled (optional; skipped)",
            "performed": "",
            "circuit_until": 0,
            "recent_actions": 0,
        }
    else:
        checks["device-manager-recover.timer"] = {
            "ok": bool(dm_ok),
            "detail": ("active" if dm_ok else "inactive (system unit needs root; check with systemctl)")
            if dm_loaded else "not installed (skipped)",
            "performed": "",
            "circuit_until": 0,
            "recent_actions": 0,
        }

    history = state.setdefault("history", [])
    history.append({
        "ts": now_iso(),
        "action": action,
        "checks": {k: {"ok": v["ok"], "performed": v["performed"], "detail": v["detail"]}
                   for k, v in checks.items()},
    })
    state["history"] = history[-30:]
    state["ts"] = now_iso()
    state["ts_ms"] = int(now * 1000)
    state["host"] = os.uname().nodename
    state["request"] = request or None
    state["checks"] = checks
    state["actions"] = state.get("actions", {})
    save_state(state_file, state)
    return state


def print_state(state):
    print("host-autoheal ts=%s request=%s" % (state.get("ts"), (state.get("request") or {}).get("action", "none")))
    for name, check in sorted((state.get("checks") or {}).items()):
        print("  %-32s %-7s %s%s" % (
            name, "ok" if check.get("ok") else "FAIL", check.get("detail", ""),
            (" action=" + check.get("performed")) if check.get("performed") else "",
        ))


def install_service():
    script = os.path.abspath(__file__)
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    service = (
        "[Unit]\n"
        "Description=Host auto-heal for graphical/network services\n"
        "After=default.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "ExecStart=%s %s --once\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    ) % (sys.executable, script)
    timer = (
        "[Unit]\n"
        "Description=Run host auto-heal every 30s\n\n"
        "[Timer]\n"
        "OnBootSec=30s\n"
        "OnUnitActiveSec=30s\n"
        "AccuracySec=5s\n"
        "RandomizedDelaySec=8s\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    (unit_dir / "host-autoheal.service").write_text(service, encoding="utf-8")
    (unit_dir / "host-autoheal.timer").write_text(timer, encoding="utf-8")
    run(["systemctl", "--user", "daemon-reload"], timeout=15)
    rc, out, err = run(["systemctl", "--user", "enable", "--now", "host-autoheal.timer"], timeout=20)
    rc2, active, err2 = run(["systemctl", "--user", "is-active", "host-autoheal.timer"], timeout=5)
    print("service=%s" % (unit_dir / "host-autoheal.service"))
    print("timer=%s" % (unit_dir / "host-autoheal.timer"))
    print("enabled=%s active=%s" % ("yes" if rc == 0 else "no", active.strip() or "unknown"))
    return 0 if rc == 0 and active.strip() == "active" else 1


def uninstall_service():
    run(["systemctl", "--user", "disable", "--now", "host-autoheal.timer"], timeout=15)
    unit_dir = Path.home() / ".config/systemd/user"
    for name in ("host-autoheal.timer", "host-autoheal.service"):
        try:
            (unit_dir / name).unlink()
        except OSError:
            pass
    run(["systemctl", "--user", "daemon-reload"], timeout=10)
    print("host-autoheal user service removed")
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

    state = {"actions": {}}
    for i in range(MAX_ACTIONS):
        ok, why, rec = allow_action(state, "nm-applet", 1000.0 + i)
        check("rate allow %d" % (i + 1), ok and why == "ok")
        if ok:
            record_action(rec, 1000.0 + i, "ok")
    ok, why, rec = allow_action(state, "nm-applet", 1100.0)
    check("rate limit opens circuit", not ok and why == "circuit_opened" and rec["circuit_until"] > 1100.0)
    ok, why, rec = allow_action(state, "nm-applet", 1200.0)
    check("circuit blocks", not ok and why == "circuit_open")
    ok, why, rec = allow_action(state, "nm-applet", 3000.0)
    check("circuit cooldown recovers", ok and why == "ok")

    tmp_dir = Path("/tmp/host-autoheal-selftest-%d" % os.getpid())
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        sf = tmp_dir / "state.json"
        rf = tmp_dir / "request.json"
        save_state(sf, {"actions": {}, "checks": {}, "history": []})
        check("state roundtrip", load_state(sf).get("checks") == {})
        rf.write_text(json.dumps({"action": "check_all"}), encoding="utf-8")
        got = pop_request(rf)
        check("request pop", got and got.get("action") == "check_all" and not rf.exists())
        rf.write_text(json.dumps({"action": "evil"}), encoding="utf-8")
        got2 = pop_request(rf)
        check("request allowlist", got2 and got2.get("action") == "check_all")
    finally:
        try:
            sf.unlink()
            rf.unlink()
            tmp_dir.rmdir()
        except OSError:
            pass
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service()
    if args.uninstall_service:
        return uninstall_service()
    if args.status:
        print(json.dumps(load_state(state_path()), indent=2, sort_keys=True))
        return 0
    if args.once:
        state = perform()
        print_state(state)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
