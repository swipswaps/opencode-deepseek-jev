#!/usr/bin/env python3
"""learn-paths.py — mine the session DB for path failures and proven fixes.

This is the missing half of the host/container path rule: the checker can only
flag roots it knows. This miner reads the opencode DB, extracts paths named in
`No such file or directory` / `can't open file` / `command not found`, groups
them by root, and records the container-only roots in
`data/observability/learned-paths.json`. It also keeps a small ledger of
`--self-test`/`RESULT: PASS` commands (the wins) so the next session starts from
what worked, not from prose.

Read-only unless `--write`. No secrets are printed: commands containing a key
or token are skipped. `--self-test` covers extraction/classification offline.

usage:
  python3 scripts/learn-paths.py
  python3 scripts/learn-paths.py --since-days 30 --write
  python3 scripts/learn-paths.py --db /path/opencode.db --json
  python3 scripts/learn-paths.py --self-test
"""

import json
import os
import re
import sqlite3
import sys
import time

CONTAINER_ROOTS = ("/workspace", "/tmp/opencode", "/home/node")
SECRET_MARKERS = ("TS_API_KEY", "Authorization", "Bearer ", "token=", "secret=", "password=")

FAIL_PATTERNS = [
    re.compile(r"No such file or directory:\s*'([^']+)'"),
    re.compile(r"cannot access '([^']+)': No such file"),
    re.compile(r"can't open file '([^']+)'"),
    re.compile(r"([^\s:'\"]+): No such file or directory"),
    re.compile(r"bash: ([^:\s]+): No such file or directory"),
    re.compile(r"command not found: ([^\s'\"]+)"),
]
PATHISH = re.compile(r"^(?:/|~/|\$HOME/)")


def repo_root():
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    while cur != "/":
        if os.path.isfile(os.path.join(cur, "opencode.json")) and \
           os.path.isfile(os.path.join(cur, "docker", "Dockerfile")):
            return cur
        cur = os.path.dirname(cur)
    return os.path.dirname(here)


def resolve_db(arg):
    if arg:
        return arg
    env = os.environ.get("OPENCODE_DB")
    if env:
        return env
    home = os.environ.get("HOME", "")
    root = repo_root()
    cands = [
        os.path.join(root, "data", "opencode", "opencode.db"),
        os.path.join(os.environ.get("XDG_DATA_HOME", ""), "opencode", "opencode.db"),
        os.path.join(home, ".local", "share", "opencode", "opencode.db"),
        "/home/node/.local/share/opencode/opencode.db",
        "/home/owner/.local/share/opencode/opencode.db",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return cands[0]


def classify(path):
    for r in CONTAINER_ROOTS:
        if path == r or path.startswith(r + "/"):
            return r, True
    if path.startswith("/home/owner/"):
        return "/home/owner", False
    if path.startswith("/tmp/"):
        return "/tmp", False
    if path.startswith("/"):
        return "/", False
    return "relative", False


def fileish(path):
    base = os.path.basename(path.rstrip("/"))
    if not base or base.endswith(".sock"):
        return False
    if path.startswith(("/var/run/", "/run/", "/proc/", "/sys/", "/dev/")):
        return False
    if base.startswith(".") and base.count(".") == 1:
        return False  # hidden directory such as .ssh / .cache
    return "." in base or base in ("Makefile", "Dockerfile")


def extract_roots(text):
    return [r for r in CONTAINER_ROOTS
            if re.search(re.escape(r) + r"(?:/|\b)", text)]


def extract_paths(text):
    found = []
    seen = set()
    # Quoted patterns name a file explicitly; the unquoted ones also match
    # capabilities (/var/run/docker.sock) and directories, so require fileish.
    quoted = (FAIL_PATTERNS[0], FAIL_PATTERNS[1], FAIL_PATTERNS[2])
    loose = (FAIL_PATTERNS[3], FAIL_PATTERNS[4], FAIL_PATTERNS[5])
    for pat in FAIL_PATTERNS:
        for m in pat.finditer(text):
            p = re.sub(r"/{2,}", "/", m.group(1).rstrip(".,;:)"))
            if not PATHISH.match(p):
                continue
            if not fileish(p):
                continue
            if p in seen:
                continue
            seen.add(p)
            found.append(p)
    return found


def script_name(command):
    m = re.search(r"([A-Za-z0-9._/-]+\.(?:py|sh|mjs))\b", command or "")
    return os.path.basename(m.group(1)) if m else ""


def mine(db, since_days, progress=False):
    if not os.path.isfile(db):
        print("error: database not found (" + db + ")", file=sys.stderr)
        return None
    con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    since = 0 if not since_days else int(time.time() * 1000) - int(since_days) * 86400000
    paths = {}
    container_hits = set()
    parts = 0
    if progress:
        print("learn-paths: scanning failure parts...", file=sys.stderr, flush=True)
    rows = con.execute(
        "select id, session_id, message_id, time_created, data from part "
        "where (data like '%No such file or directory%' "
        "or data like '%can''t open file%' "
        "or data like '%command not found%') and time_created >= ?",
        (since,),
    )
    for pid, sid, mid, ts, data in rows:
        for r in extract_roots(str(data)):
            container_hits.add(r)
        for p in extract_paths(str(data)):
            rec = paths.setdefault(p, {"path": p, "count": 0, "last_ts": 0, "samples": []})
            rec["count"] += 1
            rec["last_ts"] = max(rec["last_ts"], ts)
            if len(rec["samples"]) < 3:
                rec["samples"].append({"session": sid, "message": mid, "part": pid, "ts": ts})
        parts += 1
        if progress and parts % 50 == 0:
            print("\rlearn-paths: %d parts, %d paths" % (parts, len(paths)),
                  end="", file=sys.stderr, flush=True)
    if progress:
        print("\rlearn-paths: %d parts, %d paths" % (parts, len(paths)),
              file=sys.stderr, flush=True)

    roots = {}
    container = set()
    for p, rec in paths.items():
        root, is_container = classify(p)
        roots[root] = roots.get(root, 0) + rec["count"]
        rec["root"] = root
        rec["container_only"] = is_container
        if is_container:
            container.add(root)
    ordered = sorted(paths.values(), key=lambda r: (-r["count"], r["path"]))

    wins = {}
    if progress:
        print("learn-paths: scanning wins...", file=sys.stderr, flush=True)
    rows = con.execute(
        "select id, session_id, message_id, time_created, data from part "
        "where (data like '%self-test: PASS%' or data like '%RESULT: PASS%') "
        "and time_created >= ? order by time_created desc limit 300",
        (since,),
    )
    for pid, sid, mid, ts, data in rows:
        try:
            d = json.loads(data)
        except Exception:
            continue
        cmd = ""
        state = d.get("state")
        if isinstance(state, dict):
            inp = state.get("input")
            if isinstance(inp, dict):
                cmd = str(inp.get("command") or "")
        if not cmd or any(mark in cmd for mark in SECRET_MARKERS):
            continue
        # The ledger is for portable wins. A command that needs a container
        # root or a heredoc is not pasteable on the host; do not teach it.
        if "\n" in cmd or "<<" in cmd or len(cmd) > 240:
            continue
        if any(r in cmd for r in CONTAINER_ROOTS):
            continue
        name = script_name(cmd)
        if not name or name in wins:
            continue
        wins[name] = {"script": name, "command": cmd[:300], "last_ts": ts,
                      "session": sid, "message": mid, "part": pid}

    return {
        "db": db,
        "since_days": since_days or 0,
        "failure_parts": parts,
        "paths": ordered[:100],
        "roots": roots,
        "container_only_roots": sorted(container | container_hits),
        "wins": sorted(wins.values(), key=lambda w: -w["last_ts"]),
    }


def self_test():
    cases = [
        ("OSError", "python3: can't open file '/workspace/scripts/x.py': [Errno 2] No such file or directory", ["/workspace/scripts/x.py"]),
        ("errno", "error: [Errno 2] No such file or directory: '/tmp/opencode/bad-path.md'", ["/tmp/opencode/bad-path.md"]),
        ("bash", "bash: /home/owner/x.sh: No such file or directory", ["/home/owner/x.sh"]),
    ]
    fails = 0
    for name, text, want in cases:
        got = extract_paths(text)
        if got != want:
            fails += 1
            print("  FAIL %s (got %s)" % (name, got))
        else:
            print("  PASS %s" % name)
    root, cont = classify("/workspace/scripts/x.py")
    if (root, cont) != ("/workspace", True):
        fails += 1
        print("  FAIL classify container root")
    else:
        print("  PASS classify container root")
    root, cont = classify("/home/owner/x.sh")
    if (root, cont) != ("/home/owner", False):
        fails += 1
        print("  FAIL classify host root")
    else:
        print("  PASS classify host root")
    print("self-test: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
    db_arg = ""
    since = 0
    write = False
    as_json = False
    force_progress = False
    quiet = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--db":
            db_arg = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        elif a == "--since-days":
            since = int(argv[i + 1]) if i + 1 < len(argv) else 0
            i += 2
        elif a == "--write":
            write = True
            i += 1
        elif a == "--json":
            as_json = True
            i += 1
        elif a == "--progress":
            force_progress = True
            i += 1
        elif a == "--quiet":
            quiet = True
            i += 1
        else:
            i += 1
    db = resolve_db(db_arg)
    progress = (not quiet) and (force_progress or sys.stderr.isatty())
    if not as_json:
        print("=== learn-paths.py ===", flush=True)
        print("db: " + db, flush=True)
    result = mine(db, since, progress)
    if result is None:
        return 2
    result["generated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    out = os.path.join(repo_root(), "data", "observability", "learned-paths.json")
    if write:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, sort_keys=True)
            fh.write("\n")
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("failure parts: %d, distinct paths: %d" % (result["failure_parts"], len(result["paths"])))
        print("container-only roots: " + (", ".join(result["container_only_roots"]) or "<none>"))
        print("top paths:")
        for r in result["paths"][:10]:
            print("  %5d  %s  [%s]" % (r["count"], r["path"], r["root"]))
        print("wins (last self-test/RESULT PASS commands): %d" % len(result["wins"]))
        for w in result["wins"][:5]:
            print("  %s  %s" % (w["script"], w["command"]))
        if write:
            print("wrote: " + out)
        else:
            print("dry-run; add --write to update " + out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
