#!/usr/bin/env python3
"""check-command-paths.py — flag command paths that cannot exist on the target.

The 2026-11-26 failure: a host shell was given
`python3 /workspace/scripts/check-actionable.py`. `/workspace` is the
container mount (host: /home/owner/Documents/9e3e.../repo), so the host got
"No such file or directory". Placeholder and presence checkers did not see it:
the path was well-formed and the command was actionable. This checks the
*environment prefix* and, where possible, existence.

Scans fenced code blocks, inline code, and lines that start with a command.
Known roots only (/workspace, /home, /tmp, /opt, /usr/local, /etc, /var, /run,
~/, $HOME/), so API routes and prose are ignored.

usage:
  python3 check-command-paths.py FILE
  python3 check-command-paths.py --forbid-root /workspace FILE
  python3 check-command-paths.py --map /workspace=/host/repo FILE
  python3 check-command-paths.py --self-test

Exit 0 = clean, 1 = findings, 2 = usage. Read-only.
"""

import json
import os
import re
import sys

ROOTS = (
    "/workspace", "/home", "/tmp", "/opt", "/usr/local", "/etc", "/var",
    "/run", "~/", "$HOME/",
)
PATH_RE = re.compile(
    r"(?<![\w.-])("
    r"(?:/workspace|/home|/tmp|/opt|/usr/local|/etc|/var|/run|~|\$HOME)"
    r"(?:/[A-Za-z0-9._@%+-]+)+"
    r")"
)
FENCE = re.compile(r"^\s*```(.*)$")
SHELL_LANG = re.compile(r"^(?:bash|sh|zsh|ksh|dash|shell|console|shell-session|sh-session)$", re.I)
INLINE = re.compile(r"`([^`\n]+)`")
CMD_START = re.compile(
    r"^\s*(?:\./|/|~/|\$HOME|bash\b|sh\b|sudo\b|gh\b|git\b|curl\b|"
    r"tailscale\b|docker\b|python3?\b|npm\b|node\b|mv\b|cp\b|rm\b|mkdir\b|"
    r"chmod\b|systemctl\b|ss\b|ps\b|cd\b)"
)
TRAIL = ".,;:)]}'\""


def repo_root():
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    while cur != "/":
        if os.path.isfile(os.path.join(cur, "opencode.json")) and \
           os.path.isfile(os.path.join(cur, "docker", "Dockerfile")):
            return cur
        cur = os.path.dirname(cur)
    return os.path.dirname(here)


def resolve_learned(arg):
    if arg:
        return arg
    env = os.environ.get("LEARNED_PATHS")
    if env:
        return env
    return os.path.join(repo_root(), "data", "observability", "learned-paths.json")


def load_learned(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    roots = data.get("container_only_roots") if isinstance(data, dict) else None
    return [str(r) for r in roots] if isinstance(roots, list) else []


def forbidden_root(path, roots):
    for root in roots:
        if root and (path == root or path.startswith(root.rstrip("/") + "/")):
            return root
    return ""


def remediation(hit, path):
    # Every explanatory line is a comment, so a full copy-paste is safe. The
    # last line is the runnable command. (The 2026-11-26 paste failed because
    # the hint was prose followed by `F=$(...)`; `create` was run as a command.)
    return [
        "# error: input file is under a container-only root (%s): %s" % (hit, path),
        "# fix: create the fixture on the host, then run the last line",
        "F=$(mktemp /tmp/check-XXXX.md) && printf '%s\\n' '```' 'python3 ./scripts/x.py' '```' > \"$F\" && python3 scripts/check-command-paths.py --target host \"$F\"",
    ]




def expand(path):
    if path.startswith("~/"):
        return os.path.expanduser(path)
    if path.startswith("$HOME/"):
        return os.path.join(os.environ.get("HOME", "/nonexistent"), path[len("$HOME/"):])
    return path


def candidates(text):
    lines = text.splitlines()
    out = []
    in_fence = False
    fence_lang = ""
    seen = set()
    for i, line in enumerate(lines):
        fm = FENCE.match(line)
        if fm:
            if not in_fence:
                in_fence = True
                fence_lang = (fm.group(1) or "").strip().split(" ")[0] if (fm.group(1) or "").strip() else ""
            else:
                in_fence = False
                fence_lang = ""
            continue
        if in_fence and not SHELL_LANG.match(fence_lang):
            continue  # output/evidence fence, not a command block
        if line.lstrip().startswith("#"):
            continue  # shell comment: not executed, so not a command path
        body = line
        if not in_fence:
            if not CMD_START.match(line):
                body = " ".join(INLINE.findall(line))
        if not body.strip():
            continue
        for m in PATH_RE.finditer(body):
            raw = m.group(1).rstrip(TRAIL)
            key = (i + 1, raw)
            if key in seen:
                continue
            seen.add(key)
            out.append(key)
    return out


def check(text, forbid_roots, maps, check_exists=True):
    findings = []
    for line_no, raw in candidates(text):
        if "XXX" in raw:
            continue  # mktemp template, not a literal path
        hit = None
        for pref in forbid_roots:
            if pref and (raw == pref or raw.startswith(pref.rstrip("/") + "/")):
                hit = "forbidden root %s (container-only on a host command)" % pref
                break
        path = raw
        for src, dst in maps:
            if path == src or path.startswith(src.rstrip("/") + "/"):
                path = dst + path[len(src):]
                break
        if hit:
            findings.append({"line": line_no, "path": raw, "reason": hit})
            continue
        if check_exists and not os.path.exists(expand(path)):
            findings.append({"line": line_no, "path": raw, "reason": "does not exist on this host"})
    return findings


def report(findings, as_json):
    if as_json:
        print(json.dumps({"findings": findings}))
    else:
        for f in findings:
            print("# line %d: %s: %s" % (f["line"], f["reason"], f["path"]))
        print("# findings: %d" % len(findings))
    return 1 if findings else 0


def self_test():
    tmp = os.path.join("/tmp", "cmdpaths-selftest-%d" % os.getpid())
    os.makedirs(tmp, exist_ok=True)
    real = os.path.join(tmp, "real.py")
    with open(real, "w", encoding="utf-8") as fh:
        fh.write("# fixture\n")
    cases = [
        ("existing path is clean", "```bash\npython3 %s\n```\n" % real, [], [], True, 0),
        ("missing path is a finding", "```bash\npython3 /tmp/definitely-missing-xyz/no.py\n```\n", [], [], True, 1),
        ("forbidden container root", "```bash\npython3 /workspace/scripts/x.py\n```\n", ["/workspace"], [], False, 1),
        ("mapped container root", "```bash\npython3 /workspace/real.py\n```\n", [], [("/workspace", tmp)], True, 0),
        ("prose path is ignored", "We discussed /tmp/definitely-missing-xyz/no.py earlier.\n", [], [], True, 0),
        ("inline command path is checked", "Run `python3 /tmp/definitely-missing-xyz/no.py` now.\n", [], [], True, 1),
    ]
    fails = 0
    for name, text, forbid, maps, exists, want in cases:
        got = len(check(text, forbid, maps, exists))
        if got != want:
            fails += 1
            print("  FAIL %s (got %d, want %d)" % (name, got, want))
        else:
            print("  PASS %s" % name)
    learned = os.path.join(tmp, "learned.json")
    with open(learned, "w", encoding="utf-8") as fh:
        fh.write('{"container_only_roots": ["/tmp/opencode"]}\n')
    if forbidden_root("/tmp/opencode/x.md", ["/tmp/opencode"]) == "/tmp/opencode":
        print("  PASS forbidden_root matches an input fixture")
    else:
        fails += 1
        print("  FAIL forbidden_root matches an input fixture")
    if load_learned(learned) == ["/tmp/opencode"]:
        print("  PASS learned roots load from JSON")
    else:
        fails += 1
        print("  FAIL learned roots load from JSON")
    lines = remediation("/tmp/opencode", "/tmp/opencode/x.md")
    if lines[0].startswith("#") and lines[1].startswith("#") and lines[2].startswith("F="):
        print("  PASS remediation is paste-safe (comments + command)")
    else:
        fails += 1
        print("  FAIL remediation is paste-safe")
    try:
        os.unlink(real)
        os.unlink(learned)
        os.rmdir(tmp)
    except OSError:
        pass
    print("self-test: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv):
    as_json = "--json" in argv
    forbid = []
    allow = []
    maps = []
    check_exists = True
    target = "host"
    learned_arg = ""
    args = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--self-test":
            return self_test()
        if a == "--no-exists":
            check_exists = False
            i += 1
            continue
        if a == "--target":
            target = argv[i + 1] if i + 1 < len(argv) else "host"
            i += 2
            continue
        if a == "--learned":
            learned_arg = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
            continue
        if a == "--forbid-root":
            forbid.append(argv[i + 1] if i + 1 < len(argv) else "")
            i += 2
            continue
        if a == "--allow-root":
            allow.append(argv[i + 1] if i + 1 < len(argv) else "")
            i += 2
            continue
        if a == "--map":
            pair = argv[i + 1] if i + 1 < len(argv) else ""
            if "=" in pair:
                src, dst = pair.split("=", 1)
                maps.append((src, dst))
            i += 2
            continue
        if a.startswith("--"):
            i += 1
            continue
        args.append(a)
        i += 1
    if len(args) > 1:
        print("usage: check-command-paths.py [--json] [--no-exists] "
              "[--target host|container] [--learned FILE] "
              "[--forbid-root P] [--allow-root P] [--map FROM=TO] [FILE]",
              file=sys.stderr)
        return 2
    if target == "host":
        for root in load_learned(resolve_learned(learned_arg)):
            if root and root not in allow:
                forbid.append(root)
    if args:
        hit = forbidden_root(args[0], forbid)
        if hit:
            for line in remediation(hit, args[0]):
                print(line, file=sys.stderr)
            return 2
        try:
            with open(args[0], "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            print("error: " + str(exc), file=sys.stderr)
            return 2
    else:
        text = sys.stdin.read()
    return report(check(text, forbid, maps, check_exists), as_json)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
