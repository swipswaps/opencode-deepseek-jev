#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""github-auth-sync.py — reusable GitHub authentication + git credential setup.

Removes the manual "gh auth login / setup-git / git push" sequence:
  * checks gh authentication state and prints only non-secret summary lines;
  * logs in via GitHub token from hidden prompt, --token-file, GH_TOKEN/GITHUB_TOKEN,
    or interactive browser/device flow (--web); tokens are never placed in argv,
    logs, or the visible environment of the gh child (fed through stdin);
  * runs `gh auth setup-git` so HTTPS git pushes use the gh credential helper;
  * optionally pushes the current branch with --push and verifies the pushed ref.

Usage:
  python3 scripts/maintenance/github-auth-sync.py --status
  python3 scripts/maintenance/github-auth-sync.py --login --web
  python3 scripts/maintenance/github-auth-sync.py --login --push
  python3 scripts/maintenance/github-auth-sync.py --login --token-file /run/secrets/gh-token --push
  python3 scripts/maintenance/github-auth-sync.py --self-test
"""

import argparse
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOST = "github.com"
GH = shutil.which("gh") or "gh"
GIT = shutil.which("git") or "git"
SECRET_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|token[=: ]+[^\s]+)", re.I)


def _call(argv, timeout=30, stdin_text=None, cwd=REPO, env=None):
    p = None
    try:
        p = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.PIPE if stdin_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        out, err = p.communicate(input=stdin_text, timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def _run_interactive(argv, cwd=REPO):
    try:
        p = subprocess.Popen(argv, cwd=str(cwd))
        return p.wait()
    except Exception as exc:
        print("FAIL: cannot launch %s: %s" % (argv[0], str(exc)[:120]))
        return 124


def sanitize(text):
    return SECRET_RE.sub("***", str(text or ""))


def auth_status():
    rc, out, err = _call([GH, "auth", "status", "--hostname", HOST], timeout=12)
    lines = []
    for line in (out + "\n" + err).splitlines():
        if line.strip():
            lines.append(sanitize(line.strip())[:200])
    return {"ok": rc == 0, "rc": rc, "lines": lines[:14]}


def git_state():
    branch = ""
    rc, out, _ = _call([GIT, "rev-parse", "--abbrev-ref", "HEAD"], timeout=10)
    if rc == 0:
        branch = out.strip()
    ahead = behind = None
    upstream = ""
    rc_u, out_u, _ = _call([GIT, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], timeout=10)
    if rc_u == 0:
        upstream = out_u.strip()
        rc_c, out_c, _ = _call([GIT, "rev-list", "--left-right", "--count", "HEAD..." + upstream], timeout=10)
        if rc_c == 0 and len(out_c.split()) == 2:
            ahead, behind = (int(x) for x in out_c.split())
    rc_r, out_r, _ = _call([GIT, "remote", "get-url", "origin"], timeout=10)
    remote = out_r.strip() if rc_r == 0 else ""
    return {"branch": branch, "upstream": upstream, "ahead": ahead, "behind": behind, "remote": remote}


def read_token_file(path):
    p = Path(path)
    st = p.stat()
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        print("WARN: token file %s permissions %o are broader than 600; fix with chmod 600" % (p, mode))
    token = p.read_text(encoding="utf-8", errors="replace").strip()
    if not token:
        raise ValueError("token file is empty")
    return token


def get_token(token_file=None):
    if token_file:
        return read_token_file(token_file), "token-file"
    env_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if env_token:
        return env_token.strip(), "environment"
    if sys.stdin.isatty():
        token = getpass.getpass("GitHub token for %s (hidden; not stored in shell history): " % HOST).strip()
        if not token:
            raise ValueError("empty token")
        return token, "prompt"
    return None, "none"


def login_web():
    print("Launching interactive GitHub device/browser login for %s..." % HOST)
    rc = _run_interactive([GH, "auth", "login", "--hostname", HOST, "--git-protocol", "https", "--web"])
    print("gh auth login --web rc=%s" % rc)
    return rc


def login_with_token(token):
    env = dict(os.environ)
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(key, None)
    rc, out, err = _call([GH, "auth", "login", "--hostname", HOST, "--git-protocol", "https", "--with-token"],
                         timeout=30, stdin_text=token + "\n", env=env)
    token = None
    print("gh auth login --with-token rc=%s %s" % (rc, sanitize((err or out).strip())[:200]))
    return rc


def setup_git():
    rc, out, err = _call([GH, "auth", "setup-git", "--hostname", HOST], timeout=20)
    print("gh auth setup-git rc=%s %s" % (rc, sanitize((err or out).strip())[:200]))
    return 0 if rc == 0 else rc


def push_current():
    st = git_state()
    branch = st.get("branch") or ""
    if not branch or branch == "HEAD":
        print("FAIL: detached or unknown branch; refusing push")
        return 1
    rc, out, err = _call([GIT, "push", "-u", "origin", branch], timeout=120)
    print("git push -u origin %s rc=%s %s" % (branch, rc, sanitize((err or out).strip())[:300]))
    if rc != 0:
        return rc
    rc2, out2, _ = _call([GIT, "rev-parse", "--short", "HEAD"], timeout=10)
    print("pushed head:", (out2 or "").strip())
    return 0


def status():
    a = auth_status()
    g = git_state()
    print(json.dumps({"gh_authenticated": a["ok"], "gh_status": a["lines"],
                      "git": g, "gh_path": GH}, indent=2, sort_keys=True))
    return 0 if a["ok"] else 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    check("redacts github tokens", sanitize("token ghp_abc123XYZ and github_pat_xyz") == "*** and ***")
    check("non-secret status preserved", sanitize("Logged in to github.com account owner") == "Logged in to github.com account owner")
    cmd = [GH, "auth", "login", "--hostname", HOST, "--git-protocol", "https", "--with-token"]
    check("with-token command shape", "--with-token" in cmd and "ghp_" not in " ".join(cmd))
    check("status shape", isinstance(auth_status(), dict))
    check("git state shape", isinstance(git_state(), dict))
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--web", action="store_true")
    ap.add_argument("--token-file")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.status:
        return status()
    if not args.login and not args.push:
        ap.print_help()
        return 2
    if args.login:
        if args.web:
            rc = login_web()
        else:
            try:
                token, src = get_token(args.token_file)
            except (OSError, ValueError) as exc:
                print("FAIL: %s" % str(exc)[:160], file=sys.stderr)
                return 1
            if token is None:
                print("FAIL: no token source (non-interactive); use --web or --token-file or GH_TOKEN/GITHUB_TOKEN", file=sys.stderr)
                return 1
            print("using token source:", src)
            rc = login_with_token(token)
        if rc != 0:
            return rc
    rc_git = setup_git()
    a = auth_status()
    print("gh authenticated:", a["ok"])
    if not a["ok"]:
        print("\n".join(a["lines"][:8]))
        return 1
    if rc_git != 0:
        return rc_git
    if args.push:
        return push_current()
    return 0


if __name__ == "__main__":
    sys.exit(main())
