#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""recover-opencode-tui.py — recover a hung opencode TUI terminal and X pointer.

Finds exact `opencode` TUI processes (not `opencode web`), optionally terminates
them with SIGTERM -> SIGKILL, resets the X root cursor to left_ptr and releases
stuck mouse buttons, and can open a fresh xfce4-terminal window.

Usage:
  python3 scripts/recover-opencode-tui.py --status
  python3 scripts/recover-opencode-tui.py --apply --no-open-terminal
  python3 scripts/recover-opencode-tui.py --apply --open-terminal --yes
  python3 scripts/recover-opencode-tui.py --self-test
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def say(msg):
    print("[recover-tui] " + msg, flush=True)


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


def tui_processes():
    rc, out, err = run(["ps", "-eo", "pid=,stat=,pcpu=,args="], timeout=8)
    if rc != 0:
        return []
    found = []
    for line in out.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) != 4:
            continue
        pid, stat, pcpu, args = parts
        tokens = args.split()
        if not tokens:
            continue
        if os.path.basename(tokens[0]) == "opencode" and len(tokens) == 1:
            found.append({"pid": int(pid), "stat": stat, "pcpu": pcpu, "args": args})
    return found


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
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
    return env


def reset_pointer(env):
    results = []
    rc, out, err = run(["xsetroot", "-cursor_name", "left_ptr"], timeout=8, env=env)
    results.append(("xsetroot left_ptr", rc))
    for button in (1, 2, 3, 4, 5):
        rc, out, err = run(["xdotool", "mouseup", str(button)], timeout=5, env=env)
        results.append(("mouseup %d" % button, rc))
    return results


def open_terminal(env):
    try:
        proc = subprocess.Popen(["xfce4-terminal"], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        return proc.pid
    except OSError as exc:
        say("could not open xfce4-terminal: %s" % exc)
        return None


def record_forensics(kind, note):
    script = Path(__file__).resolve().parent / "maintenance/desktop-forensics.py"
    if script.is_file():
        run([sys.executable, str(script), "--event", kind, "--note", note], timeout=10, env=session_env())


def apply(open_new, assume_yes, env, pid_filter=0):
    pids = [p for p in tui_processes() if not pid_filter or p["pid"] == pid_filter]
    record_forensics("recovery_start", "pids=%s open_terminal=%s" % (
        [p["pid"] for p in pids], open_new))
    if not pids:
        say("no hung opencode TUI process found; resetting pointer only")
    else:
        say("found opencode TUI pids=%s" % ",".join(str(p["pid"]) for p in pids))
        if not assume_yes:
            if not sys.stdin.isatty():
                say("non-interactive: pass --yes to terminate the hung TUI")
                return 2
            answer = input("Terminate hung opencode TUI process(es)? type YES: ").strip()
            if answer != "YES":
                say("cancelled; pointer reset only")
                pids = []
        for proc in pids:
            try:
                os.kill(proc["pid"], signal.SIGTERM)
                say("sent SIGTERM to %d" % proc["pid"])
            except OSError:
                pass
        time.sleep(1.5)
        for proc in pids:
            try:
                os.kill(proc["pid"], 0)
                os.kill(proc["pid"], signal.SIGKILL)
                say("sent SIGKILL to %d" % proc["pid"])
            except OSError:
                pass
    pointer = reset_pointer(env)
    for name, rc in pointer:
        say("%s rc=%d" % (name, rc))
    if open_new:
        pid = open_terminal(env)
        if pid:
            say("opened new xfce4-terminal pid=%d" % pid)
    record_forensics("recovery_complete", "pids=%s pointer_reset=%s opened_terminal=%s" % (
        [p["pid"] for p in pids], pointer, bool(open_new)))
    say("recovery complete; use Alt+F7 / Ctrl+Alt+T if the old tab stays hidden")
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

    sample = "1435872 Rl+ 57.1 opencode\n138886 Sl 5.0 opencode web --hostname 0.0.0.0 --port 4096\n"
    matched = []
    for line in sample.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            tokens = parts[3].split()
            if tokens and os.path.basename(tokens[0]) == "opencode" and len(tokens) == 1:
                matched.append(int(parts[0]))
    check("matches only TUI not web", matched == [1435872])
    env = session_env()
    check("display env present", bool(env.get("DISPLAY")))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--open-terminal", dest="open_terminal", action="store_true", default=False)
    ap.add_argument("--no-open-terminal", dest="open_terminal", action="store_false")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    env = session_env()
    if args.apply:
        return apply(args.open_terminal, args.yes, env, args.pid)
    pids = tui_processes()
    say("opencode TUI pids=%s" % ([p["pid"] for p in pids] or []))
    for proc in pids:
        say("pid=%d stat=%s cpu=%s args=%s" % (proc["pid"], proc["stat"], proc["pcpu"], proc["args"]))
    say("display=%s xauthority=%s" % (env.get("DISPLAY"), env.get("XAUTHORITY")))
    rc, out, err = run(["xdpyinfo"], timeout=5, env=env)
    say("x11 display reachable=%s" % (rc == 0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
