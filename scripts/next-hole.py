#!/usr/bin/env python3
"""next-hole.py - project existing tool JSON into ONE deterministic next hole.

The Rattle/AnTT style loop is "one open goal per turn". The repo already emits
machine-readable findings from harness.sh, answer-audit.py, audit-tool-calls.py
and capabilities.mjs, but each has a different shape. This read-only adapter
normalizes those shapes, sorts the open holes deterministically, and returns
only the first one plus the remaining count. It adds no new gate and calls no
model or network.

Usage:
    ./scripts/next-hole.py [FILE] [--format auto|harness|answer-audit|audit-tool-calls|capabilities]
                           [--json] [--self-test]

    FILE defaults to '-' (stdin). --format auto detects by top-level keys.
    Exit: 0 no open holes, 1 open holes (active_hole is set), 2 usage/bad input.

Constraints: read-only, offline, no subprocess, no network, no writes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import tempfile
from pathlib import Path

FORMATS = ("harness", "answer-audit", "audit-tool-calls", "capabilities")


def detect_format(data: object) -> str:
    if not isinstance(data, dict):
        raise ValueError("top-level JSON must be an object")
    if isinstance(data.get("gates"), list):
        return "harness"
    if isinstance(data.get("findings"), list):
        return "answer-audit"
    if isinstance(data.get("patterns"), dict):
        return "audit-tool-calls"
    if "unaccepted" in data or isinstance(data.get("capabilities"), list):
        return "capabilities"
    raise ValueError("cannot detect format from top-level keys")


def hole(hole_id: str, kind: str, target: str, line: int,
         predicate: str, context: str, hint: str = "") -> dict:
    return {
        "hole_id": hole_id,
        "kind": kind,
        "target": target,
        "line": line,
        "failing_predicate": predicate,
        "known_context": context,
        "hint": hint,
    }


def project_harness(data: dict) -> list[dict]:
    holes = []
    gates = data.get("gates")
    if not isinstance(gates, list):
        raise ValueError("harness input needs a gates[] array")
    for index, gate in enumerate(gates):
        if not isinstance(gate, dict):
            continue
        name = str(gate.get("name") or ("gate-%d" % index))
        rc = gate.get("rc")
        timed_out = bool(gate.get("timed_out"))
        failed = (rc not in (0, None)) or timed_out
        if not failed:
            continue
        result = str(gate.get("result") or "").strip()
        target = ("scripts/%s.sh" % name) if name else "scripts/harness.sh"
        predicate = "rc=0 and timed_out=false"
        if timed_out:
            predicate = "timed_out=false (bound=%s)" % gate.get("bound", "?")
        holes.append(hole(
            "harness:%s" % name,
            "gate",
            target,
            0,
            predicate,
            result or ("rc=%s timed_out=%s" % (rc, str(timed_out).lower())),
            "run ./scripts/harness.sh --fast and fix gate %s" % name,
        ))
    return holes


def project_answer_audit(data: dict) -> list[dict]:
    findings = data.get("findings")
    if not isinstance(findings, list):
        raise ValueError("answer-audit input needs a findings[] array")
    rows = []
    for raw in findings:
        if not isinstance(raw, dict):
            continue
        try:
            line = int(raw.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        kind = str(raw.get("kind") or "finding")
        reason = str(raw.get("reason") or "")
        rows.append((line, kind, reason))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return [
        hole(
            "answer-audit:%s:%d" % (kind, line),
            "answer-audit",
            "draft",
            line,
            "0 findings under --strict",
            reason,
            "fix the named answer-audit finding, then rerun --strict",
        )
        for line, kind, reason in rows
    ]


def project_audit_tool_calls(data: dict) -> list[dict]:
    patterns = data.get("patterns")
    if not isinstance(patterns, dict):
        raise ValueError("audit-tool-calls input needs a patterns object")
    rows = []
    for name, info in patterns.items():
        if not isinstance(info, dict):
            continue
        try:
            count = int(info.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        sessions = info.get("sessions")
        session_count = len(sessions) if isinstance(sessions, (dict, list)) else 0
        samples = info.get("samples") if isinstance(info.get("samples"), list) else []
        sample = str(samples[0]) if samples else ""
        rows.append((name, count, session_count, sample, info))
    rows.sort(key=lambda r: (-r[1], r[0]))
    out = []
    for name, count, session_count, sample, info in rows:
        target = str(data.get("db") or "data/opencode/opencode.db")
        context = "count=%d sessions=%d" % (count, session_count)
        if sample:
            context += " sample=" + sample.replace("\n", " ")[:200]
        out.append(hole(
            "audit-tool-calls:%s" % name,
            "tool-call",
            target,
            0,
            "pattern count=0",
            context,
            str(info.get("substitute") or "replace the blacklisted construct"),
        ))
    return out


def project_capabilities(data: dict) -> list[dict]:
    unaccepted = data.get("unaccepted")
    if not isinstance(unaccepted, list):
        unaccepted = []
    caps = data.get("capabilities")
    by_id = {}
    if isinstance(caps, list):
        for item in caps:
            if isinstance(item, dict) and item.get("id"):
                by_id[str(item["id"])] = item
    ids = sorted({str(i) for i in unaccepted})
    out = []
    for cap_id in ids:
        item = by_id.get(cap_id) or {}
        status = str(item.get("status") or "UNACCEPTED")
        level = str(item.get("evidence_level") or "?")
        detail = str(item.get("reason") or item.get("title") or "")
        out.append(hole(
            "capabilities:%s" % cap_id,
            "capability",
            "scripts/capabilities.json",
            0,
            "status=GREEN or accepted_degraded",
            ("status=%s evidence=%s %s" % (status, level, detail)).strip(),
            "wire the missing implementation/registration/test or record an explicit waiver",
        ))
    return out


PROJECTORS = {
    "harness": project_harness,
    "answer-audit": project_answer_audit,
    "audit-tool-calls": project_audit_tool_calls,
    "capabilities": project_capabilities,
}


def build_report(data: object, fmt: str = "auto",
                 ts: str | None = None) -> dict:
    detected = detect_format(data) if fmt in ("auto", "", None) else fmt
    if detected not in PROJECTORS:
        raise ValueError("unknown format: %s" % detected)
    holes = PROJECTORS[detected](data)
    stamp = ts or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "ts": stamp,
        "source": detected,
        "open_holes": len(holes),
        "remaining": max(0, len(holes) - 1),
        "hole_ids": [h["hole_id"] for h in holes],
        "active_hole": holes[0] if holes else None,
    }


def render_human(report: dict) -> str:
    lines = [
        "=== next-hole.py ===",
        "ts=%s source=%s open_holes=%d remaining=%d" % (
            report["ts"], report["source"], report["open_holes"], report["remaining"]),
    ]
    active = report.get("active_hole")
    if active:
        lines.extend([
            "active: %s" % active["hole_id"],
            "target: %s (line %s)" % (active["target"], active["line"]),
            "predicate: %s" % active["failing_predicate"],
            "context: %s" % active["known_context"],
        ])
        if active.get("hint"):
            lines.append("hint: %s" % active["hint"])
    else:
        lines.append("active: none (no open holes)")
    return "\n".join(lines)


def parse_text(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        for line in reversed(raw.splitlines()):
            stripped = line.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                try:
                    return json.loads(stripped)
                except json.JSONDecodeError:
                    continue
        raise


def read_input(path: str) -> object:
    if path in ("", "-"):
        raw = sys.stdin.read()
    else:
        raw = Path(path).read_text(encoding="utf-8")
    return parse_text(raw)


def self_test() -> int:
    checks = []
    failures = []

    def check(name: str, condition: bool) -> None:
        checks.append(name)
        if not condition:
            failures.append(name)

    clean = build_report(
        {"ts": "t", "rev": "r", "passed": 4, "failed": 0, "gates": [
            {"name": "lint", "rc": 0, "result": "ok", "timed_out": False},
        ]}, ts="2026-01-01T00:00:00Z")
    check("clean harness -> 0 holes", clean["open_holes"] == 0 and clean["active_hole"] is None)
    check("clean harness -> source harness", clean["source"] == "harness")

    failed = build_report(
        {"gates": [
            {"name": "lint", "rc": 0, "result": "ok", "timed_out": False},
            {"name": "test-hygiene", "rc": 1, "result": "FAIL x", "timed_out": False},
            {"name": "test-patterns", "rc": 0, "result": "ok", "timed_out": False},
            {"name": "check-placeholders", "rc": 124, "result": "timed out", "timed_out": True},
        ]}, ts="2026-01-01T00:00:00Z")
    check("failed harness -> 2 holes", failed["open_holes"] == 2 and failed["remaining"] == 1)
    check("harness picks first failure", failed["active_hole"]["hole_id"] == "harness:test-hygiene")
    check("harness target", failed["active_hole"]["target"] == "scripts/test-hygiene.sh")
    check("harness ids ordered", failed["hole_ids"] == ["harness:test-hygiene", "harness:check-placeholders"])

    timed = build_report(
        {"gates": [{"name": "lint", "rc": 0, "result": "", "timed_out": True, "bound": 60}]},
        ts="2026-01-01T00:00:00Z")
    check("timed out counts as hole", timed["open_holes"] == 1 and "timed_out=false" in timed["active_hole"]["failing_predicate"])

    audit = build_report(
        {"audit_mode": True, "findings": [
            {"line": 9, "kind": "no_source", "reason": "no url"},
            {"line": 2, "kind": "no_measurement", "reason": "no count"},
            {"line": 2, "kind": "no_failure", "reason": "no failure"},
        ]}, ts="2026-01-01T00:00:00Z")
    check("answer-audit -> 3 holes", audit["open_holes"] == 3 and audit["remaining"] == 2)
    check("answer-audit deterministic first", audit["active_hole"]["hole_id"] == "answer-audit:no_failure:2")
    check("answer-audit source", audit["source"] == "answer-audit")

    calls = build_report(
        {"db": "/tmp/x.db", "patterns": {
            "sed": {"count": 2, "sessions": {"s": 2}, "samples": ["sed -i x"], "substitute": "python3"},
            "echo": {"count": 5, "sessions": {"s": 5}, "samples": ["echo hi"], "substitute": "printf"},
            "set -e": {"count": 0, "sessions": {}, "samples": [], "substitute": "pipefail"},
        }}, ts="2026-01-01T00:00:00Z")
    check("audit-tool-calls -> 2 holes", calls["open_holes"] == 2)
    check("audit-tool-calls picks highest count", calls["active_hole"]["hole_id"] == "audit-tool-calls:echo")
    check("audit-tool-calls context", "count=5" in calls["active_hole"]["known_context"])

    caps = build_report(
        {"counts": {"GREEN": 1, "DEGRADED": 1, "MISSING": 1},
         "unaccepted": ["b", "a"],
         "capabilities": [
             {"id": "a", "status": "MISSING", "evidence_level": "E0"},
             {"id": "b", "status": "DEGRADED", "evidence_level": "E2"},
             {"id": "c", "status": "GREEN", "evidence_level": "E5"},
         ]}, ts="2026-01-01T00:00:00Z")
    check("capabilities -> 2 holes", caps["open_holes"] == 2)
    check("capabilities sorted by id", caps["active_hole"]["hole_id"] == "capabilities:a")

    try:
        build_report({"unknown": True}, ts="2026-01-01T00:00:00Z")
        check("unknown shape rejected", False)
    except ValueError:
        check("unknown shape rejected", True)

    with tempfile.TemporaryDirectory() as td:
        fixture = Path(td) / "audit.json"
        fixture.write_text(json.dumps({"findings": []}), encoding="utf-8")
        rc_clean = main([str(fixture), "--json"], capture=True)
        check("file input clean exits 0", rc_clean[0] == 0 and json.loads(rc_clean[1])["open_holes"] == 0)
        fixture.write_text(json.dumps({"findings": [
            {"line": 4, "kind": "no_source", "reason": "no url"}]}), encoding="utf-8")
        rc_hole = main([str(fixture)], capture=True)
        check("file input hole exits 1", rc_hole[0] == 1 and "active: answer-audit:no_source:4" in rc_hole[1])
        bad = Path(td) / "bad.json"
        bad.write_text("{", encoding="utf-8")
        rc_bad = main([str(bad)], capture=True)
        check("malformed input exits 2", rc_bad[0] == 2)
        noisy = Path(td) / "noisy.json"
        noisy.write_text("ledger: recorded GATE\n" + json.dumps(
            {"gates": [{"name": "lint", "rc": 1, "result": "FAIL"}]}) + "\n", encoding="utf-8")
        rc_noisy = main([str(noisy), "--json"], capture=True)
        check("noisy harness output still parsed", rc_noisy[0] == 1 and
              json.loads(rc_noisy[1])["active_hole"]["hole_id"] == "harness:lint")

    print("=== next-hole.py --self-test ===")
    for name in checks:
        print("  %s %s" % ("PASS" if name not in failures else "FAIL", name))
    if failures:
        print("next-hole.py self-test FAIL (%d/%d)" % (len(failures), len(checks)))
        return 1
    print("next-hole.py self-test PASS (%d/%d)" % (len(checks), len(checks)))
    return 0


def main(argv: list[str], capture: bool = False):
    ap = argparse.ArgumentParser(
        description="Project existing tool JSON into one deterministic next hole.")
    ap.add_argument("file", nargs="?", default="-", help="input JSON path, or - for stdin")
    ap.add_argument("--format", default="auto",
                    choices=("auto",) + FORMATS, help="input format (default: auto)")
    ap.add_argument("--json", action="store_true", help="emit the report as JSON")
    ap.add_argument("--self-test", action="store_true", help="run offline fixture checks")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    try:
        data = read_input(args.file)
        report = build_report(data, args.format)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if capture:
            return 2, "next-hole: %s" % exc
        print("next-hole: %s" % exc, file=sys.stderr)
        return 2

    text = json.dumps(report, indent=2) if args.json else render_human(report)
    rc = 1 if report["open_holes"] else 0
    if capture:
        return rc, text
    print(text)
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
