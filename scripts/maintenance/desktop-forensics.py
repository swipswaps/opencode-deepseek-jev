#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""desktop-forensics.py — SQLite timeline of desktop/window/process state.

Records periodic snapshots (active window, open windows, TTY sessions, relevant
processes with cwd/TTY/CPU/args) and explicit recovery/incident events into
data/observability/desktop-forensics.db, so "what was open where/when and what
crashed how" is answerable after a TUI/desktop incident.

Usage:
  python3 scripts/maintenance/desktop-forensics.py --snapshot
  python3 scripts/maintenance/desktop-forensics.py --event recovery --note "..."
  python3 scripts/maintenance/desktop-forensics.py --report
  python3 scripts/maintenance/desktop-forensics.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DB = REPO / "data/observability/desktop-forensics.db"
MAX_SNAPSHOTS = 10000
SECRET_RE = re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*|\s+)(\S+)")


def say(msg):
    print("[desktop-forensics] " + msg, flush=True)


def run(argv, timeout=10, env=None):
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def redact(text):
    return SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + "***", str(text or ""))[:500]


def session_env():
    env = dict(os.environ)
    try:
        raw = Path("/proc/61772/environ").read_bytes()
    except OSError:
        raw = b""
    for pair in raw.split(b"\0"):
        if b"=" not in pair:
            continue
        key, val = pair.split(b"=", 1)
        key = key.decode("utf-8", "replace")
        if key in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
            env[key] = val.decode("utf-8", "replace")
    env.setdefault("DISPLAY", ":0")
    env.setdefault("XAUTHORITY", "/run/lightdm/owner/xauthority")
    return env


def connect(db_path):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=5)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA journal_size_limit=67108864")
    con.execute("PRAGMA wal_autocheckpoint=1000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            host TEXT, user TEXT, display TEXT,
            active_window TEXT, windows_json TEXT, ttys_json TEXT,
            processes_json TEXT, cursor_json TEXT, note TEXT
        );
        CREATE INDEX IF NOT EXISTS snapshots_ts_idx ON snapshots(ts DESC);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            kind TEXT NOT NULL,
            pid INTEGER, ppid INTEGER, user TEXT, tty TEXT, cwd TEXT, exe TEXT,
            args TEXT, window_title TEXT, note TEXT, details_json TEXT
        );
        CREATE INDEX IF NOT EXISTS events_ts_idx ON events(ts DESC);
        """
    )
    return con


def active_window(env):
    rc, out, err = run(["xdotool", "getactivewindow", "getwindowname"], timeout=3, env=env)
    if rc == 0 and out.strip():
        return out.strip().splitlines()[0][:300]
    rc, out, err = run(["wmctrl", "-lx"], timeout=4, env=env)
    if rc == 0 and out.strip():
        return out.strip().splitlines()[0][:300]
    return ""


def window_list(env):
    rc, out, err = run(["wmctrl", "-lx"], timeout=4, env=env)
    return [line.strip()[:300] for line in out.splitlines()] if rc == 0 else []


def tty_sessions():
    rc, out, err = run(["who"], timeout=4)
    if rc != 0:
        return []
    return [line.strip()[:200] for line in out.splitlines()]


def proc_ticks(pid):
    try:
        fields = Path("/proc/%d/stat" % pid).read_text().split()
        return int(fields[13]) + int(fields[14])
    except (OSError, ValueError, IndexError):
        return None


def recent_cpu_percent(pids, interval=0.5):
    before = {}
    for pid in pids:
        val = proc_ticks(pid)
        if val is not None:
            before[pid] = val
    time.sleep(interval)
    hz = os.sysconf("SC_CLK_TCK")
    out = {}
    for pid, first in before.items():
        second = proc_ticks(pid)
        if second is not None:
            out[pid] = round((second - first) / float(hz) / interval * 100.0, 1)
    return out


def process_rows(limit=250):
    rc, out, err = run(["ps", "-eo", "pid=,ppid=,user=,stat=,pcpu=,etime=,tty=,args="], timeout=6)
    if rc != 0:
        return []
    base = []
    for line in out.splitlines():
        parts = line.strip().split(None, 7)
        if len(parts) != 8:
            continue
        pid, ppid, user, stat, pcpu, etime, tty, args = parts
        if user not in ("owner", "root"):
            continue
        try:
            pid_i = int(pid)
        except ValueError:
            continue
        base.append((pid_i, int(ppid), user, stat, float(pcpu), etime, tty, args))
    recent = recent_cpu_percent([r[0] for r in base], interval=0.5)
    rows = []
    for pid_i, ppid, user, stat, pcpu, etime, tty, args in base:
        cwd = ""
        try:
            cwd = os.readlink("/proc/%d/cwd" % pid_i)
        except OSError:
            pass
        rows.append({
            "pid": pid_i, "ppid": ppid, "user": user, "stat": stat,
            "cpu_lifetime": pcpu, "cpu_recent": recent.get(pid_i, 0.0),
            "pcpu": recent.get(pid_i, 0.0),
            "etime": etime, "tty": tty, "cwd": cwd, "args": redact(args),
        })
    rows.sort(key=lambda r: (-r["cpu_recent"], r["pid"]))
    return rows[:limit]


def cursor_state(env):
    rc, out, err = run(["xdotool", "getmouselocation", "--shell"], timeout=3, env=env)
    loc = out.strip().replace("\n", " ") if rc == 0 else ""
    rc2, out2, err2 = run(["xinput", "query-state", "4"], timeout=3, env=env)
    buttons = []
    if rc2 == 0:
        for line in out2.splitlines():
            line = line.strip()
            if line.startswith("button["):
                buttons.append(line)
    return {"mouse": loc[:200], "buttons": buttons}


def snapshot(con, note="", env=None):
    env = env or session_env()
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    windows = window_list(env)
    procs = process_rows()
    cur = cursor_state(env)
    active = active_window(env)
    con.execute(
        "INSERT INTO snapshots(ts,host,user,display,active_window,windows_json,ttys_json,processes_json,cursor_json,note) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (ts, os.uname().nodename, os.uname().nodename and os.environ.get("USER", "owner"),
         env.get("DISPLAY", ""), active, json.dumps(windows), json.dumps(tty_sessions()),
         json.dumps(procs), json.dumps(cur), note[:300]),
    )
    con.commit()
    con.execute("DELETE FROM snapshots WHERE id NOT IN (SELECT id FROM snapshots ORDER BY id DESC LIMIT ?)",
                (MAX_SNAPSHOTS,))
    con.commit()
    return {"ts": ts, "active_window": active, "windows": len(windows), "processes": len(procs)}


def event(con, kind, note="", env=None):
    env = env or session_env()
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    con.execute(
        "INSERT INTO events(ts,kind,pid,ppid,user,tty,cwd,exe,args,window_title,note,details_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (ts, kind[:80], os.getpid(), os.getppid(), os.environ.get("USER", "owner"),
         "", "", sys.executable, redact(" ".join(sys.argv)), active_window(env),
         note[:1000], json.dumps({"display": env.get("DISPLAY", ""), "host": os.uname().nodename})),
    )
    con.commit()
    return {"ts": ts, "kind": kind, "note": note}


def report(con, limit=20, json_out=False):
    snaps = con.execute(
        "SELECT id,ts,active_window,windows_json,ttys_json,processes_json,cursor_json,note "
        "FROM snapshots ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    events = con.execute(
        "SELECT id,ts,kind,note,window_title FROM events ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    out = {"snapshots": [], "events": []}
    for row in snaps:
        id_, ts, active, windows, ttys, procs, cursor, note = row
        try:
            procs_d = json.loads(procs or "[]")
        except ValueError:
            procs_d = []
        interesting = [p for p in procs_d if any(k in (p.get("args") or "") for k in ("opencode", "terminal", "import ", "db-ops", "harden-mesh", "recover-opencode")) or "terminal" in (p.get("args") or "")]
        out["snapshots"].append({
            "id": id_, "ts": ts, "active_window": active, "note": note,
            "windows": len(json.loads(windows or "[]")),
            "ttys": json.loads(ttys or "[]"),
            "interesting_processes": interesting[:12],
            "cursor": json.loads(cursor or "{}"),
        })
    for row in events:
        out["events"].append({"id": row[0], "ts": row[1], "kind": row[2], "note": row[3], "window": row[4]})
    if json_out:
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        for s in out["snapshots"]:
            say("%s active=%s windows=%d note=%s" % (s["ts"], s["active_window"][:100], s["windows"], s["note"]))
            for p in s["interesting_processes"][:6]:
                say("  pid=%s stat=%s cpu_recent=%s%% cpu_lifetime=%s%% tty=%s cwd=%s args=%s" % (
                    p.get("pid"), p.get("stat"), p.get("cpu_recent"), p.get("cpu_lifetime"),
                    p.get("tty"), p.get("cwd"), p.get("args", "")[:120]))
        for e in out["events"]:
            say("EVENT %s %s: %s" % (e["ts"], e["kind"], e["note"]))
    return out


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    import tempfile
    with tempfile.TemporaryDirectory(prefix="desktop-forensics-selftest.") as tmp:
        con = connect(Path(tmp) / "forensics.db")
        snap = snapshot(con, note="selftest")
        ev = event(con, "selftest", "selftest note")
        rep = report(con, limit=5, json_out=True)
        check("snapshot written", snap["ts"] and rep["snapshots"])
        check("event written", ev["kind"] == "selftest" and rep["events"])
        check("secret redaction", "secret123" not in redact("password=secret123"))
        con.close()
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--event", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    con = connect(args.db)
    try:
        if args.event:
            result = event(con, args.event, args.note)
            print(json.dumps(result, sort_keys=True) if args.json else "[desktop-forensics] event %s %s" % (result["ts"], args.event))
            return 0
        if args.report:
            report(con, args.limit, args.json)
            return 0
        result = snapshot(con, args.note)
        print(json.dumps(result, sort_keys=True) if args.json else "[desktop-forensics] snapshot %s active=%s windows=%d processes=%d" % (
            result["ts"], result["active_window"][:100], result["windows"], result["processes"]))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
