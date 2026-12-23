#!/usr/bin/env python3
"""unblock-guide.py - transparent resolution of blocked host actions.

Some actions stop for two reasons the agent cannot fix silently: a missing
dependency (for example pip) or sudo asking for a password the agent cannot
type. This script measures the blocker, prints the exact commands, asks the
operator to choose run/defer/accept, and records the decision. sudo
authentication happens through `sudo -v` in the operator's terminal; the agent
never sees or stores the password.

Recipes live in scripts/unblock-recipes.json so a new blocker is data, not a
new script. Every command is printed before it runs and mutating runs need a
typed YES. State is written to data/observability/unblock.json and one DECISION
row is sent to scripts/ledger.py.

Usage:
  ./scripts/unblock-guide.py --list
  ./scripts/unblock-guide.py --check ssh-audit-install
  ./scripts/unblock-guide.py --plan ssh-audit-install
  ./scripts/unblock-guide.py --guide ssh-audit-install
  ./scripts/unblock-guide.py --apply ssh-audit-install=bootstrap-user --yes
  ./scripts/unblock-guide.py --defer openssh-patch --reason "maintenance window"
  ./scripts/unblock-guide.py --accept openssh-patch --reason "glibc+PAM"
  ./scripts/unblock-guide.py --state
  ./scripts/unblock-guide.py --self-test

Exit: 0 resolved/accepted/deferred, 1 blocked or a command failed, 2 usage or
configuration error.
Constraints: argv lists only (no shell strings), Popen(...).communicate() for
bounded runs, main() wrapper.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tempfile

SCRIPT = "unblock-guide.py"
REPO = pathlib.Path(__file__).resolve().parent.parent
RECIPES = pathlib.Path(os.environ.get("UNBLOCK_RECIPES") or (REPO / "scripts" / "unblock-recipes.json"))
STATE = pathlib.Path(os.environ.get("UNBLOCK_STATE") or (REPO / "data" / "observability" / "unblock.json"))
ENABLE_LEDGER = os.environ.get("UNBLOCK_NO_LEDGER") != "1"
MAX_TEXT = 4000


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: pathlib.Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def save_json(path: pathlib.Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def bounded(text: str, limit: int = MAX_TEXT) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return "...[bounded; %d bytes omitted]...\n%s" % (len(value) - limit, value[-limit:])


def ledger(recipe_id: str, option: str, note: str) -> None:
    if not ENABLE_LEDGER:
        return
    script = REPO / "scripts" / "ledger.py"
    if not script.is_file():
        return
    argv = [sys.executable, str(script), "record", "--type", "DECISION",
            "--actor", "unblock-guide", "--tool", "unblock-guide",
            "--resource", "unblock/" + recipe_id, "--verdict", option,
            "--detail", (note or ("selected " + option))[:300],
            "--source", "unblock-guide",
            "--key", "unblock-%s-%s-%s" % (recipe_id, option, now_iso())]
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, cwd=str(REPO))
        proc.communicate(timeout=30)
    except Exception:
        return


def record(recipe_id: str, option: str, status: str, note: str, results: list | None = None) -> None:
    state = load_json(STATE)
    state["updated"] = now_iso()
    rows = state.setdefault("recipes", {})
    rows[recipe_id] = {
        "selected": option,
        "status": status,
        "at": now_iso(),
        "note": note,
        "results": results or [],
    }
    save_json(STATE, state)
    ledger(recipe_id, option, "%s: %s" % (status, note or option))


def run_capture(argv: list[str], timeout: int = 120) -> tuple[int, str, str]:
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=str(REPO), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or "", err or ""
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        if proc is not None:
            proc.kill()
            out, err = proc.communicate()
            return 124, out or "", (err or "") + "\ntimeout after %ss" % timeout
        return 124, "", "timeout after %ss" % timeout
    except OSError as exc:
        return 126, "", str(exc)


def run_live(argv: list[str]) -> int:
    try:
        proc = subprocess.Popen(argv, cwd=str(REPO))
        return proc.wait()
    except FileNotFoundError as exc:
        print("FAIL: %s" % exc)
        return 127
    except OSError as exc:
        print("FAIL: %s" % exc)
        return 126


def eval_check(check: dict) -> dict:
    cid = str(check.get("id") or "?")
    label = str(check.get("label") or cid)
    kind = str(check.get("kind") or "")
    ok = False
    detail = ""
    if kind == "command":
        path = shutil.which(str(check.get("command") or ""))
        ok = bool(path)
        detail = path or "not found on PATH"
    elif kind == "module":
        name = str(check.get("module") or "")
        code = ("import importlib.util,sys; "
                "sys.exit(0 if importlib.util.find_spec(%r) else 1)" % name)
        rc, out, err = run_capture([sys.executable, "-c", code], timeout=20)
        ok = rc == 0
        detail = "importable" if ok else bounded(err.strip() or out.strip() or "not importable", 200)
    elif kind == "sudo":
        if os.geteuid() == 0:
            ok = True
            detail = "running as root"
        else:
            rc, out, err = run_capture(["sudo", "-n", "true"], timeout=10)
            ok = rc == 0
            detail = "passwordless sudo" if ok else bounded((err or out).strip() or "sudo needs a password", 200)
    elif kind == "path":
        path = pathlib.Path(str(check.get("path") or ""))
        ok = path.exists()
        detail = "%s %s" % (path, "exists" if ok else "missing")
    elif kind == "tty":
        ok = sys.stdin.isatty()
        detail = "interactive terminal attached" if ok else "no terminal: run this from your terminal"
    elif kind == "command_output":
        argv = [str(x) for x in (check.get("argv") or [])]
        rc, out, err = run_capture(argv, timeout=int(check.get("timeout") or 30))
        ok = rc == 0
        line = (out.strip() or err.strip()).splitlines()
        detail = "rc=%s %s" % (rc, bounded(line[0] if line else "", 200))
    else:
        detail = "unknown check kind: %s" % kind
    return {"id": cid, "label": label, "ok": ok, "detail": detail, "kind": kind}


def evaluate(recipe: dict) -> list[dict]:
    return [eval_check(c) for c in (recipe.get("checks") or [])]


def print_checks(recipe: dict, checks: list[dict]) -> bool:
    print("=== unblock-guide %s ===" % now_iso())
    print("recipe: %s - %s" % (recipe.get("id"), recipe.get("title")))
    print("why: %s" % recipe.get("why"))
    for row in checks:
        print("  %-7s %-14s %s" % ("PASS" if row["ok"] else "BLOCKED", row["id"], row["detail"]))
    return all(row["ok"] for row in checks)


def load_recipes() -> list[dict]:
    doc = load_json(RECIPES)
    rows = doc.get("recipes")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("id")]


def find_recipe(recipe_id: str) -> dict | None:
    for recipe in load_recipes():
        if recipe.get("id") == recipe_id:
            return recipe
    return None


def option_of(recipe: dict, option_id: str) -> dict | None:
    for opt in recipe.get("options") or []:
        if isinstance(opt, dict) and opt.get("id") == option_id:
            return opt
    return None


def print_plan(recipe: dict, checks: list[dict]) -> None:
    print_checks(recipe, checks)
    print("")
    for n, opt in enumerate(recipe.get("options") or [], 1):
        mark = "*" if opt.get("id") == recipe.get("recommended") else " "
        print("  %s %d. %-18s %s" % (mark, n, opt.get("id"), opt.get("label")))
        for cmd in opt.get("commands") or []:
            print("       $ %s" % shlex.join([str(x) for x in (cmd.get("argv") or [])]))
            if cmd.get("why"):
                print("         why: %s" % cmd["why"])
        for cmd in opt.get("verify") or []:
            print("       verify: %s" % shlex.join([str(x) for x in cmd]))
        if opt.get("needs_sudo"):
            print("       needs sudo")


def sudo_ready() -> bool:
    if os.geteuid() == 0:
        return True
    rc, _out, _err = run_capture(["sudo", "-n", "true"], timeout=10)
    return rc == 0


def authenticate_sudo() -> bool:
    if sudo_ready():
        return True
    print("sudo needs a password.")
    if not sys.stdin.isatty():
        print("  no interactive terminal here: run `sudo -v` in your terminal, then retry.")
        return False
    print("  The next command asks sudo to authenticate in THIS terminal.")
    print("  You type the password; the agent never sees it.")
    answer = input("Authenticate sudo now? [y/N]: ").strip().lower()
    if answer not in ("y", "yes"):
        return False
    rc = run_live(["sudo", "-v"])
    if rc != 0:
        print("FAIL: sudo -v exited %s" % rc)
        return False
    if not sudo_ready():
        print("FAIL: sudo still is not usable after authentication")
        return False
    print("PASS: sudo authenticated for this terminal")
    return True


def confirm_run(recipe_id: str, option_id: str) -> bool:
    answer = input("Type YES to run %s=%s (anything else defers): " % (recipe_id, option_id)).strip()
    return answer == "YES"


def verify_commands(recipe_id: str, opt: dict) -> tuple[bool, list[dict]]:
    results = []
    all_ok = True
    for argv in opt.get("verify") or []:
        cmd = [str(x) for x in argv]
        rc, out, err = run_capture(cmd, timeout=int(opt.get("verify_timeout") or 120))
        ok = rc == 0
        all_ok = all_ok and ok
        detail = bounded((out.strip() or err.strip()), 500)
        results.append({"argv": cmd, "rc": rc, "ok": ok, "detail": detail})
        print("  %s verify: %s (rc=%s)" % ("PASS" if ok else "FAIL", shlex.join(cmd), rc))
        if detail:
            print("    %s" % detail.replace("\n", "\n    "))
    return all_ok, results


def run_option(recipe: dict, opt: dict, assume_yes: bool = False, interactive: bool = True) -> int:
    rid = str(recipe.get("id"))
    oid = str(opt.get("id"))
    kind = str(opt.get("kind") or "")
    if kind in ("defer", "accept"):
        status = "deferred" if kind == "defer" else "accepted"
        record(rid, oid, status, str(opt.get("label") or oid))
        print("%s: %s=%s recorded" % (status.upper(), rid, oid))
        return 0
    if kind not in ("run", "script"):
        print("FAIL: option %s has unsupported kind %s" % (oid, kind))
        return 2
    if kind == "run" and opt.get("needs_sudo") and not authenticate_sudo():
        record(rid, oid, "blocked", "sudo not authenticated", [])
        print("BLOCKED: %s=%s was not run; recorded as blocked." % (rid, oid))
        return 1
    print("")
    print("=== plan %s=%s ===" % (rid, oid))
    for cmd in opt.get("commands") or []:
        argv = [str(x) for x in (cmd.get("argv") or [])]
        print("  $ %s" % shlex.join(argv))
        if cmd.get("why"):
            print("    why: %s" % cmd["why"])
    if kind == "run" and not assume_yes:
        if not sys.stdin.isatty():
            print("REFUSED: a mutating run needs an interactive terminal for the YES confirmation.")
            return 2
        if not confirm_run(rid, oid):
            record(rid, oid, "deferred", "operator did not type YES", [])
            print("DEFERRED: no command was run.")
            return 0
    results = []
    for cmd in opt.get("commands") or []:
        argv = [str(x) for x in (cmd.get("argv") or [])]
        print("RUN: %s" % shlex.join(argv))
        if interactive:
            rc = run_live(argv)
            out = err = ""
        else:
            rc, out, err = run_capture(argv, timeout=int(cmd.get("timeout") or 600))
            if out.strip():
                print(bounded(out.strip()))
            if err.strip():
                print(bounded(err.strip()))
        results.append({"argv": argv, "rc": rc, "ok": rc == 0})
        print("  rc=%s %s" % (rc, "PASS" if rc == 0 else "FAIL"))
        if rc != 0:
            record(rid, oid, "failed", "command failed: %s" % shlex.join(argv), results)
            return 1
    verified, vres = verify_commands(rid, opt)
    results.extend(vres)
    if not verified:
        record(rid, oid, "failed", "verification failed", results)
        return 1
    record(rid, oid, "done", "commands and verification passed", results)
    print("DONE: %s=%s" % (rid, oid))
    return 0


def guide(recipe: dict) -> int:
    if not sys.stdin.isatty():
        print("REFUSED: --guide needs an interactive terminal.")
        print("  noninteractive view: ./scripts/unblock-guide.py --plan %s" % recipe.get("id"))
        return 2
    checks = evaluate(recipe)
    print_plan(recipe, checks)
    if all(row["ok"] for row in checks):
        print("")
        print("All checks pass; the options below remain available.")
    print("")
    options = recipe.get("options") or []
    if not options:
        return 0
    while True:
        raw = input("Select 1-%d, q=quit: " % len(options)).strip()
        if raw in ("q", "quit", ""):
            return 0
        if not raw.isdigit() or not (1 <= int(raw) <= len(options)):
            print("enter a number in 1-%d" % len(options))
            continue
        return run_option(recipe, options[int(raw) - 1], assume_yes=False, interactive=True)


def apply_choice(spec: str, assume_yes: bool) -> int:
    if "=" not in spec:
        print("FAIL: expected ID=OPTION")
        return 2
    rid, oid = spec.split("=", 1)
    recipe = find_recipe(rid)
    if not recipe:
        print("FAIL: unknown recipe %s" % rid)
        return 2
    opt = option_of(recipe, oid)
    if not opt:
        print("FAIL: unknown option %s for %s" % (oid, rid))
        return 2
    if opt.get("needs_sudo") and not sudo_ready():
        print("REFUSED: sudo needs a password; run interactively:")
        print("  ./scripts/unblock-guide.py --guide %s" % rid)
        return 1
    if not assume_yes:
        if not sys.stdin.isatty():
            print("REFUSED: --apply without --yes needs an interactive terminal.")
            return 2
        if not confirm_run(rid, oid):
            record(rid, oid, "deferred", "operator did not type YES", [])
            print("DEFERRED: no command was run.")
            return 0
    return run_option(recipe, opt, assume_yes=True, interactive=sys.stdin.isatty())


def list_recipes() -> int:
    rows = load_recipes()
    if not rows:
        print("FAIL: no recipes in %s" % RECIPES)
        return 2
    for recipe in rows:
        checks = evaluate(recipe)
        blocked = [c["id"] for c in checks if not c["ok"]]
        print("%-22s %-8s %s" % (recipe.get("id"), "BLOCKED" if blocked else "READY",
                                recipe.get("title")))
        if blocked:
            print("  blocked: %s" % ", ".join(blocked))
    return 0


def show_state() -> int:
    state = load_json(STATE)
    rows = state.get("recipes") or {}
    if not rows:
        print("(no recorded decisions in %s)" % STATE)
        return 0
    print("state: %s updated=%s" % (STATE, state.get("updated")))
    for rid, rec in sorted(rows.items()):
        print("  %-22s %-12s %-10s %s" % (rid, rec.get("selected"), rec.get("status"), rec.get("at")))
        if rec.get("note"):
            print("    note: %s" % rec["note"])
    return 0


def self_test() -> int:
    global RECIPES, STATE, ENABLE_LEDGER
    failures = 0

    def case(name: str, condition: bool) -> None:
        nonlocal failures
        print(("PASS " if condition else "FAIL ") + name)
        failures += 0 if condition else 1

    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        recipes_path = root / "recipes.json"
        state_path = root / "state.json"
        recipes_path.write_text(json.dumps({"recipes": [{
            "id": "fixture", "title": "fixture", "why": "test", "recommended": "ok",
            "checks": [
                {"id": "yes", "kind": "command", "command": "true"},
                {"id": "no", "kind": "command", "command": "definitely-missing-command-xyz"},
                {"id": "json", "kind": "module", "module": "json"},
                {"id": "missing", "kind": "module", "module": "definitely_missing_module_xyz"},
                {"id": "repo", "kind": "path", "path": "opencode.json"},
                {"id": "absent", "kind": "path", "path": "definitely-missing-path-xyz"},
            ],
            "options": [
                {"id": "ok", "label": "run true", "kind": "run",
                 "commands": [{"argv": ["/bin/true"]}], "verify": [["/bin/true"]]},
                {"id": "bad", "label": "run false", "kind": "run",
                 "commands": [{"argv": ["/bin/false"]}]},
                {"id": "audit", "label": "read only", "kind": "script",
                 "commands": [{"argv": ["/bin/true"]}]},
                {"id": "defer", "label": "defer", "kind": "defer"},
            ],
        }]}), encoding="utf-8")
        old_r, old_s, old_l = RECIPES, STATE, ENABLE_LEDGER
        RECIPES, STATE, ENABLE_LEDGER = recipes_path, state_path, False
        try:
            recipe = find_recipe("fixture")
            case("recipe loads", bool(recipe))
            checks = {c["id"]: c for c in evaluate(recipe)}
            case("command check passes", checks["yes"]["ok"])
            case("missing command is blocked", not checks["no"]["ok"])
            case("module check passes", checks["json"]["ok"])
            case("missing module is blocked", not checks["missing"]["ok"])
            case("path check passes", checks["repo"]["ok"])
            case("missing path is blocked", not checks["absent"]["ok"])
            case("successful run records done", run_option(recipe, option_of(recipe, "ok"), True, False) == 0
                 and (load_json(state_path).get("recipes") or {}).get("fixture", {}).get("status") == "done")
            case("failed run records failed", run_option(recipe, option_of(recipe, "bad"), True, False) == 1
                 and (load_json(state_path).get("recipes") or {}).get("fixture", {}).get("status") == "failed")
            case("script run records done", run_option(recipe, option_of(recipe, "audit"), False, False) == 0
                 and (load_json(state_path).get("recipes") or {}).get("fixture", {}).get("status") == "done")
            case("defer records deferred", run_option(recipe, option_of(recipe, "defer"), True, False) == 0
                 and (load_json(state_path).get("recipes") or {}).get("fixture", {}).get("status") == "deferred")
        finally:
            RECIPES, STATE, ENABLE_LEDGER = old_r, old_s, old_l
    print("unblock-guide: self-test %s" % ("PASS" if failures == 0 else "FAIL %d" % failures))
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="transparent resolution of blocked host actions")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true", help="list recipes and measured blockers")
    group.add_argument("--check", metavar="ID", help="measure one recipe; 0 all pass, 1 blocked")
    group.add_argument("--plan", metavar="ID", help="print checks, options, and exact commands")
    group.add_argument("--guide", metavar="ID", help="interactively choose and run one option")
    group.add_argument("--apply", metavar="ID=OPTION", help="run one option noninteractively")
    group.add_argument("--defer", metavar="ID", help="record a defer decision")
    group.add_argument("--accept", metavar="ID", help="record an accept decision")
    group.add_argument("--state", action="store_true", help="print recorded decisions")
    group.add_argument("--self-test", action="store_true", help="offline fixture test")
    parser.add_argument("--reason", default="", help="note for --defer/--accept")
    parser.add_argument("--yes", action="store_true", help="skip the typed YES for --apply")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if args.state:
        return show_state()
    if args.list or not any((args.check, args.plan, args.guide, args.apply, args.defer, args.accept)):
        return list_recipes()
    if args.check:
        recipe = find_recipe(args.check)
        if not recipe:
            print("FAIL: unknown recipe %s" % args.check)
            return 2
        return 0 if print_checks(recipe, evaluate(recipe)) else 1
    if args.plan:
        recipe = find_recipe(args.plan)
        if not recipe:
            print("FAIL: unknown recipe %s" % args.plan)
            return 2
        print_plan(recipe, evaluate(recipe))
        return 0
    if args.guide:
        recipe = find_recipe(args.guide)
        if not recipe:
            print("FAIL: unknown recipe %s" % args.guide)
            return 2
        return guide(recipe)
    if args.apply:
        return apply_choice(args.apply, args.yes)
    if args.defer or args.accept:
        rid = args.defer or args.accept
        recipe = find_recipe(rid)
        if not recipe:
            print("FAIL: unknown recipe %s" % rid)
            return 2
        option = "defer" if args.defer else "accept"
        opt = option_of(recipe, option)
        if not opt:
            print("FAIL: recipe %s has no %s option" % (rid, option))
            return 2
        record(rid, option, "deferred" if args.defer else "accepted", args.reason or option)
        print("%s: %s=%s recorded" % (option.upper(), rid, option))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
