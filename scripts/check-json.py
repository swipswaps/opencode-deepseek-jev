#!/usr/bin/env python3
"""check-json.py — parse tracked JSON and enforce a few structural contracts.

There is no TypeScript or Zod layer; this is the lightweight schema gate for the
runtime configs. It parses every tracked *.json, skips JSON-with-comments
examples, and checks the shapes the tools depend on.

    python3 scripts/check-json.py [--json] [--self-test]
    python3 scripts/check-json.py --files a.json b.json

Exit: 0 clean, 1 findings, 2 usage.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

JSONC_START = re.compile(r"^\s*(?://|/\*)")


def strip_jsonc(text):
    out = []
    i = 0
    in_str = False
    esc = False
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i < len(text) and not (text[i] == "*" and i + 1 < len(text) and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", cleaned)


def is_jsonc(path):
    try:
        return bool(JSONC_START.match(Path(path).read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False


def load(path):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    if is_jsonc(path):
        return json.loads(strip_jsonc(text)), True
    return json.loads(text), False


def check_names(files):
    findings = []
    for f in files:
        rel = f.replace("\\", "/")
        try:
            data, jsonc = load(f)
        except Exception as exc:
            findings.append((f, "parse", str(exc).splitlines()[0][:120]))
            continue
        if jsonc:
            continue
        if rel == "opencode.json":
            if not isinstance(data, dict):
                findings.append((f, "shape", "top level is not an object"))
                continue
            if not isinstance(data.get("model"), str):
                findings.append((f, "shape", "model must be a string"))
            for key in ("provider", "permission"):
                if key in data and not isinstance(data[key], dict):
                    findings.append((f, "shape", f"{key} must be an object"))
            mcp = data.get("mcp")
            if isinstance(mcp, dict) and not isinstance(mcp.get("servers", {}), dict):
                findings.append((f, "shape", "mcp.servers must be an object"))
        elif rel == "models.policy.json":
            if not isinstance(data, dict):
                findings.append((f, "shape", "top level is not an object"))
            else:
                for key in ("allow", "deny"):
                    if key in data and not isinstance(data[key], list):
                        findings.append((f, "shape", f"{key} must be a list"))
        elif rel == "scripts/tools.json":
            if not isinstance(data, list):
                findings.append((f, "shape", "top level is not a list"))
                continue
            for i, item in enumerate(data):
                if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
                    findings.append((f, "shape", f"entry {i} needs id and title"))
                    break
                if "commands" in item and not isinstance(item["commands"], list):
                    findings.append((f, "shape", f"entry {item.get('id')} commands must be a list"))
                    break
    return findings


def tracked_json():
    proc = subprocess.Popen(
        ["git", "ls-files", "*.json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out, err = proc.communicate()
    if proc.returncode != 0:
        raise SystemExit("check-json: git ls-files failed: " + err.decode("utf-8", "replace").strip())
    return [x for x in out.decode("utf-8").splitlines() if x.strip()]


def self_test():
    fail = 0
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        try:
            Path("opencode.json").write_text('{"model":"m","provider":{},"permission":{}}\n')
            Path("bad.json").write_text("{bad\n")
            Path("example.json").write_text('// comment\n{"ok": true,}\n')
            Path("scripts").mkdir()
            Path("scripts/tools.json").write_text('[{"id":"a","title":"A","commands":["x"]}]\n')
            f = check_names(["opencode.json", "example.json", "scripts/tools.json"])
            if f:
                print("  FAIL valid JSON/JSONC flagged:", f)
                fail += 1
            else:
                print("  PASS valid JSON, JSONC example, and tools.json")
            f = check_names(["bad.json"])
            if not any(x[1] == "parse" for x in f):
                print("  FAIL invalid JSON not caught:", f)
                fail += 1
            else:
                print("  PASS invalid JSON caught")
            Path("opencode.json").write_text('{"model":1,"provider":[],"permission":{}}\n')
            f = check_names(["opencode.json"])
            if not any("model must be a string" in x[2] for x in f):
                print("  FAIL model shape not caught:", f)
                fail += 1
            else:
                print("  PASS opencode.json shape caught")
        finally:
            os.chdir(old)
    print("result: " + ("FAIL" if fail else "PASS"))
    return 1 if fail else 0


def main(argv):
    ap = argparse.ArgumentParser(description="Parse tracked JSON and check config shapes.")
    ap.add_argument("--json", action="store_true", help="machine output")
    ap.add_argument("--self-test", action="store_true", help="fixture checks")
    ap.add_argument("--files", nargs="*", help="explicit files instead of tracked JSON")
    args = ap.parse_args(argv[1:])
    if args.self_test:
        return self_test()
    files = args.files or tracked_json()
    findings = check_names(files)
    if args.json:
        print(json.dumps({"files": len(files), "findings": [
            {"file": f, "kind": k, "detail": d} for f, k, d in findings]}))
    else:
        for f, k, d in findings:
            print(f"{f}: {k}: {d}")
        print(f"# check-json: {len(files)} file(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
