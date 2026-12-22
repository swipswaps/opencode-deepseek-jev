#!/usr/bin/env python3
"""choices-guide.py - full-disclosure interactive guide over choice-gate choices.

A reusable terminal walkthrough for pending operator decisions in
scripts/choices.json (Lighthouse accounts-daemon, Darkhouse fullscreen, Fedora 43
worktrees, GitGuardian closure, backchannel live e2e, and any future choice).
Each screen discloses why the choice exists, every option's risk, exact
commands, preconditions, blocked reasons, verification, recommendation, and
recorded status before asking for an answer.

Safety rule: the guide NEVER runs the action commands or verify commands. It
only probes `precondition` guard commands (read-only guards already used by
choice-gate) before recording a selection. Manual steps and the exact
choice-gate sync command are printed for the operator. Verification exit codes
are recorded from the operator's manual run, not fabricated.

Persisted state (default data/observability/choices-guide.json): per-choice
selection, status, commands, verify commands, verify_rc, note, history, and
session end exit codes. It reads choice-gate state for display only; writing
choice-gate state remains an explicit manual `choice-gate.py --apply` step.

Usage:
  python3 scripts/choices-guide.py                 # interactive if TTY, else list
  python3 scripts/choices-guide.py --list          # full disclosure, no prompts
  python3 scripts/choices-guide.py --list --json
  python3 scripts/choices-guide.py --choice gitguardian-closure
  python3 scripts/choices-guide.py --answer lighthouse-accounts-daemon=diagnose --note "read-only evidence first"
  python3 scripts/choices-guide.py --record-exit lighthouse-accounts-daemon=0
  python3 scripts/choices-guide.py --self-test

Exit: 0 ok/quit, 1 blocked/invalid answer or failed verify, 2 usage/config.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
CONFIG = REPO / "scripts" / "choices.json"
STATE = REPO / "data" / "observability" / "choices-guide.json"
GATE_STATE = REPO / "data" / "observability" / "choices.json"
WRITE_MARKERS = (
    "--apply", "--fix", "--arm", "--rotate", "--open", "--clear", "--rollback",
    "--re-enable", "--enable", "--now", "sudo ", "systemctl enable",
    "systemctl start", "xdg-open", "touch ", "rm ", "mv ", "tee ", " > ",
)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save(path: pathlib.Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=1, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def as_list(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(x) for x in value]


def probe(commands: list[str], timeout: int = 15) -> list[dict]:
    """Run only configured read-only precondition guards; never action commands."""
    out = []
    for command in commands or []:
        try:
            proc = subprocess.Popen(
                shlex.split(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, cwd=str(REPO),
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, stderr = proc.communicate()
                rc = 124
            out.append({"command": command, "rc": rc,
                        "out": stdout[-500:], "err": stderr[-500:]})
        except Exception as exc:
            out.append({"command": command, "rc": 127, "out": "",
                        "err": type(exc).__name__ + ": " + str(exc)})
    return out


def find_choice(cfg: dict, cid: str) -> dict | None:
    for choice in cfg.get("choices", []):
        if isinstance(choice, dict) and choice.get("id") == cid:
            return choice
    return None


def find_option(choice: dict, oid: str) -> dict | None:
    for option in choice.get("options", []):
        if isinstance(option, dict) and option.get("id") == oid:
            return option
    return None


def option_risk(option: dict) -> str:
    commands = as_list(option.get("commands"))
    if not commands:
        return "decision-only"
    joined = " ".join(commands).lower()
    if any(marker in joined for marker in WRITE_MARKERS):
        return "changes-state"
    return "command-review"


def choice_status(cid: str, state: dict) -> dict:
    return (state.get("choices") or {}).get(cid) or {}


def gate_status(cid: str, gate: dict) -> dict:
    return (gate.get("choices") or {}).get(cid) or {}


def describe_choice(choice: dict, state: dict, gate: dict) -> dict:
    cid = str(choice.get("id") or "")
    current = choice_status(cid, state)
    gate_row = gate_status(cid, gate)
    options = []
    for option in choice.get("options", []):
        if not isinstance(option, dict):
            continue
        options.append({
            "id": option.get("id"),
            "label": option.get("label"),
            "kind": option.get("kind", "human"),
            "auto": bool(option.get("auto")),
            "recommended": option.get("id") == choice.get("recommended"),
            "risk": option_risk(option),
            "risk_note": (
                "decision-only; no command" if option_risk(option) == "decision-only"
                else "guide never runs action/verify commands; operator runs manually"
            ),
            "commands": as_list(option.get("commands")),
            "precondition": as_list(option.get("precondition")),
            "blocked_reason": option.get("blocked_reason") or "",
            "verify": as_list(option.get("verify")),
        })
    return {
        "id": cid,
        "question": choice.get("question"),
        "why": choice.get("why"),
        "recommended": choice.get("recommended"),
        "status": current.get("status", "open"),
        "selected": current.get("selected"),
        "label": current.get("label"),
        "decision_at": current.get("decision_at"),
        "note": current.get("note", ""),
        "verify_rc": current.get("verify_rc"),
        "commands": current.get("commands") or [],
        "verify": current.get("verify") or [],
        "choice_gate": {
            "selected": gate_row.get("selected"),
            "status": gate_row.get("status") or "pending",
            "at": gate_row.get("at"),
        },
        "options": options,
        "sync_command": (
            "./scripts/choice-gate.py --apply %s=%s%s" % (
                cid, current.get("selected") or "<option>",
                (" --note " + shlex.quote(current.get("note", ""))) if current.get("note") else "",
            )
        ),
    }


def progress(rows: list[dict]) -> dict:
    counts = {"total": len(rows), "open": 0, "answered": 0, "verified": 0, "failed": 0}
    for row in rows:
        st = row.get("status", "open")
        if st == "open" or not row.get("selected"):
            counts["open"] += 1
        else:
            counts["answered"] += 1
        if st == "verified":
            counts["verified"] += 1
        elif st == "verify-failed":
            counts["failed"] += 1
    return counts


def render_choice(row: dict) -> str:
    lines = [
        "=== %s ===" % row["id"],
        "question: %s" % row.get("question"),
        "status: %s%s%s" % (
            row.get("status"),
            (" selected=" + row["selected"]) if row.get("selected") else "",
            (" verify_rc=%s" % row["verify_rc"]) if row.get("verify_rc") is not None else "",
        ),
        "choice-gate: %s%s" % (
            row["choice_gate"].get("status"),
            (" selected=" + row["choice_gate"]["selected"]) if row["choice_gate"].get("selected") else "",
        ),
        "why: %s" % row.get("why"),
        "recommended: %s" % row.get("recommended"),
        "",
        "options (numbered; full disclosure):",
    ]
    for idx, opt in enumerate(row["options"], 1):
        mark = " *recommended*" if opt["recommended"] else ""
        lines.append("  [%d] %s%s" % (idx, opt["id"], mark))
        lines.append("      label: %s" % opt.get("label"))
        lines.append("      kind=%s auto=%s risk=%s" % (
            opt["kind"], "yes" if opt["auto"] else "no", opt["risk"]))
        lines.append("      safety: %s" % opt["risk_note"])
        if opt["commands"]:
            lines.append("      commands (NOT run by this guide):")
            for command in opt["commands"]:
                lines.append("        $ %s" % command)
        else:
            lines.append("      commands: (none - decision only)")
        if opt["precondition"]:
            lines.append("      preconditions (read-only guard probed before recording):")
            for command in opt["precondition"]:
                lines.append("        $ %s" % command)
        if opt["blocked_reason"]:
            lines.append("      blocked reason: %s" % opt["blocked_reason"])
        if opt["verify"]:
            lines.append("      verify manually (exit code can be recorded later):")
            for command in opt["verify"]:
                lines.append("        $ %s" % command)
        else:
            lines.append("      verify: (none configured)")
    if row.get("selected"):
        lines.append("")
        lines.append("recorded: %s [%s] at %s" % (
            row["selected"], row.get("label") or "", row.get("decision_at")))
        if row.get("note"):
            lines.append("note: %s" % row["note"])
        if row.get("verify_rc") is not None:
            lines.append("recorded verify exit: %s" % row["verify_rc"])
        lines.append("sync choice-gate manually: %s" % row["sync_command"])
    return "\n".join(lines)


def render_list(rows: list[dict]) -> str:
    counts = progress(rows)
    lines = [
        "=== choices-guide (full disclosure) ===",
        "guide never runs action or verify commands; only read-only preconditions are probed.",
        "progress: answered=%s/%s verified=%s failed=%s open=%s" % (
            counts["answered"], counts["total"], counts["verified"],
            counts["failed"], counts["open"]),
        "",
    ]
    for row in rows:
        lines.append(render_choice(row))
        lines.append("")
    return "\n".join(lines)


def append_history(state: dict, cid: str, action: str, option: str,
                   status: str, rc=None, note: str = "") -> None:
    history = state.setdefault("history", [])
    history.append({
        "at": now_iso(), "id": cid, "action": action, "option": option,
        "status": status, "rc": rc, "note": note,
    })
    state["history"] = history[-200:]


def close_session(state: dict, mode: str, exit_code: int, note: str = "") -> None:
    sessions = state.setdefault("sessions", [])
    sessions.append({
        "at": now_iso(), "mode": mode, "exit_code": int(exit_code), "note": note,
    })
    state["sessions"] = sessions[-50:]
    state["updated"] = now_iso()


def record_answer(cfg: dict, state: dict, cid: str, oid: str, note: str = "",
                  verify_rc: int | None = None, probe_fn=probe) -> dict:
    choice = find_choice(cfg, cid)
    if not choice:
        return {"ok": False, "error": "unknown choice: " + cid}
    option = find_option(choice, oid)
    if not option:
        return {"ok": False, "error": "unknown option %s for %s" % (oid, cid)}
    pre = probe_fn(as_list(option.get("precondition")))
    blocked = [item for item in pre if item["rc"] != 0]
    if blocked:
        append_history(state, cid, "blocked", oid, "blocked", blocked[0]["rc"], note)
        state["updated"] = now_iso()
        return {
            "ok": False, "blocked": True, "id": cid, "option": oid,
            "blocked_reason": option.get("blocked_reason") or "precondition failed",
            "precondition": pre,
        }
    kind = option.get("kind", "human")
    commands = as_list(option.get("commands"))
    verify = as_list(option.get("verify"))
    if verify_rc is not None:
        if int(verify_rc) == 0:
            status = "verified"
        else:
            status = "verify-failed"
    elif kind == "defer":
        status = "deferred"
    elif kind == "accept":
        status = "accepted"
    else:
        status = "action-pending"
    record = {
        "selected": oid,
        "label": option.get("label"),
        "kind": kind,
        "risk": option_risk(option),
        "status": status,
        "decision_at": now_iso(),
        "note": note or "",
        "commands": commands,
        "verify": verify,
        "verify_rc": int(verify_rc) if verify_rc is not None else None,
        "precondition": pre,
    }
    state.setdefault("choices", {})[cid] = record
    state["updated"] = now_iso()
    append_history(state, cid, "answer", oid, status,
                   int(verify_rc) if verify_rc is not None else None, note)
    return {"ok": True, "choice": record, "id": cid, "option": oid,
            "sync_command": "./scripts/choice-gate.py --apply %s=%s" % (cid, oid),
            "executed": False}


def record_exit(state: dict, cid: str, code: int) -> dict:
    record = (state.get("choices") or {}).get(cid)
    if not record:
        return {"ok": False, "error": "no recorded answer for choice: " + cid}
    record["verify_rc"] = int(code)
    record["status"] = "verified" if int(code) == 0 else "verify-failed"
    record["updated"] = now_iso()
    state["updated"] = now_iso()
    append_history(state, cid, "record-exit", record.get("selected") or "", record["status"],
                   int(code), "")
    return {"ok": True, "id": cid, "verify_rc": int(code), "status": record["status"]}


def parse_pair(text: str) -> tuple[str, str] | None:
    if "=" not in text:
        return None
    left, right = text.split("=", 1)
    if not left.strip() or not right.strip():
        return None
    return left.strip(), right.strip()


def interactive(cfg: dict, state: dict, gate: dict) -> int:
    rows = [describe_choice(c, state, gate) for c in cfg.get("choices", []) if isinstance(c, dict)]
    print("=== choices-guide interactive ===")
    print("Guide never runs action or verify commands. It only probes read-only preconditions.")
    print("Select an option by number or id; 's' skips, 'q' quits and saves progress.")
    print("State: %s" % STATE)
    print("Progress: %s" % progress(rows))
    print("")
    for index, row in enumerate(rows):
        choice = find_choice(cfg, row["id"])
        if not choice:
            continue
        print(render_choice(row))
        print("")
        options = row["options"]
        while True:
            try:
                answer = input("[%s] select #/id, s=skip, q=quit: " % row["id"]).strip()
            except EOFError:
                answer = "q"
            if answer.lower() in ("q", "quit"):
                close_session(state, "interactive", 0, "quit")
                save(STATE, state)
                print("saved progress (%s)" % progress(
                    [describe_choice(c, state, gate) for c in cfg.get("choices", []) if isinstance(c, dict)]))
                return 0
            if answer.lower() in ("s", "skip", ""):
                break
            selected = None
            if answer.isdigit():
                pos = int(answer)
                if 1 <= pos <= len(options):
                    selected = options[pos - 1]
            else:
                selected = next((o for o in options if str(o["id"]) == answer), None)
            if not selected:
                print("invalid option; enter a number, option id, s, or q")
                continue
            confirm = input("Record %s=%s WITHOUT running its commands? [y/N]: " % (
                row["id"], selected["id"])).strip().lower()
            if confirm not in ("y", "yes"):
                print("not recorded")
                continue
            rc_text = input("Manual verification exit code (blank to skip): ").strip()
            verify_rc = None
            if rc_text:
                try:
                    verify_rc = int(rc_text)
                except ValueError:
                    print("exit code must be an integer; answer not recorded")
                    continue
            result = record_answer(cfg, state, row["id"], selected["id"], "", verify_rc)
            if not result.get("ok"):
                print("BLOCKED: %s" % result.get("blocked_reason", result.get("error")))
                for item in result.get("precondition") or []:
                    if item["rc"] != 0:
                        print("  guard rc=%s: %s" % (item["rc"], item["command"]))
                save(STATE, state)
                continue
            save(STATE, state)
            break
        if index + 1 < len(rows):
            print("\n" + "-" * 60 + "\n")
    close_session(state, "interactive", 0, "completed")
    save(STATE, state)
    rows = [describe_choice(c, state, gate) for c in cfg.get("choices", []) if isinstance(c, dict)]
    print("saved progress: %s" % progress(rows))
    return 0


def self_test() -> int:
    global CONFIG, STATE
    with tempfile.TemporaryDirectory(prefix="choices-guide-") as tmp:
        root = pathlib.Path(tmp)
        marker = root / "must-not-exist"
        cfg_path = root / "choices.json"
        state_path = root / "guide-state.json"
        gate_path = root / "gate-state.json"
        cfg = {
            "version": 1,
            "choices": [
                {
                    "id": "readonly-choice", "question": "Q1?", "why": "W1",
                    "recommended": "safe",
                    "options": [
                        {"id": "safe", "label": "Safe script", "kind": "script", "auto": True,
                         "commands": ["touch " + shlex.quote(str(marker))],
                         "verify": ["true"]},
                        {"id": "defer", "label": "Defer", "kind": "defer"},
                    ],
                },
                {
                    "id": "human-choice", "question": "Q2?", "why": "W2",
                    "recommended": "apply",
                    "options": [
                        {"id": "apply", "label": "Apply write", "kind": "human",
                         "commands": ["sudo true --apply"],
                         "precondition": ["true"],
                         "verify": ["true"]},
                        {"id": "blocked", "label": "Blocked", "kind": "script",
                         "commands": ["touch " + shlex.quote(str(marker))],
                         "precondition": ["false"], "blocked_reason": "guard failed"},
                    ],
                },
            ],
        }
        cfg_path.write_text(json.dumps(cfg))
        old_c, old_s = CONFIG, STATE
        CONFIG, STATE = cfg_path, state_path
        try:
            config = load(CONFIG)
            state = {}
            gate = {"choices": {"human-choice": {"selected": "apply", "status": "pending-human"}}}
            rows = [describe_choice(c, state, gate) for c in config["choices"]]
            assert rows[0]["options"][0]["risk"] == "changes-state"
            assert rows[0]["options"][1]["risk"] == "decision-only"
            assert rows[1]["choice_gate"]["selected"] == "apply"
            listing = render_list(rows)
            assert "full disclosure" in listing and "NOT run by this guide" in listing
            assert "why: W1" in listing and "blocked reason: guard failed" in listing

            result = record_answer(config, state, "readonly-choice", "safe", "test", probe_fn=probe)
            assert result["ok"] and result["executed"] is False
            assert not marker.exists(), "action command must not run"
            assert state["choices"]["readonly-choice"]["status"] == "action-pending"

            result = record_answer(config, state, "human-choice", "apply", "manual", probe_fn=probe)
            assert result["ok"] and not marker.exists()
            assert state["choices"]["human-choice"]["commands"] == ["sudo true --apply"]

            blocked = record_answer(config, state, "human-choice", "blocked", probe_fn=probe)
            assert not blocked["ok"] and blocked["blocked"]
            assert state["choices"]["human-choice"]["selected"] == "apply"
            assert not marker.exists()

            deferred = record_answer(config, state, "readonly-choice", "defer", probe_fn=probe)
            assert deferred["ok"] and state["choices"]["readonly-choice"]["status"] == "deferred"

            exit_res = record_exit(state, "readonly-choice", 7)
            assert exit_res["ok"] and exit_res["status"] == "verify-failed"
            exit_res = record_exit(state, "readonly-choice", 0)
            assert exit_res["ok"] and exit_res["status"] == "verified"
            close_session(state, "self-test", 0, "done")
            save(STATE, state)
            again = load(STATE)
            assert again["choices"]["readonly-choice"]["verify_rc"] == 0
            assert again["sessions"][-1]["exit_code"] == 0
            assert (again.get("history") or [])[-1]["action"] == "record-exit"
            counts = progress([describe_choice(c, again, gate) for c in config["choices"]])
            assert counts["answered"] == 2 and counts["verified"] == 1 and counts["failed"] == 0
            assert parse_pair("a=b") == ("a", "b") and parse_pair("bad") is None
        finally:
            CONFIG, STATE = old_c, old_s
    print("choices-guide: self-test PASS (disclosure + no action run + blocked guard + state + exit codes)")
    return 0


def main(argv=None) -> int:
    global CONFIG, STATE
    parser = argparse.ArgumentParser(
        description="Full-disclosure terminal guide for choice-gate choices. Never runs action or verification commands."
    )
    parser.add_argument("--config", default=str(CONFIG), help="choices config JSON")
    parser.add_argument("--state", default=str(STATE), help="guide state JSON")
    parser.add_argument("--gate-state", default=str(GATE_STATE),
                        help="choice-gate state JSON (read-only display)")
    parser.add_argument("--list", action="store_true", help="print full disclosure without prompts")
    parser.add_argument("--choice", default="", help="show one choice in full")
    parser.add_argument("--interactive", action="store_true", help="run the guided prompt loop")
    parser.add_argument("--answer", default="", metavar="ID=OPTION",
                        help="record an answer without running commands")
    parser.add_argument("--record-exit", default="", metavar="ID=CODE",
                        help="record manual verification exit code")
    parser.add_argument("--note", default="", help="note stored with an answer")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--self-test", action="store_true", help="offline self-test")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    CONFIG, STATE = pathlib.Path(args.config), pathlib.Path(args.state)
    cfg = load(CONFIG)
    if not cfg.get("choices"):
        print("choices-guide: cannot read choices from %s" % CONFIG, file=sys.stderr)
        return 2
    state = load(STATE)
    gate = load(pathlib.Path(args.gate_state))

    if args.answer:
        pair = parse_pair(args.answer)
        if not pair:
            print("use --answer <choice>=<option>", file=sys.stderr)
            return 2
        cid, oid = pair
        result = record_answer(cfg, state, cid, oid, args.note)
        if result.get("ok"):
            close_session(state, "answer", 0, cid + "=" + oid)
            save(STATE, state)
            if args.json:
                print(json.dumps(result, indent=1))
            else:
                record = result["choice"]
                print("recorded %s=%s status=%s (commands NOT run)" % (
                    cid, oid, record["status"]))
                if record["commands"]:
                    print("manual commands:")
                    for command in record["commands"]:
                        print("  $ %s" % command)
                if record["verify"]:
                    print("manual verify (then --record-exit %s=<code>):" % cid)
                    for command in record["verify"]:
                        print("  $ %s" % command)
                print("sync choice-gate manually: %s" % result["sync_command"])
            return 0
        if result.get("blocked"):
            close_session(state, "answer", 1, cid + "=" + oid + " blocked")
            save(STATE, state)
            if args.json:
                print(json.dumps(result, indent=1))
            else:
                print("BLOCKED %s=%s: %s" % (cid, oid, result.get("blocked_reason")))
                for item in result.get("precondition") or []:
                    if item["rc"] != 0:
                        print("  guard rc=%s: %s" % (item["rc"], item["command"]))
            return 1
        print("FAIL: %s" % result.get("error"), file=sys.stderr)
        return 1

    if args.record_exit:
        pair = parse_pair(args.record_exit)
        if not pair:
            print("use --record-exit <choice>=<exit_code>", file=sys.stderr)
            return 2
        cid, code_text = pair
        try:
            code = int(code_text)
        except ValueError:
            print("exit code must be an integer", file=sys.stderr)
            return 2
        result = record_exit(state, cid, code)
        if not result.get("ok"):
            print("FAIL: %s" % result.get("error"), file=sys.stderr)
            return 1
        close_session(state, "record-exit", 0, cid + "=" + str(code))
        save(STATE, state)
        if args.json:
            print(json.dumps(result, indent=1))
        else:
            print("recorded verify exit %s for %s: status=%s" % (
                code, cid, result["status"]))
        return 0 if code == 0 else 1

    if args.choice:
        choice = find_choice(cfg, args.choice)
        if not choice:
            print("unknown choice: " + args.choice, file=sys.stderr)
            return 2
        row = describe_choice(choice, state, gate)
        if args.json:
            print(json.dumps(row, indent=1))
        else:
            print(render_choice(row))
        return 0

    if args.list or args.json or not (args.interactive or sys.stdin.isatty()):
        rows = [describe_choice(c, state, gate) for c in cfg.get("choices", []) if isinstance(c, dict)]
        if args.json:
            print(json.dumps({"progress": progress(rows), "choices": rows,
                              "state": str(STATE), "config": str(CONFIG)}, indent=1))
        else:
            print(render_list(rows))
        return 0

    rc = interactive(cfg, state, gate)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
