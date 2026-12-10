#!/usr/bin/env python3
"""documents-id-list.py — list every ~/Documents folder whose name is ONE
alphanumeric token (no spaces; letters/digits/_/-) that is either all digits or
contains both digits and letters. Writes id-folders.txt + .json.
"""
import argparse, json, os, re

NAME_RE = re.compile(r"^[0-9A-Za-z_-]+$")

def qualifies(name):
    if not NAME_RE.match(name):
        return False, ""
    if name.isdigit():
        return True, "digits"
    has_d = re.search(r"\d", name) is not None
    has_a = re.search(r"[A-Za-z]", name) is not None
    if has_d and has_a:
        return True, "alnum"
    return False, ""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--documents", default=os.path.expanduser("~/Documents"))
    ap.add_argument("--repo", default=os.path.expanduser("~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo"))
    args = ap.parse_args()
    obs = os.path.join(args.repo, "data", "observability")
    os.makedirs(obs, exist_ok=True)

    rows = []
    for e in os.scandir(args.documents):
        if not e.is_dir(follow_symlinks=False):
            continue
        ok, pat = qualifies(e.name)
        if not ok:
            continue
        rows.append({
            "name": e.name, "path": e.path, "pattern": pat,
            "has_notes": os.path.isdir(os.path.join(e.path, "notes")),
            "has_repo": os.path.isdir(os.path.join(e.path, "repo")),
            "has_git": any(os.path.isdir(os.path.join(e.path, s)) for s in (".git", "repo/.git", "notes/.git")),
        })
    rows.sort(key=lambda r: r["name"])
    open(os.path.join(obs, "id-folders.txt"), "w").write("\n".join(r["name"] for r in rows) + "\n")
    json.dump(rows, open(os.path.join(obs, "id-folders.json"), "w"), indent=2)
    print("id folders:", len(rows), "| with notes:", sum(r["has_notes"] for r in rows),
          "| with repo:", sum(r["has_repo"] for r in rows), "| git:", sum(r["has_git"] for r in rows))
    for r in rows[:30]:
        print(" ", r["name"], r["pattern"], "notes" if r["has_notes"] else "", "repo" if r["has_repo"] else "")

if __name__ == "__main__":
    main()
