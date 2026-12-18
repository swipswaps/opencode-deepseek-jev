#!/usr/bin/env python3
"""check-script-telemetry.py — flag scripts that can stall with zero telemetry.

The 2026-12-09 recover gap: `systemctl start docker` + wait loops ran ~2m14s
printing nothing; docker.service logged nothing, so the operator saw a silent
stall. This flags:
  - for/while/until + sleep loops with no progress/log line nearby;
  - rsync without --info=progress2/--progress and no log nearby;
  - blocking `systemctl start` (no --no-block) with no nearby telemetry;
  - long ops (docker wait, .backup, dd, cp *.db) with no telemetry.

  - a report (`--report FILE`) that has no verbatim evidence block: a line
    `$ <command>`, an ISO timestamp, and an `exit=<code>` line together.

  python3 check-script-telemetry.py FILE
  python3 check-script-telemetry.py --report REPORT.md
  python3 check-script-telemetry.py --self-test
Exit 0 clean, 1 findings, 2 usage.
"""
import re
import sys

LOOP = re.compile(r"^\s*(for|while|until)\b")
SLEEP = re.compile(r"\bsleep\b")
PROGRESS = re.compile(r"\b(printf|echo|log|progress|status|journalctl|docker ps|systemctl show)\b", re.I)
RSYNC = re.compile(r"\brsync\b")
RSYNC_PROG = re.compile(r"--info=progress2|--progress\b")
BLOCKING_START = re.compile(r"\bsystemctl\s+(?:--user\s+)?start\b(?!.*--no-block)")
LONGOP = re.compile(r"(\bdocker wait\b|\.backup\b|\bdd\s|cp\s+[^|]*\.db\b)")
PROSE = re.compile(r"\blog\b.*(\bPASS\b|\brepaired\b)", re.I)
V_CMD = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?\$\s+\S")
V_TS = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
V_EXIT = re.compile(r"\b(?:exit|rc)\s*[=: ]\s*\d+\b", re.I)


def verbatim_block_missing(text):
    """Return '' if text has a `$ cmd` + timestamp + exit block, else the reason."""
    if not any(V_CMD.match(line) for line in text.splitlines()):
        return "no `$ command` line"
    if not V_TS.search(text):
        return "no timestamp (expected ISO like 2026-12-11T09:16:04-0500)"
    if not V_EXIT.search(text):
        return "no exit=<code> line"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if V_CMD.match(line):
            window = "\n".join(lines[max(0, i - 3):i + 61])
            if V_TS.search(window) and V_EXIT.search(window):
                return ""
    return "command, timestamp, and exit are not within one block"


def verbatim_report_findings(lines):
    text = "\n".join(lines)
    reason = verbatim_block_missing(text)
    if not reason:
        return []
    line = 0
    for n, candidate in enumerate(lines, 1):
        if V_CMD.match(candidate):
            line = n
            break
    return [(line, "no_verbatim_block",
             "report lacks a '$ command' + timestamp + exit=<code> block: " + reason)]


def scan(lines):
    findings = []
    n = len(lines)
    for i, line in enumerate(lines):
        lo, hi = max(0, i - 12), min(n, i + 13)
        window = "\n".join(lines[lo:hi])
        if LOOP.match(line) and any(SLEEP.search(lines[j]) for j in range(i, min(n, i + 15))):
            if not PROGRESS.search(window):
                findings.append((i + 1, "silent_wait_loop", "wait/sleep loop without a progress/log line"))
        if RSYNC.search(line) and not RSYNC_PROG.search(line) and not PROGRESS.search(window):
            findings.append((i + 1, "rsync_no_progress", "rsync without progress and no log nearby"))
        if BLOCKING_START.search(line) and not PROGRESS.search(window):
            findings.append((i + 1, "blocking_start", "systemctl start without --no-block and no nearby telemetry"))
        if LONGOP.search(line) and not PROGRESS.search(window):
            findings.append((i + 1, "long_op_no_telemetry", "long operation without nearby telemetry"))
        if PROSE.search(line) and not any("run_verbatim" in lines[j] for j in range(lo, hi)):
            findings.append((i + 1, "prose_state", "state summary in a log line; print the command + raw output (run_verbatim)"))
    return findings


def self_test():
    bad = [
        "while true; do",
        "  sleep 5",
        "done",
        "rsync -a /x /y",
        "systemctl start docker",
    ]
    good = [
        "while true; do",
        '  log "waiting"; sleep 5',
        "done",
        "rsync -a --info=progress2 /x /y",
        "systemctl start --no-block docker",
    ]
    fails = 0
    b = {f[1] for f in scan(bad)}
    for want in ("silent_wait_loop", "rsync_no_progress", "blocking_start"):
        if want not in b:
            print("  FAIL bad missed", want)
            fails += 1
    if scan(good):
        print("  FAIL good produced findings:", scan(good))
        fails += 1

    report_bad = ["Result: PASS, everything fine."]
    report_no_exit = [
        "=== run 2026-12-11T09:16:04-0500 ===",
        "[2026-12-11T09:16:04-0500] $ lsusb -t",
        "  Port 1: uas, 5000M",
    ]
    report_good = [
        "=== run 2026-12-11T09:16:04-0500 ===",
        "[2026-12-11T09:16:04-0500] $ lsusb -t",
        "  Port 1: uas, 5000M",
        "[2026-12-11T09:16:07-0500]   exit=0",
    ]
    if not verbatim_report_findings(report_bad):
        print("  FAIL report_bad should need a verbatim block")
        fails += 1
    if not verbatim_report_findings(report_no_exit):
        print("  FAIL report_no_exit should be flagged (missing exit)")
        fails += 1
    if verbatim_report_findings(report_good):
        print("  FAIL report_good produced findings:", verbatim_report_findings(report_good))
        fails += 1

    print("check-script-telemetry: self-test", "PASS" if fails == 0 else "FAIL")
    return 0 if fails == 0 else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
    if len(argv) == 2 and argv[0] == "--report":
        try:
            lines = open(argv[1], encoding="utf-8", errors="replace").read().splitlines()
        except OSError as exc:
            print("error:", exc, file=sys.stderr)
            return 2
        findings = verbatim_report_findings(lines)
        for line, kind, reason in findings:
            print("# report telemetry line %d: %s: %s" % (line, kind, reason))
        print("# report telemetry: %d finding(s)" % len(findings))
        return 1 if findings else 0
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        lines = open(argv[0], encoding="utf-8", errors="replace").read().splitlines()
    except OSError as exc:
        print("error:", exc, file=sys.stderr)
        return 2
    findings = scan(lines)
    for line, kind, reason in findings:
        print("# telemetry line %d: %s: %s" % (line, kind, reason))
    print("# telemetry: %d finding(s)" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
