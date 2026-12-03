#!/usr/bin/env python3
"""pulse.py - one screen that answers: what is true, what needs me, what is
happening next. It is the abstraction layer over next-action, the issue
benchmark, and the choice gate; it does not replace them.

  ./scripts/pulse.py                 # human summary + writes pulse.json
  ./scripts/pulse.py --json
  ./scripts/pulse.py --open          # also open the dashboard /graph page
  ./scripts/pulse.py --refresh       # re-run the benchmark probes first
  ./scripts/pulse.py --self-test

No model calls. One bounded local probe of the decision router (/healthz,
ROUTER_URL override) so the pulse shows live router health; unreachable is
reported, never raised. Read-only except data/observability/pulse.json.
The dashboard serves the same document at /api/pulse.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser

REPO = pathlib.Path(__file__).resolve().parent.parent
ROUTER_URL = os.environ.get("ROUTER_URL", "http://172.28.0.1:8010/healthz")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path: pathlib.Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def atomic_write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def router_health(timeout: float = 2.0) -> dict:
    """Probe the live decision router /healthz. A local probe, no model calls.

    Never raises: an unreachable router is reported as reachable=false with the
    error, so pulse and the dashboard stay green and show the cause.
    """
    url = os.environ.get("ROUTER_URL", ROUTER_URL)
    doc = {"url": url, "reachable": False, "ts": now_iso()}
    if os.environ.get("PULSE_ROUTER_OFF") == "1":
        doc["error"] = "probe disabled (PULSE_ROUTER_OFF=1)"
        return doc
    try:
        req = urllib.request.Request(url, headers={"accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(65536)
        body = json.loads(raw or b"{}")
        doc.update({
            "reachable": True,
            "order": body.get("order") or [],
            "providers": body.get("providers") or [],
            "router_ts": body.get("ts"),
        })
    except Exception as e:
        doc["error"] = "%s: %s" % (type(e).__name__, e)
    return doc


def _last_line(path: pathlib.Path, limit: int = 200) -> str:
    try:
        text = path.read_bytes()[-8192:].decode("utf-8", "replace")
        lines = [x for x in text.splitlines() if x.strip()]
        return lines[-1][:limit] if lines else ""
    except Exception:
        return ""


def run_json(cmd: list[str], timeout: int, env=None, *, label: str = "", basis: str = ""):
    """Run a command with bounded, verbatim telemetry (RULES #91).

    A timeout is a measurement, not a bare sentence. Heartbeats and stall
    verdicts go to stderr so stdout stays machine-readable. On expiry the
    message carries the bound and its basis, elapsed time, progress samples,
    stall status, the last line of each stream, and the durable log paths.
    Durable logs live in logs/ (not /tmp; RULES #94).
    """
    if not label:
        label = pathlib.Path(cmd[1]).name if len(cmd) > 1 else pathlib.Path(cmd[0]).name
    safe = "".join(c if (c.isalnum() or c in "._-") else "-" for c in label)[:48]
    logs = REPO / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    outp = logs / ("pulse-%s.out" % safe)
    errp = logs / ("pulse-%s.err" % safe)
    poll_s = 2.0
    heartbeat_s = float(os.environ.get("PULSE_HEARTBEAT_S", "15"))
    stall_s = float(os.environ.get("PULSE_STALL_S", "240"))
    t0 = time.monotonic()
    last_sig = (-1, -1)
    last_progress = t0
    last_beat = t0
    samples = 0
    stalled_at = None
    timed_out = False
    rc = None
    try:
        with open(outp, "w", encoding="utf-8") as fo, open(errp, "w", encoding="utf-8") as fe:
            p = subprocess.Popen(cmd, stdout=fo, stderr=fe, text=True, env=env, cwd=str(REPO))
            while True:
                rc = p.poll()
                if rc is not None:
                    break
                now = time.monotonic()
                if now - t0 >= timeout:
                    timed_out = True
                    p.terminate()
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait()
                    break
                time.sleep(min(poll_s, max(0.1, timeout - (now - t0))))
                try:
                    sig = (outp.stat().st_size, errp.stat().st_size)
                except OSError:
                    sig = last_sig
                if sig != last_sig:
                    last_sig = sig
                    last_progress = time.monotonic()
                    samples += 1
                now = time.monotonic()
                if now - last_beat >= heartbeat_s:
                    last_beat = now
                    sys.stderr.write(
                        "[pulse] %s: elapsed=%.0fs bound=%ss out=%dB err=%dB last=%s\n" % (
                            label, now - t0, timeout, sig[0], sig[1],
                            _last_line(errp) or _last_line(outp)))
                    sys.stderr.flush()
                if stalled_at is None and (now - last_progress) >= stall_s:
                    stalled_at = now - t0
                    sys.stderr.write(
                        "[pulse] STALL %s: no output for %.0fs at elapsed=%.0fs; bound=%ss basis=%s; "
                        "last=%s; logs=%s,%s; next: inspect the log; do not raise the bound blindly\n" % (
                            label, now - last_progress, now - t0, timeout, basis or "floor",
                            _last_line(errp) or _last_line(outp), outp, errp))
                    sys.stderr.flush()
            elapsed = time.monotonic() - t0
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)

    out = outp.read_text(encoding="utf-8", errors="replace")
    err = errp.read_text(encoding="utf-8", errors="replace")
    if timed_out:
        stalled = "yes (no growth for %.0fs)" % stall_s if stalled_at is not None else "no (progressing at the bound)"
        return None, (
            "timeout after %ss (basis=%s); elapsed=%.0fs; samples=%d; stalled=%s; "
            "last stderr=%r; last stdout=%r; logs=%s,%s" % (
                timeout, basis or "floor", elapsed, samples, stalled,
                _last_line(errp), _last_line(outp), outp, errp))
    # A non-zero exit can still carry valid JSON (issue-benchmark returns 1 when
    # a metric FAILs). Separate content from transport (RULES #102): parse the
    # payload first; only treat rc as an error when there is no payload.
    try:
        data = json.loads(out)
        return data, ("" if rc == 0 else "rc=%s after %.1fs; content parsed" % (rc, elapsed))
    except Exception:
        if rc != 0:
            return None, "rc=%s after %.1fs; invalid json; last stderr=%r; logs=%s" % (
                rc, elapsed, _last_line(errp), errp)
        return None, "invalid json after %.1fs; last stderr=%r; logs=%s" % (elapsed, _last_line(errp), errp)


def build(root: pathlib.Path, refresh: bool) -> dict:
    notes = []
    router = router_health()
    na, err = run_json(["bash", str(root / "scripts" / "next-action.sh"), "--json"], 40)
    if na is None:
        notes.append("next-action: " + err)

    # Measured bound, not an arbitrary one (RULES #91). Basis, in order:
    # env override, 3x the last measured run, else the sum of the inner
    # probes (security 180s + session-health 90s + tunnel) plus margin.
    prior = read_json(root / "data" / "observability" / "benchmark.json", {}) or {}
    prior_ms = prior.get("duration_ms")
    env_to = os.environ.get("PULSE_BENCH_TIMEOUT", "")
    if refresh:
        if env_to.isdigit():
            bench_to = int(env_to)
            bench_basis = "env PULSE_BENCH_TIMEOUT=%ss" % bench_to
        elif prior_ms:
            bench_to = max(300, int(float(prior_ms) / 1000.0 * 3))
            bench_basis = "measured prior run %.0fs x3" % (float(prior_ms) / 1000.0)
        else:
            bench_to = 600
            bench_basis = "floor 600s, no prior sample (inner bounds 180+90+tunnel)"
        b, berr = run_json([sys.executable, str(root / "scripts" / "issue-benchmark.py"), "--run", "--json"],
                           bench_to, label="issue-benchmark", basis=bench_basis)
        if b is None:
            notes.append("benchmark: " + berr)
    else:
        b = read_json(root / "data" / "observability" / "benchmark.json", None)
        if b is None:
            b, berr = run_json([sys.executable, str(root / "scripts" / "issue-benchmark.py"), "--json"],
                               120, label="issue-benchmark-read", basis="floor 120s (cached JSON read)")
            if b is None:
                notes.append("benchmark: " + berr)

    ch, cerr = run_json([sys.executable, str(root / "scripts" / "choice-gate.py"), "--json"], 30)
    if ch is None:
        notes.append("choices: " + cerr)
        choices = []
    else:
        choices = ch.get("choices") or []

    us = read_json(root / "data" / "observability" / "usability.json", None) or {}
    gdoc = read_json(root / "data" / "observability" / "usability-guided.json", None) or {}
    guided = (gdoc.get("sessions") or [None])[0]
    metrics = (b or {}).get("metrics") or []
    bench_age_s = None
    try:
        bts = (b or {}).get("ts") or ""
        if bts:
            t0 = dt.datetime.strptime(bts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
            bench_age_s = int((dt.datetime.now(dt.timezone.utc) - t0).total_seconds())
            if bench_age_s > 3600:
                notes.append("benchmark is %dm old; run ./scripts/pulse.py --refresh" % (bench_age_s // 60))
    except Exception:
        bench_age_s = None
    attention = []
    for m in metrics:
        if m.get("verdict") in ("FAIL", "WARN"):
            attention.append({
                "kind": "metric", "area": m.get("area"), "id": m.get("metric"),
                "level": m.get("verdict"), "value": m.get("value"),
                "detail": m.get("detail", ""),
            })
    if guided:
        if guided.get("effectiveness") is not None and guided.get("effectiveness") < 0.9:
            attention.append({"kind": "metric", "area": "usability-guided", "id": "effectiveness",
                              "level": "FAIL", "value": guided.get("effectiveness"),
                              "detail": "guided session %s: %s/%s tasks" % (
                                  guided.get("id"), guided.get("completed"), guided.get("total"))})
        if guided.get("satisfaction_sus") is not None and guided.get("satisfaction_sus") < 68:
            attention.append({"kind": "metric", "area": "usability-guided", "id": "sus",
                              "level": "WARN", "value": guided.get("satisfaction_sus"),
                              "detail": "guided session %s SUS below the 68 average" % guided.get("id")})
    for f in (us.get("failures") or [])[:6]:
        attention.append({
            "kind": "metric", "area": "usability", "id": f.get("axis", "?") + "/" + f.get("metric", "?"),
            "level": "FAIL", "value": 0, "detail": f.get("detail", ""),
        })
    pending = [c for c in choices if not c.get("selected")]
    for c in pending:
        attention.append({
            "kind": "choice", "id": c.get("id"), "level": "DECIDE",
            "question": c.get("question"), "recommended": c.get("recommended"),
            "apply": "./scripts/choice-gate.py --apply %s=%s" % (c.get("id"), c.get("recommended")),
        })

    fails = [m for m in metrics if m.get("verdict") == "FAIL"]
    warns = [m for m in metrics if m.get("verdict") == "WARN"]
    if us.get("verdict") == "FAIL":
        fails = list(fails) + [{"area": "usability", "metric": "run", "value": us.get("fail_count", 0)}]
    if guided and guided.get("effectiveness") is not None and guided.get("effectiveness") < 0.9:
        fails = list(fails) + [{"area": "usability-guided", "metric": "effectiveness",
                                "value": guided.get("effectiveness")}]
    if fails:
        headline = "Attention: %d measured failure(s) - %s" % (
            len(fails), ", ".join("%s=%s" % (m["area"] + "/" + m["metric"], m["value"]) for m in fails[:3]))
    elif warns:
        headline = "Steady with residuals: %d warning(s), %d decision(s) pending" % (len(warns), len(pending))
    else:
        headline = "No measured failure; %d decision(s) pending" % len(pending)

    gate = (na or {}).get("last_gate") or {}
    docs = (na or {}).get("docs") or {}
    nxt = ((na or {}).get("next") or {}).get("text") or ""
    ext = (na or {}).get("external") or []
    tasks = (na or {}).get("tasks") or []

    auto = []
    for c in pending:
        rec = next((o for o in (c.get("options") or []) if o.get("id") == c.get("recommended")), {})
        if rec.get("auto"):
            auto.append({"choice": c.get("id"), "option": rec.get("id"),
                         "command": "./scripts/choice-gate.py --apply %s=%s" % (c.get("id"), rec.get("id"))})
    if nxt:
        auto.append({"choice": "queue", "option": "next-unit", "command": nxt[:240]})
    if ext:
        auto.append({"choice": "external", "option": "poll",
                     "command": "./scripts/issue-bridge.py poll --repo %s --number %s --gh" % (
                         ext[0].get("resource", "?").split("#")[0], ext[0].get("resource", "?").split("#")[-1])})

    return {
        "ts": now_iso(),
        "rev": (na or {}).get("rev", ""),
        "headline": headline,
        "gate": gate,
        "docs": docs,
        "since_gate": (na or {}).get("since_gate") or {},
        "next": nxt,
        "external": ext,
        "tasks": tasks,
        "blockers": (na or {}).get("blockers") or [],
        "scores": (b or {}).get("score") or {},
        "guided": {
            "id": guided.get("id"), "ts": guided.get("ts"), "participant": guided.get("participant"),
            "effectiveness": guided.get("effectiveness"), "efficiency_s": guided.get("efficiency_s"),
            "satisfaction_sus": guided.get("satisfaction_sus"),
            "completed": guided.get("completed"), "total": guided.get("total"),
        } if guided else None,
        "usability": {
            "verdict": us.get("verdict"), "mode": us.get("mode"), "ts": us.get("ts"),
            "effectiveness": us.get("effectiveness"), "efficiency_s": us.get("efficiency_s"),
            "satisfaction_sus": us.get("satisfaction_sus"),
            "fail_count": us.get("fail_count"), "skip_count": us.get("skip_count"),
            "axes": us.get("axes") or {}, "caveat": us.get("caveat") or "",
        } if us else None,
        "benchmark_ts": (b or {}).get("ts"),
        "benchmark_age_s": bench_age_s,
        "metrics": metrics,
        "skips": (b or {}).get("skips") or [],
        "attention": attention,
        "pending_choices": len(pending),
        "next_auto": auto,
        "links": {
            "dashboard": "http://127.0.0.1:5099/",
            "graph": "http://127.0.0.1:5099/graph",
            "explore": "http://127.0.0.1:5099/explore",
        },
        "router": router,
        "notes": notes,
    }


def human(p: dict) -> str:
    g = p.get("gate") or {}
    d = p.get("docs") or {}
    lines = [
        "=== PROJECT PULSE @ %s ===" % p["ts"],
        "rev %s   gate %s/%s   docs %s/%s   ahead? see since-gate" % (
            p.get("rev") or "?", g.get("passed", "?"), g.get("failed", "?"),
            d.get("tier1_tokens", "?"), d.get("budget", "?")),
        "HEADLINE: " + p.get("headline", ""),
    ]
    sc = p.get("scores") or {}
    if sc:
        parts = []
        for area in ("security", "stalls", "tunnel"):
            if sc.get(area) is not None:
                parts.append("%s=%s" % (area, sc[area]))
        if parts:
            lines.append("SCORES: " + "  ".join(parts))
    rt = p.get("router") or {}
    if rt:
        state = "up" if rt.get("reachable") else "down"
        order = ",".join(rt.get("order") or []) or "?"
        line = "ROUTER: %s order=%s url=%s" % (state, order, rt.get("url", "?"))
        if rt.get("error"):
            line += " err=" + str(rt["error"])[:90]
        lines.append(line)
    us = p.get("usability") or {}
    if us:
        eff = us.get("efficiency_s")
        lines.append("USABILITY: %s (mode=%s, effectiveness=%s, efficiency=%s, failures=%s) %s" % (
            us.get("verdict"), us.get("mode"),
            "n/a" if us.get("effectiveness") is None else us.get("effectiveness"),
            "n/a" if eff is None else str(eff) + "s",
            us.get("fail_count"), (us.get("ts") or "")))
    gd = p.get("guided") or {}
    if gd:
        lines.append("GUIDED: session %s (%s) effectiveness=%s efficiency=%s SUS=%s" % (
            gd.get("id"), gd.get("ts"), gd.get("effectiveness"),
            "n/a" if gd.get("efficiency_s") is None else str(gd.get("efficiency_s")) + "s",
            "n/a" if gd.get("satisfaction_sus") is None else gd.get("satisfaction_sus")))
    nxt = p.get("next")
    if nxt:
        lines.append("NEXT UNIT: " + nxt[:220])
    att = p.get("attention") or []
    if att:
        lines.append("-- needs attention (%d) --" % len(att))
        for a in att[:8]:
            if a["kind"] == "choice":
                lines.append("  DECIDE %-22s %s" % (a["id"], a.get("question")))
                lines.append("         recommended: %s -> %s" % (a.get("recommended"), a.get("apply")))
            else:
                lines.append("  %-5s %-22s %s" % (a.get("level"), a.get("id"), a.get("detail", "")[:120]))
    auto = p.get("next_auto") or []
    if auto:
        lines.append("-- next automatic --")
        for a in auto[:5]:
            lines.append("  %s" % a.get("command"))
    for n in p.get("notes") or []:
        lines.append("note: " + n)
    return "\n".join(lines)


def self_test() -> int:
    fail = 0
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        (root / "scripts").mkdir()
        (root / "data" / "observability").mkdir(parents=True)
        (root / "scripts" / "next-action.sh").write_text(
            "printf '%s' '{\"rev\":\"abc123\",\"last_gate\":{\"passed\":4,\"failed\":0},"
            "\"docs\":{\"tier1_tokens\":1,\"budget\":2},\"next\":{\"text\":\"unit\"},"
            "\"external\":[],\"tasks\":[],\"blockers\":[]}'\n")
        (root / "data" / "observability" / "benchmark.json").write_text(json.dumps({
            "metrics": [{"area": "stalls", "metric": "running_tools", "value": 2, "verdict": "FAIL", "detail": "x"}],
            "score": {"stalls": 0.0}, "skips": []}))
        (root / "scripts" / "choice-gate.py").write_text(
            "import json,sys\nprint(json.dumps({'choices':[{'id':'c','question':'q','recommended':'go',"
            "'selected':None,'options':[{'id':'go','auto':True}]}]}))\n")
        os.environ["PULSE_ROUTER_OFF"] = "1"
        try:
            p = build(root, refresh=False)
        finally:
            os.environ.pop("PULSE_ROUTER_OFF", None)
        if p["rev"] != "abc123":
            print("FAIL rev"); fail = 1
        if not p["attention"]:
            print("FAIL attention"); fail = 1
        if p["pending_choices"] != 1:
            print("FAIL pending"); fail = 1
        if "Attention" not in p["headline"]:
            print("FAIL headline", p["headline"]); fail = 1
        path = root / "data" / "observability" / "pulse.json"
        atomic_write(path, json.dumps(p, indent=1) + "\n")
        if not path.is_file():
            print("FAIL pulse not written"); fail = 1
    # RULES #91/#102: valid JSON on a non-zero exit is content, not transport
    # failure; a stalled command must name its bound, basis, and last sample.
    d, e = run_json([sys.executable, "-c",
                     "import json,sys; print(json.dumps({'ok':1})); sys.exit(1)"],
                    10, label="selftest-rc1", basis="self-test")
    if not d or d.get("ok") != 1 or "rc=1" not in e:
        print("FAIL rc=1 json", d, e); fail = 1
    os.environ["PULSE_STALL_S"] = "1"
    os.environ["PULSE_HEARTBEAT_S"] = "1"
    try:
        d2, e2 = run_json(["bash", "-c", "printf 'phase=1\\n'; sleep 3"], 2,
                          label="selftest-stall", basis="self-test floor 2s")
    finally:
        os.environ.pop("PULSE_STALL_S", None)
        os.environ.pop("PULSE_HEARTBEAT_S", None)
    if d2 is not None or "basis=self-test floor 2s" not in e2 or "stalled=" not in e2 or "samples=" not in e2:
        print("FAIL stall telemetry", d2, e2); fail = 1
    for nm in ("selftest-rc1", "selftest-stall"):
        for ext in (".out", ".err"):
            try:
                (REPO / "logs" / ("pulse-%s%s" % (nm, ext))).unlink()
            except OSError:
                pass
    print("pulse: self-test " + ("PASS" if fail == 0 else "FAIL"))
    return fail


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("PULSE_ROOT", str(REPO)))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    root = pathlib.Path(a.root).resolve()
    p = build(root, a.refresh)
    try:
        atomic_write(root / "data" / "observability" / "pulse.json", json.dumps(p, indent=1) + "\n")
    except Exception as e:
        p.setdefault("notes", []).append("pulse.json: " + type(e).__name__ + ": " + str(e))
    if a.json:
        print(json.dumps(p, indent=1))
    else:
        print(human(p))
    if a.open:
        try:
            webbrowser.open(p["links"]["graph"])
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
