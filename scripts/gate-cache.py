#!/usr/bin/env python3
"""gate-cache.py - definition-addressed incremental verdict cache for gates.

Blood's incremental checking idea adapted to the existing harness: hash the
gate definition and its declared dependencies, and reuse a prior PASSING
verdict only when that exact digest matches. Fail closed on any miss, error,
corrupt cache, unknown gate, or non-cacheable gate. State stays under
`<state>/data/observability/gate-cache.json` (default: the gate repo).

Only static file gates are cacheable. Gates that read live state (the session
database, the dashboard, or the tool-call ledger) are deliberately absent: a
file digest cannot prove their inputs unchanged, so they always run.

Usage:
    ./scripts/gate-cache.py --gate lint --check [--json]
    ./scripts/gate-cache.py --gate lint --record --rc 0 --elapsed 12
    ./scripts/gate-cache.py --gate lint --key
    ./scripts/gate-cache.py --self-test
    ./scripts/gate-cache.py --list [--json]

Options: --repo PATH, --state DIR (default $HARNESS_STATE or repo).
Exit: --check 0 fresh PASS / 1 stale or miss; --key 0; --record 0;
      2 usage error or non-cacheable/unknown gate; --self-test 0 pass / 1 fail.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA = 1

CACHEABLE = {
    "lint": {
        "globs": [
            "scripts/*.sh",
            "scripts/*.mjs",
            "scripts/*.py",
            ".opencode/plugins/*.js",
            "docker/*.sh",
        ],
        "tools": ["shellcheck", "node", "python3"],
        "why": "pure static file checks; no database or network input",
    },
}

NON_CACHEABLE = {
    "test-hygiene": "self-tests read the live session database and host tools",
    "test-patterns": "reads the live opencode session database",
    "check-placeholders": "scans the live session database cursor",
    "test-dashboard": "starts the live dashboard and browser probe",
}


def repo_root() -> Path:
    here = Path(__file__).resolve().parent
    c = here
    while c != c.parent:
        if (c / "opencode.json").is_file() and (c / "docker" / "Dockerfile").is_file():
            return c
        c = c.parent
    return here.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(131072)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def tool_state(name: str) -> str:
    found = shutil.which(name)
    if not found:
        return "%s:missing" % name
    p = Path(found)
    try:
        st = p.stat()
        return "%s:path=%s:size=%d:mtime=%d" % (name, p.resolve(), st.st_size, st.st_mtime_ns)
    except OSError:
        return "%s:stat-error" % name


def dependency_files(repo: Path, gate: str) -> list[tuple[str, Path]]:
    spec = CACHEABLE[gate]
    seen: dict[str, Path] = {}
    for pattern in spec["globs"]:
        for path in sorted(repo.glob(pattern)):
            if path.is_file():
                rel = path.relative_to(repo).as_posix()
                seen[rel] = path
    return sorted(seen.items())


def gate_key(repo: Path, gate: str) -> str:
    if gate not in CACHEABLE:
        raise ValueError("gate %r is not cacheable" % gate)
    parts = ["schema=%d" % SCHEMA, "gate=%s" % gate]
    script = repo / "scripts" / ("%s.sh" % gate)
    parts.append("script=%s:%s" % (
        script.relative_to(repo).as_posix(),
        sha256_file(script) if script.is_file() else "missing"))
    for rel, path in dependency_files(repo, gate):
        parts.append("file=%s:%s" % (rel, sha256_file(path)))
    for tool in CACHEABLE[gate]["tools"]:
        parts.append("tool=%s" % tool_state(tool))
    blob = "\n".join(parts).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def cache_path(state: Path) -> Path:
    return state / "data" / "observability" / "gate-cache.json"


def load_cache(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {"schema": SCHEMA, "gates": {}}
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return {"schema": SCHEMA, "gates": {}}
    gates = data.get("gates")
    if not isinstance(gates, dict):
        return {"schema": SCHEMA, "gates": {}}
    return {"schema": SCHEMA, "gates": gates}


def save_cache(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def check_gate(repo: Path, state: Path, gate: str) -> tuple[bool, str, str]:
    key = gate_key(repo, gate)
    path = cache_path(state)
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        return False, key, "miss:no-cache"
    except (OSError, ValueError):
        return False, key, "stale:unreadable-cache"
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return False, key, "stale:bad-schema"
    gates = data.get("gates")
    entry = gates.get(gate) if isinstance(gates, dict) else None
    if not isinstance(entry, dict):
        return False, key, "miss:no-entry"
    if entry.get("passed") is not True:
        return False, key, "stale:last-run-not-pass"
    if entry.get("key") != key:
        return False, key, "stale:dependency-changed"
    return True, key, "fresh"


def record_gate(repo: Path, state: Path, gate: str, rc: int, elapsed: float) -> dict:
    key = gate_key(repo, gate)
    path = cache_path(state)
    data = load_cache(path)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["gates"][gate] = {
        "key": key,
        "passed": rc == 0,
        "rc": rc,
        "elapsed": elapsed,
        "ts": ts,
    }
    save_cache(path, data)
    return data["gates"][gate]


def self_test() -> int:
    checks: list[str] = []
    failures: list[str] = []

    def check(name: str, condition: bool) -> None:
        checks.append(name)
        if not condition:
            failures.append(name)

    def run_cli(args: list[str]) -> tuple[int, str]:
        proc = subprocess.Popen(
            ["python3", str(Path(__file__).resolve())] + args,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, _ = proc.communicate()
        return proc.returncode, out

    with tempfile.TemporaryDirectory(prefix="gate-cache-test-") as td:
        root = Path(td)
        repo = root / "repo"
        state = repo
        (repo / "scripts").mkdir(parents=True)
        (repo / "docker").mkdir(parents=True)
        (repo / "opencode.json").write_text("{}\n", encoding="utf-8")
        (repo / "docker" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        for name in ("lint", "test-hygiene", "test-patterns", "check-placeholders"):
            script = repo / "scripts" / ("%s.sh" % name)
            script.write_text("#!/usr/bin/env bash\nprintf 'gate %s\\n'\n" % name, encoding="utf-8")
            script.chmod(0o755)
        (repo / "scripts" / "helper.sh").write_text("printf 'helper\\n'\n", encoding="utf-8")
        (repo / "scripts" / "lintsh-def.py").write_text("X = 1\n", encoding="utf-8")
        (repo / "docs").mkdir()
        (repo / "docs" / "note.md").write_text("hello\n", encoding="utf-8")

        rc, out = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("empty cache is a miss", rc == 1 and "miss" in out)

        rc1, out1 = run_cli(["--gate", "lint", "--key", "--repo", str(repo)])
        rc2, out2 = run_cli(["--gate", "lint", "--key", "--repo", str(repo)])
        key1 = out1.strip().split("key=")[-1]
        check("key is deterministic", rc1 == 0 and rc2 == 0 and out1 == out2 and len(key1) == 64)

        rc, out = run_cli(["--gate", "lint", "--record", "--rc", "0", "--elapsed", "3",
                           "--repo", str(repo)])
        check("record pass exits 0", rc == 0)
        check("record wrote cache file",
              (repo / "data" / "observability" / "gate-cache.json").is_file())
        rc, out = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("matching key is fresh", rc == 0 and "fresh" in out)

        rc, out = run_cli(["--gate", "lint", "--check", "--json", "--repo", str(repo)])
        data = json.loads(out) if rc in (0, 1) else {}
        check("json check reports fresh", rc == 0 and data.get("fresh") is True
              and data.get("gate") == "lint")

        (repo / "docs" / "note.md").write_text("unrelated change\n", encoding="utf-8")
        rc, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("unrelated file does not invalidate", rc == 0)

        (repo / "scripts" / "helper.sh").write_text("printf 'changed\\n'\n", encoding="utf-8")
        rc, out = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("changed dependency is stale", rc == 1 and "dependency-changed" in out)

        (repo / "scripts" / "helper.sh").write_text("printf 'helper\\n'\n", encoding="utf-8")
        rc, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("reverted dependency is fresh again", rc == 0)

        (repo / "scripts" / "new.sh").write_text("printf 'new\\n'\n", encoding="utf-8")
        rc, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("new matching file invalidates", rc == 1)
        (repo / "scripts" / "new.sh").unlink()
        rc, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("removed file restores fresh", rc == 0)

        rc, out = run_cli(["--gate", "lint", "--record", "--rc", "1", "--elapsed", "3",
                           "--repo", str(repo)])
        rc2, out2 = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("failed run invalidates cache", rc == 0 and rc2 == 1 and "not-pass" in out2)

        run_cli(["--gate", "lint", "--record", "--rc", "0", "--elapsed", "3",
                 "--repo", str(repo)])
        cache = repo / "data" / "observability" / "gate-cache.json"
        cache.write_text("{ broken", encoding="utf-8")
        rc, out = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("corrupt cache fails closed", rc == 1 and "unreadable-cache" in out)
        rc, _ = run_cli(["--gate", "lint", "--record", "--rc", "0", "--elapsed", "1",
                         "--repo", str(repo)])
        rc2, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo)])
        check("record repairs corrupt cache", rc == 0 and rc2 == 0)

        rc, out = run_cli(["--gate", "test-hygiene", "--check", "--repo", str(repo)])
        check("live-state gate is refused", rc == 2)
        rc, out = run_cli(["--gate", "nope", "--check", "--repo", str(repo)])
        check("unknown gate exits 2", rc == 2)
        rc, out = run_cli(["--list", "--json"])
        listing = json.loads(out) if rc == 0 else {}
        check("list names cacheable and refused gates",
              rc == 0 and "lint" in listing.get("cacheable", {})
              and "test-hygiene" in listing.get("non_cacheable", {}))

        other_state = root / "other-state"
        rc, _ = run_cli(["--gate", "lint", "--check", "--repo", str(repo),
                         "--state", str(other_state)])
        check("state isolation is a miss", rc == 1)

        fake_bin = root / "bin"
        fake_bin.mkdir()
        for tool in ("shellcheck", "node", "python3"):
            fake = fake_bin / tool
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o755)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
        rc, out = run_cli(["--gate", "lint", "--key", "--repo", str(repo)])
        os.environ["PATH"] = old_path
        check("tool change alters key", rc == 0 and key1 not in out)

        harness = repo_root() / "scripts" / "harness.sh"
        if harness.is_file():
            rc, out = run_cli(["--gate", "lint", "--record", "--rc", "0",
                               "--repo", str(repo)])
            fixtures = [
                "lint", "test-hygiene", "test-patterns", "check-placeholders",
            ]
            for name in fixtures:
                counter = repo / "scripts" / ("%s.sh" % name)
                count_file = repo / ("count-%s" % name)
                counter.write_text(
                    "#!/usr/bin/env bash\n"
                    "printf 'x\\n' >> '%s'\n"
                    "printf '=== %s result: 1 pass, 0 fail ===\\n'\n" % (count_file, name),
                    encoding="utf-8")
                counter.chmod(0o755)
            env = os.environ.copy()
            env["HARNESS_REPO"] = str(repo)
            env["HARNESS_STATE"] = str(repo)
            argv = ["bash", str(harness), "--fast", "--incremental", "--json"]
            proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            first, _ = proc.communicate()
            rc_first = proc.returncode
            proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            second, _ = proc.communicate()
            rc_second = proc.returncode

            def count_lines(name: str) -> int:
                p = repo / ("count-%s" % name)
                if not p.is_file():
                    return 0
                return len([x for x in p.read_text(encoding="utf-8").splitlines() if x])

            check("harness --incremental runs clean", rc_first == 0 and rc_second == 0)
            check("harness skips unchanged lint on second run",
                  count_lines("lint") == 1)
            check("harness still runs live-state gates",
                  count_lines("test-hygiene") == 2 and count_lines("test-patterns") == 2)
            report = json.loads(second.strip().splitlines()[-1]) if rc_second == 0 else {}
            gate_rows = {g.get("name"): g for g in report.get("gates", [])
                         if isinstance(g, dict)}
            check("harness JSON marks cached lint",
                  gate_rows.get("lint", {}).get("cached") is True
                  and gate_rows.get("test-hygiene", {}).get("cached") is not True)

    print("=== gate-cache.py --self-test ===")
    for name in checks:
        print("  %s %s" % ("PASS" if name not in failures else "FAIL", name))
    if failures:
        print("gate-cache.py self-test FAIL (%d/%d)" % (len(failures), len(checks)))
        return 1
    print("gate-cache.py self-test PASS (%d/%d)" % (len(checks), len(checks)))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="Definition-addressed incremental verdict cache for gates.")
    ap.add_argument("--gate", help="gate name")
    ap.add_argument("--check", action="store_true", help="exit 0 only on fresh cached PASS")
    ap.add_argument("--record", action="store_true", help="record a run verdict")
    ap.add_argument("--key", action="store_true", help="print the current dependency key")
    ap.add_argument("--rc", type=int, help="gate exit code for --record")
    ap.add_argument("--elapsed", type=float, default=0.0, help="gate elapsed seconds")
    ap.add_argument("--list", action="store_true", help="list cacheable gates")
    ap.add_argument("--repo", help="gate repo root (default: resolved repo root)")
    ap.add_argument("--state", help="state root (default: $HARNESS_STATE or repo)")
    ap.add_argument("--json", action="store_true", help="emit JSON only")
    ap.add_argument("--self-test", action="store_true", help="run offline fixture checks")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    if args.list:
        if args.json:
            print(json.dumps({"cacheable": CACHEABLE, "non_cacheable": NON_CACHEABLE},
                             indent=2, sort_keys=True))
        else:
            for name, spec in sorted(CACHEABLE.items()):
                print("cacheable: %s (%s)" % (name, spec["why"]))
            for name, why in sorted(NON_CACHEABLE.items()):
                print("never-cache: %s (%s)" % (name, why))
        return 0

    if not args.gate:
        print("gate-cache: --gate is required", file=sys.stderr)
        return 2
    if args.gate not in CACHEABLE:
        why = NON_CACHEABLE.get(args.gate, "unknown gate")
        print("gate-cache: refusing %r: %s" % (args.gate, why), file=sys.stderr)
        return 2
    modes = sum(1 for x in (args.check, args.record, args.key) if x)
    if modes != 1:
        print("gate-cache: choose exactly one of --check, --record, --key", file=sys.stderr)
        return 2
    if args.record and args.rc is None:
        print("gate-cache: --record requires --rc", file=sys.stderr)
        return 2

    repo = Path(args.repo).resolve() if args.repo else repo_root()
    if not repo.is_dir():
        print("gate-cache: repo not found: %s" % repo, file=sys.stderr)
        return 2
    if not (repo / "scripts" / ("%s.sh" % args.gate)).is_file():
        print("gate-cache: gate script missing: scripts/%s.sh" % args.gate, file=sys.stderr)
        return 2
    state = Path(args.state).resolve() if args.state else Path(
        os.environ.get("HARNESS_STATE") or str(repo)).resolve()

    if args.key:
        key = gate_key(repo, args.gate)
        if args.json:
            print(json.dumps({"gate": args.gate, "key": key}))
        else:
            print("gate=%s key=%s" % (args.gate, key))
        return 0
    if args.check:
        fresh, key, reason = check_gate(repo, state, args.gate)
        if args.json:
            print(json.dumps({"gate": args.gate, "fresh": fresh, "key": key,
                              "reason": reason}))
        else:
            print("gate=%s fresh=%s reason=%s key=%s" % (
                args.gate, str(fresh).lower(), reason, key))
        return 0 if fresh else 1
    entry = record_gate(repo, state, args.gate, args.rc, args.elapsed)
    if args.json:
        print(json.dumps({"gate": args.gate, "recorded": entry}))
    else:
        print("gate=%s recorded passed=%s rc=%d elapsed=%.1fs" % (
            args.gate, str(entry["passed"]).lower(), entry["rc"], entry["elapsed"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
