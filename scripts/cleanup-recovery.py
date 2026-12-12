#!/usr/bin/env python3
"""cleanup-recovery.py — augment the Docker inventory with (a) rebuild recovery
map from project Dockerfiles/compose, (b) repo hygiene findings for the known
banned constructs, (c) word-cloud data. Consumes fast `find`/`rg` outputs so it
never walks the whole ~/Documents tree. No docker/subprocess calls.
"""
import argparse, json, os, re, sqlite3
from collections import Counter, defaultdict

RULES = [
    ("set -e", "remove `set -e`; use explicit checks (RULES.md)"),
    ("2>/dev/null", "do not suppress stderr; branch on exit status and surface the error"),
    ("subprocess.run", "avoid subprocess in scripts; use the approved runner pattern"),
    ("exit 1", "fail-closed but prefer explicit, documented failures (RULES.md)"),
    ("sed", "use python3, then awk, then grep/find instead of sed (RULES.md #7)"),
]
STOP = set("the a an and or to of in on for with from by is are be this that it as at we you i not no yes do does did can could should would will just like get got make made use used using new old run runs running into out up down over under again also more less than then so if else when how why what which who whom whose all any some none each every per via vs ok okay pls please thanks thank etc eg ie".split())

def uuid_of(path):
    m = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16})/", path + "/")
    return m.group(1) if m else None

def parse_compose(path):
    refs = []
    try:
        txt = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return refs
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("image:"):
            refs.append(s.split(":", 1)[1].strip().strip('"').strip("'"))
    return refs

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inventory", required=True)
    ap.add_argument("--buildfiles", required=True)
    ap.add_argument("--hygiene-dir", required=True)
    ap.add_argument("--db", default=os.path.expanduser("~/.local/share/opencode/opencode.db"))
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    inv = json.load(open(args.inventory, encoding="utf-8"))
    buildfiles = [l.strip() for l in open(args.buildfiles, encoding="utf-8", errors="replace") if l.strip()]
    projects = defaultdict(lambda: {"dockerfiles": [], "compose": [], "buildfiles": 0})
    tag_map = {}
    for bf in buildfiles:
        uid = uuid_of(bf) or "?"
        projects[uid]["buildfiles"] += 1
        low = os.path.basename(bf).lower()
        if low == "dockerfile" or low.startswith("dockerfile."):
            projects[uid]["dockerfiles"].append(bf)
        elif "compose" in low and low.endswith((".yml", ".yaml")):
            projects[uid]["compose"].append(bf)
            for ref in parse_compose(bf):
                tag_map.setdefault(ref, {"compose": bf, "project": uid})

    for img in inv.get("images", []):
        ref = img.get("ref", "")
        rec = None
        if ref and ref != "<none>:<none>":
            hit = tag_map.get(ref) or tag_map.get(ref.split(":")[0] + ":latest")
            if hit:
                p = projects[hit["project"]]
                rec = {"via": "compose build / Dockerfile" if (p["dockerfiles"] or p["compose"]) else "pull",
                       "project": hit["project"], "compose": hit["compose"]}
            elif not img.get("dangling"):
                rec = {"via": "pull (registry; no local source tag match)", "project": None, "compose": None}
        else:
            rec = {"via": "rebuild from any project with a Dockerfile (dangling layer has no tag)", "project": None, "compose": None}
        img["recovery"] = rec

    # hygiene files: hyg-1.txt .. hyg-5.txt matching RULES order
    findings = defaultdict(lambda: {"counts": Counter(), "examples": []})
    totals = Counter()
    for i, (rule, fix) in enumerate(RULES, 1):
        path = os.path.join(args.hygiene_dir, "hyg-%d.txt" % i)
        try:
            lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        for line in lines:
            m = re.match(r"^(.+?):(\d+):(.*)$", line)
            if not m:
                continue
            fpath, lno, text = m.group(1), int(m.group(2)), m.group(3).strip()
            uid = uuid_of(fpath) or "?"
            findings[uid]["counts"][rule] += 1
            totals[rule] += 1
            if len(findings[uid]["examples"]) < 6:
                findings[uid]["examples"].append({"file": fpath, "line": lno, "rule": rule, "text": text[:160]})

    inv["recovery"] = tag_map
    inv["projects"] = [
        {"uuid": uid, "buildfiles": p["buildfiles"], "dockerfiles": p["dockerfiles"][:10],
         "compose": p["compose"][:10], "hygiene": dict(findings[uid]["counts"]) if uid in findings else {},
         "examples": findings[uid]["examples"] if uid in findings else []}
        for uid, p in projects.items()
    ]
    inv["projects"].sort(key=lambda x: (-sum(x["hygiene"].values()), -x["buildfiles"]))
    inv["hygiene_totals"] = dict(totals)
    inv["findings"] = [
        {"repo": uid, "counts": dict(findings[uid]["counts"]), "examples": findings[uid]["examples"],
         "fixes": {r: f for r, f in RULES}}
        for uid in findings
    ]
    inv["findings"].sort(key=lambda x: -sum(x["counts"].values()))

    words = Counter()
    for img in inv.get("images", []):
        ref = img.get("ref", "")
        if ref and ref != "<none>:<none>":
            name = ref.split(":")[0].split("/")[-1]
            if name:
                words[name] += max(1, int((img.get("size_bytes") or 0) / 1e8))
    for uid, p in projects.items():
        words["proj:" + uid[:8]] += p["buildfiles"] * 2
    for rule, n in totals.items():
        words["rule:" + rule] += n
    try:
        con = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
        for (title,) in con.execute("SELECT title FROM session WHERE title IS NOT NULL LIMIT 800"):
            for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", (title or "").lower()):
                if w not in STOP:
                    words[w] += 1
        con.close()
    except Exception as e:
        inv["session_words_error"] = str(e)
    inv["wordcloud"] = [{"text": t, "weight": w} for t, w in words.most_common(140)]

    s = inv.setdefault("summary", {})
    s["projects_with_buildfiles"] = sum(1 for p in projects.values() if p["buildfiles"])
    s["recovery_mapped_images"] = sum(1 for i in inv.get("images", []) if i.get("recovery") and i["recovery"].get("project"))
    s["hygiene_total_hits"] = sum(totals.values())
    s["hygiene_repos"] = len(findings)

    json.dump(inv, open(args.out, "w", encoding="utf-8"), indent=2)
    open(args.out, "a").write("\n")
    print("wrote", args.out)
    print("projects_with_buildfiles=%d mapped_images=%d hygiene_hits=%d repos=%d" % (
        s["projects_with_buildfiles"], s["recovery_mapped_images"], s["hygiene_total_hits"], s["hygiene_repos"]))
    print("hygiene_totals=", dict(totals))

if __name__ == "__main__":
    main()
