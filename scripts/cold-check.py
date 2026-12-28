#!/usr/bin/env python3
"""cold-check.py - cache-bypassed offline recheck for handoff/closeout.

Rattle/AnTT separates a fast cached check from a cold recheck that ignores the
cache. The repo already has the fast path (`harness.sh` + `last-gate.json`) and
cached hashes (`doc-budget.sh` docs.json, `handoff-validate.py` handoff.json).
This is the additive cold equivalent: it never reads `last-gate.json`, writes
all tool state into a fresh temporary directory, and runs offline deterministic
checks directly.

Usage:
    ./scripts/cold-check.py [--full] [--json] [--repo PATH]
    ./scripts/cold-check.py --manifest FILE [--json] [--repo PATH]
    ./scripts/cold-check.py --timeout SECONDS [--json]
    ./scripts/cold-check.py --self-test

Default checks: scan-constraints, source-guard, capabilities (live),
handoff-validate --check, next-hole --self-test. --full adds lint,
test-hygiene, test-patterns, check-placeholders. A manifest JSON is a list of
{"name": ..., "argv": [...]} (or {"checks": [...]}) for offline fixtures.

Exit: 0 all checks PASS, 1 any FAIL/TIMEOUT, 2 usage/bad manifest.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def repo_root() -> Path:
    here = Path(__file__).resolve().parent
    c = here
    while c != c.parent:
        if (c / "opencode.json").is_file() and (c / "docker" / "Dockerfile").is_file():
            return c
        c = c.parent
    return here.parent


def default_checks(repo: Path, full: bool) -> list[dict]:
    s = repo / "scripts"
    checks = [
        {"name": "scan-constraints", "argv": [
            "python3", str(s / "scan-constraints.py"), str(s),
            "--exclude-dir", "archive", "--include", "*.sh", "--quiet"]},
        {"name": "source-guard", "argv": [
            "python3", str(s / "source-guard.py"), str(s),
            "--quiet", "--ext", ".py,.sh"]},
        {"name": "capabilities", "argv": ["node", str(s / "capabilities.mjs")]},
        {"name": "handoff-validate", "argv": [
            "python3", str(s / "handoff-validate.py"), "--check"]},
        {"name": "next-hole-self-test", "argv": [
            "python3", str(s / "next-hole.py"), "--self-test"]},
    ]
    if full:
        checks.extend([
            {"name": "lint", "argv": ["bash", str(s / "lint.sh")]},
            {"name": "test-hygiene", "argv": ["bash", str(s / "test-hygiene.sh")]},
            {"name": "test-patterns", "argv": ["bash", str(s / "test-patterns.sh")]},
            {"name": "check-placeholders", "argv": ["bash", str(s / "check-placeholders.sh")]},
        ])
    return checks


def load_manifest(path: str) -> list[dict]:
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("checks")
    if not isinstance(data, list) or not data:
        raise ValueError("manifest must be a non-empty checks list")
    checks = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError("manifest check %d is not an object" % index)
        name = str(item.get("name") or "").strip()
        argv = item.get("argv")
        if not name:
            raise ValueError("manifest check %d has no name" % index)
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError("manifest check %s needs a non-empty string argv" % name)
        checks.append({"name": name, "argv": argv})
    return checks


def isolated_env(state_dir: Path) -> dict:
    env = os.environ.copy()
    env["HARNESS_STATE"] = str(state_dir)
    env["LEDGER_DB"] = str(state_dir / "observability.db")
    env["GATE_TIMINGS"] = str(state_dir / "gate-timings.json")
    env["LOOP_LOCK_FILE"] = str(state_dir / "dev-loop.lock")
    env["COLD_CHECK"] = "1"
    env["COLD_CHECK_STATE"] = str(state_dir)
    env.pop("GATE_TIMEOUT", None)
    return env


def run_one(check: dict, cwd: Path, env: dict, timeout: float) -> dict:
    start = time.monotonic()
    proc = subprocess.Popen(
        check["argv"], cwd=str(cwd), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        rc = 124
    ms = int((time.monotonic() - start) * 1000)
    lines = [ln for ln in (out or "").splitlines() if ln.strip()]
    result = lines[-1][:300] if lines else ""
    status = "PASS" if (rc == 0 and not timed_out) else ("TIMEOUT" if timed_out else "FAIL")
    return {
        "name": check["name"],
        "argv": check["argv"],
        "rc": rc,
        "timed_out": timed_out,
        "status": status,
        "ms": ms,
        "result": result,
    }


def build_report(repo: Path, checks: list[dict], timeout: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="cold-check-") as td:
        state_dir = Path(td)
        env = isolated_env(state_dir)
        results = [run_one(c, repo, env, timeout) for c in checks]
        state_path = str(state_dir)
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    timed = sum(1 for r in results if r["status"] == "TIMEOUT")
    return {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": str(repo),
        "cold": True,
        "ignores": ["data/observability/last-gate.json"],
        "state_dir": state_path,
        "timeout": timeout,
        "passed": passed,
        "failed": failed,
        "timed_out": timed,
        "checks": results,
    }


def render_human(report: dict) -> str:
    lines = [
        "=== cold-check.py ===",
        "ts=%s repo=%s cold=%s timeout=%ss" % (
            report["ts"], report["repo"], str(report["cold"]).lower(), report["timeout"]),
    ]
    for item in report["checks"]:
        lines.append("  %-6s %-22s ms=%s %s" % (
            item["status"], item["name"], item["ms"], item["result"]))
    lines.append("cold-check: passed=%d failed=%d timed_out=%d" % (
        report["passed"], report["failed"], report["timed_out"]))
    return "\n".join(lines)


def self_test() -> int:
    checks = []
    failures = []

    def check(name: str, condition: bool) -> None:
        checks.append(name)
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        fixture_repo = root / "repo"
        (fixture_repo / "data" / "observability").mkdir(parents=True)
        (fixture_repo / "data" / "observability" / "last-gate.json").write_text(
            '{"ts":"stale","passed":99,"failed":0,"state":"complete"}\n', encoding="utf-8")

        pass_manifest = root / "pass.json"
        env_manifest = root / "env.json"
        fail_manifest = root / "fail.json"
        timeout_manifest = root / "timeout.json"
        bad_manifest = root / "bad.json"
        empty_manifest = root / "empty.json"
        env_cmd = (
            "import os, pathlib; "
            "p = pathlib.Path(os.environ['COLD_CHECK_STATE']) / 'seen.txt'; "
            "p.write_text(os.environ['HARNESS_STATE']); "
            "print(os.environ['HARNESS_STATE']); "
            "assert os.environ['LEDGER_DB'].startswith(os.environ['COLD_CHECK_STATE']); "
            "assert os.environ['COLD_CHECK'] == '1'"
        )
        pass_manifest.write_text(json.dumps({"checks": [
            {"name": "pass", "argv": ["python3", "-c", "print('ok')"]},
            {"name": "env", "argv": ["python3", "-c", env_cmd]},
        ]}), encoding="utf-8")
        env_manifest.write_text(json.dumps([
            {"name": "env", "argv": ["python3", "-c", env_cmd]},
        ]), encoding="utf-8")
        fail_manifest.write_text(json.dumps([
            {"name": "pass", "argv": ["python3", "-c", "print('ok')"]},
            {"name": "fail", "argv": ["python3", "-c", "import sys; print('bad'); sys.exit(3)"]},
        ]), encoding="utf-8")
        timeout_manifest.write_text(json.dumps([
            {"name": "slow", "argv": ["python3", "-c", "import time; time.sleep(5)"]},
        ]), encoding="utf-8")
        bad_manifest.write_text("{", encoding="utf-8")
        empty_manifest.write_text("[]", encoding="utf-8")

        rc, out = main(["--manifest", str(pass_manifest), "--repo", str(fixture_repo),
                        "--json", "--timeout", "30"], capture=True)
        parsed = json.loads(out) if rc in (0, 1) else {}
        check("manifest all pass exits 0", rc == 0)
        check("report counts 2 pass", parsed.get("passed") == 2 and parsed.get("failed") == 0)
        check("report marked cold", parsed.get("cold") is True)
        check("report names cold-check state", "cold-check-" in str(parsed.get("state_dir", "")))

        rc, out = main(["--manifest", str(env_manifest), "--repo", str(fixture_repo),
                        "--json", "--timeout", "30"], capture=True)
        env_report = json.loads(out)
        env_result = env_report["checks"][0]["result"]
        check("isolated HARNESS_STATE under temp", env_result == env_report["state_dir"])

        rc, out = main(["--manifest", str(fail_manifest), "--repo", str(fixture_repo),
                        "--json", "--timeout", "30"], capture=True)
        fail_report = json.loads(out)
        check("failing check exits 1", rc == 1 and fail_report["failed"] == 1)
        check("failing check result captured", fail_report["checks"][1]["result"] == "bad")
        check("stale passing last-gate ignored", fail_report["failed"] == 1)

        rc, out = main(["--manifest", str(timeout_manifest), "--repo", str(fixture_repo),
                        "--json", "--timeout", "0.2"], capture=True)
        timeout_report = json.loads(out)
        check("timeout exits 1", rc == 1 and timeout_report["timed_out"] == 1)
        check("timeout status recorded", timeout_report["checks"][0]["status"] == "TIMEOUT")

        rc, _ = main(["--manifest", str(bad_manifest), "--repo", str(fixture_repo)],
                     capture=True)
        check("malformed manifest exits 2", rc == 2)
        rc, _ = main(["--manifest", str(empty_manifest), "--repo", str(fixture_repo)],
                     capture=True)
        check("empty manifest exits 2", rc == 2)

        rc, out = main(["--manifest", str(fail_manifest), "--repo", str(fixture_repo)],
                       capture=True)
        check("human output names failing row", rc == 1 and "FAIL" in out and "fail" in out)

    print("=== cold-check.py --self-test ===")
    for name in checks:
        print("  %s %s" % ("PASS" if name not in failures else "FAIL", name))
    if failures:
        print("cold-check.py self-test FAIL (%d/%d)" % (len(failures), len(checks)))
        return 1
    print("cold-check.py self-test PASS (%d/%d)" % (len(checks), len(checks)))
    return 0


def main(argv: list[str], capture: bool = False):
    ap = argparse.ArgumentParser(
        description="Cache-bypassed offline recheck for handoff/closeout.")
    ap.add_argument("--full", action="store_true", help="include the full gate set")
    ap.add_argument("--manifest", help="offline check manifest JSON")
    ap.add_argument("--repo", help="repo/cwd to check (default: resolved repo root)")
    ap.add_argument("--timeout", type=float, default=600.0, help="per-check timeout seconds")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--self-test", action="store_true", help="run offline fixture checks")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    repo = Path(args.repo).resolve() if args.repo else repo_root()
    try:
        checks = load_manifest(args.manifest) if args.manifest else default_checks(repo, args.full)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if capture:
            return 2, "cold-check: %s" % exc
        print("cold-check: %s" % exc, file=sys.stderr)
        return 2
    if not repo.is_dir():
        if capture:
            return 2, "cold-check: repo not found: %s" % repo
        print("cold-check: repo not found: %s" % repo, file=sys.stderr)
        return 2

    report = build_report(repo, checks, args.timeout)
    text = json.dumps(report, indent=2) if args.json else render_human(report)
    rc = 0 if (report["failed"] == 0 and report["timed_out"] == 0) else 1
    if capture:
        return rc, text
    print(text)
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
