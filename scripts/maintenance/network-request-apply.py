#!/usr/bin/env python3
"""network-request-apply.py - forward a dashboard network request to the agent.

The /app Network hero cannot run privileged commands from its container. It
writes one allowlisted request JSON to data/observability/network-request.json
(validated by dashboard.mjs). This host-side applier re-validates that request
against scripts/network-actions.json, forwards it to the root request agent
(priv-request -> ws24-priv-agent), and records the agent result in
data/observability/network-request-result.json. The request file is removed
after every attempt so one bad request cannot wedge the queue.

A systemd USER path unit installed by scripts/network-request-install.sh runs
this on each request change. No sudo and no password prompt are involved; the
root agent executes only its own allowlisted argv templates and appends a
ledger row for every action.

Usage:
  python3 scripts/maintenance/network-request-apply.py --once
  python3 scripts/maintenance/network-request-apply.py --status
  python3 scripts/maintenance/network-request-apply.py --dry-run
  python3 scripts/maintenance/network-request-apply.py --self-test

Exit 0 nothing to do or the action succeeded, 1 the action failed,
2 the request was rejected. --once always writes a result for a request.
"""

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ACTIONS_PATH = REPO / "scripts" / "network-actions.json"
DATA_DIR = REPO / "data" / "observability"
REQUEST_PATH = DATA_DIR / "network-request.json"
RESULT_PATH = DATA_DIR / "network-request-result.json"
MAX_REQUEST_BYTES = 16384
STALE_SECONDS = 900
ARG_PATTERNS = {
    "iface": re.compile(r"^[A-Za-z0-9_.-]{1,32}$"),
    "profile": re.compile(r"^[A-Za-z0-9_. -]{0,64}$"),
}
SECRET_RE = re.compile(
    r"(?i)(password|passwd|token|secret|api[_-]?key|authorization|bearer|psk)"
    r"(\s*[=:]\s*|\s+)(\S+)")


def now_iso(epoch=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def say(msg):
    print("[network-apply] " + msg, flush=True)


def load_actions(path=ACTIONS_PATH):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return doc if isinstance(doc, list) else []


def validate(doc, actions):
    """Re-check the dashboard request; returns (action, args) or raises."""
    if not isinstance(doc, dict):
        raise ValueError("request must be a JSON object")
    action = next((a for a in actions if a.get("id") == doc.get("action")), None)
    if action is None:
        raise ValueError("action is not allowlisted")
    if str(doc.get("confirm") or "") != action.get("id"):
        raise ValueError("typed confirmation mismatch")
    raw = doc.get("args")
    raw = raw if isinstance(raw, dict) else {}
    spec = action.get("args") or {}
    unknown = sorted(set(raw) - set(spec))
    if unknown:
        raise ValueError("unknown args: %s" % ",".join(unknown))
    args = {}
    for key, item in spec.items():
        value = "" if raw.get(key) is None else str(raw.get(key)).strip()
        if not value:
            if item.get("required"):
                raise ValueError("missing required arg: %s" % key)
            continue
        pattern = ARG_PATTERNS.get(item.get("kind"))
        if pattern is None or not pattern.match(value):
            raise ValueError("invalid %s" % key)
        args[key] = value
    return action, args


def client_path():
    found = shutil.which("priv-request")
    if found:
        return found
    return str(REPO / "scripts" / "maintenance" / "priv-request.py")


def plan_argv(action, args, client=None):
    argv = [client or client_path(), str(action.get("agent_action") or action.get("id"))]
    for key in sorted(args):
        argv += ["--arg", "%s=%s" % (key, args[key])]
    argv += ["--json", "--wait-timeout", str(int(action.get("timeout_s") or 120) + 120)]
    return argv


def read_request(path=REQUEST_PATH):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("request is not a regular file")
        if info.st_size > MAX_REQUEST_BYTES:
            raise ValueError("request too large")
        data = os.read(fd, MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_REQUEST_BYTES:
        raise ValueError("request too large")
    return json.loads(data.decode("utf-8"))


def write_json_atomic(path, doc, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".%s.tmp.%d" % (path.name, os.getpid()))
    temp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temp, mode)
    os.replace(temp, path)


def redact(text, limit=8000):
    cleaned = SECRET_RE.sub(r"\1\2***", str(text or ""))
    return cleaned[-limit:]


def execute(argv, timeout):
    env = dict(os.environ)
    env.setdefault("PATH", "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out or "", err or ""


def process_request(request_path=REQUEST_PATH, result_path=RESULT_PATH,
                    actions=None, execute_request=True, client=None, timeout=None):
    """Consume one request file. Returns the result dict, or None if absent."""
    request_path = Path(request_path)
    if not request_path.exists():
        return None
    actions = actions if actions is not None else load_actions()
    started = time.time()
    doc = {}
    try:
        age = started - request_path.stat().st_mtime
        if age > STALE_SECONDS:
            raise ValueError("stale request (%.0fs old)" % age)
        doc = read_request(request_path)
        action, args = validate(doc, actions)
        argv = plan_argv(action, args, client=client)
        if execute_request:
            rc, out, err = execute(argv, timeout or (int(action.get("timeout_s") or 120) + 180))
        else:
            rc, out, err = 0, json.dumps({"dry_run": True, "argv": argv}), ""
        result = {
            "id": doc.get("id"), "action": action.get("id"),
            "agent_action": action.get("agent_action"),
            "args": args, "rc": rc, "out": redact(out), "err": redact(err),
            "started": now_iso(started), "finished": now_iso(),
            "duration_s": round(time.time() - started, 3),
            "requested_by": str(doc.get("requested_by") or "")[:64],
            "reversible": action.get("reversible") or "",
            "ledger": "ws24-priv-agent ledger row per executed action",
        }
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        result = {
            "id": doc.get("id") if isinstance(doc, dict) else None,
            "action": doc.get("action") if isinstance(doc, dict) else None,
            "rc": 2, "out": "", "err": str(exc)[:400],
            "started": now_iso(started), "finished": now_iso(),
            "duration_s": round(time.time() - started, 3),
            "rejected": True,
        }
    write_json_atomic(result_path, result)
    try:
        request_path.unlink()
    except OSError:
        pass
    return result


def status(request_path=REQUEST_PATH, result_path=RESULT_PATH):
    def read(path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    print(json.dumps({"request": read(request_path), "result": read(result_path),
                      "request_path": str(request_path),
                      "result_path": str(result_path)}, indent=2, sort_keys=True))
    return 0


def self_test():
    failures = []

    def check(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    def rejects(name, fn, *args):
        try:
            fn(*args)
        except ValueError:
            check(name, True)
            return
        check(name, False)

    actions = load_actions()
    check("action spec loads", len(actions) >= 6
          and any(a.get("id") == "noop" for a in actions))
    action, args = validate({"action": "noop", "confirm": "noop", "args": {}}, actions)
    check("valid noop request", action.get("id") == "noop" and args == {})
    rejects("reject unknown action", validate,
            {"action": "shell", "confirm": "shell", "args": {}}, actions)
    rejects("reject missing confirmation", validate,
            {"action": "noop", "args": {}}, actions)
    rejects("reject unknown arg", validate,
            {"action": "nmcli_connect", "confirm": "nmcli_connect",
             "args": {"device": "wlp5s0", "x": "y"}}, actions)
    rejects("reject shell in iface", validate,
            {"action": "nmcli_connect", "confirm": "nmcli_connect",
             "args": {"device": "x; id"}}, actions)
    rejects("reject missing required arg", validate,
            {"action": "nmcli_connect", "confirm": "nmcli_connect", "args": {}}, actions)
    fo = next(a for a in actions if a.get("id") == "failover_apply")
    argv = plan_argv(fo, {"primary_iface": "wlp5s0"}, client="/usr/local/bin/priv-request")
    check("argv maps to the agent action",
          argv[:2] == ["/usr/local/bin/priv-request", "failover_apply"]
          and "primary_iface=wlp5s0" in argv and "--json" in argv)
    with tempfile.TemporaryDirectory() as temp:
        req = Path(temp) / "network-request.json"
        res = Path(temp) / "network-request-result.json"
        write_json_atomic(req, {"id": "t1", "action": "noop", "confirm": "noop", "args": {}},
                          mode=0o600)
        out = process_request(req, res, actions=actions, execute_request=False)
        check("dry-run request consumed",
              out is not None and out.get("rc") == 0 and not req.exists()
              and "dry_run" in (out.get("out") or ""))
        check("result written", res.is_file()
              and json.loads(res.read_text(encoding="utf-8")).get("id") == "t1")
        write_json_atomic(req, {"id": "t2", "action": "nmcli_connect",
                                "confirm": "nmcli_connect", "args": {"device": "x; id"}})
        out = process_request(req, res, actions=actions, execute_request=False)
        check("invalid request rejected and removed",
              out is not None and out.get("rc") == 2 and out.get("rejected") is True
              and not req.exists())
        old = time.time() - STALE_SECONDS - 10
        write_json_atomic(req, {"id": "t3", "action": "noop", "confirm": "noop", "args": {}})
        os.utime(req, (old, old))
        out = process_request(req, res, actions=actions, execute_request=False)
        check("stale request rejected", out is not None and "stale" in (out.get("err") or ""))
        check("absent request is a no-op", process_request(req, res, actions=actions) is None)
    print("network-request-apply: self-test %s"
          % ("PASS" if not failures else "FAIL %d" % len(failures)))
    return 0 if not failures else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--request", default=str(REQUEST_PATH))
    parser.add_argument("--result", default=str(RESULT_PATH))
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.status:
        return status(args.request, args.result)
    result = process_request(args.request, args.result, execute_request=not args.dry_run)
    if result is None:
        say("no request pending")
        return 0
    say("action=%s rc=%s duration_s=%s" % (result.get("action"), result.get("rc"),
                                           result.get("duration_s")))
    if result.get("err"):
        say("err: " + str(result.get("err"))[:240])
    return 0 if result.get("rc") == 0 else (2 if result.get("rejected") else 1)


if __name__ == "__main__":
    sys.exit(main())
