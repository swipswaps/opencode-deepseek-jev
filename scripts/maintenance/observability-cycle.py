#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""observability-cycle.py — sequential coordinator for heavy observability pollers.

Instead of six independent user timers waking, competing for SQLite/SSH/IO, and
overlapping on slow storage, this single oneshot timer runs due tasks sequentially
with fixed phase offsets (mod clock), OnUnitInactiveSec cadence, jitter, and idle
IO priority. Safety/recovery timers (observability-extras, recovery-panel,
host-autoheal, opencode watchdogs) remain independent.

Managed tasks:
  topology-collect (15s), node-net-fleet (30s), mesh-soak-report (60s),
  desktop-forensics (60s), lifecycle-watch (60s), error-index (1h).

Usage:
  python3 scripts/maintenance/observability-cycle.py --once
  python3 scripts/maintenance/observability-cycle.py --status
  python3 scripts/maintenance/observability-cycle.py --install-service
  python3 scripts/maintenance/observability-cycle.py --uninstall-service
  python3 scripts/maintenance/observability-cycle.py --self-test
"""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
STATE = OBS / "observability-cycle.json"
LOCK = OBS / ".observability-cycle.lock"
UNIT_DIR = Path.home() / ".config/systemd/user"
HERE = REPO / "scripts/maintenance"
LEGACY_TIMERS = (
    "topology-collect.timer",
    "node-net-fleet.timer",
    "mesh-soak-report.timer",
    "desktop-forensics.timer",
    "lifecycle-watch.timer",
)
TASKS = [
    {"name": "topology-collect", "every": 15, "offset": 0, "timeout": 30,
     "cmd": [sys.executable, str(HERE / "topology-collect.py"), "--once"]},
    {"name": "node-net-fleet", "every": 30, "offset": 15, "timeout": 45,
     "cmd": [sys.executable, str(HERE / "node-net-fleet.py"), "--once"]},
    {"name": "mesh-soak-report", "every": 60, "offset": 30, "timeout": 90, "optional": True,
     "cmd": [sys.executable, str(HERE / "mesh-soak-report.py"), "--once"]},
    {"name": "desktop-forensics", "every": 60, "offset": 0, "timeout": 60, "optional": True,
     "cmd": [sys.executable, str(HERE / "desktop-forensics.py"), "--snapshot"]},
    {"name": "lifecycle-watch", "every": 60, "offset": 45, "timeout": 60, "optional": True,
     "cmd": ["/bin/bash", str(REPO / "scripts/lifecycle-watch.sh"), "--run"]},
    {"name": "error-index", "every": 3600, "offset": 120, "timeout": 180, "optional": True,
     "cmd": ["/bin/bash", str(HERE / "rebuild-error-index.sh")]},
]


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run_service(argv, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


PRESSURE_LIMITS = {
    "mem_avail_pct_below": 12.0,
    "swap_used_pct_above": 70.0,
    "load_per_cpu_above": 3.0,
    "io_full_above": 50.0,
}


def read_pressure_metrics():
    out = {"mem_avail_pct": None, "swap_used_pct": None,
           "load_per_cpu": None, "io_full": None}
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts:
                    info[k.strip()] = int(parts[0])
        mt = info.get("MemTotal")
        ma = info.get("MemAvailable")
        if mt and ma is not None:
            out["mem_avail_pct"] = round(ma / mt * 100.0, 2)
        st = info.get("SwapTotal", 0)
        sf = info.get("SwapFree", 0)
        if st:
            out["swap_used_pct"] = round((st - sf) / st * 100.0, 2)
    except (OSError, ValueError):
        pass
    try:
        load1 = float(Path("/proc/loadavg").read_text(encoding="utf-8").split()[0])
        cpu = os.cpu_count() or 1
        out["load_per_cpu"] = round(load1 / cpu, 2)
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in Path("/proc/pressure/io").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if parts and parts[0] == "full":
                for tok in parts:
                    if tok.startswith("avg10="):
                        out["io_full"] = float(tok.split("=", 1)[1])
    except (OSError, ValueError):
        pass
    return out


def pressure_verdict(metrics):
    reasons = []
    m = metrics or {}
    if m.get("mem_avail_pct") is not None and m["mem_avail_pct"] < PRESSURE_LIMITS["mem_avail_pct_below"]:
        reasons.append("mem_avail %.1f%%" % m["mem_avail_pct"])
    if m.get("swap_used_pct") is not None and m["swap_used_pct"] >= PRESSURE_LIMITS["swap_used_pct_above"]:
        reasons.append("swap %.1f%%" % m["swap_used_pct"])
    if m.get("load_per_cpu") is not None and m["load_per_cpu"] >= PRESSURE_LIMITS["load_per_cpu_above"]:
        reasons.append("load/CPU %.2f" % m["load_per_cpu"])
    if m.get("io_full") is not None and m["io_full"] >= PRESSURE_LIMITS["io_full_above"]:
        reasons.append("IO full %.1f%%" % m["io_full"])
    return {"active": bool(reasons), "reasons": reasons}


def next_due(now, every, offset):
    return (int((now - offset) // every) + 1) * every + offset


def load_state(state_path=STATE):
    try:
        doc = json.loads(Path(state_path).read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"tasks": {}}


def save_state(doc, state_path=STATE):
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(state_path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)


def due_tasks(now, doc):
    due = []
    tasks = doc.setdefault("tasks", {})
    for task in TASKS:
        entry = tasks.setdefault(task["name"], {})
        nd = entry.get("next_due")
        if not isinstance(nd, (int, float)):
            entry["next_due"] = next_due(now, task["every"], task["offset"])
        elif now >= nd:
            due.append(task)
    return due


def execute_task(task, timeout=None):
    started = time.monotonic()
    p = None
    out = err = ""
    try:
        p = subprocess.Popen(task["cmd"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout or task["timeout"])
        rc = p.returncode
    except subprocess.TimeoutExpired:
        if p is not None:
            try:
                p.kill()
                p.communicate(timeout=5)
            except Exception:
                pass
        rc = 124
        err = "timeout"
    except Exception as exc:
        rc = 124
        err = str(exc)[:160]
    duration = round(time.monotonic() - started, 2)
    detail = ""
    if rc != 0:
        detail = " | ".join((err or out or "").strip().splitlines())[-240:]
    return rc, duration, detail


def run_cycle(state_path=STATE, now=None, execute=True, lock_path=LOCK):
    OBS.mkdir(parents=True, exist_ok=True)
    lock_fh = None
    try:
        lock_fh = open(str(lock_path), "w")
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError):
        if lock_fh is not None:
            lock_fh.close()
        print("observability-cycle busy; skipping overlapping run")
        return {"busy": True, "tasks": []}
    try:
        doc = load_state(state_path)
        now = float(time.time() if now is None else now)
        due = due_tasks(now, doc)
        pressure_metrics = read_pressure_metrics()
        pressure = pressure_verdict(pressure_metrics)
        doc["pressure_backoff"] = {"ts": now_iso(), "active": pressure["active"],
                                   "reasons": pressure["reasons"], "metrics": pressure_metrics}
        results = []
        if pressure["active"]:
            print("%s pressure_backoff active: %s" % (now_iso(), "; ".join(pressure["reasons"])))
        for task in due:
            entry = doc["tasks"].setdefault(task["name"], {})
            if execute and pressure["active"] and task.get("optional"):
                entry.update({"last_skip": now_iso(), "last_skip_reason": "; ".join(pressure["reasons"]),
                              "next_due": next_due(time.time(), task["every"], task["offset"])})
                print("%s task=%s SKIPPED pressure_backoff=%s" % (now_iso(), task["name"], "; ".join(pressure["reasons"])))
                results.append({"name": task["name"], "skipped": True, "reason": "pressure_backoff"})
                continue
            if execute:
                rc, duration, detail = execute_task(task)
                entry.update({"last_run": now_iso(), "last_rc": rc,
                              "last_duration_s": duration, "last_error": detail,
                              "next_due": next_due(time.time(), task["every"], task["offset"])})
                print("%s task=%s rc=%s duration=%ss%s" % (
                    now_iso(), task["name"], rc, duration,
                    (" detail=" + detail) if detail else ""))
                results.append({"name": task["name"], "rc": rc, "duration_s": duration,
                                "detail": detail})
            else:
                entry["due_at"] = task["offset"]
                results.append({"name": task["name"], "due": True, "every": task["every"],
                                "offset": task["offset"]})
        save_state(doc, state_path)
        return {"busy": False, "tasks": results}
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def render_units():
    service = (
        "[Unit]\n"
        "Description=Sequential observability cycle (topology, fleet, soak, forensics, lifecycle)\n"
        "After=default.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "Nice=10\n"
        "IOSchedulingClass=idle\n"
        "TimeoutStartSec=300\n"
        "ExecStart=/usr/bin/python3 %s --once\n\n"
        "[Install]\n"
        "WantedBy=default.target\n" % (Path(__file__).resolve())
    )
    timer = (
        "[Unit]\n"
        "Description=Run sequential observability cycle with phase offsets and jitter\n\n"
        "[Timer]\n"
        "OnBootSec=45s\n"
        "OnUnitInactiveSec=15s\n"
        "AccuracySec=2s\n"
        "RandomizedDelaySec=3s\n"
        "Persistent=false\n"
        "Unit=observability-cycle.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return service, timer


def install_service():
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    service, timer = render_units()
    for name, text in (("observability-cycle.service", service),
                       ("observability-cycle.timer", timer)):
        tmp = UNIT_DIR / (name + ".tmp.%d" % os.getpid())
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, UNIT_DIR / name)
    rc, out, err = run_service(["systemctl", "--user", "daemon-reload"], timeout=30)
    if rc != 0:
        print("FAIL daemon-reload: %s" % (err or out)[:200])
        return 1
    disabled = []
    for unit in LEGACY_TIMERS:
        rc, out, err = run_service(["systemctl", "--user", "is-active", unit], timeout=10)
        was_active = rc == 0 and out.strip() == "active"
        run_service(["systemctl", "--user", "disable", "--now", unit], timeout=20)
        if was_active:
            disabled.append(unit)
    for args in (["--user", "enable", "--now", "observability-cycle.timer"],
                 ["--user", "restart", "observability-cycle.timer"]):
        rc, out, err = run_service(["systemctl"] + args, timeout=30)
        if rc != 0:
            print("FAIL %s: %s" % (" ".join(args), (err or out)[:200]))
            return 1
    print("installed observability-cycle.timer (OnUnitInactiveSec=15s, jitter=3s, idle IO)")
    print("disabled legacy timers: %s" % (", ".join(disabled) or "none active"))
    return 0


def uninstall_service():
    run_service(["systemctl", "--user", "disable", "--now", "observability-cycle.timer"], timeout=20)
    for name in ("observability-cycle.timer", "observability-cycle.service"):
        p = UNIT_DIR / name
        if p.exists():
            p.unlink()
    run_service(["systemctl", "--user", "daemon-reload"], timeout=30)
    print("removed observability-cycle timer/service; legacy timers were not re-enabled automatically")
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

    import tempfile
    with tempfile.TemporaryDirectory(prefix="obs-cycle.") as td:
        sp = Path(td) / "state.json"
        doc = load_state(sp)
        now = 1000.0  # aligned to 15/30/60
        due = due_tasks(now, doc)
        check("initial tasks scheduled in future", due == [])
        doc["tasks"]["topology-collect"]["next_due"] = now - 1
        due = due_tasks(now, doc)
        check("due task selected", [t["name"] for t in due] == ["topology-collect"])
        save_state(doc, sp)
        out = run_cycle(sp, now=now, execute=False, lock_path=Path(td) / "cycle.lock")
        check("dry cycle returns due tasks", out["tasks"] and out["tasks"][0]["name"] == "topology-collect")
        check("state roundtrip", load_state(sp)["tasks"]["topology-collect"]["next_due"] == now - 1)
    service, timer = render_units()
    check("timer uses inactive cadence + jitter", "OnUnitInactiveSec=15s" in timer
          and "RandomizedDelaySec=3s" in timer)
    check("service runs idle IO", "IOSchedulingClass=idle" in service and "Nice=10" in service)
    check("phase offsets present", all("offset" in t and "every" in t for t in TASKS))
    check("six heavy tasks managed", len(TASKS) == 6 and len(LEGACY_TIMERS) == 5)
    prev = pressure_verdict({"mem_avail_pct": 8.0, "swap_used_pct": 85.0,
                             "load_per_cpu": 5.0, "io_full": 60.0})
    okp = pressure_verdict({"mem_avail_pct": 25.0, "swap_used_pct": 40.0,
                            "load_per_cpu": 1.0, "io_full": 5.0})
    check("pressure backoff detects danger", prev["active"] is True and len(prev["reasons"]) == 4)
    check("pressure backoff allows normal", okp["active"] is False)
    check("optional tasks include noncritical samplers", sum(1 for t in TASKS if t.get("optional")) == 4)
    check("error-index task rebuilds :5099 evidence hourly",
          any(t["name"] == "error-index" and t["every"] == 3600
              and t["cmd"][-1].endswith("rebuild-error-index.sh") for t in TASKS))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service()
    if args.uninstall_service:
        return uninstall_service()
    if args.once:
        result = run_cycle()
        return 2 if result.get("busy") else 0
    if args.status or not argv:
        print(json.dumps({"state": load_state(), "tasks": [{"name": t["name"], "every": t["every"],
                       "offset": t["offset"]} for t in TASKS]}, indent=2, sort_keys=True))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
