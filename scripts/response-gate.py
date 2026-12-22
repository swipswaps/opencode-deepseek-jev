#!/usr/bin/env python3
"""response-gate.py — enforce the response rules on the latest assistant text.

The checkers existed but nothing ran them on what the operator actually reads.
This extracts the last assistant text from the opencode DB (or reads --text),
runs check-actionable.py and check-command-paths.py --target host, and exits
non-zero on findings. It also runs answer-audit.py --strict --require-telemetry,
so the full evidence contract (measured claim, source, what will fail, plain
language, outstanding items, verification, and a verbatim `$ command` +
timestamp + `exit=<code>` block) is BLOCKING: a reply that does not carry the
contract fails by definition.

  python3 scripts/response-gate.py                 # latest session
  python3 scripts/response-gate.py --session ses_...
  python3 scripts/response-gate.py --text draft.md
  python3 scripts/response-gate.py --self-test

uExit 0 = clean, 1 = findings, 2 = usage/DB error. No secrets are printed:
the JSON findings are reduced to line numbers and reasons.
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile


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
    for c in (
        os.path.join(root, "data", "opencode", "opencode.db"),
        os.path.join(os.environ.get("XDG_DATA_HOME", ""), "opencode", "opencode.db"),
        os.path.join(home, ".local", "share", "opencode", "opencode.db"),
        "/home/node/.local/share/opencode/opencode.db",
        "/home/owner/.local/share/opencode/opencode.db",
    ):
        if c and os.path.isfile(c):
            return c
    return ""


def latest_session(db):
    con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    row = con.execute("select id from session order by time_updated desc limit 1").fetchone()
    return row[0] if row else ""


def latest_text(db, session):
    con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    # The host store is >1 GB. `where p.session_id = ? order by p.time_created`
    # can scan/sort the whole part table when no composite index covers it
    # (observed: the host gate hung in latest_text). Walk insertion order
    # (rowid is the fast path) and filter the session inside the window.
    rows = con.execute(
        "select p.session_id, p.data, m.data from part p "
        "join message m on p.message_id = m.id "
        "order by p.rowid desc limit 2000"
    )
    for sid, pdata, mdata in rows:
        if session and sid != session:
            continue
        try:
            part = json.loads(pdata)
            msg = json.loads(mdata)
        except Exception:
            continue
        if msg.get("role") != "assistant":
            continue
        if part.get("type") == "text" and str(part.get("text") or "").strip():
            return str(part["text"])
    return ""


FENCE = re.compile(r"^\s*```(.*)$")


def paste_findings(text):
    """Evidence fences must be comments; shell fences must parse.

    The 2026-11-26 failure: a `text` fence line `path line 11: ...` was copied
    into bash and hit `syntax error near unexpected token '('`. An octothorpe
    (`#`) is the shell-safe prefix, so `text`/`output` fences may contain only
    comments, and `bash` fences are checked with `bash -n`.
    """
    findings = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = FENCE.match(lines[i])
        if not m:
            i += 1
            continue
        raw = (m.group(1) or "").strip()
        lang = raw.split()[0].lower() if raw else ""
        start = i
        i += 1
        body = []
        while i < len(lines) and not FENCE.match(lines[i]):
            body.append(lines[i])
            i += 1
        i += 1
        if lang in ("text", "output", "log"):
            for j, line in enumerate(body):
                if line.strip() and not line.lstrip().startswith("#"):
                    findings.append({
                        "line": start + 2 + j,
                        "reason": "evidence line is not a # comment in a %s fence" % lang,
                    })
        elif lang in ("bash", "sh", "shell", "zsh", "console"):
            proc = subprocess.Popen(["bash", "-n"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = proc.communicate("\n".join(body) + "\n")
            if proc.returncode != 0:
                findings.append({
                    "line": start + 1,
                    "reason": "shell fence does not parse: " + (err or out).strip()[:140],
                })
    return findings


def run_checker(argv, text_path):
    cmd = [sys.executable] + argv + [text_path]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = proc.communicate()
    return proc.returncode, out, err


def actionable_findings(root, text_path):
    script = os.path.join(root, "scripts", "check-actionable.py")
    if not os.path.isfile(script):
        return [{"line": 0, "text": "checker missing: " + script}], 1
    rc, out, err = run_checker([script, "--json"], text_path)
    try:
        data = json.loads(out)
        return data.get("findings", []), (1 if data.get("findings") else 0)
    except ValueError:
        return [{"line": 0, "text": (out or err).strip()[:200]}], 1


def path_findings(root, text_path):
    script = os.path.join(root, "scripts", "check-command-paths.py")
    if not os.path.isfile(script):
        return [{"line": 0, "path": "checker missing: " + script, "reason": "missing"}], 1
    rc, out, err = run_checker([script, "--target", "host", "--no-exists", "--json"], text_path)
    try:
        data = json.loads(out)
        return data.get("findings", []), (1 if data.get("findings") else 0)
    except ValueError:
        return [{"line": 0, "path": (out or err).strip()[:200], "reason": "unreadable"}], 1


def answer_findings(root, text_path):
    """Blocking evidence-contract check (scripts/answer-audit.py).

    Runs answer-audit.py --strict --require-telemetry: a reply that lacks the
    full contract (measurement, source, what will fail, plain language,
    outstanding items, verification, and a verbatim `$ command` + timestamp +
    `exit=<code>` block) is a failure, not a review note.
    """
    script = os.path.join(root, "scripts", "answer-audit.py")
    if not os.path.isfile(script):
        return [], 0
    rc, out, err = run_checker(
        [script, "--json", "--strict", "--require-telemetry", "--require-deploy", "--text"], text_path)
    try:
        data = json.loads(out)
        return data.get("findings", []), rc
    except ValueError:
        return [{"line": 0, "kind": "unreadable",
                 "reason": (out or err).strip()[:160]}], 1


def gate(text, root):
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix="response-gate-", suffix=".md", dir="/tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        a, a_rc = actionable_findings(root, tmp)
        p, p_rc = path_findings(root, tmp)
        q, q_rc = answer_findings(root, tmp)
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    ps = paste_findings(text)
    for f in a:
        print("# actionable line %s" % f.get("line"))
    for f in p:
        print("# path line %s: %s: %s" % (f.get("line"), f.get("reason"), f.get("path")))
    for f in q:
        print("# answer-audit line %s: %s: %s" % (f.get("line"), f.get("kind"), f.get("reason")))
    for f in ps:
        print("# paste line %s: %s" % (f.get("line"), f.get("reason")))
    print("# response-gate: %d finding(s), %d blocking (answer-audit)" %
          (len(a) + len(p) + len(ps) + len(q), len(q)))
    return 1 if (a_rc or p_rc or ps or q or q_rc) else 0


def self_test():
    root = repo_root()
    fails = 0
    # A bare action bullet with no command is rejected by check-actionable on
    # any host (do not rely on /workspace path detection, which is host-config
    # dependent and false-passes in CI).
    bad = "- Apply the policy.\n\nThe command is omitted.\n"
    good = "- Move the file.\n\n```bash\nmv a b\n```\n"
    for name, text, want in (("bad draft is rejected", bad, 1), ("good draft is clean", good, 0)):
        fd, path = tempfile.mkstemp(prefix="rg-selftest-", suffix=".md", dir="/tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        a, a_rc = actionable_findings(root, path)
        p, p_rc = path_findings(root, path)
        os.unlink(path)
        got = 1 if (a_rc or p_rc) else 0
        if got != want:
            fails += 1
            print("  FAIL %s (got %d, want %d)" % (name, got, want))
        else:
            print("  PASS %s" % name)
    paste_cases = [
        ("evidence fence without # is a finding", "```text\npath line 11: x\n```\n", 1),
        ("evidence fence with # is clean", "```text\n# path line 11: x\n```\n", 0),
        ("bad shell fence is a finding", "```bash\n[blocked (x)]\n```\n", 1),
        ("good shell fence is clean", "```bash\necho ok\n```\n", 0),
    ]
    for name, text, want in paste_cases:
        got = len(paste_findings(text))
        if got != want:
            fails += 1
            print("  FAIL %s (got %d, want %d)" % (name, got, want))
        else:
            print("  PASS %s" % name)
    # The full answer contract is blocking: no contract => failure.
    bad_answer = "The disk is fine.\n"
    good_answer = (
        "Measured 0 failed at 2026-12-11T09:58:54-0500. "
        "In plain terms this is a smoke test. What will fail: nothing. "
        "Outstanding: none; keep the backup. Verify: run `true`; expected exit=0. "
        "Source: https://man7.org/linux/man-pages/man1/true.1.html\n\n"
        "[2026-12-11T09:58:54-0500] $ true\n"
        "[2026-12-11T09:58:54-0500]   exit=0\n"
    )
    for name, text, want_fail in (("non-contract reply blocked", bad_answer, True),
                                  ("contract-complete reply accepted", good_answer, False)):
        fd, path = tempfile.mkstemp(prefix="rg-answer-", suffix=".md", dir="/tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        _q, rc = answer_findings(root, path)
        os.unlink(path)
        got_fail = rc != 0
        if got_fail != want_fail:
            fails += 1
            print("  FAIL %s (rc=%d)" % (name, rc))
        else:
            print("  PASS %s" % name)
    # DB extraction on a minimal fixture.
    tmpdir = tempfile.mkdtemp(prefix="rg-db-", dir="/tmp")
    db = os.path.join(tmpdir, "opencode.db")
    con = sqlite3.connect(db)
    con.execute("create table session (id text, time_updated integer)")
    con.execute("create table message (id text, session_id text, time_created integer, data text)")
    con.execute("create table part (message_id text, session_id text, time_created integer, data text)")
    con.execute("insert into session values ('ses_test', 2)")
    con.execute("insert into message values ('msg_t', 'ses_test', 1, ?)",
                (json.dumps({"role": "assistant"}),))
    con.execute("insert into part values ('msg_t', 'ses_test', 1, ?)",
                (json.dumps({"type": "text", "text": "hello"}),))
    con.commit()
    con.close()
    got = latest_text(db, "ses_test")
    if got == "hello":
        print("  PASS DB text extraction")
    else:
        fails += 1
        print("  FAIL DB text extraction (got %r)" % got)
    try:
        os.unlink(db)
        os.rmdir(tmpdir)
    except OSError:
        pass
    print("self-test: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv):
    text_arg = ""
    db_arg = ""
    session = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--self-test":
            return self_test()
        if a == "--text":
            text_arg = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        elif a == "--db":
            db_arg = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        elif a == "--session":
            session = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        else:
            i += 1
    root = repo_root()
    if text_arg:
        try:
            with open(text_arg, "r", encoding="utf-8") as fh:
                return gate(fh.read(), root)
        except OSError as exc:
            print("error: " + str(exc), file=sys.stderr)
            return 2
    db = resolve_db(db_arg)
    if not db or not os.path.isfile(db):
        print("error: database not found (" + (db or "no candidate") + ")", file=sys.stderr)
        return 2
    if not session:
        session = latest_session(db)
    if not session:
        print("error: no session in " + db, file=sys.stderr)
        return 2
    text = latest_text(db, session)
    if not text:
        print("error: no assistant text part for " + session, file=sys.stderr)
        return 2
    return gate(text, root)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
