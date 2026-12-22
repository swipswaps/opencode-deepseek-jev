#!/usr/bin/env python3
"""check-autonomy.py - no interactive privilege in autonomous paths.

Fails when a script that runs unattended (timers, dashboard, e2e) asks a human
for a password or triggers a polkit/sudo dialog:
  * getpass
  * sudo without -n
  * pkexec
  * nmcli writes outside the root agent

Privileged work must go through priv-agent.py (root-owned systemd .path unit).

Usage:
  python3 scripts/check-autonomy.py --check
  python3 scripts/check-autonomy.py --self-test
"""

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

AUTONOMOUS = (
    "scripts/maintenance/backchannel-e2e.py",
    "scripts/maintenance/backchannel-failover.py",
    "scripts/maintenance/priv-request.py",
    "scripts/maintenance/network-request-apply.py",
    "scripts/maintenance/issue-autorecover.py",
    "scripts/maintenance/host-autoheal.py",
    "scripts/maintenance/observability-cycle.py",
)

PASSWORD_RE = re.compile(r"\bgetpass\b")
SUDO_ARGV_RE = re.compile(r'"sudo"')
SUDO_CMD_RE = re.compile(r"\bsudo\s+(-\S+|[A-Za-z0-9_./])")
PKEXEC_RE = re.compile(r"\bpkexec\b")
NM_WRITE_RE = re.compile(
    r"\bnmcli\b.*\b(connection\s+(up|modify|add|delete|down)|device\s+(connect|disconnect)|networking\s+(on|off))\b")
DOC_RE = re.compile(r'"""(?:.|\n)*?"""|\'\'\'(?:.|\n)*?\'\'\'')


def code_lines(text):
    for number, line in enumerate(DOC_RE.sub("", text).splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        yield number, line


def sudo_needs_password(line):
    if SUDO_ARGV_RE.search(line):
        return '"-n"' not in line and "--non-interactive" not in line
    match = SUDO_CMD_RE.search(line)
    if not match:
        return False
    rest = line[match.start():]
    return "-n" not in rest.split("#")[0] and "--non-interactive" not in rest


def scan_text(text):
    findings = []
    for number, line in code_lines(text):
        if PASSWORD_RE.search(line):
            findings.append((number, "getpass (interactive password)", line.strip()[:100]))
        if sudo_needs_password(line):
            findings.append((number, "sudo without -n", line.strip()[:100]))
        if PKEXEC_RE.search(line):
            findings.append((number, "pkexec (polkit elevation)", line.strip()[:100]))
        if NM_WRITE_RE.search(line):
            findings.append((number, "nmcli write outside the root agent", line.strip()[:100]))
    return findings


def check():
    failures = 0
    for relative in AUTONOMOUS:
        path = REPO / relative
        if not path.is_file():
            continue
        findings = scan_text(path.read_text(encoding="utf-8", errors="replace"))
        if findings:
            failures += len(findings)
            print("FAIL %s" % relative)
            for number, reason, snippet in findings[:8]:
                print("  %s:%s %s | %s" % (relative, number, reason, snippet))
        else:
            print("PASS %s" % relative)
    for path in sorted((REPO / "scripts").rglob("*.py")):
        if "archive" in path.parts or path.name == "check-autonomy.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in code_lines(text):
            if PKEXEC_RE.search(line):
                failures += 1
                print("FAIL %s:%s pkexec outside an install path" % (path.relative_to(REPO), number))
    print("check-autonomy: %s" % ("PASS" if not failures else "FAIL %d finding(s)" % failures))
    return 0 if not failures else 1


def self_test():
    failures = []

    def check_case(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    good = "import subprocess\nsubprocess.Popen(['sudo', '-n', 'true'])\n# getpass in a comment is fine\n"
    check_case("sudo -n allowed", scan_text(good) == [])
    check_case("getpass flagged", any("getpass" in f[1] for f in scan_text("import getpass\ngetpass.getpass('x')\n")))
    check_case("sudo -S flagged", any("sudo" in f[1] for f in scan_text("cmd = 'sudo -S true'\n")))
    check_case("pkexec flagged", any("pkexec" in f[1] for f in scan_text("cmd = 'pkexec true'\n")))
    check_case("nmcli write flagged", any("nmcli" in f[1] for f in scan_text("cmd = 'nmcli device disconnect wlan0'\n")))
    check_case("docstring ignored", scan_text('"""run sudo without a password"""\nx = 1\n') == [])
    check_case("descriptive sudo ignored", scan_text('say("owner home under sudo")\n') == [])
    check_case("autonomous list non-empty", len(AUTONOMOUS) >= 4)
    print("check-autonomy: self-test %s" % ("PASS" if not failures else "FAIL %d" % len(failures)))
    return 0 if not failures else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    return check()


if __name__ == "__main__":
    sys.exit(main())
