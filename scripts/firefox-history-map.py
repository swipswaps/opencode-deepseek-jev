#!/usr/bin/env python3
"""firefox-history-map.py — map ~/Documents folder tokens to the web provider by
reading Firefox history (places.sqlite) directly. The folder name is a token in
the page URL; the domain gives the provider. No browser, no network, no lock on
Firefox (reads a RAM copy). Writes data/observability/documents-history.json and
merges provider/url into documents-inventory.json when present.
"""
import argparse, glob, json, os, re, shutil, sqlite3, sys
from urllib.parse import urlparse

PROVIDERS = {
    "chatgpt": ("chatgpt.com", "chat.openai.com", "openai.com"),
    "claude": ("claude.ai", "claude.com"),
    "deepseek": ("chat.deepseek.com", "deepseek.com"),
    "kimi": ("kimi.ai", "kimi.com", "kimi.moonshot.cn", "moonshot.cn"),
    "gemini": ("gemini.google.com", "bard.google.com"),
    "copilot": ("copilot.microsoft.com",),
    "grok": ("grok.com",),
    "perplexity": ("perplexity.ai",),
    "qwen": ("chat.qwen.ai", "qwen.ai"),
    "mistral": ("chat.mistral.ai",),
    "poe": ("poe.com",),
}

def provider_of(url):
    host = (urlparse(url).hostname or "").lower()
    for name, domains in PROVIDERS.items():
        for d in domains:
            if host == d or host.endswith("." + d):
                return name
    return ""

def id_like(name):
    s = name.replace("-", "")
    if len(s) <= 8:
        return False
    return s.isdigit() or bool(re.fullmatch(r"[0-9a-fA-F]+", s))

def load_urls(db):
    tmp = "/dev/shm/firefox-places-%d.sqlite" % os.getpid()
    try:
        shutil.copyfile(db, tmp)
        for ext in ("-wal", "-shm"):
            if os.path.exists(db + ext):
                shutil.copyfile(db + ext, tmp + ext)
        con = sqlite3.connect("file:%s?mode=ro&immutable=1" % tmp, uri=True)
    except Exception as e:
        return [], "copy/open failed: %s" % e
    urls = []
    try:
        for url, title, ts in con.execute("SELECT url, title, last_visit_date FROM moz_places LIMIT 400000"):
            if url:
                urls.append((url, title or "", int(ts or 0)))
    except Exception as e:
        con.close()
        return urls, "query error: %s" % e
    con.close()
    for ext in ("", "-wal", "-shm"):
        try: os.remove(tmp + ext)
        except OSError: pass
    return urls, ""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--documents", default=os.path.expanduser("~/Documents"))
    ap.add_argument("--profiles", default="/mnt/nvme/firefox/profile")
    ap.add_argument("--inventory", default=os.path.expanduser(
        "~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/data/observability/documents-inventory.json"))
    ap.add_argument("--out", default=os.path.expanduser(
        "~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo/data/observability/documents-history.json"))
    args = ap.parse_args()

    # prefer the largest/most-recent places.sqlite (the active default profile)
    dbs = sorted(glob.glob(os.path.join(args.profiles, "*/places.sqlite")),
                 key=lambda p: os.path.getsize(p), reverse=True)
    if not dbs:
        print("no places.sqlite found under", args.profiles); sys.exit(1)
    db = dbs[0]
    urls, err = load_urls(db)
    print("history db:", db, "rows:", len(urls), ("(" + err + ")") if err else "")

    folders = [e.name for e in os.scandir(args.documents)
               if e.is_dir(follow_symlinks=False) and id_like(e.name)]
    # index lowercased urls once
    low = [(u.lower(), u, t, ts) for (u, t, ts) in urls]
    rows, svc = [], {}
    for name in folders:
        toks = {name.lower(), name.replace("-", "").lower()}
        hits = [x for x in low if any(tok and tok in x[0] for tok in toks)]
        if not hits:
            rows.append({"name": name, "provider": "", "url": "", "title": ""})
            continue
        # collect ALL providers; a token can appear under several services
        provs = []
        for x in hits:
            pv = provider_of(x[1])
            if pv and pv not in provs:
                provs.append(pv)
        cands, seen = [], set()
        for x in sorted(hits, key=lambda z: z[3], reverse=True):
            if x[1] in seen:
                continue
            seen.add(x[1])
            cands.append({"provider": provider_of(x[1]), "url": x[1], "title": x[2]})
            if len(cands) >= 8:
                break
        if len(provs) == 1:
            prov = provs[0]
        elif len(provs) > 1:
            prov = "ambiguous"
        else:
            prov = ""
        rows.append({"name": name, "provider": prov, "providers": provs,
                     "candidates": cands, "url": cands[0]["url"] if cands else "",
                     "title": cands[0]["title"] if cands else ""})
        svc[prov or "unknown"] = svc.get(prov or "unknown", 0) + 1

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    json.dump({"db": db, "folders": len(folders), "providers": svc, "rows": rows},
              open(args.out, "w", encoding="utf-8"), indent=2)
    open(args.out, "a").write("\n")
    print("mapped", len(rows), "folders; providers:", svc)

    # merge into the inventory if present
    try:
        inv = json.load(open(args.inventory, encoding="utf-8"))
        by = {r["name"]: r for r in rows}
        for e in inv.get("entries", []):
            h = by.get(e["name"])
            if h:
                e["service"] = h["provider"] or e.get("service", "")
                e["history_url"] = h["url"]
                e["history_title"] = h["title"]
                e["history_candidates"] = h.get("candidates", [])
                e["ambiguous_provider"] = len(h.get("providers", [])) > 1
        inv["history_providers"] = svc
        json.dump(inv, open(args.inventory, "w", encoding="utf-8"), indent=2)
        open(args.inventory, "a").write("\n")
        print("merged into", args.inventory)
    except Exception as e:
        print("inventory merge skipped:", e)

if __name__ == "__main__":
    main()
