#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""resource-gate.py — preflight gate + cgroup memory/CPU limits for heavy jobs.

Checks current memory, zram swap, load and IO pressure before launching a heavy
job; refuses to start while dangerous memory/swap/IO/load levels are present
(unless --force). Runs the command inside a user systemd scope with MemoryHigh,
MemoryMax, CPUQuota and IOWeight limits so a runaway Playwright/Firefox/script
is contained instead of driving the host into zram/IO thrash.

Usage:
  python3 scripts/maintenance/resource-gate.py --check
  python3 scripts/maintenance/resource-gate.py --run -- python3 scripts/test-backchannel-n8n.py
  python3 scripts/maintenance/resource-gate.py --run --memory-max-mb 2048 -- npx ...
  python3 scripts/maintenance/resource-gate.py --self-test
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
OBS = REPO / "data/observability"
STATE = OBS / "resource-gate.json"
LIMITS = {
    "mem_avail_pct_warn_below": 12.0,
    "swap_used_pct_block_above": 70.0,
    "load_per_cpu_block_above": 3.0,
    "io_full_block_above": 50.0,
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_metrics():
    out = {"ts": now_iso(), "mem_total_kb": None, "mem_avail_kb": None,
           "mem_avail_pct": None, "swap_total_kb": None, "swap_used_kb": None,
           "swap_used_pct": None, "load1": None, "cpu_count": os.cpu_count(),
           "load_per_cpu": None, "io_full": None, "io_some": None}
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts:
                    info[k.strip()] = int(parts[0])
        out["mem_total_kb"] = info.get("MemTotal")
        out["mem_avail_kb"] = info.get("MemAvailable")
        if out["mem_total_kb"]:
            out["mem_avail_pct"] = round(out["mem_avail_kb"] / out["mem_total_kb"] * 100.0, 2)
        st = info.get("SwapTotal", 0)
        sf = info.get("SwapFree", 0)
        out["swap_total_kb"] = st
        out["swap_used_kb"] = max(0, st - sf)
        if st:
            out["swap_used_pct"] = round(out["swap_used_kb"] / st * 100.0, 2)
    except (OSError, ValueError):
        pass
    try:
        out["load1"] = round(float(Path("/proc/loadavg").read_text(encoding="utf-8").split()[0]), 2)
        if out["cpu_count"]:
            out["load_per_cpu"] = round(out["load1"] / out["cpu_count"], 2)
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in Path("/proc/pressure/io").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            avg10 = None
            for token in parts:
                if token.startswith("avg10="):
                    avg10 = float(token.split("=", 1)[1])
            if parts[0] == "full":
                out["io_full"] = avg10
            elif parts[0] == "some":
                out["io_some"] = avg10
    except (OSError, ValueError):
        pass
    return out


def evaluate(metrics):
    reasons = []
    if metrics.get("mem_avail_pct") is not None and metrics["mem_avail_pct"] < LIMITS["mem_avail_pct_warn_below"]:
        reasons.append("available memory %.1f%% < %.0f%%" % (
            metrics["mem_avail_pct"], LIMITS["mem_avail_pct_warn_below"]))
    if metrics.get("swap_used_pct") is not None and metrics["swap_used_pct"] >= LIMITS["swap_used_pct_block_above"]:
        reasons.append("zram swap used %.1f%% >= %.0f%%" % (
            metrics["swap_used_pct"], LIMITS["swap_used_pct_block_above"]))
    if metrics.get("load_per_cpu") is not None and metrics["load_per_cpu"] >= LIMITS["load_per_cpu_block_above"]:
        reasons.append("load1/CPU %.2f >= %.1f" % (
            metrics["load_per_cpu"], LIMITS["load_per_cpu_block_above"]))
    if metrics.get("io_full") is not None and metrics["io_full"] >= LIMITS["io_full_block_above"]:
        reasons.append("PSI IO full %.1f%% >= %.0f%%" % (
            metrics["io_full"], LIMITS["io_full_block_above"]))
    return {"ok": not reasons, "blocked": bool(reasons), "reasons": reasons}


def write_state(doc):
    OBS.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_name(STATE.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, STATE)


def check(metrics=None):
    metrics = metrics or read_metrics()
    verdict = evaluate(metrics)
    verdict["metrics"] = metrics
    verdict["limits"] = LIMITS
    return verdict


def run_guarded(cmd, max_mb=2048, high_mb=1536, cpu_quota=200, force=False):
    metrics = read_metrics()
    verdict = evaluate(metrics)
    allowed = bool(verdict["ok"] or force)
    state = {"ts": now_iso(), "command": " ".join(cmd[:2])[:160],
             "metrics": metrics, "limits": LIMITS,
             "allowed": allowed, "reasons": verdict["reasons"],
             "force": bool(force), "limits_applied": {
                 "memory_high_mb": high_mb, "memory_max_mb": max_mb,
                 "cpu_quota_pct": cpu_quota}}
    if not allowed:
        state["rc"] = 75
        write_state(state)
        print("BLOCKED by resource-gate: " + "; ".join(verdict["reasons"]))
        print("State: %s" % STATE)
        return 75
    scope = ["systemd-run", "--user", "--scope", "--collect",
             "-p", "MemoryHigh=%dM" % high_mb,
             "-p", "MemoryMax=%dM" % max_mb,
             "-p", "CPUQuota=%d%%" % cpu_quota,
             "-p", "IOWeight=100", "--"] + list(cmd)
    started = time.monotonic()
    try:
        proc = subprocess.Popen(scope)
        rc = proc.wait()
    except Exception as exc:
        print("FAIL systemd-run guard: %s" % exc)
        state["rc"] = 125
        state["error"] = str(exc)[:160]
        write_state(state)
        return 125
    state["rc"] = rc
    state["elapsed_s"] = round(time.monotonic() - started, 2)
    write_state(state)
    return rc


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    safe = {"mem_avail_pct": 25.0, "swap_used_pct": 45.0, "load_per_cpu": 1.5, "io_full": 5.0}
    danger = {"mem_avail_pct": 9.0, "swap_used_pct": 80.0, "load_per_cpu": 4.0, "io_full": 60.0}
    v1 = evaluate(safe)
    v2 = evaluate(danger)
    check("safe state allowed", v1["ok"] is True and v1["reasons"] == [])
    check("danger state blocked with reasons", v2["ok"] is False and len(v2["reasons"]) == 4)
    check("thresholds include swap/load/io/mem", LIMITS["swap_used_pct_block_above"] == 70.0
          and LIMITS["load_per_cpu_block_above"] == 3.0 and LIMITS["io_full_block_above"] == 50.0
          and LIMITS["mem_avail_pct_warn_below"] == 12.0)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--memory-max-mb", type=int, default=2048)
    ap.add_argument("--memory-high-mb", type=int, default=1536)
    ap.add_argument("--cpu-quota", type=int, default=200)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.check:
        doc = check()
        print(json.dumps(doc, indent=2, sort_keys=True))
        return 0 if doc["ok"] else 75
    if args.run:
        cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
        if not cmd:
            print("FAIL: provide a command after --")
            return 2
        return run_guarded(cmd, args.memory_max_mb, args.memory_high_mb, args.cpu_quota, args.force)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
