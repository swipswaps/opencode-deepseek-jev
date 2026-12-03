#!/usr/bin/env python3
"""recall-sessions.py — Hermes-style keyword recall over opencode sessions.

Usage:
  python3 scripts/recall-sessions.py <keyword> [--limit N]
  python3 scripts/recall-sessions.py duckdns --limit 10

Read-only (sqlite mode=ro). Searches session titles first, then message
bodies, printing id + directory + title + updated time as provenance.
"""
import sqlite3
import sys
import os
import subprocess
from pathlib import Path

MAX_SESSIONS = 40  # bound the message scan; lower(data) LIKE is unbounded (#102)


def resolve_repo() -> Path | None:
    c = Path(__file__).resolve().parent
    while c != c.parent:
        if (c / "opencode.json").is_file() and (c / "docker" / "Dockerfile").is_file():
            return c
        c = c.parent
    return None


def resolve_db() -> str:
    """Canonical store: delegate to scripts/db-path.sh (RULES #102)."""
    if os.environ.get("OPENCODE_DB"):
        return os.environ["OPENCODE_DB"]
    repo = resolve_repo()
    if repo is not None:
        script = repo / "scripts" / "db-path.sh"
        if script.is_file():
            proc = subprocess.Popen(
                ["bash", str(script)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            out, _err = proc.communicate()
            if proc.returncode == 0 and out.strip():
                return out.strip()
    return "/home/owner/.local/share/opencode/opencode.db"


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 2
    kw = argv[1].lower()
    limit = 10
    if "--limit" in argv:
        try:
            limit = int(argv[argv.index("--limit") + 1])
        except (ValueError, IndexError):
            pass
    DB = resolve_db()
    con = sqlite3.connect("file:" + DB + "?mode=ro", uri=True)
    cur = con.cursor()
    print("db:", DB)
    rows = cur.execute(
        "SELECT id, directory, title, time_updated FROM session "
        "WHERE lower(title) LIKE ? ORDER BY time_updated DESC LIMIT ?",
        ("%" + kw + "%", limit),
    ).fetchall()
    print("title-hits:", len(rows))
    for sid, d, t, u in rows:
        print("-", sid, "|", d, "|", (t or "")[:80])
    # Do not scan every message: lower(data) LIKE over the whole (growing) table
    # pushed this 60 s gate to rc=124. Check only the most recently updated
    # sessions, one index lookup each, so the scan is proportional to the window
    # not the DB size (#102).
    pat = "%" + kw + "%"
    keep = [r[0] for r in cur.execute(
        "SELECT id FROM session ORDER BY time_updated DESC LIMIT ?",
        (MAX_SESSIONS,),
    ).fetchall()]
    mrows = []
    for sid in keep:
        n = cur.execute(
            "SELECT COUNT(*) FROM message WHERE session_id=? AND lower(data) LIKE ?",
            (sid, pat),
        ).fetchone()[0]
        if n:
            mrows.append((sid, n))
    mrows.sort(key=lambda x: -x[1])
    mrows = mrows[:limit]
    print("message-hits:", len(mrows))
    for sid, n in mrows:
        meta = cur.execute(
            "SELECT directory, title FROM session WHERE id=?", (sid,)
        ).fetchone()
        d, t = meta if meta else ("?", "?")
        print("-", sid, "msgs=" + str(n), "|", d, "|", (t or "")[:80])
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
