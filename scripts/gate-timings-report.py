#!/usr/bin/env python3
"""gate-timings-report.py - read-only summary of measured gate durations.

Reads `data/observability/gate-timings.json` (written by gate-bound.py from
harness.sh PASS runs) and prints per-gate, per-environment sample counts,
min/p50/p95/max, and mean. This is the monitoring view for the cache decision:
if `lint` stops being the slow gate, revisit which gates are cacheable.

Usage:
    ./scripts/gate-timings-report.py [--repo PATH] [--file PATH] [--json]
    ./scripts/gate-timings-report.py --self-test

Read-only; writes nothing, makes no model or network call.
Exit: 0 report printed, 2 usage or unreadable/invalid timings file.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


def repo_root() -> Path:
    here = Path(__file__).resolve().parent
    c = here
    while c != c.parent:
        if (c / "opencode.json").is_file() and (c / "docker" / "Dockerfile").is_file():
            return c
        c = c.parent
    return here.parent


def summarize(samples: list) -> dict:
    values = sorted(float(x) for x in samples if isinstance(x, (int, float)))
    n = len(values)
    if n == 0:
        return {"n": 0, "min": None, "p50": None, "p95": None, "max": None, "mean": None}

    def pct(p: float) -> float:
        idx = max(0, min(n - 1, int(math.ceil(p * n)) - 1))
        return values[idx]

    return {
        "n": n,
        "min": values[0],
        "p50": pct(0.50),
        "p95": pct(0.95),
        "max": values[-1],
        "mean": round(sum(values) / n, 1),
    }


def build_report(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("timings root must be a JSON object")
    gates = {}
    for gate in sorted(data):
        envs = data[gate]
        if not isinstance(envs, dict):
            raise ValueError("gate %r must map environments to sample lists" % gate)
        gates[gate] = {}
        for env in sorted(envs):
            samples = envs[env]
            if not isinstance(samples, list):
                raise ValueError("gate %r env %r samples must be a list" % (gate, env))
            gates[gate][env] = summarize(samples)
    return {"gates": gates, "gates_n": len(gates)}


def render_human(report: dict) -> str:
    lines = ["=== gate-timings-report.py ==="]
    if report["gates_n"] == 0:
        lines.append("(no gates recorded)")
        return "\n".join(lines)
    lines.append("%-20s %-8s %4s %7s %7s %7s %7s %7s" % (
        "gate", "env", "n", "min_s", "p50_s", "p95_s", "max_s", "mean_s"))
    for gate, envs in report["gates"].items():
        for env, s in envs.items():
            if s["n"] == 0:
                lines.append("%-20s %-8s %4d %7s %7s %7s %7s %7s" % (
                    gate, env, 0, "-", "-", "-", "-", "-"))
            else:
                lines.append("%-20s %-8s %4d %7.1f %7.1f %7.1f %7.1f %7.1f" % (
                    gate, env, s["n"], s["min"], s["p50"], s["p95"],
                    s["max"], s["mean"]))
    return "\n".join(lines)


def self_test() -> int:
    import tempfile

    checks: list[str] = []
    failures: list[str] = []

    def check(name: str, condition: bool) -> None:
        checks.append(name)
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory(prefix="gate-timings-test-") as td:
        root = Path(td)
        good = root / "good.json"
        good.write_text(json.dumps({
            "lint": {"host": [10, 20, 30, 40, 50]},
            "empty": {"host": []},
            "pattern": {"sandbox": [100]},
        }), encoding="utf-8")
        bad = root / "bad.json"
        bad.write_text("{broken", encoding="utf-8")
        wrong = root / "wrong.json"
        wrong.write_text(json.dumps({"lint": {"host": "nope"}}), encoding="utf-8")

        rc, out = main(["--file", str(good), "--json"], capture=True)
        data = json.loads(out) if rc == 0 else {}
        lint = data.get("gates", {}).get("lint", {}).get("host", {})
        check("valid file exits 0", rc == 0)
        check("sample count is exact", lint.get("n") == 5)
        check("p95 nearest-rank is max for five samples", lint.get("p95") == 50.0)
        check("p50 is median", lint.get("p50") == 30.0)
        check("empty env keeps n=0 with nulls", data.get("gates", {}).get("empty", {}).get("host", {}).get("n") == 0
              and data["gates"]["empty"]["host"]["p95"] is None)
        check("gates sorted deterministically", list(data.get("gates", {})) == ["empty", "lint", "pattern"])

        rc, out = main(["--file", str(good)], capture=True)
        check("human output names gate and p95 column", rc == 0 and "lint" in out and "p95_s" in out)

        rc, _ = main(["--file", str(root / "missing.json")], capture=True)
        check("missing file exits 2", rc == 2)
        rc, _ = main(["--file", str(bad)], capture=True)
        check("bad JSON exits 2", rc == 2)
        rc, _ = main(["--file", str(wrong)], capture=True)
        check("wrong sample type exits 2", rc == 2)

    print("=== gate-timings-report.py --self-test ===")
    for name in checks:
        print("  %s %s" % ("PASS" if name not in failures else "FAIL", name))
    if failures:
        print("gate-timings-report.py self-test FAIL (%d/%d)" % (len(failures), len(checks)))
        return 1
    print("gate-timings-report.py self-test PASS (%d/%d)" % (len(checks), len(checks)))
    return 0


def main(argv: list[str], capture: bool = False):
    ap = argparse.ArgumentParser(
        description="Read-only summary of measured gate durations.")
    ap.add_argument("--repo", help="repo root (default: resolved repo root)")
    ap.add_argument("--file", help="explicit gate-timings.json path")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--self-test", action="store_true", help="run offline fixture checks")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    if args.file:
        path = Path(args.file)
    else:
        repo = Path(args.repo).resolve() if args.repo else repo_root()
        path = repo / "data" / "observability" / "gate-timings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        report = build_report(data)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        msg = "gate-timings-report: %s" % exc
        if capture:
            return 2, msg
        print(msg, file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2, sort_keys=True) if args.json else render_human(report)
    if capture:
        return 0, text
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
