#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""service-steward.py - observe, throttle, pause, thaw, or quarantine services.

Default mode is observe-only. It reads Linux Pressure Stall Information (PSI),
cgroup v2 / systemd unit state, and the service-policy.json allowlist, then
reports findings and proposed reversible actions. --apply records observe-only
decisions unless --live is passed; system-scope actions are refused when not
rooted. Protected units are never acted on. Every decision can be written to a
JSON ledger.

Usage:
  python3 scripts/maintenance/service-steward.py --check
  python3 scripts/maintenance/service-steward.py --plan
  python3 scripts/maintenance/service-steward.py --apply
  python3 scripts/maintenance/service-steward.py --apply --live
  python3 scripts/maintenance/service-steward.py --json
  python3 scripts/maintenance/service-steward.py --self-test

Exit: 0 ok/observe, 1 action failure, 2 usage.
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
POLICY_PATH = Path(__file__).resolve().parent / "service-policy.json"
STATE_PATH = OBS / "service-steward.json"
LEDGER_PATH = OBS / "service-steward-ledger.jsonl"

PROPS = (
    "Id", "LoadState", "ActiveState", "SubState", "UnitFileState", "MainPID",
    "NRestarts", "MemoryCurrent", "CPUUsageNSec", "TasksCurrent", "CanFreeze",
    "FreezerState", "StateChangeTimestampMonotonic", "Slice", "Result",
)

DEFAULT_POLICY = {
    "schema": 1,
    "observe_only": True,
    "allow_mask": False,
    "allowed_actions": ["throttle", "pause", "thaw", "quarantine"],
    "protected_units": ["sshd.service", "nebula.service", "NetworkManager.service"],
    "protected_slices": ["init.scope"],
    "thresholds": {
        "psi_io_full_warn": 30.0, "psi_io_full_crit": 60.0,
        "psi_mem_full_warn": 10.0, "psi_mem_full_crit": 30.0,
        "psi_cpu_some_warn": 50.0,
        "mem_avail_pct_warn": 15.0, "mem_avail_pct_crit": 8.0,
        "swap_used_pct_warn": 50.0, "swap_used_pct_crit": 85.0,
        "load_per_cpu_warn": 2.0, "load_per_cpu_crit": 4.0,
        "activating_max_s": 120, "restart_window_s": 600,
        "restart_count_warn": 3, "consecutive_samples": 3,
        "cooldown_s": 900,
        "unit_memory_warn_mb": 1024, "unit_memory_crit_mb": 2048,
    },
    "actions": {
        "throttle": {"cpu_weight": 20, "io_weight": 50},
        "pause": {"auto_thaw_s": 300},
        "quarantine": {"memory_max": "256M", "cpu_quota": "10%",
                       "tasks_max": 64, "io_weight": 10},
        "restart": {"max_per_hour": 2},
        "mask": {"require_approval": True},
    },
}


def now_iso(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch).astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[service-steward] " + msg, flush=True)


def run(argv, timeout=12):
    proc = None
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def merge_policy(base, override):
    out = json.loads(json.dumps(base))
    if not isinstance(override, dict):
        return out
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key].update(value)
        else:
            out[key] = value
    return out


def load_policy(path=POLICY_PATH):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    return merge_policy(DEFAULT_POLICY, doc)


def load_state(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            for key in ("samples", "streaks", "frozen", "actions"):
                if not isinstance(doc.get(key), dict):
                    doc[key] = {}
            return doc
    except (OSError, ValueError):
        pass
    return {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}


def write_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def append_ledger(path, entry):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=True) + "\n")
            fh.flush()
    except OSError as exc:
        say("ledger write failed: %s" % str(exc)[:120])


def parse_pressure(text):
    out = {}
    for raw in (text or "").splitlines():
        parts = raw.split()
        if not parts:
            continue
        kind = parts[0]
        vals = {}
        for token in parts[1:]:
            if "=" in token:
                k, v = token.split("=", 1)
                try:
                    vals[k] = float(v)
                except ValueError:
                    vals[k] = 0.0
        out[kind] = vals
    return out


def read_pressure(prefix="/proc/pressure"):
    out = {}
    for name in ("cpu", "memory", "io"):
        try:
            out[name] = parse_pressure(Path(prefix, name).read_text(encoding="utf-8"))
        except OSError:
            out[name] = {}
    return out


def read_metrics(proc_root="/proc"):
    metrics = {
        "ts": now_iso(),
        "mem_total_kb": None, "mem_avail_kb": None, "mem_avail_pct": None,
        "swap_total_kb": None, "swap_used_kb": None, "swap_used_pct": None,
        "load1": None, "cpu_count": os.cpu_count() or 1, "load_per_cpu": None,
        "uptime_s": None, "pressure": {},
    }
    try:
        info = {}
        for line in Path(proc_root, "meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts:
                    info[k.strip()] = int(parts[0])
        metrics["mem_total_kb"] = info.get("MemTotal")
        metrics["mem_avail_kb"] = info.get("MemAvailable")
        if metrics["mem_total_kb"]:
            metrics["mem_avail_pct"] = round(metrics["mem_avail_kb"] / metrics["mem_total_kb"] * 100.0, 2)
        st = info.get("SwapTotal", 0)
        sf = info.get("SwapFree", 0)
        metrics["swap_total_kb"] = st
        metrics["swap_used_kb"] = max(0, st - sf)
        if st:
            metrics["swap_used_pct"] = round(metrics["swap_used_kb"] / st * 100.0, 2)
    except (OSError, ValueError):
        pass
    try:
        metrics["load1"] = round(float(Path(proc_root, "loadavg").read_text(encoding="utf-8").split()[0]), 2)
        metrics["load_per_cpu"] = round(metrics["load1"] / metrics["cpu_count"], 2)
    except (OSError, ValueError, IndexError):
        pass
    try:
        metrics["uptime_s"] = round(float(Path(proc_root, "uptime").read_text(encoding="utf-8").split()[0]), 2)
    except (OSError, ValueError, IndexError):
        pass
    metrics["pressure"] = read_pressure("/proc/pressure")
    return metrics


def local_health(metrics, thresholds):
    p = metrics.get("pressure") or {}
    io_full = (p.get("io") or {}).get("full", {}).get("avg10", 0.0)
    mem_full = (p.get("memory") or {}).get("full", {}).get("avg10", 0.0)
    cpu_some = (p.get("cpu") or {}).get("some", {}).get("avg10", 0.0)
    load = metrics.get("load_per_cpu") or 0.0
    flags = []
    if io_full >= thresholds.get("psi_io_full_crit", 60.0):
        flags.append("io_crit")
    elif io_full >= thresholds.get("psi_io_full_warn", 30.0):
        flags.append("io_warn")
    if mem_full >= thresholds.get("psi_mem_full_crit", 30.0):
        flags.append("mem_crit")
    elif mem_full >= thresholds.get("psi_mem_full_warn", 10.0):
        flags.append("mem_warn")
    if cpu_some >= thresholds.get("psi_cpu_some_warn", 50.0):
        flags.append("cpu_warn")
    if load >= thresholds.get("load_per_cpu_crit", 4.0):
        flags.append("load_crit")
    elif load >= thresholds.get("load_per_cpu_warn", 2.0):
        flags.append("load_warn")
    if any(f.endswith("_crit") for f in flags):
        status = "strained"
    elif flags:
        status = "busy"
    else:
        status = "ok"
    return {"status": status, "flags": flags, "io_full": io_full,
            "mem_full": mem_full, "cpu_some": cpu_some,
            "load_per_cpu": load}


def systemctl_argv(scope, args):
    return (["systemctl", "--user"] if scope == "user" else ["systemctl"]) + list(args)


def discover_units(scope, runner=run):
    argv = systemctl_argv(scope, ["list-units", "--type=service",
                                  "--state=running,activating,deactivating,failed",
                                  "--no-legend", "--plain"])
    rc, out, err = runner(argv, 10)
    if rc != 0 and not out.strip():
        return [], (err or out).strip()[-180:] or ("rc=%d" % rc)
    units = []
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service"):
            units.append(parts[0])
    return units, ""


def parse_show_blocks(text):
    blocks = []
    cur = {}
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key == "Id" and cur:
            blocks.append(cur)
            cur = {}
        cur[key] = val.strip()
    if cur:
        blocks.append(cur)
    return [b for b in blocks if b.get("Id")]


def get_props(units, scope, runner=run):
    if not units:
        return {}
    argv = systemctl_argv(scope, ["show", "--no-pager"])
    for prop in PROPS:
        argv.extend(["-p", prop])
    argv.extend(units)
    rc, out, err = runner(argv, 12)
    if rc != 0 and not out.strip():
        return {}
    return {b["Id"]: b for b in parse_show_blocks(out)}


def to_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def to_float(value, default=0.0):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def update_streak(state, key, now, consecutive, immediate=False):
    rec = state["streaks"].get(key) or {"count": 0, "first": now, "last": now}
    rec["count"] = int(rec.get("count", 0)) + 1
    rec["last"] = now
    if not rec.get("first"):
        rec["first"] = now
    state["streaks"][key] = rec
    return immediate or rec["count"] >= consecutive


def clear_streak(state, key):
    state["streaks"].pop(key, None)


def evaluate_unit(unit, props, scope, policy, state, metrics, now, runner=None):
    thresholds = policy["thresholds"]
    protected = unit in set(policy.get("protected_units") or [])
    slice_name = props.get("Slice", "")
    if slice_name in set(policy.get("protected_slices") or []):
        protected = True
    findings = []
    if props.get("LoadState") not in ("loaded", "", None):
        return findings
    active = props.get("ActiveState", "")
    sub = props.get("SubState", "")
    freezer = props.get("FreezerState", "")
    can_freeze = props.get("CanFreeze", "") == "yes"
    memory_bytes = to_int(props.get("MemoryCurrent"), 0)
    memory_mb = round(memory_bytes / (1024.0 * 1024.0), 1) if memory_bytes > 0 else 0.0
    nrestarts = to_int(props.get("NRestarts"), 0)
    sample = state["samples"].get(unit) or {}
    history = list(sample.get("restart_history") or [])
    if history and sample.get("nrestarts") is not None and nrestarts > to_int(sample.get("nrestarts"), 0):
        history.append([now, nrestarts])
    elif not history:
        history.append([now, nrestarts])
    window = to_float(thresholds.get("restart_window_s"), 600.0)
    history = [x for x in history if now - to_float(x[0], now) <= window]
    restart_delta = 0
    if history:
        restart_delta = max(0, to_int(history[-1][1]) - to_int(history[0][1]))
    state["samples"][unit] = {
        "ts": now, "nrestarts": nrestarts, "restart_history": history[-20:],
        "memory_mb": memory_mb, "active": active, "scope": scope,
    }

    # Pause expiry is tracked locally; thaw even if the process is still active.
    frozen_rec = state["frozen"].get(unit)
    if frozen_rec and now >= to_float(frozen_rec.get("until"), now + 1):
        findings.append({"code": "thaw_due", "severity": "warning",
                         "detail": "steward pause expired", "immediate": True})
    if freezer in ("frozen", "frozen-by-parent") and not frozen_rec:
        findings.append({"code": "frozen_untracked", "severity": "info",
                         "detail": "frozen outside steward control", "immediate": True})

    state_mono = to_int(props.get("StateChangeTimestampMonotonic"), 0)
    uptime = to_float(metrics.get("uptime_s"), 0.0)
    activating_max = to_float(thresholds.get("activating_max_s"), 120.0)
    if active in ("activating", "deactivating") and state_mono > 0 and uptime > 0:
        age_s = uptime - (state_mono / 1000000.0)
        if age_s > activating_max:
            findings.append({"code": "stalled", "severity": "warning",
                             "detail": "%s for %.0fs (> %.0fs)" % (active, age_s, activating_max),
                             "immediate": True})

    restart_warn = to_int(thresholds.get("restart_count_warn"), 3)
    if restart_delta >= restart_warn:
        findings.append({"code": "restart_loop", "severity": "warning",
                         "detail": "NRestarts +%d in %.0fs" % (restart_delta, window),
                         "immediate": True})

    mem_avail = metrics.get("mem_avail_pct")
    pressure = (metrics.get("pressure") or {})
    mem_full = (pressure.get("memory") or {}).get("full", {}).get("avg10", 0.0)
    io_full = (pressure.get("io") or {}).get("full", {}).get("avg10", 0.0)
    global_pressure = (
        (mem_avail is not None and mem_avail < to_float(thresholds.get("mem_avail_pct_warn"), 15.0))
        or mem_full >= to_float(thresholds.get("psi_mem_full_warn"), 10.0)
        or io_full >= to_float(thresholds.get("psi_io_full_warn"), 30.0)
    )
    mem_warn = to_float(thresholds.get("unit_memory_warn_mb"), 1024.0)
    mem_crit = to_float(thresholds.get("unit_memory_crit_mb"), 2048.0)
    if global_pressure and memory_mb >= mem_warn:
        findings.append({"code": "resource_hog", "severity": "error" if memory_mb >= mem_crit else "warning",
                         "detail": "MemoryCurrent=%.0f MB under %s" % (
                             memory_mb, ",".join(local_health(metrics, thresholds)["flags"]) or "pressure"),
                         "immediate": False})

    consecutive = to_int(thresholds.get("consecutive_samples"), 3)
    kept = []
    active_keys = set()
    for finding in findings:
        key = unit + ":" + finding["code"]
        active_keys.add(key)
        confirmed = update_streak(state, key, now, consecutive, bool(finding.get("immediate")))
        finding = dict(finding)
        finding["unit"] = unit
        finding["scope"] = scope
        finding["protected"] = protected
        finding["streak"] = state["streaks"][key]["count"]
        finding["confirmed"] = confirmed
        finding["action"] = choose_action(finding, props, policy, state, now) if confirmed else "observe"
        if protected:
            finding["action"] = "none"
            finding["detail"] = finding["detail"] + " [protected]"
        kept.append(finding)
    for key in list(state["streaks"]):
        if key.startswith(unit + ":") and key not in active_keys:
            clear_streak(state, key)
    return kept


def action_allowed(policy, action):
    return action in set(policy.get("allowed_actions") or [])


def choose_action(finding, props, policy, state, now):
    code = finding["code"]
    if code == "thaw_due":
        return "thaw" if action_allowed(policy, "thaw") else "observe"
    if code == "frozen_untracked":
        return "observe"
    if code == "stalled":
        if props.get("CanFreeze") == "yes" and action_allowed(policy, "pause"):
            return "pause"
        if action_allowed(policy, "restart"):
            return "restart"
        return "observe"
    if code == "restart_loop":
        return "throttle" if action_allowed(policy, "throttle") else "observe"
    if code == "resource_hog":
        if finding.get("severity") == "error" and action_allowed(policy, "quarantine"):
            return "quarantine"
        return "throttle" if action_allowed(policy, "throttle") else "observe"
    return "observe"


def build_action_argv(action, unit, scope, policy):
    actions = policy.get("actions") or {}
    if action == "throttle":
        cfg = actions.get("throttle") or {}
        cmd = ["--runtime", "set-property", unit,
               "CPUWeight=%d" % to_int(cfg.get("cpu_weight"), 20),
               "IOWeight=%d" % to_int(cfg.get("io_weight"), 50)]
    elif action == "pause":
        cmd = ["freeze", unit]
    elif action == "thaw":
        cmd = ["thaw", unit]
    elif action == "quarantine":
        cfg = actions.get("quarantine") or {}
        cmd = ["--runtime", "set-property", unit,
               "MemoryMax=%s" % (cfg.get("memory_max") or "256M"),
               "CPUQuota=%s" % (cfg.get("cpu_quota") or "10%"),
               "TasksMax=%d" % to_int(cfg.get("tasks_max"), 64),
               "IOWeight=%d" % to_int(cfg.get("io_weight"), 10)]
    elif action == "restart":
        cmd = ["restart", unit]
    elif action == "mask":
        cmd = ["mask", unit]
    else:
        return None
    return systemctl_argv(scope, cmd)


def apply_actions(actions, policy, state, ledger_path, runner, is_root, now,
                  observe_only, approve_mask=False):
    results = []
    actions_cfg = policy.get("actions") or {}
    cooldown = to_float(policy["thresholds"].get("cooldown_s"), 900.0)
    for act in actions:
        action = act.get("action")
        unit = act.get("unit")
        scope = act.get("scope", "system")
        if action in (None, "", "none", "observe"):
            continue
        entry = {"ts": now_iso(now), "action": action, "unit": unit, "scope": scope,
                 "reason": act.get("code"), "detail": act.get("detail", ""),
                 "observe_only": bool(observe_only)}
        if observe_only:
            entry["result"] = "observe_only"
            append_ledger(ledger_path, entry)
            results.append(entry)
            continue
        if action == "mask":
            if not policy.get("allow_mask") or not approve_mask:
                entry["result"] = "blocked_mask_requires_approval"
                append_ledger(ledger_path, entry)
                results.append(entry)
                continue
        prev = state["actions"].get(unit) or {}
        if now < to_float(prev.get("cooldown_until"), 0):
            entry["result"] = "blocked_cooldown"
            append_ledger(ledger_path, entry)
            results.append(entry)
            continue
        if scope == "system" and not is_root:
            entry["result"] = "blocked_root_required"
            append_ledger(ledger_path, entry)
            results.append(entry)
            continue
        if action == "pause" and act.get("can_freeze") is not True:
            entry["result"] = "blocked_cannot_freeze"
            append_ledger(ledger_path, entry)
            results.append(entry)
            continue
        argv = build_action_argv(action, unit, scope, policy)
        if not argv:
            entry["result"] = "blocked_unknown_action"
            append_ledger(ledger_path, entry)
            results.append(entry)
            continue
        rc, out, err = runner(argv, 12)
        entry.update({"argv": argv, "rc": rc,
                      "stdout": (out or "").strip()[-240:],
                      "stderr": (err or "").strip()[-240:]})
        if rc == 0:
            entry["result"] = "ok"
            state["actions"][unit] = {
                "last_action": action, "last_ts": now,
                "cooldown_until": now + cooldown,
            }
            if action == "pause":
                auto_thaw = to_float((actions_cfg.get("pause") or {}).get("auto_thaw_s"), 300.0)
                state["frozen"][unit] = {"since": now, "until": now + auto_thaw,
                                         "action": "pause"}
            elif action == "thaw":
                state["frozen"].pop(unit, None)
        else:
            entry["result"] = "failed"
        append_ledger(ledger_path, entry)
        results.append(entry)
    return results


def collect_and_plan(policy, state, metrics, now, runner=run, scopes=("user", "system"),
                     is_root=None):
    if is_root is None:
        is_root = os.geteuid() == 0
    all_units = {}
    errors = {}
    for scope in scopes:
        units, err = discover_units(scope, runner)
        if err:
            errors[scope] = err
        if units:
            all_units.update({u: scope for u in units})
    props_by_scope = {}
    for scope in scopes:
        names = [u for u, s in all_units.items() if s == scope]
        props_by_scope[scope] = get_props(names, scope, runner)
    findings = []
    for scope in scopes:
        for unit, props in props_by_scope.get(scope, {}).items():
            findings.extend(evaluate_unit(unit, props, scope, policy, state, metrics,
                                          now, runner))
    actions = []
    for finding in findings:
        if finding.get("action") in (None, "", "none", "observe"):
            continue
        if not finding.get("confirmed"):
            continue
        actions.append({
            "unit": finding["unit"], "scope": finding["scope"],
            "action": finding["action"], "code": finding["code"],
            "severity": finding["severity"], "detail": finding["detail"],
            "can_freeze": (props_by_scope.get(finding["scope"], {})
                           .get(finding["unit"], {}).get("CanFreeze") == "yes"),
        })
    return {"units": all_units, "findings": findings, "actions": actions,
            "errors": errors, "is_root": bool(is_root)}


def report_doc(policy, metrics, plan, results=None):
    health = local_health(metrics, policy["thresholds"])
    doc = {
        "ts": metrics.get("ts") or now_iso(),
        "metrics": {k: metrics.get(k) for k in (
            "mem_avail_pct", "swap_used_pct", "load_per_cpu", "uptime_s")},
        "pressure": health,
        "policy": {"observe_only": bool(policy.get("observe_only")),
                   "allowed_actions": policy.get("allowed_actions") or [],
                   "allow_mask": bool(policy.get("allow_mask"))},
        "counts": {"units": len(plan["units"]), "findings": len(plan["findings"]),
                   "actions": len(plan["actions"])},
        "findings": plan["findings"],
        "actions": plan["actions"],
        "errors": plan["errors"],
    }
    if results is not None:
        doc["results"] = results
    return doc


def print_human(doc):
    say("metrics: mem_avail=%s%% swap_used=%s%% load/cpu=%s pressure=%s flags=%s" % (
        doc["metrics"].get("mem_avail_pct"), doc["metrics"].get("swap_used_pct"),
        doc["metrics"].get("load_per_cpu"), doc["pressure"]["status"],
        ",".join(doc["pressure"]["flags"]) or "none"))
    say("policy: observe_only=%s allowed=%s mask=%s" % (
        doc["policy"]["observe_only"], ",".join(doc["policy"]["allowed_actions"]),
        doc["policy"]["allow_mask"]))
    for f in doc["findings"]:
        say("FINDING unit=%s scope=%s code=%s severity=%s confirmed=%s action=%s detail=%s" % (
            f.get("unit"), f.get("scope"), f.get("code"), f.get("severity"),
            f.get("confirmed"), f.get("action"), f.get("detail")))
    for a in doc["actions"]:
        say("PLAN action=%s unit=%s scope=%s reason=%s" % (
            a.get("action"), a.get("unit"), a.get("scope"), a.get("code")))
    for r in doc.get("results") or []:
        say("RESULT action=%s unit=%s result=%s rc=%s" % (
            r.get("action"), r.get("unit"), r.get("result"), r.get("rc")))
    say("counts: units=%d findings=%d actions=%d errors=%s" % (
        doc["counts"]["units"], doc["counts"]["findings"], doc["counts"]["actions"],
        json.dumps(doc["errors"])))


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    policy = load_policy()
    check("policy protects sshd/nebula", "sshd.service" in policy["protected_units"]
          and "nebula.service" in policy["protected_units"])
    check("default observe-only", policy.get("observe_only") is True)
    check("mask disabled by default", policy.get("allow_mask") is False)

    p = parse_pressure("some avg10=0.00 avg60=0.00 avg300=0.00 total=0\nfull avg10=1.50 avg60=0.00 avg300=0.00 total=0\n")
    check("pressure parser", p["full"]["avg10"] == 1.5)

    metrics = {"mem_avail_pct": 5.0, "swap_used_pct": 10.0, "load_per_cpu": 1.0,
               "uptime_s": 1000.0,
               "pressure": {"memory": {"full": {"avg10": 20.0}},
                            "io": {"full": {"avg10": 0.0}},
                            "cpu": {"some": {"avg10": 1.0}}}}
    health = local_health(metrics, policy["thresholds"])
    check("local health detects memory warn", health["status"] == "busy" and "mem_warn" in health["flags"])

    state = {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}
    now = 10000
    props = {"LoadState": "loaded", "ActiveState": "activating", "SubState": "start",
             "StateChangeTimestampMonotonic": str(int((1000.0 - 500.0) * 1000000)),
             "CanFreeze": "yes", "FreezerState": "running", "NRestarts": "0",
             "MemoryCurrent": "0", "Slice": "system.slice"}
    findings = evaluate_unit("slow.service", props, "system", policy, state, metrics, now)
    stalled = [f for f in findings if f["code"] == "stalled"]
    check("stalled unit confirmed", bool(stalled) and stalled[0]["confirmed"] is True)
    check("stalled unit chooses pause", bool(stalled) and stalled[0]["action"] == "pause")

    protected_props = dict(props)
    protected_findings = evaluate_unit("sshd.service", protected_props, "system", policy, state, metrics, now)
    protected_stalled = [f for f in protected_findings if f["code"] == "stalled"]
    check("protected unit never acted on", bool(protected_stalled)
          and protected_stalled[0]["action"] == "none"
          and protected_stalled[0]["protected"] is True)

    pig_props = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running",
                 "StateChangeTimestampMonotonic": str(int(999.0 * 1000000)),
                 "CanFreeze": "yes", "FreezerState": "running", "NRestarts": "0",
                 "MemoryCurrent": str(3000 * 1024 * 1024), "Slice": "system.slice"}
    hog_policy = merge_policy(policy, {"observe_only": False})
    hog_state = {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}
    for i in range(3):
        hog = evaluate_unit("hog.service", pig_props, "system", hog_policy, hog_state, metrics, now + i)
    hogs = [f for f in hog if f["code"] == "resource_hog"]
    check("memory hog needs consecutive samples", bool(hogs) and hogs[0]["confirmed"] is True)
    check("memory hog chooses quarantine", bool(hogs) and hogs[0]["action"] == "quarantine")

    stale_policy = merge_policy(policy, {"observe_only": False})
    prepared = {"samples": {}, "streaks": {}, "frozen": {"old.service": {"since": 1, "until": now - 1}},
                "actions": {}}
    old_props = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running",
                 "StateChangeTimestampMonotonic": str(int(999.0 * 1000000)),
                 "CanFreeze": "yes", "FreezerState": "frozen", "NRestarts": "0",
                 "MemoryCurrent": "0", "Slice": "system.slice"}
    old_findings = evaluate_unit("old.service", old_props, "system", stale_policy, prepared, metrics, now)
    thaw = [f for f in old_findings if f["code"] == "thaw_due"]
    check("expired pause schedules thaw", bool(thaw) and thaw[0]["action"] == "thaw")

    calls = []

    def fake_runner(argv, timeout=12):
        calls.append(list(argv))
        return 0, "", ""

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        ledger = Path(tmp) / "ledger.jsonl"
        actions = [
            {"unit": "hog.service", "scope": "user", "action": "throttle",
             "code": "resource_hog", "detail": "test", "can_freeze": True},
            {"unit": "slow.service", "scope": "user", "action": "pause",
             "code": "stalled", "detail": "test", "can_freeze": True},
            {"unit": "old.service", "scope": "user", "action": "thaw",
             "code": "thaw_due", "detail": "test", "can_freeze": True},
        ]
        live_state = {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}
        results = apply_actions(actions, hog_policy, live_state, ledger, fake_runner,
                                is_root=True, now=now, observe_only=False)
        check("throttle reset-pause-thaw executed", len(calls) == 3
              and "--user" in calls[0] and "set-property" in calls[0]
              and "freeze" in calls[1] and "thaw" in calls[2])
        check("pause records auto-thaw", "slow.service" in live_state["frozen"]
              and live_state["frozen"]["slow.service"]["until"] == now + 300)
        check("ledger rows written", ledger.exists() and len(ledger.read_text(encoding="utf-8").splitlines()) == 3)
        check("apply results ok", all(r.get("result") == "ok" for r in results))

        calls.clear()
        observe_state = {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}
        observe_results = apply_actions(actions, policy, observe_state, ledger, fake_runner,
                                        is_root=True, now=now, observe_only=True)
        check("observe-only applies nothing", calls == []
              and all(r.get("result") == "observe_only" for r in observe_results))

        calls.clear()
        root_state = {"samples": {}, "streaks": {}, "frozen": {}, "actions": {}}
        sys_actions = [{"unit": "hog.service", "scope": "system", "action": "throttle",
                        "code": "resource_hog", "detail": "test", "can_freeze": True}]
        root_results = apply_actions(sys_actions, hog_policy, root_state, ledger, fake_runner,
                                     is_root=False, now=now + 10, observe_only=False)
        check("system action blocked without root", calls == []
              and root_results[0].get("result") == "blocked_root_required")

    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--live", action="store_true", help="override observe_only policy for allowed actions")
    ap.add_argument("--approve-mask", action="store_true", help="explicit approval for mask action")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--policy", default=str(POLICY_PATH))
    ap.add_argument("--state", default=str(STATE_PATH))
    ap.add_argument("--ledger", default=str(LEDGER_PATH))
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()

    policy = load_policy(args.policy)
    state = load_state(args.state)
    metrics = read_metrics()
    now = time.time()
    plan = collect_and_plan(policy, state, metrics, now)
    results = None
    rc = 0
    if args.apply:
        observe_only = bool(policy.get("observe_only")) and not args.live
        results = apply_actions(plan["actions"], policy, state, args.ledger, run,
                                is_root=(os.geteuid() == 0), now=now,
                                observe_only=observe_only,
                                approve_mask=args.approve_mask)
        if not observe_only:
            for r in results:
                if r.get("result") == "failed":
                    rc = 1
    write_state(args.state, state)
    doc = report_doc(policy, metrics, plan, results)
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print_human(doc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
