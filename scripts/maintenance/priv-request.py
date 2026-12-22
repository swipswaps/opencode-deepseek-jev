#!/usr/bin/env python3
"""priv-request.py - enqueue an allowlisted privileged action and wait for it.

The root agent (priv-agent.py, started by ws24-priv-agent.path) performs the
work. This client never calls sudo: no password prompt is shown to the user.

Usage:
  priv-request.py backchannel_status
  priv-request.py failover_apply --arg primary_iface=wlp5s0 --timeout 600
  priv-request.py nmcli_disconnect --arg device=wlp5s0 --json

Exit status mirrors the action's exit code (124 on wait timeout, 2 on error).
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_STATE = Path("/var/lib/ws24")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def make_id(prefix=""):
    raw = "%s%d-%d" % (prefix, time.time_ns(), os.getpid())
    return raw[:64]


def build_doc(action, pairs, timeout):
    args = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not KEY_RE.match(key):
            raise ValueError("--arg expects key=value with a lowercase key: %r" % pair)
        args[key] = value
    doc = {"action": action, "args": args, "requested_by": "owner", "requested_at": int(time.time())}
    if timeout:
        doc["timeout"] = int(timeout)
    return doc


def write_request(requests_dir, rid, doc):
    requests_dir = Path(requests_dir)
    temp = requests_dir / (".%s.tmp.%d" % (rid, os.getpid()))
    temp.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temp, 0o644)
    os.replace(temp, requests_dir / (rid + ".json"))


def wait_result(results_dir, rid, wait_timeout):
    path = Path(results_dir) / (rid + ".json")
    deadline = time.time() + wait_timeout
    while time.time() < deadline:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.1)
                continue
        time.sleep(0.2)
    return None


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?")
    parser.add_argument("--arg", action="append", default=[])
    parser.add_argument("--timeout", type=int, default=0)
    parser.add_argument("--wait-timeout", type=int, default=0)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--id", default="")
    parser.add_argument("--no-wait", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.action:
        parser.error("action is required")
    try:
        doc = build_doc(args.action, args.arg, args.timeout)
    except ValueError as exc:
        print("[priv-request] %s" % exc, file=sys.stderr)
        return 2
    rid = args.id or make_id()
    if not ID_RE.match(rid):
        print("[priv-request] invalid id", file=sys.stderr)
        return 2
    requests = Path(args.state_dir) / "requests"
    results = Path(args.state_dir) / "results"
    if not requests.is_dir():
        print("[priv-request] agent not installed: %s missing (run the one-time install)" % requests,
              file=sys.stderr)
        return 2
    write_request(requests, rid, doc)
    if args.no_wait:
        print(rid)
        return 0
    wait_timeout = args.wait_timeout or (int(doc.get("timeout") or 120) + 60)
    result = wait_result(results, rid, wait_timeout)
    if result is None:
        try:
            (requests / (rid + ".json")).unlink()
        except OSError:
            pass
        print("[priv-request] timed out waiting for %s after %ss" % (rid, wait_timeout), file=sys.stderr)
        return 124
    if args.as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        if result.get("out"):
            sys.stdout.write(result["out"])
        if result.get("err"):
            sys.stderr.write(result["err"])
    return int(result.get("rc") or 0)


def self_test():
    import tempfile
    failures = []

    def check(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    doc = build_doc("failover_apply", ["primary_iface=wlp5s0"], 600)
    check("build doc", doc["action"] == "failover_apply" and doc["args"]["primary_iface"] == "wlp5s0"
          and doc["timeout"] == 600)
    try:
        build_doc("x", ["Primary=Iface"], 0)
        check("reject bad key", False)
    except ValueError:
        check("reject bad key", True)
    with tempfile.TemporaryDirectory() as temp:
        requests = Path(temp) / "requests"
        results = Path(temp) / "results"
        requests.mkdir()
        results.mkdir()
        rid = make_id("t-")
        write_request(requests, rid, doc)
        check("request written", (requests / (rid + ".json")).is_file())
        (results / (rid + ".json")).write_text(json.dumps({"rc": 0, "out": "ok\n", "err": ""}),
                                               encoding="utf-8")
        result = wait_result(results, rid, 5)
        check("result read", result is not None and result["rc"] == 0)
        check("timeout path", wait_result(results, "missing-id", 0.5) is None)
    print("priv-request: self-test %s" % ("PASS" if not failures else "FAIL %d" % len(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
