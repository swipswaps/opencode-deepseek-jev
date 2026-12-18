#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""system-autoheal.py — rate-limited root watchdog for critical network units.

Runs as a system systemd timer and restarts only allowlisted system units that
are enabled/active but no longer running. Every repair passes through a
persisted circuit breaker (3 actions per 10 minutes, then a 15 minute cooldown)
so a broken service cannot be restart-looped. State is written atomically to
/mnt/nvme/syswatch/system-autoheal.json (fallback /var/lib/syswatch).

The script gives interactive guidance when privileged actions are requested
without root, and asks for confirmation before installing/removing system units.

Usage:
  python3 scripts/maintenance/system-autoheal.py --guide
  python3 scripts/maintenance/system-autoheal.py --status
  python3 scripts/maintenance/system-autoheal.py --dry-run
  sudo python3 scripts/maintenance/system-autoheal.py --install-service
  sudo python3 scripts/maintenance/system-autoheal.py --once
  sudo python3 scripts/maintenance/system-autoheal.py --uninstall-service
  python3 scripts/maintenance/system-autoheal.py --self-test
"""

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

INSTALL_PATH = Path("/usr/local/sbin/system-autoheal.py")
SERVICE_PATH = Path("/etc/systemd/system/system-autoheal.service")
TIMER_PATH = Path("/etc/systemd/system/system-autoheal.timer")
DEFAULT_STATE = Path("/mnt/nvme/syswatch/system-autoheal.json")
FALLBACK_STATE = Path("/var/lib/syswatch/system-autoheal.json")

MAX_ACTIONS = 3
WINDOW_S = 600
COOLDOWN_S = 900

CRITICAL_UNITS = [
    "NetworkManager.service",
    "nebula.service",
    "device-manager-recover.timer",
    "rustdesk-hbbs.service",
    "rustdesk-hbbr.service",
    "rustdesk.service",
    "tailscaled.service",
    "yggdrasil.service",
    "docker.service",
]


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[system-autoheal] " + msg, flush=True)


def state_path():
    env = os.environ.get("SYSTEM_AUTOHEAL_STATE")
    if env:
        return Path(env)
    if DEFAULT_STATE.parent.is_dir():
        return DEFAULT_STATE
    return FALLBACK_STATE


def run(argv, timeout=15):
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
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def unit_props(unit):
    rc, out, err = run(
        ["systemctl", "show", "--no-pager", "-p", "LoadState", "-p", "UnitFileState",
         "-p", "ActiveState", "-p", "SubState", "-p", "Result", unit],
        timeout=6,
    )
    props = {}
    for line in out.splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            props[key] = val.strip()
    if rc != 0 and not props:
        props["error"] = (err or out).strip()[:160] or ("rc=%d" % rc)
    return props


def decide_unit(props):
    """Return (monitored, ok, detail, enabled_state)."""
    load = props.get("LoadState", "")
    ufs = props.get("UnitFileState", "")
    active = props.get("ActiveState", "")
    sub = props.get("SubState", "")
    result = props.get("Result", "")
    if load != "loaded":
        return False, True, "not installed (skipped)", ufs or "not-found"
    enabled = ufs in ("enabled", "enabled-runtime", "static", "indirect", "generated")
    running = active in ("active", "activating", "reloading")
    if not enabled and not running:
        return False, True, "%s (%s; skipped)" % (active or "inactive", ufs or "disabled"), ufs or "disabled"
    if running:
        detail = "%s/%s" % (active, sub or active)
        if result and result != "success":
            detail += " result=%s" % result
        return True, True, detail, ufs
    detail = "%s/%s" % (active or "unknown", sub or active or "unknown")
    if result:
        detail += " result=%s" % result
    return True, False, detail, ufs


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


def restart_unit(unit):
    rc, out, err = run(["systemctl", "restart", unit], timeout=25)
    detail = (err or out).strip()[:160] or ("rc=%d" % rc)
    if rc != 0:
        return False, "restart failed: " + detail
    time.sleep(0.8)
    monitored, ok, detail, _ = decide_unit(unit_props(unit))
    if not ok:
        return False, "restart did not recover: " + detail
    return True, "restarted -> " + detail


def perform(state_file=None, now=None, allow_restart=True, write=True):
    now = time.time() if now is None else float(now)
    state_file = state_path() if state_file is None else Path(state_file)
    state = load_state(state_file)
    checks = {}
    for unit in CRITICAL_UNITS:
        props = unit_props(unit)
        monitored, ok, detail, enabled = decide_unit(props)
        performed = ""
        if monitored and not ok and allow_restart:
            allowed, why, rec = allow_action(state, unit, now)
            if allowed:
                repaired, repair_detail = restart_unit(unit)
                record_action(rec, now, "ok" if repaired else "failed")
                ok = repaired
                detail = repair_detail
                performed = "repaired" if repaired else "repair_failed"
            else:
                performed = why
                detail = "%s; %s" % (detail, why)
        elif monitored and not ok:
            performed = "dry_run"
        rec = state.get("actions", {}).get(unit)
        checks[unit] = {
            "ok": bool(ok),
            "detail": detail,
            "performed": performed,
            "monitored": monitored,
            "enabled": enabled,
            "circuit_until": rec.get("circuit_until", 0) if rec else 0,
            "recent_actions": len(rec.get("times", [])) if rec else 0,
        }
    history = state.setdefault("history", [])
    history.append({
        "ts": now_iso(),
        "checks": {k: {"ok": v["ok"], "performed": v["performed"], "detail": v["detail"]}
                   for k, v in checks.items()},
    })
    state["history"] = history[-30:]
    state["ts"] = now_iso()
    state["ts_ms"] = int(now * 1000)
    state["host"] = os.uname().nodename
    state["mode"] = "system"
    state["checks"] = checks
    state["actions"] = state.get("actions", {})
    state["root"] = os.geteuid() == 0
    if write:
        save_state(state_file, state)
    return state


def print_state(state):
    print("system-autoheal ts=%s host=%s root=%s" % (
        state.get("ts"), state.get("host"), state.get("root")))
    for name, check in sorted((state.get("checks") or {}).items()):
        print("  %-38s %-7s %s%s" % (
            name,
            "ok" if check.get("ok") else "FAIL",
            check.get("detail", ""),
            (" action=" + check.get("performed")) if check.get("performed") else "",
        ))


def timer_status():
    rc_a, out_a, _ = run(["systemctl", "is-active", "system-autoheal.timer"], timeout=5)
    rc_e, out_e, _ = run(["systemctl", "is-enabled", "system-autoheal.timer"], timeout=5)
    return {
        "active": out_a.strip() if rc_a == 0 else (out_a.strip() or "inactive"),
        "enabled": out_e.strip() if rc_e == 0 else (out_e.strip() or "disabled"),
        "service_installed": INSTALL_PATH.exists(),
    }


def root_guidance(flag, extra=""):
    script = os.path.abspath(__file__)
    say("root privileges are required for %s." % flag)
    say("run this exact command in your terminal (it will ask for your sudo password):")
    say("  sudo python3 %s %s%s" % (script, flag, (" " + extra) if extra else ""))
    say("why: the watchdog restarts system units and writes /etc/systemd/system + /usr/local/sbin files.")
    say("after installation verify with:")
    say("  systemctl is-active system-autoheal.timer")
    say("  systemctl list-timers system-autoheal.timer --no-pager")
    say("  systemctl status system-autoheal.service --no-pager")
    say("  sudo python3 /usr/local/sbin/system-autoheal.py --once")
    say("  cat /mnt/nvme/syswatch/system-autoheal.json")


def guide():
    say("root-level watchdog for critical network services (rate-limited restarts).")
    say("candidates: " + ", ".join(CRITICAL_UNITS))
    say("state: %s" % state_path())
    print_state(perform(allow_restart=False, write=False))
    ts = timer_status()
    say("timer active=%s enabled=%s installed_script=%s" % (
        ts["active"], ts["enabled"], ts["service_installed"]))
    if not ts["service_installed"] or ts["active"] != "active":
        script = os.path.abspath(__file__)
        say("next step — install/enable (run in your terminal):")
        say("  sudo python3 %s --install-service" % script)
        say("verify:")
        say("  systemctl is-active system-autoheal.timer")
        say("  sudo python3 /usr/local/sbin/system-autoheal.py --status")
        say("  cat /mnt/nvme/syswatch/system-autoheal.json")
        say("rollback:")
        say("  sudo python3 %s --uninstall-service" % script)
    else:
        say("watchdog is installed and active; no privileged action needed.")
    return 0


def confirm(question, yes=False):
    if yes:
        return True
    if not sys.stdin.isatty():
        say("non-interactive shell: pass --yes to confirm non-interactively")
        return False
    answer = input("%s [y/N] " % question).strip().lower()
    return answer in ("y", "yes")


def render_units(python_path, script_path):
    service = (
        "[Unit]\n"
        "Description=Root system watchdog for critical network services\n"
        "After=network-online.target multi-user.target\n"
        "Wants=network-online.target\n"
        "ConditionPathExists=%s\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "User=root\n"
        "ExecStart=%s %s --once\n"
        "Nice=5\n"
        "TimeoutStartSec=120\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    ) % (script_path, python_path, script_path)
    timer = (
        "[Unit]\n"
        "Description=Run root system watchdog every 30s\n\n"
        "[Timer]\n"
        "OnBootSec=45s\n"
        "OnUnitActiveSec=30s\n"
        "AccuracySec=5s\n"
        "RandomizedDelaySec=7s\n"
        "Persistent=true\n"
        "Unit=system-autoheal.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, timer


def install_service(yes=False):
    if os.geteuid() != 0:
        root_guidance("--install-service", "--yes" if not sys.stdin.isatty() else "")
        return 2
    if not confirm("install system-autoheal service + 30s timer and enable it now?", yes):
        say("cancelled; no files changed")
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
            say("backed up %s -> %s" % (path, backup))
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o644)
    rc, out, err = run(["systemctl", "daemon-reload"], timeout=15)
    if rc != 0:
        say("daemon-reload failed: %s" % ((err or out).strip()[:200] or rc))
        return 1
    rc, out, err = run(["systemctl", "enable", "--now", "system-autoheal.timer"], timeout=20)
    if rc != 0:
        say("enable failed: %s" % ((err or out).strip()[:200] or rc))
        return 1
    rc, out, err = run(["systemctl", "start", "system-autoheal.service"], timeout=60)
    if rc != 0:
        say("first watchdog run returned rc=%d: %s" % (rc, (err or out).strip()[:200]))
    state = load_state(state_path())
    print_state(state)
    ts = timer_status()
    say("installed %s" % INSTALL_PATH)
    say("service=%s timer=%s" % (SERVICE_PATH, TIMER_PATH))
    say("timer active=%s enabled=%s state=%s" % (ts["active"], ts["enabled"], state_path()))
    say("verify:")
    say("  systemctl is-active system-autoheal.timer")
    say("  systemctl list-timers system-autoheal.timer --no-pager")
    say("  sudo python3 %s --status" % INSTALL_PATH)
    return 0 if ts["active"] == "active" else 1


def uninstall_service(yes=False):
    if os.geteuid() != 0:
        root_guidance("--uninstall-service", "--yes" if not sys.stdin.isatty() else "")
        return 2
    if not confirm("disable and remove system-autoheal unit files?", yes):
        say("cancelled; no files changed")
        return 0
    run(["systemctl", "disable", "--now", "system-autoheal.timer"], timeout=20)
    for path in (TIMER_PATH, SERVICE_PATH):
        try:
            path.unlink()
        except OSError:
            pass
    try:
        if INSTALL_PATH.exists():
            INSTALL_PATH.unlink()
    except OSError:
        pass
    run(["systemctl", "daemon-reload"], timeout=15)
    say("removed system-autoheal service/timer (state file left at %s)" % state_path())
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

    check("candidate list unique", len(CRITICAL_UNITS) == len(set(CRITICAL_UNITS)))
    check("includes NetworkManager + nebula + device-manager",
          {"NetworkManager.service", "nebula.service", "device-manager-recover.timer"} <= set(CRITICAL_UNITS))
    check("includes rustdesk server/client",
          {"rustdesk-hbbs.service", "rustdesk-hbbr.service", "rustdesk.service"} <= set(CRITICAL_UNITS))

    props_active = {"LoadState": "loaded", "UnitFileState": "enabled",
                    "ActiveState": "active", "SubState": "running", "Result": "success"}
    props_inactive = dict(props_active, ActiveState="inactive", SubState="dead")
    props_disabled = dict(props_inactive, UnitFileState="disabled")
    props_missing = {"LoadState": "not-found", "UnitFileState": "not-found",
                     "ActiveState": "inactive"}
    props_activating = dict(props_active, ActiveState="activating", SubState="start")
    check("active monitored ok", decide_unit(props_active)[:2] == (True, True))
    check("inactive enabled needs repair", decide_unit(props_inactive)[:2] == (True, False))
    check("disabled skipped", decide_unit(props_disabled)[:2] == (False, True))
    check("missing skipped", decide_unit(props_missing)[:2] == (False, True))
    check("activating wait ok", decide_unit(props_activating)[:2] == (True, True))

    state = {"actions": {}}
    for i in range(MAX_ACTIONS):
        ok, why, rec = allow_action(state, "nebula.service", 1000.0 + i)
        check("rate allow %d" % (i + 1), ok and why == "ok")
        if ok:
            record_action(rec, 1000.0 + i, "ok")
    ok, why, rec = allow_action(state, "nebula.service", 1100.0)
    check("rate limit opens circuit", not ok and why == "circuit_opened" and rec["circuit_until"] > 1100.0)
    ok, why, rec = allow_action(state, "nebula.service", 1200.0)
    check("circuit blocks", not ok and why == "circuit_open")
    ok, why, rec = allow_action(state, "nebula.service", 3000.0)
    check("circuit cooldown recovers", ok and why == "ok")
    ok2, _, _ = allow_action(state, "NetworkManager.service", 1200.0)
    check("circuit isolated per unit", ok2)

    service, timer = render_units("/usr/bin/python3", "/usr/local/sbin/system-autoheal.py")
    check("unit has once exec", "ExecStart=/usr/bin/python3 /usr/local/sbin/system-autoheal.py --once" in service)
    check("unit runs as root", "User=root" in service)
    check("timer every 30s", "OnUnitActiveSec=30s" in timer and "Unit=system-autoheal.service" in timer)

    with tempfile.TemporaryDirectory(prefix="system-autoheal-selftest.") as tmp:
        sf = Path(tmp) / "state.json"
        save_state(sf, {"actions": {}, "checks": {}, "history": []})
        check("state roundtrip", load_state(sf).get("checks") == {})
        check("state mode 644", stat.S_IMODE(sf.stat().st_mode) == 0o644)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--guide", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--yes", action="store_true", help="skip confirmation prompts")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service(yes=args.yes)
    if args.uninstall_service:
        return uninstall_service(yes=args.yes)
    if args.once:
        if os.geteuid() != 0:
            root_guidance("--once")
            return 2
        state = perform()
        if args.json:
            print(json.dumps(state, indent=2, sort_keys=True))
        else:
            print_state(state)
        return 0
    if args.dry_run:
        state = perform(allow_restart=False, write=False)
        if args.json:
            print(json.dumps(state, indent=2, sort_keys=True))
        else:
            print_state(state)
        return 0
    if args.status:
        state = load_state(state_path())
        ts = timer_status()
        if args.json:
            print(json.dumps({"timer": ts, "state": state}, indent=2, sort_keys=True))
        else:
            say("state=%s timer_active=%s timer_enabled=%s installed=%s" % (
                state_path(), ts["active"], ts["enabled"], ts["service_installed"]))
            if state.get("checks"):
                print_state(state)
            else:
                print_state(perform(allow_restart=False, write=False))
        return 0
    return guide()


if __name__ == "__main__":
    sys.exit(main())
