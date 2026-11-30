#!/usr/bin/env python3
"""check-actionable.py — flag actionable bullets that carry no command.

The rule already exists (RULES #88, the `typed-must-be-scripted` skill): a
recommendation the operator can type must come with a runnable path or an
exact command. The placeholder gate only checks the *shape* of commands that
are present; it cannot see advice that omitted the command entirely. This
detector closes that gap.

Input: a markdown/text file, or stdin. Exit 0 = clean, 1 = findings, 2 = usage.
Only list items are checked; prose paragraphs are out of scope by design.
`--self-test` proves the positive and the two negative cases.
"""

import json
import re
import sys

ACTION_VERBS = {
    "add", "apply", "archive", "authorize", "build", "commit", "configure",
    "create", "delete", "disable", "edit", "enable", "ensure", "fix", "ignore",
    "install", "move", "push", "quarantine", "remove", "rename", "restart",
    "revert", "run", "set", "stage", "update", "verify",
}

WORD = re.compile(r"[A-Za-z][A-Za-z-]*")
INLINE_CODE = re.compile(r"`[^`]*`")

BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")
FENCE = re.compile(r"^\s*```")
CMD_LINE = re.compile(
    r"^\s*(?:\./|/|~/|\$HOME|bash\b|sh\b|sudo\b|gh\b|git\b|curl\b|"
    r"tailscale\b|docker\b|python3?\b|npm\b|node\b|mv\b|cp\b|rm\b|mkdir\b|"
    r"chmod\b|systemctl\b|ss\b|ps\b)"
)
PATH_TOKEN = re.compile(r"`((?:\./|/|~/|\$HOME)[^`]*)`")
SCRIPT_CMD = re.compile(r"`[^`]*\.(?:py|sh|mjs)\s+-{1,2}[A-Za-z][^`]*`")
LOOKAHEAD = 8


def has_action(text):
    prose = INLINE_CODE.sub(" ", text)
    return any(word.lower() in ACTION_VERBS for word in WORD.findall(prose))


def command_backed(text):
    return bool(CMD_LINE.match(text) or PATH_TOKEN.search(text) or SCRIPT_CMD.search(text))


def scan(lines):
    findings = []
    in_fence = False
    for i, line in enumerate(lines):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = BULLET.match(line)
        if not m:
            continue
        body = m.group(1)
        if not has_action(body):
            continue
        if command_backed(body):
            continue
        backed = False
        for j in range(i + 1, min(i + 1 + LOOKAHEAD, len(lines))):
            nxt = lines[j]
            if FENCE.match(nxt) or command_backed(nxt):
                backed = True
                break
            bm = BULLET.match(nxt)
            if bm and has_action(bm.group(1)):
                break
        if not backed:
            findings.append((i + 1, body))
    return findings


def report(findings, as_json):
    if as_json:
        print(json.dumps({"findings": [{"line": n, "text": t} for n, t in findings]}))
    else:
        for n, t in findings:
            print("# line %d: actionable prose without a command: %s" % (n, t))
        print("# findings: %d" % len(findings))
    return 1 if findings else 0


def self_test():
    cases = [
        ("bare bullet is a finding", "- Move the file out of the repo.\n", 1),
        ("followed by a fence is fine", "- Move the file.\n\n```bash\nmv a b\n```\n", 0),
        ("inline script path is fine", "- Run `./scripts/x.sh` and paste the output.\n", 0),
        ("inline script with args is fine", "- `check-command-paths.py --self-test`: PASS\n", 0),
        ("inline non-command backtick is not backing", "- Apply the `tag:server` policy.\n", 1),
        ("numbered list is checked", "1. Apply the policy.\n", 1),
        ("paragraph is out of scope", "Move the file out of the repo.\n", 0),
        ("non-action verb is ignored", "- Note that the funnel is off.\n", 0),
        ("code token is not a verb", "- Constraints: no `subprocess.run` (use Popen).\n", 0),
    ]
    fails = 0
    for name, text, want in cases:
        got = len(scan(text.splitlines()))
        if got != want:
            fails += 1
            print("  FAIL %s (got %d, want %d)" % (name, got, want))
        else:
            print("  PASS %s" % name)
    print("self-test: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv):
    as_json = "--json" in argv
    args = [a for a in argv if not a.startswith("--")]
    if "--self-test" in argv:
        return self_test()
    if len(args) > 1:
        print("usage: check-actionable.py [--json] [FILE]", file=sys.stderr)
        return 2
    if args:
        try:
            with open(args[0], "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            print("error: " + str(exc), file=sys.stderr)
            return 2
    else:
        text = sys.stdin.read()
    return report(scan(text.splitlines()), as_json)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
