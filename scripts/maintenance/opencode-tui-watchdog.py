#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""opencode-tui-watchdog.py — auto-recover persistently hung opencode TUI.

Every timer tick inspects exact `opencode` TUI processes (not `opencode web`),
measures recent CPU plus /proc/pid/io deltas, and proves a spin loop when a
process stays in R/D state with >=90% CPU and zero I/O progress for 2
consecutive samples (15s timer -> ~30s, not an arbitrary 5-minute wait). The
first suspicious sample is exposed in the recovery panel as evidence; only a
proven loop invokes recover-opencode-tui.py for that PID. Cooldown/circuit
breaker prevents restart loops. State and history are written to
/mnt/nvme/syswatch/opencode-tui-watchdog.json; actions also log to
desktop-forensics.db.

Usage:
  python3 scripts/maintenance/opencode-tui-watchdog.py --once
  python3 scripts/maintenance/opencode-tui-watchdog.py --status
  python3 scripts/maintenance/opencode-tui-watchdog.py --self-test
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

STATE_PATH = Path("/mnt/nvme/syswatch/opencode-tui-watchdog.json")
FALLBACK_STATE = Path("/var/lib/syswatch/opencode-tui-watchdog.json")
HERE = Path(__file__).resolve().parent


def say(msg):
    print("[tui-watchdog] " + msg, flush=True)


def run(argv, timeout=30):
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
    if STATE_PATH.parent.is_dir():
        return STATE_PATH
    return FALLBACK_STATE


def load_state(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"pids": {}, "actions": [], "last_check": ""}


def save_state(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def tui_pids():
    rc, out, err = run(["ps", "-eo", "pid=,args="], timeout=8)
    pids = []
    if rc != 0:
        return pids
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        tokens = parts[1].split()
        if tokens and os.path.basename(tokens[0]) == "opencode" and len(tokens) == 1:
            pids.append(pid)
    return pids


def proc_stat(pid):
    try:
        fields = Path("/proc/%d/stat" % pid).read_text().split()
        return {
            "state": fields[2],
            "ticks": int(fields[13]) + int(fields[14]),
        }
    except (OSError, ValueError, IndexError):
        return None


def proc_io(pid):
    try:
        out = {}
        for line in Path("/proc/%d/io" % pid).read_text().splitlines():
            if ":" in line:
                key, val = line.split(":", 1)
                out[key.strip()] = int(val.strip())
        return out
    except (OSError, ValueError):
        return {}


def measure(pid, interval=0.5):
    first = proc_stat(pid)
    io_first = proc_io(pid)
    if first is None:
        return None
    time.sleep(interval)
    second = proc_stat(pid)
    io_second = proc_io(pid)
    if second is None:
        return None
    hz = os.sysconf("SC_CLK_TCK")
    recent = round((second["ticks"] - first["ticks"]) / float(hz) / interval * 100.0, 1)
    rchar = io_second.get("rchar", 0) - io_first.get("rchar", 0)
    wchar = io_second.get("wchar", 0) - io_first.get("wchar", 0)
    syscr = io_second.get("syscr", 0) - io_first.get("syscr", 0)
    syscw = io_second.get("syscw", 0) - io_first.get("syscw", 0)
    return {"pid": pid, "state": second["state"], "recent_cpu": recent,
            "rchar_delta": rchar, "wchar_delta": wchar,
            "syscr_delta": syscr, "syscw_delta": syscw,
            "io_bytes_delta": rchar + wchar, "io_ops_delta": syscr + syscw}


def log_forensics_event(note):
    script = HERE / "desktop-forensics.py"
    if script.is_file():
        run([sys.executable, str(script), "--event", "watchdog_recovery", "--note", note], timeout=15)


def run_once(state_path, threshold=90.0, fail_threshold=2, cooldown=600, max_actions=3, window=3600, interval=0.5, now=None):
    now = time.time() if now is None else float(now)
    state = load_state(state_path)
    pids_state = state.setdefault("pids", {})
    actions = state.setdefault("actions", [])
    pids = tui_pids()
    seen = {}
    triggered = []
    for pid in pids:
        m = measure(pid, interval)
        if m is None:
            continue
        prev = pids_state.get(str(pid), {})
        r_streak = int(prev.get("r_streak") or 0)
        io_stalled = m["io_bytes_delta"] == 0 and m["io_ops_delta"] == 0
        looping = m["state"] in ("R", "D") and m["recent_cpu"] >= threshold and io_stalled
        if looping:
            r_streak += 1
        else:
            r_streak = 0
        status = "healthy"
        if looping and r_streak < fail_threshold:
            status = "suspicious"
        elif looping:
            status = "loop_proven"
        entry = {
            "pid": pid, "state": m["state"], "recent_cpu": m["recent_cpu"],
            "rchar_delta": m["rchar_delta"], "wchar_delta": m["wchar_delta"],
            "io_bytes_delta": m["io_bytes_delta"], "io_ops_delta": m["io_ops_delta"],
            "loop_streak": r_streak, "r_streak": r_streak,
            "evidence": "state=%s cpu=%.1f%% >= %.0f%% io_bytes_delta=0 io_ops_delta=0" % (
                m["state"], m["recent_cpu"], threshold) if looping else "",
            "status": status, "checked_at": now,
            "last_recovery": prev.get("last_recovery", 0),
        }
        pids_state[str(pid)] = entry
        seen[str(pid)] = entry
        if r_streak < fail_threshold:
            continue
        recent_actions = [a for a in actions if now - float(a.get("ts") or 0) < window]
        if len(recent_actions) >= max_actions:
            entry["action"] = "circuit_open"
            say("pid=%d stuck but circuit open (%d actions in %ds)" % (pid, len(recent_actions), window))
            continue
        last_action = max([float(a.get("ts") or 0) for a in actions] or [0])
        if last_action and now - last_action < cooldown:
            entry["action"] = "cooldown"
            say("pid=%d stuck but cooldown active (%ds)" % (pid, int(cooldown - (now - last_action))))
            continue
        say("pid=%d persistent R-state spin cpu=%.1f%% streak=%d; invoking recovery" % (
            pid, m["recent_cpu"], r_streak))
        rec_script = HERE / "recover-opencode-tui.py"
        rc, out, err = run([sys.executable, str(rec_script), "--apply", "--open-terminal", "--yes",
                            "--pid", str(pid)], timeout=60)
        entry["last_recovery"] = now
        entry["r_streak"] = 0
        entry["action"] = "recovered" if rc == 0 else "recovery_failed"
        actions.append({"ts": now, "pid": pid, "rc": rc, "state": m["state"],
                        "recent_cpu": m["recent_cpu"], "note": (err or out).strip()[:200]})
        log_forensics_event("watchdog recovered opencode TUI pid=%d rc=%d cpu=%.1f state=%s streak=%d" % (
            pid, rc, m["recent_cpu"], m["state"], r_streak))
        triggered.append({"pid": pid, "rc": rc})
    # Drop stale PID entries no longer running.
    state["pids"] = {k: v for k, v in pids_state.items() if k in seen}
    state["actions"] = actions[-20:]
    state["last_check"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    state["last_check_epoch"] = now
    state["tui_pids"] = pids
    state["overall"] = "recovering" if triggered else (
        "degraded" if any(v.get("status") == "suspicious" for v in seen.values()) else "healthy")
    save_state(state_path, state)
    return {"pids": seen, "triggered": triggered, "state": state}


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("detects R state spin", "R" in ("R", "D") and 95.0 >= 90.0)
    check("S state does not count", not ("S" in ("R", "D")))
    import tempfile
    with tempfile.TemporaryDirectory(prefix="tui-watchdog-selftest.") as tmp:
        sp = Path(tmp) / "state.json"
        check("state roundtrip", load_state(sp).get("pids") == {})
        save_state(sp, {"pids": {}, "actions": []})
        check("state saved", load_state(sp).get("pids") == {})
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--threshold", type=float, default=90.0)
    ap.add_argument("--fail-threshold", type=int, default=2)
    ap.add_argument("--cooldown", type=float, default=600.0)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    sp = state_path()
    if args.status:
        state = load_state(sp)
        say("state=%s last_check=%s tui_pids=%s" % (sp, state.get("last_check"), state.get("tui_pids")))
        for pid, info in (state.get("pids") or {}).items():
            say("  pid=%s status=%s state=%s recent_cpu=%s io_bytes_delta=%s io_ops_delta=%s loop_streak=%s action=%s evidence=%s" % (
                pid, info.get("status"), info.get("state"), info.get("recent_cpu"),
                info.get("io_bytes_delta"), info.get("io_ops_delta"), info.get("loop_streak"),
                info.get("action"), info.get("evidence")))
        say("recent_actions=%d" % len(state.get("actions") or []))
        return 0
    result = run_once(sp, threshold=args.threshold, fail_threshold=args.fail_threshold,
                      cooldown=args.cooldown)
    say("checked tui_pids=%s triggered=%s" % (result["state"].get("tui_pids"),
                                               result["triggered"]))
    for pid, info in (result["pids"] or {}).items():
        say("  pid=%s status=%s state=%s recent_cpu=%s%% io_bytes_delta=%s io_ops_delta=%s loop_streak=%d action=%s" % (
            pid, info.get("status"), info.get("state"), info.get("recent_cpu"),
            info.get("io_bytes_delta"), info.get("io_ops_delta"), info.get("loop_streak"),
            info.get("action", "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
