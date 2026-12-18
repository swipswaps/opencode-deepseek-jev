#!/usr/bin/env python3
"""check-command-portability.py — flag commands that will fail when pasted.

Covers the recurring omissions that the other linters miss:
  - `sudo <user-tool>` (e.g. `sudo maint`) — not on sudo secure_path;
  - cwd-relative `scripts/...` / `maintenance/...` paths in runnable commands;
  - long-running/background commands (setsid, nohup, rsync, dd, mkfs, .backup, &)
    with no nearby verify/progress/status line;
  - command lines with no nearby verification.

  python3 check-command-portability.py FILE
  python3 check-command-portability.py --self-test
Exit 0 clean, 1 findings, 2 usage.
"""
import re
import sys

SUDO_USER_TOOL = re.compile(
    r"\bsudo\s+(?:-\S+\s+)*(maint|opencode-db-move|usb3-verify|firefox-cache-off|"
    r"stop-mothballed-containers|move-opencode-db|lifecycle-watch|syswatch|"
    r"check-invariants|recover|response-gate|host-preflight)\b"
)
REL_SCRIPT = re.compile(r"(?<![\w/$.])(?:\./)?(?:scripts|maintenance)/[A-Za-z0-9_.-]+\.(?:sh|py|mjs)")
ABS_HINT = re.compile(r"(\$REPO|\$SUITE|/home/|/usr/|/mnt/|/etc/|/opt/|/var/)")
LONG = re.compile(r"(\bsetsid\b|\bnohup\b|\brsync\b|\bdd\b|\bmkfs(?:\.\w+)?\b|\.backup\b|&\s*$)")
VERIFY = re.compile(r"\b(verify|verification|progress|watch|status|done|log|expected|rc=|check)\b", re.I)
CMD = re.compile(r"^\s*(sudo|bash|sh|python3|docker|systemctl|mount|umount|rsync|cp|mv|ln|mkfs|git|gh|curl|tee)\b")
FENCE = re.compile(r"^\s*```")


def scan(lines):
    findings = []
    n = len(lines)
    for i, line in enumerate(lines):
        if SUDO_USER_TOOL.search(line):
            findings.append((i + 1, "sudo_secure_path",
                             "sudo cannot see a user-PATH tool; use an absolute path or /usr/local/bin symlink"))
        if REL_SCRIPT.search(line) and not ABS_HINT.search(line):
            findings.append((i + 1, "relative_script_path",
                             "cwd-relative script path; use an absolute or self-locating path"))
        if LONG.search(line):
            lo, hi = max(0, i - 8), min(n, i + 9)
            if not any(VERIFY.search(lines[j]) for j in range(lo, hi)):
                findings.append((i + 1, "long_job_no_progress",
                                 "long/background command without a nearby verify/progress/status line"))
        if CMD.match(line) and not FENCE.match(line):
            lo, hi = max(0, i - 6), min(n, i + 7)
            if not any(VERIFY.search(lines[j]) for j in range(lo, hi)):
                findings.append((i + 1, "command_no_verify",
                                 "command line without a nearby verification line"))
    return findings


def self_test():
    bad = [
        "Run `sudo maint recover`.",
        "Then `scripts/move-opencode-db.sh --copy`.",
        "setsid rsync -a /home/owner/.local/share/opencode/opencode.db /mnt/nvme/opencode-data/ &",
        "docker restart opencode-deepseek-web",
    ]
    good = [
        "sudo /home/owner/Documents/x/repo/scripts/maintenance/maint recover",
        "Verify: `systemctl is-active docker` expected active.",
        "setsid /home/owner/Documents/x/repo/scripts/maintenance/maint recover > /tmp/r.log 2>&1 &",
        "Verify: `opencode-db-move --status` expected RESULT: PASS.",
    ]
    fails = 0
    b = {f[1] for f in scan(bad)}
    for want in ("sudo_secure_path", "relative_script_path", "long_job_no_progress", "command_no_verify"):
        if want not in b:
            print("  FAIL bad missed", want)
            fails += 1
    g = scan(good)
    if g:
        print("  FAIL good produced findings:", g)
        fails += 1
    print("check-command-portability: self-test", "PASS" if fails == 0 else "FAIL")
    return 0 if fails == 0 else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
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
        print("# portability line %d: %s: %s" % (line, kind, reason))
    print("# portability: %d finding(s)" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
