#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""llm-operator.py — persistent, allowlisted local console the LLM can drive.

A tiny Unix-socket daemon keeps running across tool calls. The LLM/clients send
fixed, documented commands; each command is executed without a shell, logged to
SQLite, and answered with bounded output. No arbitrary commands or arguments
are accepted.

  python3 scripts/maintenance/llm-operator.py --start
  python3 scripts/maintenance/llm-operator.py --send ping
  python3 scripts/maintenance/llm-operator.py --send help
  python3 scripts/maintenance/llm-operator.py --send status
  python3 scripts/maintenance/llm-operator.py --send soak
  python3 scripts/maintenance/llm-operator.py --send recovery
  python3 scripts/maintenance/llm-operator.py --send eero
  python3 scripts/maintenance/llm-operator.py --send mtu
  python3 scripts/maintenance/llm-operator.py --send history 5
  python3 scripts/maintenance/llm-operator.py --stop
  python3 scripts/maintenance/llm-operator.py --self-test

State: data/observability/llm-operator.{sock,pid,log,db} (all gitignored).
"""

import argparse
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve()
DEFAULT_STATE = REPO / "data/observability"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def paths(state_dir):
    d = Path(state_dir)
    return {"dir": d, "sock": d / "llm-operator.sock", "pid": d / "llm-operator.pid",
            "log": d / "llm-operator.log", "db": d / "llm-operator.db"}


def run(argv, timeout=75, input_text=None):
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env={**os.environ, "LC_ALL": "C"})
        out, err = p.communicate(input=input_text, timeout=timeout)
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try:
                p.kill()
                p.communicate(timeout=5)
            except Exception:
                pass
        return 124, "", str(exc)


def command_table():
    py = sys.executable or "python3"
    return {
        "status": ([py, str(REPO / "scripts/maintenance/node-net-fleet.py"), "--once"], 70),
        "soak": ([py, str(REPO / "scripts/maintenance/mesh-soak-report.py"), "--once"], 70),
        "recovery": (["bash", str(REPO / "scripts/recovery-status.sh"), "--write"], 40),
        "eero": ([py, str(REPO / "scripts/maintenance/eero-net-audit.py"), "--once"], 90),
        "eero-analysis": ([py, str(REPO / "scripts/maintenance/eero-contention-analyze.py"), "--once"], 90),
        "mtu": ([py, str(REPO / "scripts/maintenance/wan-mtu-audit.py"), "--once"], 90),
        "backchannel-plan": ([py, str(REPO / "scripts/maintenance/wifi-backchannel.py"), "--plan"], 20),
        "selftest-node": ([py, str(REPO / "scripts/maintenance/node-net-watchdog.py"), "--self-test"], 40),
        "selftest-backchannel": ([py, str(REPO / "scripts/maintenance/wifi-backchannel.py"), "--self-test"], 30),
        "selftest-soak": ([py, str(REPO / "scripts/maintenance/mesh-soak-report.py"), "--self-test"], 30),
        "tail-e2e": (["tail", "-n", "40", str(REPO / "data/observability/backchannel-e2e.log")], 10),
    }


def init_db(db_path):
    con = sqlite3.connect(str(db_path), timeout=5)
    con.execute("PRAGMA busy_timeout=3000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS ops (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL, command TEXT NOT NULL, args TEXT NOT NULL,
        rc INTEGER NOT NULL, duration_ms INTEGER NOT NULL, output TEXT NOT NULL, pid INTEGER NOT NULL)""")
    con.commit()
    con.close()


def log_op(db_path, command, args, rc, duration_ms, output, pid):
    con = sqlite3.connect(str(db_path), timeout=5)
    con.execute("PRAGMA busy_timeout=3000")
    con.execute("INSERT INTO ops(ts,command,args,rc,duration_ms,output,pid) VALUES(?,?,?,?,?,?,?)",
                (now_iso(), command, json.dumps(args), int(rc), int(duration_ms), output[-12000:], int(pid)))
    con.commit()
    con.close()


def history(db_path, limit=10):
    try:
        limit = max(1, min(50, int(limit)))
    except (TypeError, ValueError):
        limit = 10
    try:
        con = sqlite3.connect(str(db_path), timeout=5)
        rows = con.execute("SELECT ts,command,args,rc,duration_ms,substr(output,1,180) FROM ops ORDER BY id DESC LIMIT ?",
                           (limit,)).fetchall()
        con.close()
    except sqlite3.Error as exc:
        return 1, "history DB error: %s" % exc
    lines = []
    for ts, cmd, args, rc, ms, out in reversed(rows):
        lines.append("%s rc=%s %sms cmd=%s %s :: %s" % (ts, rc, ms, cmd, args, " ".join(out.split())[:140]))
    return 0, "\n".join(lines) or "no history yet"


def dispatch(state_dir, command, args):
    p = paths(state_dir)
    command = (command or "").strip()
    args = [str(a) for a in (args or [])]
    t0 = time.time()
    if command in ("ping", "help", "history", "shutdown"):
        if command == "ping":
            rc, out = 0, json.dumps({"pid": os.getpid(), "ts": now_iso(), "state_dir": str(state_dir),
                                     "socket": str(p["sock"])})
        elif command == "help":
            rc, out = 0, "\n".join(["ping", "history [N]", "shutdown", "status", "soak", "recovery",
                                    "eero", "eero-analysis", "mtu", "backchannel-plan",
                                    "selftest-node", "selftest-backchannel", "selftest-soak", "tail-e2e"])
        elif command == "history":
            rc, out = history(p["db"], args[0] if args else 10)
        else:
            rc, out = 0, "shutdown requested"
    else:
        table = command_table()
        if command not in table:
            rc, out = 2, "unknown command: %s (try help)" % command[:80]
        elif args:
            rc, out = 2, "command %s takes no arguments" % command
        else:
            argv, timeout = table[command]
            rc, o, e = run(argv, timeout=timeout)
            merged = []
            if o.strip():
                merged.append(o.rstrip())
            if e.strip():
                merged.append("[stderr]\n" + e.rstrip())
            out = "\n".join(merged)[-12000:] or "(no output)"
    duration_ms = int((time.time() - t0) * 1000)
    if command not in ("history", "ping", "help", "shutdown"):
        log_op(p["db"], command, args, rc, duration_ms, out, os.getpid())
    elif command == "history":
        log_op(p["db"], command, args, rc, duration_ms, out, os.getpid())
    return {"ok": rc == 0, "rc": rc, "command": command, "args": args,
            "duration_ms": duration_ms, "output": out, "pid": os.getpid(), "ts": now_iso()}


def read_line(sock, limit=65536):
    data = b""
    while b"\n" not in data and len(data) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data.split(b"\n", 1)[0].decode("utf-8", "replace")


def serve(state_dir):
    p = paths(state_dir)
    p["dir"].mkdir(parents=True, exist_ok=True)
    init_db(p["db"])
    try:
        if p["sock"].exists():
            p["sock"].unlink()
    except OSError:
        pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(p["sock"]))
    os.chmod(p["sock"], 0o600)
    server.listen(8)
    server.settimeout(0.5)
    p["pid"].write_text(str(os.getpid()) + "\n", encoding="utf-8")
    stop = {"v": False}

    def _stop(signum, frame):
        stop["v"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    with p["log"].open("a", encoding="utf-8") as lf:
        lf.write("%s serve pid=%s sock=%s\n" % (now_iso(), os.getpid(), p["sock"]))
        lf.flush()
        while not stop["v"]:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(85)
                    line = read_line(conn)
                    req = json.loads(line) if line else {}
                    cmd = str(req.get("cmd") or "")
                    args = req.get("args") or []
                    if cmd == "shutdown":
                        resp = dispatch(state_dir, cmd, args)
                        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                        stop["v"] = True
                        continue
                    resp = dispatch(state_dir, cmd, args)
                    lf.write("%s cmd=%s rc=%s ms=%s\n" % (now_iso(), cmd, resp.get("rc"), resp.get("duration_ms")))
                    lf.flush()
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                except Exception as exc:
                    err = {"ok": False, "rc": 2, "command": "?", "output": "daemon error: %s: %s" % (
                        type(exc).__name__, str(exc)[:200]), "pid": os.getpid(), "ts": now_iso()}
                    try:
                        conn.sendall((json.dumps(err) + "\n").encode("utf-8"))
                    except OSError:
                        pass
    try:
        server.close()
    except OSError:
        pass
    for f in (p["sock"], p["pid"]):
        try:
            if f.exists():
                f.unlink()
        except OSError:
            pass
    return 0


def request(state_dir, cmd, args, timeout=95):
    p = paths(state_dir)
    if not p["sock"].exists():
        return {"ok": False, "rc": 3, "output": "daemon not running (socket missing)"}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(p["sock"]))
            s.sendall((json.dumps({"cmd": cmd, "args": args}) + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data:
                chunk = s.recv(8192)
                if not chunk:
                    break
                data += chunk
            if not data:
                return {"ok": False, "rc": 4, "output": "empty response from daemon"}
            return json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "rc": 4, "output": "socket error: %s: %s" % (type(exc).__name__, str(exc)[:180])}


def start_daemon(state_dir):
    p = paths(state_dir)
    if p["sock"].exists():
        r = request(state_dir, "ping", [], timeout=5)
        if r.get("ok"):
            print(json.dumps({"started": False, "already_running": True, "pid": r.get("pid"),
                              "socket": str(p["sock"])}))
            return 0
    p["dir"].mkdir(parents=True, exist_ok=True)
    logf = p["log"].open("a", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(SCRIPT), "--serve", "--state-dir", str(p["dir"])],
                            stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                            start_new_session=True)
    deadline = time.time() + 6
    while time.time() < deadline:
        if p["sock"].exists():
            r = request(state_dir, "ping", [], timeout=4)
            if r.get("ok"):
                print(json.dumps({"started": True, "pid": r.get("pid"), "socket": str(p["sock"]),
                                  "db": str(p["db"]), "log": str(p["log"])}))
                return 0
        time.sleep(0.2)
    print(json.dumps({"started": False, "error": "daemon did not become ready", "pid": proc.pid}))
    return 1


def stop_daemon(state_dir):
    r = request(state_dir, "shutdown", [], timeout=10)
    deadline = time.time() + 5
    p = paths(state_dir)
    while time.time() < deadline and p["sock"].exists():
        time.sleep(0.1)
    print(json.dumps({"stopped": not p["sock"].exists(), "response": r}))
    return 0 if not p["sock"].exists() else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    with tempfile.TemporaryDirectory(prefix="llm-op.") as td:
        p = paths(td)
        p["dir"].mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "--serve", "--state-dir", td],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 4
            while time.time() < deadline and not p["sock"].exists():
                time.sleep(0.1)
            check("daemon socket ready", p["sock"].exists())
            r = request(td, "ping", [], timeout=5)
            check("ping over live socket", r.get("ok") and r.get("pid") == proc.pid)
            r = request(td, "bogus-command", [], timeout=5)
            check("unknown command rejected", r.get("rc") == 2)
            r = request(td, "help", [], timeout=5)
            check("help lists commands", r.get("ok") and "status" in r.get("output", ""))
            r = request(td, "history", ["5"], timeout=5)
            check("history persists SQLite log", r.get("ok") and r.get("output"))
            r = request(td, "shutdown", [], timeout=5)
            check("shutdown reply", r.get("ok"))
        finally:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--send", nargs="+", metavar="CMD")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.serve:
        return serve(args.state_dir)
    if args.start:
        return start_daemon(args.state_dir)
    if args.stop:
        return stop_daemon(args.state_dir)
    if args.send:
        cmd = args.send[0]
        cargs = args.send[1:]
        r = request(args.state_dir, cmd, cargs)
        if r.get("output"):
            print(r["output"])
        if not r.get("ok"):
            print(json.dumps({k: r.get(k) for k in ("ok", "rc", "command", "pid", "ts")}))
            return int(r.get("rc") or 1)
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
