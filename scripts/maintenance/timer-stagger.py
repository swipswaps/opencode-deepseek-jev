#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""timer-stagger.py — desynchronize user timers and idle-prioritize heavy samplers.

Triage finding: multiple user timers shared identical OnBootSec/OnUnitActiveSec
cadences and fired together, producing periodic IO/CPU/D-state bursts. This tool
adds per-unit RandomizedDelaySec (jitter) and IOSchedulingClass=idle / Nice=10
to selected heavy oneshot services. It edits only the current user's systemd
unit files and is idempotent.

Usage:
  timer-stagger.py --plan
  timer-stagger.py --apply
  timer-stagger.py --self-test
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

UNIT_DIR = Path.home() / ".config/systemd/user"

TIMER_DELAYS = {
    "desktop-forensics.timer": "17s",
    "topology-collect.timer": "5s",
    "node-net-fleet.timer": "9s",
    "observability-extras.timer": "7s",
    "mesh-soak-report.timer": "13s",
    "lifecycle-watch.timer": "11s",
    "host-autoheal.timer": "8s",
    "recovery-panel.timer": "4s",
    "opencode-tui-watchdog.timer": "4s",
    "opencode-web-health.timer.d/10-fast.conf": "7s",
    "wifi-reconcile.timer": "7s",
    "eero-net-audit.timer": "30s",
    "wan-mtu-audit.timer": "30s",
    "syswatch.timer": "5s",
}

IDLE_SERVICES = {
    "desktop-forensics.service",
    "topology-collect.service",
    "observability-extras.service",
    "node-net-fleet.service",
    "mesh-soak-report.service",
    "wifi-reconcile.service",
    "eero-net-audit.service",
    "wan-mtu-audit.service",
}


def _set_in_section(text, section, key, value):
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "[%s]" % section:
            start = i
            break
    if start is None:
        return text, False
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = i
            break
    for i in range(start + 1, end):
        if lines[i].split("=", 1)[0].strip() == key:
            if lines[i].strip() == "%s=%s" % (key, value):
                return text, False
            lines[i] = "%s=%s" % (key, value)
            return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), True
    lines.insert(start + 1, "%s=%s" % (key, value))
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), True


def _append_under_service(text, key, value):
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "[Service]":
            start = i
            break
    if start is None:
        return text, False
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = i
            break
    for i in range(start + 1, end):
        if lines[i].split("=", 1)[0].strip() == key:
            if lines[i].strip() == "%s=%s" % (key, value):
                return text, False
            lines[i] = "%s=%s" % (key, value)
            return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), True
    lines.insert(start + 1, "%s=%s" % (key, value))
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), True


def plan(unit_dir=UNIT_DIR):
    changes = []
    for rel, delay in sorted(TIMER_DELAYS.items()):
        path = unit_dir / rel
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        after, changed = _set_in_section(before, "Timer", "RandomizedDelaySec", delay)
        if changed:
            changes.append((str(path), "RandomizedDelaySec=%s" % delay))
    for name in sorted(IDLE_SERVICES):
        path = unit_dir / name
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        text = before
        for key, value in (("IOSchedulingClass", "idle"), ("Nice", "10")):
            text, _ = _append_under_service(text, key, value)
        if text != before:
            changes.append((str(path), "IOSchedulingClass=idle/Nice=10"))
    return changes


def apply(unit_dir=UNIT_DIR):
    changes = plan(unit_dir)
    for rel, delay in sorted(TIMER_DELAYS.items()):
        path = unit_dir / rel
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        after, changed = _set_in_section(before, "Timer", "RandomizedDelaySec", delay)
        if changed:
            tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
            tmp.write_text(after, encoding="utf-8")
            os.replace(tmp, path)
    for name in sorted(IDLE_SERVICES):
        path = unit_dir / name
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        text = before
        for key, value in (("IOSchedulingClass", "idle"), ("Nice", "10")):
            text, _ = _append_under_service(text, key, value)
        if text != before:
            tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
    return changes


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    with tempfile.TemporaryDirectory(prefix="timer-stagger.") as td:
        root = Path(td)
        timer = root / "desktop-forensics.timer"
        timer.write_text("[Unit]\nDescription=x\n[Timer]\nOnBootSec=30s\nOnUnitActiveSec=60s\nAccuracySec=5s\n[Install]\nWantedBy=timers.target\n")
        svc = root / "desktop-forensics.service"
        svc.write_text("[Unit]\nDescription=x\n[Service]\nType=oneshot\nNice=10\nExecStart=/bin/true\n")
        before = plan(root)
        check("plan detects timer and service", len(before) == 2)
        after = apply(root)
        text = timer.read_text()
        check("timer gets randomized delay", "RandomizedDelaySec=17s" in text)
        check("service gets idle IO", "IOSchedulingClass=idle" in svc.read_text())
        check("apply is idempotent", apply(root) == [])
        changed, did = _set_in_section("no sections\n", "Timer", "RandomizedDelaySec", "5s")
        check("missing timer section is skipped", did is False and changed == "no sections\n")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--unit-dir", default=str(UNIT_DIR))
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    unit_dir = Path(args.unit_dir)
    if args.apply:
        changes = apply(unit_dir)
        print("applied %d timer/service stagger update(s)" % len(changes))
        for path, change in changes:
            print("  %s: %s" % (path, change))
        return 0
    changes = plan(unit_dir)
    print("planned %d timer/service stagger update(s)" % len(changes))
    for path, change in changes:
        print("  %s: %s" % (path, change))
    return 0


if __name__ == "__main__":
    sys.exit(main())
