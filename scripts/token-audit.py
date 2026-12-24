#!/usr/bin/env python3
"""token-audit.py — why is token use high? Per-session, per-part attribution.

Read-only audit of data/opencode/opencode.db (session token columns +
message/part breakdown), the always-listed skill descriptions, and the
RTK history totals. Separates billed input from cache reads, and retained
history (parts bytes) from one-turn spikes.

Usage:
  python3 scripts/token-audit.py [--db PATH] [--session ID] [--top N]
                                 [--budget TOKENS] [--json] [--self-test]

Exit: 0 target session within budget, 2 target session over budget,
      1 usage/IO error.
"""
import argparse
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO / "data" / "opencode" / "opencode.db"
DEFAULT_RT = REPO / "data" / "observability" / "rtk" / "history.db"


def approx_tokens(text):
    return max(0, len(text) // 4)


def skill_overhead(global_dir, repo_dir):
    seen = {}
    for root in (Path(global_dir), Path(repo_dir)):
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            name = skill_md.parent.name
            try:
                text = skill_md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            desc = ""
            for line in text.splitlines()[:20]:
                if line.startswith("description:"):
                    desc = line.split(":", 1)[1].strip()
                    break
            if name not in seen:
                seen[name] = {"name": name, "desc_chars": len(desc),
                              "desc_tokens_approx": approx_tokens(desc),
                              "bytes": len(text.encode("utf-8", errors="replace"))}
    total = sum(v["desc_tokens_approx"] for v in seen.values())
    obsidian = sum(v["desc_tokens_approx"] for v in seen.values()
                   if v["name"].startswith("obsidian") or v["name"] in ("json-canvas", "defuddle", "knap"))
    return {"skills_listed": len(seen), "description_tokens_approx": total,
            "obsidian_description_tokens_approx": obsidian,
            "top": sorted(seen.values(), key=lambda v: -v["desc_tokens_approx"])[:5]}


def rtk_totals(rtk_db):
    p = Path(rtk_db)
    if not p.is_file():
        return {"available": False}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), "
                "COALESCE(SUM(output_tokens),0), COALESCE(SUM(saved_tokens),0) "
                "FROM commands").fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {"available": False, "error": str(exc)[:160]}
    return {"available": True, "commands": row[0], "input_tokens_est": row[1],
            "output_tokens_est": row[2], "saved_tokens_est": row[3]}


def session_row(con, sid):
    row = con.execute(
        "SELECT id, title, tokens_input, tokens_output, tokens_reasoning, "
        "tokens_cache_read, tokens_cache_write, cost, time_created, time_updated "
        "FROM session WHERE id=?", (sid,)).fetchone()
    if not row:
        return None
    keys = ("id", "title", "input", "output", "reasoning", "cache_read",
            "cache_write", "cost", "time_created", "time_updated")
    return dict(zip(keys, row))


def part_breakdown(con, sid, top_n=10):
    agg = Counter()
    cnt = Counter()
    largest = []
    total = 0
    for (data,) in con.execute("SELECT data FROM part WHERE session_id=?", (sid,)):
        size = len(data or "")
        total += size
        kind = "?"
        try:
            d = json.loads(data)
            kind = str(d.get("type") or "?")
            if kind == "tool":
                kind = "tool:" + str(d.get("tool") or "?")
        except (ValueError, TypeError):
            pass
        agg[kind] += size
        cnt[kind] += 1
        largest.append((size, kind, (data or "")[:160].replace("\n", " ")))
    largest.sort(reverse=True)
    return {"part_bytes_total": total,
            "by_kind": [{"kind": k, "count": cnt[k], "bytes": agg[k]} for k, _ in agg.most_common()],
            "largest": [{"bytes": s, "kind": k, "preview": p} for s, k, p in largest[:top_n]]}


def build_report(db_path, session_id, top_n, budget, skill_global, skill_repo, rtk_db):
    con = sqlite3.connect("file:%s?mode=ro" % Path(db_path), uri=True, timeout=10)
    try:
        if session_id:
            target = session_row(con, session_id)
            if target is None:
                raise SystemExit("session not found: %s" % session_id)
        else:
            row = con.execute(
                "SELECT id FROM session ORDER BY time_updated DESC LIMIT 1").fetchone()
            if not row:
                raise SystemExit("no sessions in %s" % db_path)
            target = session_row(con, row[0])
        top = []
        for (sid,) in con.execute(
                "SELECT id FROM session ORDER BY tokens_input DESC LIMIT ?", (top_n,)):
            s = session_row(con, sid)
            if s:
                top.append(s)
        parts = part_breakdown(con, target["id"])
    finally:
        con.close()
    over = int(target["input"]) > int(budget)
    return {
        "db": str(db_path),
        "budget_input_tokens": int(budget),
        "target": target,
        "target_over_budget": over,
        "target_ratio": round(float(target["input"]) / float(budget), 2) if budget else None,
        "top_sessions_by_input": top,
        "parts": parts,
        "skill_list_overhead": skill_overhead(skill_global, skill_repo),
        "rtk": rtk_totals(rtk_db),
        "verdict": "FAIL" if over else "PASS",
    }


def print_text(rep):
    t = rep["target"]
    print("=== token-audit ===")
    print("db: %s" % rep["db"])
    print("target_session: %s" % t["id"])
    print("title: %s" % (t["title"] or "")[:90])
    print("input=%s output=%s reasoning=%s cache_read=%s cache_write=%s cost_usd=%.4f" % (
        t["input"], t["output"], t["reasoning"], t["cache_read"], t["cache_write"], float(t["cost"] or 0)))
    print("budget_input=%s ratio=%s verdict=%s" % (
        rep["budget_input_tokens"], rep["target_ratio"], rep["verdict"]))
    print("note: cache_read is cumulative re-sent history (charged at cache rate, still context);")
    print("      input is uncached input tokens. Long sessions re-send retained parts every turn.")
    print("--- parts retained in target session ---")
    print("total_part_bytes=%s" % rep["parts"]["part_bytes_total"])
    for row in rep["parts"]["by_kind"][:10]:
        print("  %-18s count=%-5s bytes=%d (~%d tok)" % (
            row["kind"], row["count"], row["bytes"], row["bytes"] // 4))
    print("largest parts:")
    for row in rep["parts"]["largest"][:5]:
        print("  bytes=%d kind=%s preview=%s" % (row["bytes"], row["kind"], row["preview"][:120]))
    sk = rep["skill_list_overhead"]
    print("--- skill list overhead (approximate, charged every turn if uncached) ---")
    print("skills_listed=%d description_tokens≈%d obsidian_description_tokens≈%d" % (
        sk["skills_listed"], sk["description_tokens_approx"], sk["obsidian_description_tokens_approx"]))
    for row in sk["top"]:
        print("  %-24s desc_tokens≈%d file_bytes=%d" % (row["name"], row["desc_tokens_approx"], row["bytes"]))
    rt = rep["rtk"]
    print("--- RTK history (bash-output estimate: bytes/4, NOT billed tokens) ---")
    if rt.get("available"):
        print("commands=%s input_est=%s output_est=%s saved_est=%s" % (
            rt["commands"], rt["input_tokens_est"], rt["output_tokens_est"], rt["saved_tokens_est"]))
    else:
        print("available=false %s" % rt.get("error", ""))
    print("--- top sessions by input ---")
    for s in rep["top_sessions_by_input"]:
        print("  %s in=%s cacheR=%s %s" % (s["id"], s["input"], s["cache_read"], (s["title"] or "")[:50]))
    if rep["target_over_budget"]:
        print("guidance: STOP prompting %s; hand off (./scripts/session-guard.sh --handoff) "
              "and continue in a fresh session. Never --fork/--continue an over-budget session." % t["id"])


def self_test():
    fails = []

    def check(name, cond):
        print("%s %s" % ("PASS" if cond else "FAIL", name))
        if not cond:
            fails.append(name)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = root / "opencode.db"
        con = sqlite3.connect(str(db))
        con.executescript(
            "CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, cost REAL, "
            "tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER, "
            "tokens_cache_read INTEGER, tokens_cache_write INTEGER, "
            "time_created INTEGER, time_updated INTEGER);"
            "CREATE TABLE part (id TEXT PRIMARY KEY, session_id TEXT, message_id TEXT, "
            "time_created INTEGER, time_updated INTEGER, data TEXT);"
            "INSERT INTO session VALUES ('s_small','small',0.01,1000,100,10,5000,0,1,2);"
            "INSERT INTO session VALUES ('s_big','big',1.50,250000,9000,1000,9000000,0,1,3);"
        )
        con.execute("INSERT INTO part VALUES ('p1','s_big','m1',1,1,?)",
                    (json.dumps({"type": "tool", "tool": "bash", "state": {"output": "x" * 4000}}),))
        con.execute("INSERT INTO part VALUES ('p2','s_big','m2',2,2,?)",
                    (json.dumps({"type": "text", "text": "hello"}),))
        con.commit()
        con.close()
        gdir = root / "skills"
        (gdir / "obsidian-cli").mkdir(parents=True)
        (gdir / "obsidian-cli" / "SKILL.md").write_text(
            "---\nname: obsidian-cli\ndescription: Interact with vaults.\n---\nbody\n", encoding="utf-8")
        rep_big = build_report(db, "s_big", 2, 200000, gdir, root / "none", root / "no.db")
        check("over-budget session verdict FAIL", rep_big["verdict"] == "FAIL" and rep_big["target_over_budget"])
        check("under-budget session verdict PASS",
              build_report(db, "s_small", 2, 200000, gdir, root / "none", root / "no.db")["verdict"] == "PASS")
        check("part breakdown counts tool:bash bytes",
              any(r["kind"] == "tool:bash" and r["bytes"] > 4000 for r in rep_big["parts"]["by_kind"]))
        check("skill overhead counts obsidian description",
              rep_big["skill_list_overhead"]["obsidian_description_tokens_approx"] > 0)
        check("top sessions ordered by input",
              rep_big["top_sessions_by_input"][0]["id"] == "s_big")
    print("result: %s" % ("PASS" if not fails else "FAIL (%d)" % len(fails)))
    return 2 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--session", default="")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--budget", type=int,
                    default=int(os.environ.get("CONTEXT_BUDGET", "200000") or 200000))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    skill_global = os.environ.get("OPENCODE_SKILL_DIR", str(Path.home() / ".config" / "opencode" / "skills"))
    rep = build_report(args.db, args.session or None, max(1, args.top), args.budget,
                       skill_global, str(REPO / ".opencode" / "skills"), str(DEFAULT_RT))
    if args.json:
        print(json.dumps(rep, indent=1, sort_keys=True))
    else:
        print_text(rep)
    return 2 if rep["target_over_budget"] else 0


if __name__ == "__main__":
    sys.exit(main())
