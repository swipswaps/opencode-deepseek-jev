#!/usr/bin/env python3
"""stack-diagnostics.py — layered, provenance-first diagnostics for the wiring.

Every item answers:
  where   the layer (host, tailnet, edge, app, guard, agent, chat_db, gates)
  what    the check and measured value
  why     the reason/evidence and the exact command, file, or DB query
  status  PASS / WARN / FAIL / SKIP / INFO

The snapshot is written to data/observability/diagnostics.json for the D3
Lineage view and, with --write, to observability.db:diagnostics for queries.
The chat DB is read-only; its latest session id is linked into the snapshot and
never written. Secrets are never printed.

Usage:
  python3 scripts/stack-diagnostics.py                 # one pass, print
  python3 scripts/stack-diagnostics.py --json          # one pass, JSON
  python3 scripts/stack-diagnostics.py --write         # persist JSON + DB
  python3 scripts/stack-diagnostics.py --watch 10      # loop, persist each pass
  python3 scripts/stack-diagnostics.py --self-test

Exit: 0 no FAIL, 1 at least one FAIL, 2 usage/environment.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OBS = REPO / "data" / "observability"
FOIL = Path(os.environ.get("FOIL_REPO", "/home/owner/Documents/6af8cd4d-b390-83ea-80a1-abdf7f0df839/foil-cfd-site"))
if not FOIL.is_dir() and Path("/audit/foil-cfd-site").is_dir():
    FOIL = Path("/audit/foil-cfd-site")
GUARD_REPO = REPO / ".opencode" / "plugins" / "blacklist-guard.js"
GUARD_GLOBAL = Path.home() / ".config" / "opencode" / "plugins" / "blacklist-guard.js"
DIAG_JSON = OBS / "diagnostics.json"
DIAG_DB = OBS / "observability.db"
LINEAGE_JSON = OBS / "lineage.json"
TRIAGE_JSON = OBS / "lineage-triage.json"
SELFHEAL_LOG = OBS / "selfheal.log"
GUARD_LOG = OBS / "guard.log"
BUDGET = int(os.environ.get("CONTEXT_BUDGET", "200000") or 200000)
STATUS_RANK = {"FAIL": 4, "WARN": 3, "SKIP": 2, "PASS": 1, "INFO": 0}

SESSION = {"id": "", "title": "", "model": "", "tokens_input": 0, "cost": 0.0}
TSN = ""
HOST_ONLY = False


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def have(name: str) -> bool:
    return shutil.which(name) is not None


HOST_ONLY = have("tailscale") or Path("/var/run/docker.sock").exists()


def run(args: list[str], timeout: int = 5) -> tuple[int, str, str, int]:
    start = time.monotonic()
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        return 127, "", "not found", 0
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out or "", err or "timeout", int((time.monotonic() - start) * 1000)
    return proc.returncode, out or "", err or "", int((time.monotonic() - start) * 1000)


def http_probe(url: str, timeout: int = 5) -> tuple[int, int, str]:
    start = time.monotonic()
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, headers={"User-Agent": "stack-diagnostics"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read(65536).decode("utf-8", "replace")
            return int(resp.status), int((time.monotonic() - start) * 1000), body
    except urllib.error.HTTPError as exc:
        body = exc.read(65536).decode("utf-8", "replace")
        return int(exc.code), int((time.monotonic() - start) * 1000), body
    except Exception as exc:  # noqa: BLE001
        return 0, int((time.monotonic() - start) * 1000), str(exc)


def item(check: str, status: str, value: str, why: str, source: str, ms: int = 0) -> dict:
    return {"check": check, "status": status, "value": str(value)[:240],
            "why": str(why)[:300], "source": str(source)[:200], "ms": int(ms)}


def layer_status(items: list[dict]) -> str:
    statuses = {row["status"] for row in items}
    for status in ("FAIL", "WARN", "PASS", "INFO"):
        if status in statuses:
            return status
    return "SKIP"


def resolve_chat_db() -> str | None:
    env = os.environ.get("OPENCODE_DB")
    if env and Path(env).is_file():
        return env
    rc, out, _err, _ms = run([str(REPO / "scripts" / "db-path.sh")], 5)
    if rc == 0 and out.strip() and Path(out.strip()).is_file():
        return out.strip()
    for candidate in (REPO / "data" / "opencode" / "opencode.db",
                      Path.home() / ".local" / "share" / "opencode" / "opencode.db"):
        if candidate.is_file():
            return str(candidate)
    return None


def host_layer() -> list[dict]:
    items: list[dict] = []
    rows = Path("/proc/loadavg").read_text(encoding="utf-8").split()
    load1 = float(rows[0])
    cores = os.cpu_count() or 1
    items.append(item("load1", "WARN" if load1 > cores * 2 else "PASS",
                      f"{load1:.2f} on {cores} cores", "load relative to CPU count",
                      "/proc/loadavg"))
    mem = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, val = line.split(":", 1)
        mem[key] = int(val.strip().split()[0])
    avail = mem.get("MemAvailable", 0) // 1024
    total = mem.get("MemTotal", 1) // 1024
    pct = 100.0 * avail / total if total else 0
    items.append(item("memory", "WARN" if pct < 10 else "PASS",
                      f"{avail} MiB free of {total} MiB ({pct:.0f}%)",
                      "MemAvailable / MemTotal", "/proc/meminfo"))
    usage = shutil.disk_usage("/")
    disk_pct = 100.0 * usage.used / usage.total if usage.total else 0
    items.append(item("disk", "WARN" if disk_pct > 90 else "PASS",
                      f"{disk_pct:.0f}% used on /", "shutil.disk_usage('/')", "python:shutil"))
    up = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    items.append(item("uptime", "INFO", f"{up / 3600:.1f} h", "seconds since boot", "/proc/uptime"))
    for pressure in ("cpu", "io", "memory"):
        path = Path(f"/proc/pressure/{pressure}")
        if path.is_file():
            first = path.read_text(encoding="utf-8").splitlines()[0]
            items.append(item(f"pressure-{pressure}", "PASS" if "avg10=" in first else "INFO",
                              first.strip(), "some avg10/avg60/avg300", str(path)))
    return items


def tailnet_layer() -> list[dict]:
    global TSN
    items: list[dict] = []
    if not have("tailscale"):
        return [item("tailscale", "SKIP", "CLI absent", "tailscale not on PATH", "command -v tailscale")]
    rc, out, err, ms = run(["tailscale", "status", "--json"], 8)
    if rc != 0:
        return [item("identity", "FAIL", f"rc={rc}", err.strip()[:160], "tailscale status --json", ms)]
    try:
        data = json.loads(out)
    except Exception as exc:  # noqa: BLE001
        return [item("identity", "FAIL", "invalid JSON", str(exc), "tailscale status --json", ms)]
    self_node = data.get("Self") or {}
    TSN = str(self_node.get("DNSName") or "").rstrip(".")
    tailnet = (data.get("CurrentTailnet") or {}).get("Name", "")
    peers = data.get("Peer") or {}
    online = sum(1 for p in peers.values() if p.get("Online"))
    items.append(item("identity", "PASS" if TSN else "WARN",
                      f"dns={TSN or '-'} tailnet={tailnet or '-'}",
                      "Self.DNSName and CurrentTailnet.Name", "tailscale status --json", ms))
    items.append(item("peers", "PASS" if online else "WARN", f"{online}/{len(peers)} online",
                      "Peer[*].Online", "tailscale status --json"))
    rc, out, err, ms = run(["tailscale", "serve", "status"], 8)
    if rc == 0 and "8443" in out and "4174" in out:
        items.append(item("serve", "PASS", "8443 -> 127.0.0.1:4174",
                          "tailscale serve status contains the mapping", "tailscale serve status", ms))
    else:
        items.append(item("serve", "FAIL", "mapping missing", (out or err).strip()[:160],
                          "tailscale serve status", ms))
    rc, out, err, ms = run(["tailscale", "funnel", "status"], 8)
    text = (out or err).lower()
    if "funnel on" in text or "available on the internet" in text:
        items.append(item("funnel", "FAIL", "on", "Funnel is publicly reachable", "tailscale funnel status", ms))
    else:
        items.append(item("funnel", "PASS", "off/tailnet-only", "no public Funnel marker",
                          "tailscale funnel status", ms))
    return items


def edge_layer() -> list[dict]:
    items: list[dict] = []
    code, ms, _body = http_probe("https://127.0.0.1:5099/")
    used = "https"
    if code not in (200, 302, 307, 401):
        code, ms, _body = http_probe("http://127.0.0.1:5099/")
        used = "http"
    items.append(item("dashboard", "PASS" if code in (200, 302, 307, 401) else "FAIL",
                      f"{code}/{ms}ms via {used}", "401 is healthy (auth required)",
                      f"GET {used}://127.0.0.1:5099/", ms))
    for name, url, ok in (
        ("proxy", "http://127.0.0.1:4174/", (200, 302, 307)),
        ("backend", "http://127.0.0.1:8002/api/health", (200,)),
    ):
        if not HOST_ONLY:
            items.append(item(name, "SKIP", "host-only", "no tailscale/docker socket in this environment",
                              "host-only probe"))
            continue
        code, ms, body = http_probe(url)
        items.append(item(name, "PASS" if code in ok else "FAIL", f"{code}/{ms}ms",
                          (body or "no body")[:160], f"GET {url}", ms))
    if have("ss"):
        for port in (4174, 8002):
            rc, out, _err, _ms = run(["ss", "-ltnp", f"sport = :{port}"], 5)
            pid = re.search(r"pid=(\d+)", out or "")
            items.append(item(f"pid-{port}", "INFO", pid.group(1) if pid else "none",
                              "listener PID from ss", f"ss -ltnp 'sport = :{port}'"))
    return items


def app_layer(tailnet_items: list[dict]) -> list[dict]:
    global TSN
    items: list[dict] = []
    if not HOST_ONLY:
        return [item("app", "SKIP", "host-only", "no tailscale/docker socket in this environment",
                     "host-only probe")]
    _code, ms, body = http_probe("http://127.0.0.1:8002/api/health")
    try:
        health = json.loads(body)
        items.append(item("backend-health", "PASS" if health.get("status") else "WARN",
                          f"status={health.get('status')} solver={health.get('solver_available')} mesh={health.get('blockMesh_available')}",
                          "backend /api/health JSON", "GET http://127.0.0.1:8002/api/health", ms))
    except Exception:  # noqa: BLE001
        items.append(item("backend-health", "FAIL", "no JSON", body[:160],
                          "GET http://127.0.0.1:8002/api/health", ms))
    if TSN:
        for name, path in (("secure-app", "/"), ("secure-api", "/api/health")):
            url = f"https://{TSN}:8443{path}"
            code, ms, body = http_probe(url)
            items.append(item(name, "PASS" if code == 200 else "FAIL", f"{code}/{ms}ms",
                              (body or "no body")[:160], f"GET {url}", ms))
    else:
        items.append(item("secure-origin", "SKIP", "no Tailscale DNS name",
                          "tailscale identity unavailable", "tailscale status --json"))
    return items


def guard_layer() -> list[dict]:
    items: list[dict] = []
    guard = GUARD_REPO if GUARD_REPO.is_file() else GUARD_GLOBAL
    if not guard.is_file():
        return [item("file", "FAIL", "missing", "no guard plugin file", str(guard))]
    file_sha = sha256(guard.read_bytes()).hexdigest()[:12]
    loaded = ""
    events: list[dict] = []
    if GUARD_LOG.is_file():
        for line in GUARD_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
            try:
                row = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if row.get("verdict") == "loaded":
                loaded = str(row.get("sha") or "")[:12]
            events.append(row)
    stale = bool(loaded and loaded != file_sha)
    items.append(item("loaded", "WARN" if stale else "PASS" if loaded else "SKIP",
                      f"loaded={loaded or 'none'} file={file_sha} stale={int(stale)}",
                      "last loaded sha vs current file sha", str(GUARD_LOG)))
    recent = events[-5:]
    items.append(item("events", "INFO",
                      " ".join(str(e.get("verdict")) for e in recent) or "none",
                      "last five guard verdicts", str(GUARD_LOG)))
    if GUARD_GLOBAL.is_file() and GUARD_REPO.is_file():
        global_sha = sha256(GUARD_GLOBAL.read_bytes()).hexdigest()[:12]
        items.append(item("global-copy", "PASS" if global_sha == file_sha else "WARN",
                          f"repo={file_sha} global={global_sha}",
                          "repo and global guard bytes", str(GUARD_GLOBAL)))
    return items


def agent_layer() -> list[dict]:
    global SESSION
    db = resolve_chat_db()
    if not db:
        return [item("session", "SKIP", "chat DB not found", "no opencode.db", "db-path.sh")]
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute(
            "SELECT id,title,model,tokens_input,tokens_output,tokens_cache_read,cost,time_created "
            "FROM session ORDER BY time_created DESC LIMIT 1").fetchone()
        con.close()
    except Exception as exc:  # noqa: BLE001
        return [item("session", "FAIL", "query failed", str(exc), "opencode.db session", 0)]
    if not row:
        return [item("session", "SKIP", "no rows", "session table empty", "opencode.db session")]
    sid, title, model, tin, tout, tcache, cost, created = row
    try:
        mid = json.loads(model).get("id", model) if model else "(none)"
    except Exception:  # noqa: BLE001
        mid = str(model)
    SESSION = {"id": sid or "", "title": title or "", "model": mid, "tokens_input": int(tin or 0),
               "cost": float(cost or 0)}
    ratio = (int(tin or 0) / BUDGET) if BUDGET else 0
    status = "FAIL" if ratio > 1 else "WARN" if ratio >= 0.8 else "PASS"
    items = [
        item("session", "INFO", f"{sid[:14]} {mid}", "latest session by time_created",
             "opencode.db session", 0),
        item("context", status, f"{int(tin or 0)}/{BUDGET} ({ratio * 100:.0f}%)",
             "tokens_input / CONTEXT_BUDGET", "opencode.db session"),
        item("cost", "INFO", f"${float(cost or 0):.4f}",
             f"cache_read={int(tcache or 0)} output={int(tout or 0)}", "opencode.db session"),
        item("title", "INFO", (title or "")[:120], "session title", "opencode.db session"),
    ]
    return items


def chat_db_layer() -> list[dict]:
    items: list[dict] = []
    counts = {}
    opens: list[dict] = []
    generated = ""
    try:
        data = json.loads(LINEAGE_JSON.read_text(encoding="utf-8"))
        counts = dict(data.get("counts") or {})
        generated = str(data.get("generated") or "")
    except Exception as exc:  # noqa: BLE001
        items.append(item("counts", "SKIP", "lineage.json missing", str(exc), str(LINEAGE_JSON)))
    try:
        tri = json.loads(TRIAGE_JSON.read_text(encoding="utf-8"))
        opens = tri.get("open") or []
        counts["outstanding"] = len(opens)
        counts["openEvents"] = sum(int(row.get("events") or 0) for row in opens)
        for row in opens:
            items.append(item(f"open:{row.get('key')}", "WARN",
                              f"{row.get('events')} event(s) last={row.get('last') or 'none'}",
                              row.get("reason") or "unresolved signature",
                              str(TRIAGE_JSON)))
        if not opens:
            items.append(item("open", "PASS", "none", "no unresolved signatures", str(TRIAGE_JSON)))
    except Exception as exc:  # noqa: BLE001
        items.append(item("triage", "SKIP", "triage missing", str(exc), str(TRIAGE_JSON)))
    if counts:
        try:
            stale_json = LINEAGE_JSON.stat().st_mtime < TRIAGE_JSON.stat().st_mtime
        except OSError:
            stale_json = False
        items.insert(0, item("counts", "WARN" if stale_json else "INFO",
                             " ".join(f"{k}={counts.get(k)}" for k in
                                      ("failure", "win", "outstanding", "openEvents", "caught", "accepted", "fixedEvents")),
                             f"lineage.json generated={generated or 'unknown'}; open count reconciled with triage"
                             + ("; lineage.json is older than triage" if stale_json else ""),
                             str(LINEAGE_JSON)))
    return items


def gates_layer() -> list[dict]:
    items: list[dict] = []
    latest: dict[str, dict] = {}
    actions: list[dict] = []
    if SELFHEAL_LOG.is_file():
        for line in SELFHEAL_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.match(r"^(\S+)\s+(\{.*\})$", line)
            if m:
                try:
                    row = json.loads(m.group(2))
                except Exception:  # noqa: BLE001
                    continue
                if row.get("check"):
                    latest[row["check"]] = row
                continue
            m = re.match(r"^(\S+)\s+action=(.*)$", line)
            if m:
                actions.append({"ts": m.group(1), "action": m.group(2)})
    if latest:
        for check, row in latest.items():
            items.append(item(check, row.get("status", "INFO"),
                              row.get("detail", ""), row.get("action") or "selfheal check",
                              f"{SELFHEAL_LOG}:{check}"))
    else:
        try:
            gate = json.loads((OBS / "last-gate.json").read_text(encoding="utf-8"))
            items.append(item("last-gate", "PASS" if gate.get("failed") == 0 else "FAIL",
                              f"passed={gate.get('passed')} failed={gate.get('failed')}",
                              "last harness result", str(OBS / "last-gate.json")))
        except Exception:  # noqa: BLE001
            items.append(item("last-gate", "SKIP", "no selfheal log or last-gate",
                              "run selfheal-monitor.sh", str(SELFHEAL_LOG)))
    for action in actions[-5:]:
        items.append(item("action", "INFO", action["action"][:160],
                          f"at {action['ts']}", str(SELFHEAL_LOG)))
    return items


def collect() -> dict:
    ts = now_iso()
    tailnet = tailnet_layer()
    layers = {
        "host": host_layer(),
        "tailnet": tailnet,
        "edge": edge_layer(),
        "app": app_layer(tailnet),
        "guard": guard_layer(),
        "agent": agent_layer(),
        "chat_db": chat_db_layer(),
        "gates": gates_layer(),
    }
    summary: dict[str, int] = {}
    nodes: list[dict] = []
    edges: list[dict] = []
    ts_ms = int(time.time() * 1000)
    for layer, items in layers.items():
        status = layer_status(items)
        for row in items:
            summary[row["status"]] = summary.get(row["status"], 0) + 1
        nodes.append({
            "id": f"diag:layer:{layer}", "kind": "diag", "source": "diagnostics",
            "status": status, "sig": layer,
            "summary": f"{layer}: {status} ({len(items)} checks)",
            "why": "layer summary; see child checks", "evidence": "stack-diagnostics.py",
            "tsMs": ts_ms, "role": "layer", "layer": layer, "session": SESSION["id"],
        })
        for row in items:
            cid = f"diag:{layer}:{row['check']}"
            nodes.append({
                "id": cid, "kind": "diag", "source": "diagnostics",
                "status": row["status"], "sig": f"{layer} · {row['check']}",
                "summary": row["value"], "why": row["why"], "evidence": row["source"],
                "latency": row["ms"], "tsMs": ts_ms, "role": "check", "layer": layer,
                "check": row["check"], "value": row["value"], "session": SESSION["id"],
            })
            edges.append({"source": f"diag:layer:{layer}", "target": cid, "relation": "contains"})
    return {
        "ts": ts, "host": socket.gethostname(), "rev": (run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], 5)[1] or "").strip(),
        "session": SESSION, "layers": {k: {"status": layer_status(v), "items": v} for k, v in layers.items()},
        "summary": summary, "nodes": nodes, "edges": edges,
    }


def write_json(snapshot: dict, path: Path = DIAG_JSON) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


def write_db(snapshot: dict, path: Path = DIAG_DB) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=15)
    con.execute("PRAGMA busy_timeout=15000")
    with con:
        con.execute("""CREATE TABLE IF NOT EXISTS diagnostics (
            ts TEXT, host TEXT, rev TEXT, layer TEXT, check_name TEXT,
            status TEXT, value TEXT, why TEXT, source TEXT, latency_ms INTEGER,
            session_id TEXT)""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_diagnostics_ts ON diagnostics(ts)")
        con.execute("DELETE FROM diagnostics WHERE ts < datetime('now','-7 day')")
        for layer, data in snapshot["layers"].items():
            for row in data["items"]:
                con.execute(
                    "INSERT INTO diagnostics (ts,host,rev,layer,check_name,status,value,why,source,latency_ms,session_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (snapshot["ts"], snapshot["host"], snapshot["rev"], layer, row["check"],
                     row["status"], row["value"], row["why"], row["source"], row["ms"],
                     snapshot["session"].get("id", "")),
                )
    con.close()


def print_tree(snapshot: dict) -> None:
    print(f"=== stack diagnostics @ {snapshot['ts']} host={snapshot['host']} rev={snapshot['rev']} ===")
    for layer, data in snapshot["layers"].items():
        print(f"{layer:10} {data['status']:5} {len(data['items'])} checks")
        for row in data["items"]:
            print(f"  {row['check']:24} {row['status']:5} {row['value'][:58]:58} "
                  f"why={row['why'][:46]:46} source={row['source']} {row['ms']}ms")
    print("summary " + " ".join(f"{k}={v}" for k, v in sorted(snapshot["summary"].items())))


def fixture_snapshot() -> dict:
    items = [
        item("dashboard", "PASS", "401/3ms", "401 is healthy", "GET https://127.0.0.1:5099/", 3),
        item("proxy", "FAIL", "000/1ms", "connection refused", "GET http://127.0.0.1:4174/", 1),
    ]
    return {
        "ts": now_iso(), "host": "fixture", "rev": "fixture", "session": {"id": "ses_fixture"},
        "layers": {"edge": {"status": "FAIL", "items": items}},
        "summary": {"PASS": 1, "FAIL": 1},
        "nodes": [
            {"id": "diag:layer:edge", "kind": "diag", "source": "diagnostics", "status": "FAIL",
             "sig": "edge", "summary": "edge: FAIL (2 checks)", "why": "layer summary", "tsMs": 1},
            {"id": "diag:edge:dashboard", "kind": "diag", "source": "diagnostics", "status": "PASS",
             "sig": "edge · dashboard", "summary": "401/3ms", "why": "401 is healthy", "tsMs": 1},
        ],
        "edges": [{"source": "diag:layer:edge", "target": "diag:edge:dashboard", "relation": "contains"}],
    }


def self_test() -> int:
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="stack-diag-"))
    fail = 0
    snap = fixture_snapshot()
    write_json(snap, work / "diagnostics.json")
    write_db(snap, work / "observability.db")
    if json.loads((work / "diagnostics.json").read_text(encoding="utf-8"))["layers"]["edge"]["status"] != "FAIL":
        print("  FAIL fixture JSON"); fail = 1
    con = sqlite3.connect(str(work / "observability.db"))
    n = con.execute("SELECT COUNT(*) FROM diagnostics").fetchone()[0]
    status = con.execute("SELECT status FROM diagnostics WHERE check_name='proxy'").fetchone()[0]
    con.close()
    if n != 2 or status != "FAIL":
        print(f"  FAIL fixture DB rows={n} proxy={status}"); fail = 1
    if not snap["nodes"] or not snap["edges"]:
        print("  FAIL fixture graph"); fail = 1
    for child in work.iterdir():
        child.unlink()
    work.rmdir()
    print("stack-diagnostics: self-test " + ("PASS" if not fail else "FAIL"))
    return 1 if fail else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Layered, provenance-first stack diagnostics")
    ap.add_argument("--write", action="store_true", help="write diagnostics.json and observability.db")
    ap.add_argument("--json", action="store_true", help="print the JSON snapshot")
    ap.add_argument("--quiet", action="store_true", help="print only the summary")
    ap.add_argument("--watch", type=int, default=0, metavar="SECONDS")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.watch < 0:
        print("FAIL: --watch needs a positive interval", file=sys.stderr)
        return 2
    while True:
        snap = collect()
        if args.write:
            write_json(snap)
            try:
                write_db(snap)
            except Exception as exc:  # noqa: BLE001
                print(f"WARN: diagnostics DB write failed: {exc}", file=sys.stderr)
        if args.json:
            print(json.dumps(snap, indent=2))
        elif args.quiet:
            print(f"{snap['ts']} " + " ".join(f"{k}={v}" for k, v in sorted(snap["summary"].items())))
        else:
            print_tree(snap)
        if snap["summary"].get("FAIL"):
            rc = 1
        else:
            rc = 0
        if args.watch <= 0:
            return rc
        time.sleep(args.watch)


if __name__ == "__main__":
    raise SystemExit(main())
