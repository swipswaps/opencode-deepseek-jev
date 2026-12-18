#!/usr/bin/env python3
"""link-comments.py — find near-identical comments between each project's repo
code and its captured chat history (notes/), and link them.

Normalizes lines (case/punctuation/whitespace), then matches exact-normalized
and substring-contained comment lines of length>=30. Bounded so it never walks
the whole tree; reads only folders from id-folders.json.

  python3 link-comments.py --limit-folders 8 --max-code-files 40 --max-note-files 4
"""
import argparse, json, os, re

CODE_EXT = (".sh", ".bash", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs",
            ".c", ".h", ".cpp", ".hpp", ".java", ".rb", ".php", ".yml", ".yaml",
            ".toml", ".ini", ".conf", ".lua", ".pl", ".kt", ".swift")
SKIP = {"node_modules", ".git", ".venv", "venv", "dist", "build", "vendor", "__pycache__", ".cache", ".next", "target", "data"}
COMMENT_MARKS = ("#", "//", "/*", "*", "--", ";")

def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s.lower())).strip()

def comment_text(line):
    s = line.strip()
    for mk in COMMENT_MARKS:
        if s.startswith(mk):
            c = s[len(mk):].strip().rstrip("*/").strip()
            return c
    for mk in (" # ", " // ", " -- "):
        if mk in line:
            return line.split(mk, 1)[1].strip()
    return ""

def walk_files(root, exts, max_files, max_bytes):
    n = 0
    for dp, dns, fns in os.walk(root, onerror=lambda e: None):
        dns[:] = [d for d in dns if d not in SKIP]
        for f in fns:
            low = f.lower()
            if not (low.endswith(exts) or low == "dockerfile"):
                continue
            p = os.path.join(dp, f)
            try:
                if os.path.getsize(p) > max_bytes:
                    continue
                txt = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            n += 1
            if n > max_files:
                return
            yield p, txt

def main():
    ap = argparse.ArgumentParser()
    base = os.path.expanduser("~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo")
    ap.add_argument("--repo", default=base)
    ap.add_argument("--ids", default=os.path.join(base, "data/observability/id-folders.json"))
    ap.add_argument("--history", default=os.path.join(base, "data/observability/documents-history.json"))
    ap.add_argument("--out", default=os.path.join(base, "data/observability/comment-links.json"))
    ap.add_argument("--limit-folders", type=int, default=8)
    ap.add_argument("--max-code-files", type=int, default=40)
    ap.add_argument("--max-note-files", type=int, default=4)
    ap.add_argument("--max-bytes", type=int, default=262144)
    ap.add_argument("--min-len", type=int, default=30)
    args = ap.parse_args()

    ids = json.load(open(args.ids, encoding="utf-8"))
    hist = {}
    try:
        for r in json.load(open(args.history, encoding="utf-8"))["rows"]:
            hist[r["name"]] = r
    except Exception:
        pass

    folders = [r for r in ids if r.get("has_notes") and r.get("has_repo")][: args.limit_folders]
    results = []
    for f in folders:
        name, path = f["name"], f["path"]
        # notes lines
        note_lines = []
        for p, txt in walk_files(os.path.join(path, "notes"), (".txt", ".md"), args.max_note_files, args.max_bytes):
            for i, line in enumerate(txt.splitlines(), 1):
                n = norm(line)
                if len(n) >= args.min_len:
                    note_lines.append((n, p, i, line.strip()[:200]))
        if not note_lines:
            continue
        note_exact = {}
        for n, p, i, t in note_lines:
            note_exact.setdefault(n, (p, i, t))
        # code comments
        matches = []
        for p, txt in walk_files(os.path.join(path, "repo"), CODE_EXT, args.max_code_files, args.max_bytes):
            for i, line in enumerate(txt.splitlines(), 1):
                c = comment_text(line)
                n = norm(c)
                if len(n) < args.min_len:
                    continue
                hit = note_exact.get(n)
                method = "exact"
                if not hit:
                    for nn, np, ni, nt in note_lines:
                        if n in nn or (len(nn) >= 40 and nn in n):
                            hit = (np, ni, nt); method = "near"; break
                if hit:
                    matches.append({"code_file": p, "code_line": i, "code": c[:200],
                                    "note_file": hit[0], "note_line": hit[1], "note": hit[2],
                                    "method": method})
                    if len(matches) >= 25:
                        break
            if len(matches) >= 25:
                break
        h = hist.get(name, {})
        for m in matches:
            m.update({"folder": name, "provider": h.get("provider", ""),
                      "url": h.get("url", ""), "title": h.get("title", "")})
        results.extend(matches)
        print("  %-34s matches=%d provider=%s" % (name, len(matches), h.get("provider", "")))

    json.dump({"folders_scanned": len(folders), "matches": len(results), "links": results},
              open(args.out, "w", encoding="utf-8"), indent=2)
    print("scanned folders:", len(folders), "matches:", len(results), "->", args.out)
    for m in results[:12]:
        print("\n[%s] %s" % (m["provider"] or "?", m["folder"]))
        print("  code:", m["code_file"] + ":" + str(m["code_line"]))
        print("  chat:", m["note_file"] + ":" + str(m["note_line"]))
        print("  text:", m["code"][:140])

if __name__ == "__main__":
    main()
