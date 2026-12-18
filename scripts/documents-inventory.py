#!/usr/bin/env python3
"""documents-inventory.py — classify ~/Documents folders by the operator's rule
and attribute the AI service by scanning the local notes text (not the folder
name, which is only an id/hash).

Include when either:
  (a) name with dashes removed is >8 chars hex/digits AND it has /notes or /repo; or
  (b) it contains a git repository.

No network, no browser, no subprocess.
"""
import argparse, json, os, re
from collections import Counter

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SERVICES = {
    "chatgpt": r"chatgpt\.com|chat\.openai\.com|openai\.com|chatgpt",
    "claude": r"claude\.ai|anthropic|\bclaude\b",
    "deepseek": r"chat\.deepseek\.com|deepseek\.com|deepseek",
    "kimi": r"kimi\.ai|kimi\.com|moonshot",
    "gemini": r"gemini\.google\.com|bard\.google\.com|gemini",
    "copilot": r"copilot\.microsoft\.com|\bcopilot\b",
    "grok": r"grok\.com|\bgrok\b",
    "perplexity": r"perplexity\.ai|perplexity",
    "qwen": r"chat\.qwen|qwen",
    "mistral": r"chat\.mistral\.ai|mistral",
}
SERVICE_RE = {k: re.compile(v, re.I) for k, v in SERVICES.items()}

def id_like(name):
    s = name.replace("-", "")
    if len(s) <= 8:
        return False, ""
    if s.isdigit():
        return True, "decimal"
    if re.fullmatch(r"[0-9a-fA-F]+", s):
        return True, "hex%d" % len(s)
    if UUID_RE.match(name.lower()):
        return True, "uuid"
    return False, ""

def has_git(path):
    return any(os.path.isdir(os.path.join(path, s)) for s in (".git", "repo/.git", "notes/.git"))

def attribute_notes(path, budget):
    """Return (service, hits) by scanning notes text; bounded by budget dict."""
    hits = Counter()
    for root, dirs, files in os.walk(os.path.join(path, "notes"), onerror=lambda e: None):
        for f in files:
            if budget["files"] <= 0 or budget["bytes"] <= 0:
                return (hits.most_common(1)[0][0] if hits else "unknown"), dict(hits)
            fp = os.path.join(root, f)
            try:
                sz = os.path.getsize(fp)
                if sz > 262144:
                    sz = 262144
                txt = open(fp, encoding="utf-8", errors="replace").read(sz)
            except OSError:
                continue
            budget["files"] -= 1; budget["bytes"] -= sz
            for name, rx in SERVICE_RE.items():
                c = len(rx.findall(txt))
                if c:
                    hits[name] += c
    return (hits.most_common(1)[0][0] if hits else "unknown"), dict(hits)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--documents", default=os.path.expanduser("~/Documents"))
    ap.add_argument("--out", default=os.path.expanduser(
        "~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/data/observability/documents-inventory.json"))
    args = ap.parse_args()

    budget = {"files": 400, "bytes": 48 * 1024 * 1024}
    rows = []
    for e in os.scandir(args.documents):
        if not e.is_dir(follow_symlinks=False):
            continue
        name = e.name
        is_id, pat = id_like(name)
        has_notes = os.path.isdir(os.path.join(e.path, "notes"))
        has_repo = os.path.isdir(os.path.join(e.path, "repo"))
        git = has_git(e.path)
        content = has_notes or has_repo or git
        if is_id and content:
            kind = "webchat-capture"
        elif git:
            kind = "git-repo"
        elif is_id:
            kind = "id-only"
        else:
            kind = "other"
        service, hits = ("unknown", {})
        if kind == "webchat-capture" and has_notes:
            service, hits = attribute_notes(e.path, budget)
        rows.append({
            "name": name, "path": e.path, "kind": kind, "id_like": is_id, "pattern": pat,
            "has_notes": has_notes, "has_repo": has_repo, "has_git": git,
            "service": service, "service_hits": hits,
        })

    counts = Counter(r["kind"] for r in rows)
    svc = Counter(r["service"] for r in rows if r["kind"] == "webchat-capture")
    doc = {
        "documents": args.documents,
        "rule": "id/hash name (>8 hex/digits after removing dashes) with /notes or /repo, OR any git repo",
        "counts": dict(counts), "included": counts["webchat-capture"] + counts["git-repo"],
        "service_counts": dict(svc),
        "entries": sorted(rows, key=lambda r: (r["kind"], r["name"])),
        "note": "Service is inferred from local notes text (keyword hits), not from the folder name; "
                "the id/hash alone does not identify chatgpt/claude/deepseek/kimi/gemini.",
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    json.dump(doc, open(args.out, "w", encoding="utf-8"), indent=2)
    open(args.out, "a").write("\n")
    print("wrote", args.out)
    print("counts:", dict(counts), "included:", doc["included"])
    print("service_counts:", dict(svc))

if __name__ == "__main__":
    main()
