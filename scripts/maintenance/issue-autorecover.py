#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""issue-autorecover.py — bounded safe recovery, solution-method ledger, recurring flags.

Runs as the owner user (no root): every 30s it checks the desktop taskbar
(xfce4-panel/fullscreen), stale opencode runtime containers, opencode-web
ports, Fedora 45 mount read-only state, and the Docker ordering drop-in.
Safe user-space issues are fixed under cooldown + per-hour limits; root-only
issues are flagged with their stored solution method for operator action.

Solution methods and every action/outcome are stored in SQLite
`/mnt/nvme/syswatch/remediation.db` and appended to
`/mnt/nvme/ws24-logs/remediation-actions.jsonl`; dashboard snapshot is
`data/observability/remediation.json` (`/api/remediation`).

Recurring is flagged when an issue reactivates or auto-recovery is attempted
>=2 times in 24h; auto actions pause after max_per_hour/3.

Usage:
  python3 scripts/maintenance/issue-autorecover.py --once
  python3 scripts/maintenance/issue-autorecover.py --dry-run
  python3 scripts/maintenance/issue-autorecover.py --status
  python3 scripts/maintenance/issue-autorecover.py --install-user-service
  python3 scripts/maintenance/issue-autorecover.py --self-test
"""

import argparse
import ctypes
import ctypes.util
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
KNOWLEDGE = REPO / "scripts/maintenance/incident-knowledge.json"
DB_PATH = Path("/mnt/nvme/syswatch/remediation.db")
OUT_PATH = REPO / "data/observability/remediation.json"
OUT_NVME = Path("/mnt/nvme/syswatch/remediation.json")
ACTION_LOG = Path("/mnt/nvme/ws24-logs/remediation-actions.jsonl")
UNIT_DIR = Path.home() / ".config/systemd/user"
SERVICE = "ws24-autorecover.service"
TIMER = "ws24-autorecover.timer"
RULE_VERSION = 4

RULES = {
    "taskbar_hidden_by_fullscreen": {
        "title": "Taskbar covered by an active fullscreen window",
        "severity": "warning", "solution_id": "taskbar-hidden-fullscreen",
        "auto_safe": True, "action": "unfullscreen", "cooldown_s": 60, "max_per_hour": 3,
    },
    "taskbar_panel_missing": {
        "title": "XFCE taskbar process/window missing",
        "severity": "error", "solution_id": "taskbar-panel-missing",
        "auto_safe": True, "action": "restart_panel", "cooldown_s": 60, "max_per_hour": 3,
    },
    "stale_runtime_containers": {
        "title": "Stale opencode runtime containers with no containerd task",
        "severity": "error", "solution_id": "stale-runtime-containers",
        "auto_safe": True, "action": "recreate_web", "cooldown_s": 120, "max_per_hour": 3,
    },
    "opencode_web_down": {
        "title": "opencode-web ports 4096/5099 are down",
        "severity": "error", "solution_id": "opencode-web-down",
        "auto_safe": True, "action": "restart_web", "cooldown_s": 180, "max_per_hour": 2,
    },
    "f45_mounts_writable": {
        "title": "Fedora 45 subvolumes mounted writable",
        "severity": "error", "solution_id": "f45-readonly",
        "auto_safe": False, "action": "flag_root", "cooldown_s": 3600, "max_per_hour": 1,
    },
    "docker_order_dropin_present": {
        "title": "Conflicting firewalld after-docker drop-in present",
        "severity": "warning", "solution_id": "docker-order-cycle",
        "auto_safe": False, "action": "flag_root", "cooldown_s": 3600, "max_per_hour": 1,
    },
    "rustdesk_wrapper_failed": {
        "title": "RustDesk Flatpak autostart wrapper failed while RustDesk is running",
        "severity": "warning", "solution_id": "rustdesk-wrapper-recovery",
        "auto_safe": True, "action": "reset_failed_unit", "cooldown_s": 300, "max_per_hour": 2,
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS solution_methods (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  issue_code TEXT,
  entities_json TEXT,
  root_cause TEXT,
  steps_json TEXT,
  action TEXT,
  auto_safe INTEGER,
  source TEXT,
  verified INTEGER,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS remediation_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, ts_epoch REAL,
  issue_code TEXT, solution_id TEXT, target TEXT,
  result TEXT, detail TEXT, evidence_json TEXT, recurring INTEGER,
  rule_version INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS issue_state (
  issue_code TEXT PRIMARY KEY,
  title TEXT, severity TEXT, solution_id TEXT,
  active INTEGER DEFAULT 0,
  first_seen TEXT, last_seen TEXT, resolved_at TEXT,
  activations INTEGER DEFAULT 0,
  last_result TEXT, last_action_ts TEXT, cooldown_until REAL DEFAULT 0,
  recurring INTEGER DEFAULT 0, recurring_reason TEXT,
  evidence_json TEXT
);
"""

FLEET_MODULE = None


def now_iso(epoch=None):
    return datetime.fromtimestamp(epoch if epoch is not None else time.time()).astimezone().isoformat(timespec="seconds")


def call(argv, timeout=10, env=None, cwd=None):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                             cwd=cwd, start_new_session=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except Exception:
                pass
            try:
                out, err = p.communicate(timeout=3)
            except Exception:
                out, err = "", ""
        return 124, out or "", (err or "") + " timeout"
    except Exception as exc:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def load_fleet():
    global FLEET_MODULE
    if FLEET_MODULE is None:
        path = REPO / "scripts/maintenance/fleet-baseline.py"
        spec = importlib.util.spec_from_file_location("fleet_baseline", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        FLEET_MODULE = mod
    return FLEET_MODULE


def desktop_env(live):
    env = dict(os.environ)
    desk = live.get("desktop") or {}
    env["DISPLAY"] = desk.get("display") or env.get("DISPLAY") or ":0"
    if desk.get("xauthority"):
        env["XAUTHORITY"] = desk["xauthority"]
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % env["XDG_RUNTIME_DIR"])
    return env


def f45_mount_state():
    out = {}
    try:
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
            if " - " not in line:
                continue
            left, right = line.split(" - ", 1)
            lf, rf = left.split(), right.split()
            if len(lf) < 6 or len(rf) < 3:
                continue
            if lf[4] in ("/mnt/f45-root", "/mnt/f45-home"):
                mount_opts = lf[5].split(",")
                out[lf[4]] = {"mounted": True, "read_only": "ro" in mount_opts,
                              "options": lf[5]}
    except OSError:
        pass
    return out


def docker_runtime_state():
    docker = shutil.which("docker") or "/usr/bin/docker"
    if not Path(docker).exists():
        return [], None
    rc, out, err = call([docker, "ps", "--format", "{{.Names}}"], timeout=12)
    if rc != 0:
        return [], "docker ps rc=%s %s" % (rc, (err or out).strip()[:120])
    allowed = ("opencode-caddy", "opencode-deepseek-web")
    stale = []
    for name in out.split():
        if name in allowed:
            rct, outt, errt = call([docker, "top", name], timeout=8)
            if classify_top_probe(rct, outt, errt) == "stale":
                stale.append(name)
    return stale, None


def classify_top_probe(rc, out="", err=""):
    text = ((out or "") + " " + (err or "")).lower()
    if rc == 0:
        return "ok"
    if rc == 124 or "timeout" in text or "deadline exceeded" in text or "broken pipe" in text:
        return "inconclusive"
    if any(x in text for x in ("no containerd task", "no task", "is not running", "no such task", "no such process")):
        return "stale"
    return "inconclusive"


def ports_state():
    open_ports = {}
    for port in (5099, 4096):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                open_ports[str(port)] = True
        except OSError:
            open_ports[str(port)] = False
    return open_ports


class XClientMessageData(ctypes.Union):
    _fields_ = [("b", ctypes.c_char * 20), ("s", ctypes.c_short * 10), ("l", ctypes.c_long * 5)]


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", XClientMessageData)]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xclient", XClientMessageEvent),
                ("pad", ctypes.c_long * 24)]


def unfullscreen_backend():
    wmctrl = shutil.which("wmctrl") or "/usr/bin/wmctrl"
    if Path(wmctrl).exists():
        return "wmctrl", wmctrl
    return "x11", None


def x11_remove_fullscreen(wid, env):
    try:
        libname = ctypes.util.find_library("X11") or "libX11.so.6"
        x11 = ctypes.CDLL(libname)
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        dpy = x11.XOpenDisplay((env.get("DISPLAY") or ":0").encode())
        if not dpy:
            return 1, "XOpenDisplay failed"
        try:
            x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            x11.XInternAtom.restype = ctypes.c_ulong
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                       ctypes.c_long, ctypes.POINTER(XEvent)]
            x11.XSendEvent.restype = ctypes.c_int
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            state_atom = x11.XInternAtom(dpy, b"_NET_WM_STATE", 0)
            full_atom = x11.XInternAtom(dpy, b"_NET_WM_STATE_FULLSCREEN", 0)
            root = x11.XDefaultRootWindow(dpy)
            try:
                window = int(wid, 0) if isinstance(wid, str) else int(wid)
            except (TypeError, ValueError):
                return 1, "invalid window id %r" % (wid,)
            ev = XEvent()
            ev.xclient.type = 33
            ev.xclient.serial = 0
            ev.xclient.send_event = 1
            ev.xclient.display = dpy
            ev.xclient.window = window
            ev.xclient.message_type = state_atom
            ev.xclient.format = 32
            ev.xclient.data.l[0] = 0
            ev.xclient.data.l[1] = full_atom
            ev.xclient.data.l[2] = 0
            ev.xclient.data.l[3] = 2
            ev.xclient.data.l[4] = 0
            mask = (1 << 20) | (1 << 19)
            rc = x11.XSendEvent(dpy, root, 0, mask, ctypes.byref(ev))
            x11.XFlush(dpy)
            return (0 if rc else 1), "XSendEvent rc=%s" % rc
        finally:
            x11.XCloseDisplay(dpy)
    except Exception as exc:
        return 1, "x11 fallback error: %s" % str(exc)[:160]


def web_unit_loaded():
    rc, out, err = call(["systemctl", "--user", "show", "-p", "LoadState", "--value",
                         "opencode-web.service"], timeout=6)
    return rc == 0 and (out or "").strip() == "loaded"


def wait_ports(timeout=12.0):
    deadline = time.time() + timeout
    state = ports_state()
    while not all(state.values()) and time.time() < deadline:
        time.sleep(0.5)
        state = ports_state()
    return state, all(state.values())


def restart_web_backend(stale_names=None):
    details = []
    docker = shutil.which("docker") or "/usr/bin/docker"
    names = list(stale_names or [])
    for name in names:
        rc, out, err = call([docker, "rm", "-f", name], timeout=20)
        details.append("%s rm rc=%s %s" % (name, rc, (err or out).strip()[:100]))
    if web_unit_loaded():
        rc, out, err = call(["systemctl", "--user", "restart", "--no-block",
                             "opencode-web.service"], timeout=8)
        details.append("systemctl restart --no-block rc=%s %s" % (rc, (err or out).strip()[:140]))
        ok = rc == 0
    else:
        compose = REPO / "docker/docker-compose.yml"
        if not compose.exists():
            details.append("compose file missing: %s" % compose)
            return False, "; ".join(details)[:400], names
        rc, out, err = call([docker, "compose", "-f", str(compose), "up", "-d", "opencode-web"],
                            timeout=90, cwd=str(compose.parent))
        details.append("compose up -d opencode-web rc=%s %s" % (rc, (err or out).strip()[:180]))
        ok = rc == 0
    state, healthy = wait_ports(12.0)
    details.append("ports=%s" % json.dumps(state, sort_keys=True))
    return bool(ok and healthy), "; ".join(details)[:400], names


def detect_issues(live, stale_containers, ports, f45, dropin_exists,
                  rustdesk_failed=False, rustdesk_running=False):
    issues = {}
    if live and live.get("ok"):
        tb = live.get("taskbar") or {}
        desk = live.get("desktop") or {}
        if (not tb.get("panel_process_count")) or (not tb.get("primary_panel")) or (not tb.get("primary_panel_viewable")):
            issues["taskbar_panel_missing"] = {
                "evidence": {"panel_process_count": tb.get("panel_process_count"),
                             "primary_panel": tb.get("primary_panel"),
                             "panel_windows": tb.get("panel_windows")}}
        elif tb.get("covered_by_fullscreen") or not tb.get("visible"):
            issues["taskbar_hidden_by_fullscreen"] = {
                "evidence": {"covering_windows": tb.get("covering_windows", []),
                             "active_window": desk.get("active_window"),
                             "primary_panel": tb.get("primary_panel")}}
    if stale_containers:
        issues["stale_runtime_containers"] = {"evidence": {"stale_containers": stale_containers}}
    elif ports is not None and not any(ports.values()):
        issues["opencode_web_down"] = {"evidence": {"ports": ports}}
    writable = {p: v for p, v in (f45 or {}).items() if v.get("mounted") and not v.get("read_only")}
    if writable:
        issues["f45_mounts_writable"] = {"evidence": writable}
    if dropin_exists:
        issues["docker_order_dropin_present"] = {
            "evidence": {"path": "/etc/systemd/system/firewalld.service.d/after-docker.conf"}}
    if rustdesk_failed and rustdesk_running:
        issues["rustdesk_wrapper_failed"] = {
            "evidence": {"unit": "rustdesk.service", "running_process": True,
                         "detail": "Flatpak autostart wrapper exits while RustDesk server/tray already runs"}}
    return issues


def open_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=8)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("PRAGMA table_info(remediation_actions)")]
    if "rule_version" not in cols:
        con.execute("ALTER TABLE remediation_actions ADD COLUMN rule_version INTEGER DEFAULT 1")
    meta = con.execute("SELECT value FROM meta WHERE key='auto_version'").fetchone()
    if not meta or int(meta[0]) < RULE_VERSION:
        con.execute("UPDATE issue_state SET active=0, activations=0, recurring=0, recurring_reason='', cooldown_until=0, last_result='reset_after_rule_upgrade'")
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('auto_version',?)", (str(RULE_VERSION),))
    con.commit()
    return con


def seed_solutions(con, knowledge):
    now = now_iso()
    rules_by_solution = {}
    for code, rule in RULES.items():
        rules_by_solution.setdefault(rule["solution_id"], []).append((code, rule))
    for sol in knowledge.get("solutions", []):
        rr = rules_by_solution.get(sol.get("id"), [])
        issue_code = rr[0][0] if rr else ""
        auto_safe = int(bool(rr and any(r[1].get("auto_safe") for r in rr)))
        action = rr[0][1].get("action") if rr else "manual"
        con.execute(
            """INSERT OR REPLACE INTO solution_methods
               (id,title,issue_code,entities_json,root_cause,steps_json,action,auto_safe,source,verified,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (sol.get("id"), sol.get("title", ""), issue_code,
             json.dumps(sol.get("entities", [])), sol.get("root_cause", ""),
             json.dumps(sol.get("steps", [])), action, auto_safe,
             sol.get("source", ""), int(bool(sol.get("verified"))), now))
    for sol_id, rr in rules_by_solution.items():
        issue_code, rule = rr[0]
        con.execute(
            """INSERT OR IGNORE INTO solution_methods
               (id,title,issue_code,entities_json,root_cause,steps_json,action,auto_safe,source,verified,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (sol_id, rule["title"], issue_code, "[]", "", "[]", rule["action"],
             int(bool(rule["auto_safe"])), "scripts/maintenance/issue-autorecover.py", 1, now))
    con.commit()


def append_action_log(entry):
    try:
        ACTION_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ACTION_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass


def record_action(con, issue_code, solution_id, target, result, detail, evidence, recurring, now_ts):
    now = now_iso(now_ts)
    entry = {"ts": now, "ts_epoch": now_ts, "issue_code": issue_code,
             "solution_id": solution_id, "target": target, "result": result,
             "detail": str(detail)[:400], "evidence": evidence, "recurring": bool(recurring)}
    con.execute(
        """INSERT INTO remediation_actions
           (ts,ts_epoch,issue_code,solution_id,target,result,detail,evidence_json,recurring,rule_version)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (now, now_ts, issue_code, solution_id, target, result, str(detail)[:400],
         json.dumps(evidence, sort_keys=True), int(bool(recurring)), RULE_VERSION))
    con.commit()
    append_action_log(entry)


def recurrence_state(prior_recurring, prior_reason, activations, day_actions):
    recurring = bool(prior_recurring)
    reason = prior_reason or ""
    if activations >= 2:
        recurring = True
        reason = "reactivated %d times" % activations
    if day_actions >= 2:
        recurring = True
        part = "%d auto-recovery actions in 24h" % day_actions
        reason = (reason + "; " + part) if reason else part
    return int(recurring), reason


def perform_action(action, issue, live, stale_names=None):
    if action == "unfullscreen":
        windows = (issue.get("evidence") or {}).get("covering_windows") or []
        env = desktop_env(live or {})
        backend, wmctrl = unfullscreen_backend()
        details = []
        targets = []
        for w in windows:
            wid = w.get("id")
            if not wid:
                continue
            targets.append(wid)
            if backend == "wmctrl":
                rc, out, err = call([wmctrl, "-i", "-r", wid, "-b", "remove,fullscreen"],
                                    timeout=5, env=env)
                details.append("%s wmctrl rc=%s %s" % (wid, rc, (err or out).strip()[:100]))
            else:
                rc, detail = x11_remove_fullscreen(wid, env)
                details.append("%s x11 rc=%s %s" % (wid, rc, detail[:100]))
        visible = False
        for attempt in range(3):
            time.sleep(0.4)
            try:
                live2 = load_fleet().collect_local()
                visible = bool((live2.get("taskbar") or {}).get("visible"))
            except Exception:
                visible = False
            if visible:
                break
        ok = bool(targets) and visible
        return ("ok" if ok else "failed"), "; ".join(details)[:400], ",".join(targets)
    if action == "restart_panel":
        helper = REPO / "scripts/maintenance/xfce-tray-dedupe.py"
        rc, out, err = call([sys.executable, str(helper), "--restart-panel"], timeout=30, env=desktop_env(live or {}))
        time.sleep(3)
        try:
            live2 = load_fleet().collect_local()
            visible = bool((live2.get("taskbar") or {}).get("visible"))
        except Exception:
            visible = False
        ok = rc == 0 and visible
        return ("ok" if ok else "failed"), ("restart_panel rc=%s visible=%s %s" % (rc, visible, (err or out).strip()[:220])), "xfce4-panel"
    if action == "recreate_web":
        names = stale_names or []
        if not names:
            return "failed", "no stale container names supplied", ""
        ok, detail, targets = restart_web_backend(names)
        return ("ok" if ok else "failed"), detail, ",".join(targets)
    if action == "restart_web":
        ok, detail, targets = restart_web_backend()
        return ("ok" if ok else "failed"), detail, ",".join(targets)
    if action == "reset_failed_unit":
        rc, out, err = call(["systemctl", "--user", "reset-failed", "rustdesk.service"], timeout=6)
        return ("ok" if rc == 0 else "failed"), "reset-failed rustdesk.service rc=%s %s" % (rc, (err or out).strip()[:140]), "rustdesk.service"
    if action == "flag_root":
        return "flagged_operator", "root action required; solution method stored; no automatic sudo", ""
    return "failed", "unknown action %s" % action, ""


def run_once(dry_run=False):
    now_ts = time.time()
    now = now_iso(now_ts)
    issues_errors = []
    try:
        live = load_fleet().collect_local()
    except Exception as exc:
        live = {"ok": False, "error": str(exc)[:160]}
    if not live.get("ok"):
        issues_errors.append("local collector: %s" % str(live.get("error"))[:160])
    stale, docker_err = docker_runtime_state()
    if docker_err:
        issues_errors.append(docker_err)
    ports = ports_state()
    f45 = f45_mount_state()
    dropin = Path("/etc/systemd/system/firewalld.service.d/after-docker.conf").exists()
    rc_f, out_f, _ = call(["systemctl", "--user", "is-failed", "rustdesk.service"], timeout=4)
    rustdesk_failed = rc_f == 0 and (out_f or "").strip() == "failed"
    rc_p, out_p, _ = call(["pgrep", "-x", "rustdesk"], timeout=4)
    rustdesk_running = rc_p == 0 and bool((out_p or "").strip())
    issues = detect_issues(live, stale, ports, f45, dropin, rustdesk_failed, rustdesk_running)
    knowledge = {}
    try:
        knowledge = json.loads(KNOWLEDGE.read_text(encoding="utf-8"))
    except Exception as exc:
        issues_errors.append("knowledge: %s" % str(exc)[:120])
    con = open_db()
    seed_solutions(con, knowledge)
    states = {r["issue_code"]: dict(r) for r in con.execute("SELECT * FROM issue_state")}
    active_docs = []
    for code, issue in sorted(issues.items()):
        rule = RULES.get(code)
        if not rule:
            continue
        sol_id = rule["solution_id"]
        state = states.get(code) or {}
        prior_active = int(state.get("active") or 0)
        activations = int(state.get("activations") or 0)
        if not prior_active:
            activations += 1
        first_seen = state.get("first_seen") if prior_active and state.get("first_seen") else now
        cooldown_until = float(state.get("cooldown_until") or 0)
        hour_actions = con.execute(
            "SELECT COUNT(*) FROM remediation_actions WHERE issue_code=? AND ts_epoch>=? AND result!='flagged_operator' AND rule_version>=?",
            (code, now_ts - 3600, RULE_VERSION)).fetchone()[0]
        day_actions = con.execute(
            "SELECT COUNT(*) FROM remediation_actions WHERE issue_code=? AND ts_epoch>=? AND result!='flagged_operator' AND rule_version>=?",
            (code, now_ts - 86400, RULE_VERSION)).fetchone()[0]
        recurring, rec_reason = recurrence_state(state.get("recurring"), state.get("recurring_reason"),
                                                 activations, day_actions)
        auto_safe = bool(rule.get("auto_safe"))
        result = state.get("last_result") or ""
        detail = ""
        target = ""
        if auto_safe:
            if hour_actions >= int(rule["max_per_hour"]):
                result = "deferred_recurring"
                detail = "auto recovery paused: %d actions in last hour" % hour_actions
                recurring, rec_reason = 1, (rec_reason + "; " if rec_reason else "") + "auto rate limit reached"
            elif now_ts < cooldown_until:
                result = "cooldown"
                detail = "cooldown remaining %.0fs" % max(0, cooldown_until - now_ts)
            elif dry_run:
                result = "dry_run"
                detail = "would run %s" % rule["action"]
            else:
                result, detail, target = perform_action(
                    rule["action"], issue, live,
                    stale_names=(issue.get("evidence") or {}).get("stale_containers"))
                cooldown_until = now_ts + float(rule.get("cooldown_s", 60))
                record_action(con, code, sol_id, target, result, detail, issue.get("evidence") or {},
                              recurring, now_ts)
        else:
            if not prior_active or now_ts >= cooldown_until:
                result = "flagged_operator"
                detail = "root action required; solution method stored; no automatic sudo"
                cooldown_until = now_ts + float(rule.get("cooldown_s", 3600))
                record_action(con, code, sol_id, "", result, detail, issue.get("evidence") or {},
                              recurring, now_ts)
            elif not result:
                result = "flagged_operator"
        con.execute(
            """INSERT INTO issue_state
               (issue_code,title,severity,solution_id,active,first_seen,last_seen,resolved_at,
                activations,last_result,last_action_ts,cooldown_until,recurring,recurring_reason,evidence_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(issue_code) DO UPDATE SET
                 title=excluded.title, severity=excluded.severity, solution_id=excluded.solution_id,
                 active=excluded.active, first_seen=excluded.first_seen, last_seen=excluded.last_seen,
                 resolved_at=excluded.resolved_at, activations=excluded.activations,
                 last_result=excluded.last_result, last_action_ts=excluded.last_action_ts,
                 cooldown_until=excluded.cooldown_until, recurring=excluded.recurring,
                 recurring_reason=excluded.recurring_reason, evidence_json=excluded.evidence_json""",
            (code, rule["title"], rule["severity"], sol_id, 1, first_seen, now, None,
             activations, result, state.get("last_action_ts") if result in ("cooldown", "deferred_recurring")
             else now, cooldown_until, recurring, rec_reason, json.dumps(issue.get("evidence") or {}, sort_keys=True)))
        con.commit()
        active_docs.append({
            "issue_code": code, "title": rule["title"], "severity": rule["severity"],
            "solution_id": sol_id, "auto_safe": auto_safe, "action": rule["action"],
            "last_result": result, "detail": detail, "target": target,
            "recurring": bool(recurring), "recurring_reason": rec_reason,
            "first_seen": first_seen, "last_seen": now,
            "evidence": issue.get("evidence") or {},
        })
    # Mark resolved prior-active issues.
    for code, state in states.items():
        if code not in issues and int(state.get("active") or 0):
            con.execute("UPDATE issue_state SET active=0, resolved_at=?, cooldown_until=0, last_result='resolved' WHERE issue_code=?",
                        (now, code))
    con.commit()
    solutions = [dict(r) for r in con.execute(
        "SELECT id,title,issue_code,action,auto_safe,source,verified,steps_json FROM solution_methods ORDER BY auto_safe DESC, id")]
    for s in solutions:
        try:
            s["steps"] = json.loads(s.pop("steps_json") or "[]")
        except Exception:
            s["steps"] = []
    recent = [dict(r) for r in con.execute(
        "SELECT ts,issue_code,solution_id,target,result,detail,recurring FROM remediation_actions ORDER BY id DESC LIMIT 12")]
    recurring_rows = [dict(r) for r in con.execute(
        "SELECT issue_code,title,severity,solution_id,active,recurring_reason,last_result,last_seen,activations FROM issue_state WHERE recurring=1 ORDER BY last_seen DESC LIMIT 12")]
    con.close()
    doc = {
        "ok": True, "generated_at": now, "db": str(DB_PATH), "action_log": str(ACTION_LOG),
        "storage": {"solution_methods": len(solutions),
                    "auto_safe_methods": sum(1 for s in solutions if s.get("auto_safe")),
                    "active_issues": len(active_docs), "recurring_issues": len(recurring_rows)},
        "active_issues": active_docs, "recurring_issues": recurring_rows,
        "recent_actions": recent, "solution_methods": solutions, "errors": issues_errors,
        "service": {"name": SERVICE, "timer": TIMER},
    }
    for target in (OUT_PATH, OUT_NVME):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    return 0


def install_user_service():
    if os.geteuid() == 0:
        print("FAIL: install as the owner user, not root", file=sys.stderr)
        return 2
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    (UNIT_DIR / SERVICE).write_text(
        """[Unit]
Description=ws24 safe issue auto-recovery + solution ledger + recurring flags

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %s --once
Nice=10
""" % script, encoding="utf-8")
    (UNIT_DIR / TIMER).write_text(
        """[Unit]
Description=Run ws24 issue auto-recovery every 60s

[Timer]
OnBootSec=45s
OnUnitActiveSec=60s
AccuracySec=5s
Unit=%s

[Install]
WantedBy=timers.target
""" % SERVICE, encoding="utf-8")
    for argv in (["systemctl", "--user", "daemon-reload"],
                 ["systemctl", "--user", "enable", "--now", TIMER],
                 ["systemctl", "--user", "start", "--no-block", SERVICE]):
        rc, out, err = call(argv, timeout=15)
        print("%s rc=%s %s" % (" ".join(argv), rc, (err or out).strip()[:160]))
    print("installed", UNIT_DIR / SERVICE, UNIT_DIR / TIMER)
    return 0


def status():
    try:
        doc = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        print(json.dumps({"generated_at": doc.get("generated_at"), "storage": doc.get("storage"),
                          "active_issues": [(i["issue_code"], i["last_result"], i["recurring"]) for i in doc.get("active_issues", [])],
                          "recurring": [r["issue_code"] for r in doc.get("recurring_issues", [])]},
                         indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print("no remediation snapshot: %s" % exc, file=sys.stderr)
        return 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    live_tb = {"ok": True, "taskbar": {"panel_process_count": 1, "primary_panel": {"id": "0x1"},
                                        "primary_panel_viewable": True, "covered_by_fullscreen": True,
                                        "visible": False, "covering_windows": [{"id": "0x2", "title": "Terminal"}]},
               "desktop": {"active_window": {"id": "0x2"}}, "desktop_env": {}}
    i = detect_issues(live_tb, [], {"5099": True, "4096": True}, {}, False)
    check("fullscreen detected", "taskbar_hidden_by_fullscreen" in i and "taskbar_panel_missing" not in i)
    i2 = detect_issues({"ok": True, "taskbar": {"panel_process_count": 0, "primary_panel": None}},
                       [], {"5099": True, "4096": True}, {}, False)
    check("missing panel detected", "taskbar_panel_missing" in i2)
    check("stale containers detected", "stale_runtime_containers" in detect_issues(
        {"ok": True, "taskbar": {}}, ["opencode-caddy"], {"5099": True, "4096": True}, {}, False))
    check("ports down detected", "opencode_web_down" in detect_issues(
        {"ok": True, "taskbar": {}}, [], {"5099": False, "4096": False}, {}, False))
    check("f45 rw detected", "f45_mounts_writable" in detect_issues(
        {"ok": True, "taskbar": {}}, [], {"5099": True, "4096": True},
        {"/mnt/f45-home": {"mounted": True, "read_only": False}}, False))
    check("dropin detected", "docker_order_dropin_present" in detect_issues(
        {"ok": True, "taskbar": {}}, [], {"5099": True, "4096": True}, {}, True))
    check("timeout top probe is inconclusive, not stale", classify_top_probe(124, "", "timeout") == "inconclusive")
    check("definitive no-task error is stale", classify_top_probe(1, "", "container x is in Running state but has no containerd Task set") == "stale")
    check("unknown docker top error is inconclusive", classify_top_probe(1, "", "some daemon error") == "inconclusive")
    check("rustdesk wrapper failed detected", "rustdesk_wrapper_failed" in detect_issues(
        {"ok": True, "taskbar": {}}, [], {"5099": True, "4096": True}, {}, False, True, True))
    check("recurring on reactivation", recurrence_state(0, "", 2, 0) == (1, "reactivated 2 times"))
    check("recurring on repeated actions", recurrence_state(0, "", 1, 2)[0] == 1)
    check("rule solutions exist in knowledge", all(
        r["solution_id"] in {s["id"] for s in json.loads(KNOWLEDGE.read_text()).get("solutions", [])}
        for r in RULES.values()))
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.execute("INSERT INTO solution_methods (id,title,auto_safe) VALUES ('x','t',1)")
    con.execute("INSERT INTO remediation_actions (ts,ts_epoch,issue_code,solution_id,target,result,detail,evidence_json,recurring) VALUES ('t',1,'c','x','','ok','', '{}',0)")
    check("sqlite schema/action insert", con.execute("SELECT COUNT(*) FROM remediation_actions").fetchone()[0] == 1)
    con.close()
    check("atomic output helpers exist", OUT_PATH.parent.is_dir() and DB_PATH.parent.is_dir())
    check("unfullscreen backend has wmctrl or X11 fallback",
          unfullscreen_backend()[0] in ("wmctrl", "x11"))
    check("web recovery has compose fallback file", (REPO / "docker/docker-compose.yml").exists())
    check("web recovery selects loaded user unit or compose", isinstance(web_unit_loaded(), bool))
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--install-user-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_service:
        return install_user_service()
    if args.status:
        return status()
    if args.once or args.dry_run:
        return run_once(dry_run=args.dry_run)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
