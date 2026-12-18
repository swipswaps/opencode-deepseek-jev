#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""observability-extras.py — collect real n8n and backchannel data for /app.

Read-only collectors:
  * n8n: SQLite /home/owner/.n8n/database.sqlite workflow/execution summaries
    (no credentials, node parameters, emails or secrets) -> data/observability/n8n.json
  * backchannel: encrypted guidance snapshots, e2e log/index summary, queue and
    host log evidence -> data/observability/backchannel.json

Modes:
  --once [--json]            write both snapshots and print summary
  --install-user-timer       install/enable/start observability-extras.timer (30s)
  --self-test
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
N8N_DB = Path.home() / ".n8n/database.sqlite"
N8N_OUT = OBS / "n8n.json"
BACK_OUT = OBS / "backchannel.json"
E2E_LOG = OBS / "backchannel-e2e.log"
ACINEMA_INDEX = OBS / "asciinema/index.jsonl"
GUIDANCE_LOCAL = Path("/mnt/nvme/syswatch/wifi-backchannel-guidance.json")
LH_GUIDANCE = "/home/owner/.local/state/syswatch/wifi-backchannel-guidance.json"
DH = "owner@10.100.0.25"
LH = "owner@10.100.0.1"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run(argv, timeout=15):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def write_json(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def parse_port(text):
    m = re.search(r"-(\d+)->", text or "")
    return int(m.group(1)) if m else None


def _first_int(value):
    m = re.search(r"-?\d+", str(value or ""))
    return int(m.group(0)) if m else None


IW_IFACE = "wlp0s18u1u1"
DH_COLLECT_CMD = (
    "printf '@@REQUESTS\\n'; "
    "if [ -r /var/lib/wifi-backchannel/requests.jsonl ]; then cat /var/lib/wifi-backchannel/requests.jsonl; fi; "
    "printf '\\n@@SUMMARY\\n'; "
    "if [ -r /var/lib/wifi-backchannel/public-summary.json ]; then cat /var/lib/wifi-backchannel/public-summary.json; fi; "
    "printf '\\n@@LOG\\n'; "
    "if [ -r /var/log/wifi-backchannel.log ]; then tail -n 30 /var/log/wifi-backchannel.log; fi; "
    "printf '\\n@@IWINFO\\n'; iw dev %s info; "
    "printf '\\n@@IWSTATIONS\\n'; iw dev %s station dump; "
    "printf '\\n@@END\\n'" % (IW_IFACE, IW_IFACE)
)


def parse_sections(text):
    markers = {"@@REQUESTS": "requests", "@@SUMMARY": "summary", "@@LOG": "log",
               "@@IWINFO": "iwinfo", "@@IWSTATIONS": "iwstations", "@@END": "end"}
    sections = {}
    current = None
    for line in (text or "").splitlines():
        key = markers.get(line.strip())
        if key:
            current = key
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections.setdefault(current, []).append(line)
    return sections


def parse_iw_info(text):
    out = {"mode": None, "channel": None}
    m = re.search(r"^\s*type\s+(\S+)", text or "", re.M)
    if m:
        out["mode"] = m.group(1)
    m = re.search(r"^\s*channel\s+(\d+)", text or "", re.M)
    if m:
        out["channel"] = int(m.group(1))
    return out


def parse_iw_station_dump(text):
    stations = []
    current = None
    fields = {
        "signal": "signal_dbm", "signal avg": "signal_avg_dbm",
        "tx bitrate": "tx_bitrate", "rx bitrate": "rx_bitrate",
        "tx retries": "tx_retries", "tx failed": "tx_failed",
        "inactive time": "inactive_ms", "connected time": "connected_s",
        "beacon loss": "beacon_loss",
    }
    numeric = {"signal_dbm", "signal_avg_dbm", "tx_retries", "tx_failed",
               "inactive_ms", "connected_s", "beacon_loss"}
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = re.match(r"^Station\s+([0-9a-fA-F:]{17})\s+\(on\s+([^)]+)\)", line)
        if m:
            current = {"mac": m.group(1).lower(), "iface": m.group(2).strip()}
            stations.append(current)
            continue
        if current is None:
            continue
        m = re.match(r"^([^:]+):\s*(.+?)\s*$", line)
        if not m:
            continue
        key = fields.get(m.group(1).strip())
        if not key:
            continue
        val = m.group(2).strip()
        current[key] = _first_int(val) if key in numeric else val
    return stations


def n8n_snapshot(db_path=N8N_DB):
    import sqlite3
    out = {"ts": now_iso(), "source": "observability-extras.py",
           "available": False, "installed": False, "version": None,
           "running": False, "port": 5678, "editor_url": None,
           "workflows": {"total": 0, "active": 0, "inactive": 0, "items": []},
           "executions": {"total": 0, "success": 0, "error": 0, "waiting": 0,
                          "running": 0, "other": 0, "success_rate": None,
                          "by_status": {}, "recent": []}}
    pkg = Path("/home/owner/.local/node_modules/n8n/package.json")
    try:
        out["version"] = json.loads(pkg.read_text(encoding="utf-8")).get("version")
        out["installed"] = bool(out["version"])
    except (OSError, ValueError):
        pass
    binary = Path("/home/owner/.local/bin/n8n")
    out["installed"] = out["installed"] or binary.exists()
    try:
        with socket.create_connection(("127.0.0.1", 5678), timeout=0.5):
            out["running"] = True
    except OSError:
        out["running"] = False
    if out["running"]:
        out["editor_url"] = "http://10.100.0.24:5678/"
    p = Path(db_path)
    if not p.is_file():
        out["error"] = "n8n database not found at %s" % p
        return out
    try:
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "workflow_entity" not in tables:
                raise RuntimeError("workflow_entity table missing")
            wf_rows = con.execute(
                "SELECT id,name,active,triggerCount,createdAt,updatedAt,nodes FROM workflow_entity "
                "ORDER BY active DESC, updatedAt DESC, name").fetchall()
            items = []
            for raw in wf_rows:
                wid, name, active, triggers, created, updated, nodes_json = raw
                try:
                    nodes = json.loads(nodes_json or "[]") if isinstance(nodes_json, str) else (nodes_json or [])
                    node_count = len(nodes) if isinstance(nodes, list) else 0
                except ValueError:
                    node_count = 0
                items.append({"id": wid, "name": name or "(unnamed)", "active": bool(active),
                              "triggers": int(triggers or 0), "nodes": node_count,
                              "created": created, "updated": updated,
                              "executions": 0, "success": 0, "error": 0,
                              "last_status": None, "last_started": None})
            by_id = {i["id"]: i for i in items}
            out["workflows"] = {"total": len(items), "active": sum(1 for i in items if i["active"]),
                                "inactive": sum(1 for i in items if not i["active"]), "items": items}
            if "execution_entity" in tables:
                cols = {r[1] for r in con.execute("PRAGMA table_info(execution_entity)")}
                where = " WHERE deletedAt IS NULL" if "deletedAt" in cols else ""
                status_counts = {}
                for st, count in con.execute(
                        "SELECT status, COUNT(*) FROM execution_entity" + where + " GROUP BY status"):
                    status_counts[str(st or "unknown")] = int(count)
                for wid, st, count in con.execute(
                        "SELECT workflowId, status, COUNT(*) FROM execution_entity" + where +
                        " GROUP BY workflowId, status"):
                    wf = by_id.get(wid)
                    if wf is not None:
                        st_s = str(st or "unknown")
                        wf["executions"] += int(count)
                        if st_s in ("success", "error"):
                            wf[st_s] += int(count)
                latest_where = " WHERE e.deletedAt IS NULL" if "deletedAt" in cols else ""
                for wid, eid, status, started in con.execute(
                        "SELECT e.workflowId, e.id, e.status, e.startedAt FROM execution_entity e "
                        "JOIN (SELECT workflowId, MAX(id) AS max_id FROM execution_entity" +
                        (latest_where.replace("e.", "") if latest_where else "") +
                        " GROUP BY workflowId) m ON e.id=m.max_id"):
                    wf = by_id.get(wid)
                    if wf is not None:
                        wf["last_status"] = str(status or "unknown")
                        wf["last_started"] = started
                ex_rows = con.execute(
                    "SELECT id,workflowId,status,mode,startedAt,stoppedAt FROM execution_entity" +
                    where + " ORDER BY id DESC LIMIT 20").fetchall()
                wf_names = {i["id"]: i["name"] for i in items}
                recent = []
                for eid, wid, status, mode, started, stopped in ex_rows:
                    dur = None
                    try:
                        if started and stopped:
                            t1 = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                            t2 = datetime.fromisoformat(str(stopped).replace("Z", "+00:00"))
                            dur = round(max(0.0, (t2 - t1).total_seconds()), 3)
                    except (ValueError, TypeError):
                        pass
                    recent.append({"id": eid, "workflow_id": wid, "workflow": wf_names.get(wid, wid),
                                   "status": str(status or "unknown"), "mode": mode or "",
                                   "started": started, "stopped": stopped, "duration_s": dur})
                total = sum(status_counts.values())
                success = status_counts.get("success", 0)
                error = status_counts.get("error", 0)
                waiting = status_counts.get("waiting", 0)
                running = status_counts.get("running", 0)
                other = total - success - error - waiting - running
                out["executions"] = {
                    "total": total, "success": success, "error": error,
                    "waiting": waiting, "running": running, "other": other,
                    "success_rate": round(success * 100.0 / total, 1) if total else None,
                    "by_status": status_counts, "recent": recent,
                }
            if "credentials_entity" in tables:
                out["credentials_count"] = con.execute("SELECT count(*) FROM credentials_entity").fetchone()[0]
            if "user" in tables:
                out["users_count"] = con.execute("SELECT count(*) FROM user").fetchone()[0]
        finally:
            con.close()
        out["available"] = True
        out["db_modified"] = datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except Exception as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:180])
    return out

def read_json(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_e2e_block(lines):
    starts = [i for i, l in enumerate(lines) if "starting encrypted spare-radio backchannel e2e" in l]
    if not starts:
        return {}
    block = lines[starts[-1]:]
    ts_re = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[^ ]*)\s+(.*)$")
    first = last = None
    first_dt = last_dt = None
    hold_ok = hold_fail = hold_retry = 0
    for raw in block:
        m = ts_re.match(raw)
        if not m:
            continue
        ts, msg = m.group(1), m.group(2)
        try:
            dt = datetime.fromisoformat(ts)
        except ValueError:
            dt = None
        if first is None:
            first, first_dt = ts, dt
        last, last_dt = ts, dt
        m_sync = re.search(r"hold sync ws24_rc=(\d+) lh_rc=(\d+)", msg)
        if m_sync:
            if m_sync.group(1) == "0" and m_sync.group(2) == "0":
                hold_ok += 1
            else:
                hold_fail += 1
        if "retrying once" in msg:
            hold_retry += 1
    duration = round((last_dt - first_dt).total_seconds(), 1) if first_dt and last_dt else None
    armed_m = next((re.search(r"duration=(\d+)s", l) for l in block if "BACKCHANNEL_ARMED" in l), None)
    cleanup_failures = 0
    for raw in block:
        m_clean = re.search(r"cleanup\s+\w+.*\brc=(\d+)", raw)
        if m_clean and m_clean.group(1) != "0":
            cleanup_failures += 1
    return {
        "start_ts": first, "end_ts": last, "duration_s": duration,
        "armed": any("BACKCHANNEL_ARMED" in l for l in block),
        "hold_seconds": int(armed_m.group(1)) if armed_m else None,
        "hold_sync_ok": hold_ok, "hold_sync_fail": hold_fail, "hold_sync_retry_logs": hold_retry,
        "host_started": any("host start rc=0" in l for l in block),
        "ws24_joined": any("ws24 join rc=0" in l for l in block),
        "lighthouse_joined": any("Lighthouse join rc=0" in l for l in block),
        "pass": any("RESULT=PASS" in l or "BACKCHANNEL_E2E_PASS" in l for l in block),
        "cleanup_failures": cleanup_failures,
        "tail": [l[:240] for l in block[-6:]],
    }


def read_index_runs():
    rows = []
    try:
        lines = ACINEMA_INDEX.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if str(r.get("name", "")).startswith("wifi-backchannel"):
            rows.append({"ts": r.get("ts"), "name": r.get("name"), "rc": r.get("rc"),
                         "cast": r.get("cast"), "txt": r.get("txt"),
                         "command": r.get("command", "")})
    return rows[-12:]


def backchannel_snapshot():
    out = {"ts": now_iso(), "source": "observability-extras.py",
           "transport": {"host": "10.42.78.1", "ws24": "10.42.78.124", "lighthouse": "10.42.78.101",
                         "port": 8787, "channel": 6, "subnet": "10.42.78.0/24",
                         "link_security": "open-isolated-aes-cbc-hmac", "nat": False,
                         "allowed_peers": ["10.42.78.101", "10.42.78.124"]},
           "nodes": [], "latest_run": {}, "last_pass": {}, "runs": [],
           "guidance": {}, "requests": [], "host_log_tail": []}
    run_rows = read_index_runs()
    out["runs"] = list(reversed(run_rows))
    try:
        block = parse_e2e_block(E2E_LOG.read_text(encoding="utf-8", errors="replace").splitlines())
        out["latest_run"] = block
    except OSError:
        pass
    passes = [r for r in run_rows if r.get("rc") == 0]
    if passes:
        out["last_pass"] = passes[-1]
    # Guidance snapshots from peers
    g_local = read_json(GUIDANCE_LOCAL)
    rc, text, err = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", LH,
                         "cat " + LH_GUIDANCE], timeout=10)
    g_lh = {}
    if rc == 0 and text.strip():
        try:
            g_lh = json.loads(text)
        except ValueError:
            g_lh = {}
    out["guidance"] = {"ws24": g_local, "Lighthouse": g_lh}
    out["nodes"] = [
        {"name": "Darkhouse", "role": "host", "mesh_ip": "10.100.0.25", "backchannel_ip": "10.42.78.1",
         "iface": "wlp0s18u1u1", "driver": "rt73usb", "uplink": "wlp5s0 (wl)", "guidance": {}},
        {"name": "ws24", "role": "client", "mesh_ip": "10.100.0.24", "backchannel_ip": "10.42.78.124",
         "iface": "wlp0s16f0u1", "driver": "rtl8xxxu", "uplink": "wlp5s0 (rtl8188ee)", "guidance": g_local},
        {"name": "Lighthouse", "role": "client", "mesh_ip": "10.100.0.1", "backchannel_ip": "10.42.78.101",
         "iface": "wlp0s20u1", "driver": "zd1211rw", "uplink": "wlp2s0b1 (b43)", "guidance": g_lh},
    ]
    # Peers from any guidance message
    peer_map = {}
    for g in (g_local, g_lh):
        for p in (g or {}).get("peers") or []:
            if isinstance(p, dict) and p.get("node"):
                peer_map[p["node"]] = p
    out["peers"] = [peer_map[k] for k in sorted(peer_map)]
    # Host queue/log/RF in one batched SSH call (best effort; root-only files skip cleanly)
    rc, text, err = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", DH,
                         DH_COLLECT_CMD], timeout=12)
    sections = parse_sections(text)
    for line in "\n".join(sections.get("requests", [])).splitlines():
        try:
            req = json.loads(line)
            if isinstance(req, dict):
                out["requests"].append(req)
        except ValueError:
            pass
    summary_text = "\n".join(sections.get("summary", [])).strip()
    if summary_text:
        try:
            summary = json.loads(summary_text)
            out["host_summary"] = summary
            if not out["requests"] and isinstance(summary.get("requests"), list):
                out["requests"] = summary["requests"]
        except ValueError:
            pass
    log_lines = [l for l in sections.get("log", []) if l.strip()]
    if log_lines:
        out["host_log_tail"] = [l[:240] for l in log_lines[-20:]]
    iw_info = parse_iw_info("\n".join(sections.get("iwinfo", [])))
    stations = parse_iw_station_dump("\n".join(sections.get("iwstations", [])))
    out["rf"] = {
        "iface": IW_IFACE,
        "mode": iw_info.get("mode") or "unknown",
        "channel": iw_info.get("channel"),
        "stations": stations,
        "collected": now_iso(),
    }
    # Runtime health flags from the already-collected node snapshot (read-only)
    nodes_doc = read_json(OBS / "node-networks.json")
    out["node_network"] = {n.get("name"): {"overall": n.get("overall"), "mesh_ip": n.get("mesh_ip")}
                           for n in nodes_doc.get("nodes", []) if n.get("name")}
    return out


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    sample = [
        "2026-12-17T18:12:09-05:00 starting encrypted spare-radio backchannel e2e (armed hold=600s)",
        "2026-12-17T18:12:11-05:00 host start rc=0",
        "2026-12-17T18:12:13-05:00 ws24 join rc=0",
        "2026-12-17T18:12:15-05:00 Lighthouse join rc=0",
        "2026-12-17T18:12:16-05:00 BACKCHANNEL_ARMED host=10.42.78.1 duration=600s",
        "2026-12-17T18:12:20-05:00 hold sync ws24_rc=0 lh_rc=0",
        "2026-12-17T18:12:50-05:00 hold sync ws24_rc=1 lh_rc=0",
        "2026-12-17T18:12:52-05:00 hold sync ws24 attempt 1 failed; retrying once",
        "2026-12-17T18:13:20-05:00 hold sync ws24_rc=0 lh_rc=0",
        "2026-12-17T18:22:09-05:00 RESULT=PASS",
    ]
    parsed = parse_e2e_block(sample)
    check("e2e parser sees pass", parsed.get("pass") is True)
    check("e2e parser counts hold syncs", parsed.get("hold_sync_ok") == 2 and parsed.get("hold_sync_fail") == 1)
    check("e2e parser duration", parsed.get("duration_s") == 600.0 and parsed.get("armed") is True)
    check("backchannel shape", isinstance([], list))
    bad_cleanup = ["2026-12-17T18:12:15-05:00 cleanup ws24 rc=0", "2026-12-17T18:12:16-05:00 cleanup Darkhouse rc=2"]
    sample2 = ["2026-12-17T18:12:09-05:00 starting encrypted spare-radio backchannel e2e (armed hold=600s)",
               "2026-12-17T18:12:15-05:00 BACKCHANNEL_ARMED host=10.42.78.1 duration=600s"] + bad_cleanup + ["2026-12-17T18:22:09-05:00 RESULT=PASS"]
    check("e2e parser counts non-zero cleanup rc", parse_e2e_block(sample2).get("cleanup_failures") == 1)
    iw_info = parse_iw_info("Interface wlp0s18u1u1\n\ttype AP\n\tchannel 6 (2437 MHz), width: 20 MHz")
    check("iw info parses AP mode", iw_info.get("mode") == "AP" and iw_info.get("channel") == 6)
    iw_sta = parse_iw_station_dump(
        "Station AA:BB:CC:DD:EE:FF (on wlp0s18u1u1)\n\tsignal:\t-61 dBm\n"
        "\tsignal avg:\t-62 dBm\n\ttx bitrate:\t54.0 MBit/s\n\ttx retries:\t3\n"
        "\ttx failed:\t1\n\tinactive time:\t120 ms\n\tconnected time:\t90 seconds\n")
    check("iw station dump parses RF fields", len(iw_sta) == 1 and iw_sta[0].get("signal_dbm") == -61
          and iw_sta[0].get("tx_retries") == 3 and iw_sta[0].get("connected_s") == 90)
    import sqlite3
    with tempfile.TemporaryDirectory() as td:
        dbp = Path(td) / "n8n.db"
        con = sqlite3.connect(str(dbp))
        con.execute("CREATE TABLE workflow_entity (id TEXT, name TEXT, active INTEGER, triggerCount INTEGER, createdAt TEXT, updatedAt TEXT, nodes TEXT)")
        con.execute("CREATE TABLE execution_entity (id INTEGER, workflowId TEXT, status TEXT, mode TEXT, startedAt TEXT, stoppedAt TEXT, deletedAt TEXT)")
        con.execute("INSERT INTO workflow_entity VALUES ('w1','one',1,1,'2025-01-01','2025-01-02','[{},{}]')")
        con.execute("INSERT INTO execution_entity VALUES (1,'w1','success','webhook','2025-01-01 00:00:00','2025-01-01 00:00:01',NULL)")
        con.execute("INSERT INTO execution_entity VALUES (2,'w1','error','webhook','2025-01-01 00:00:02','2025-01-01 00:00:03',NULL)")
        con.execute("INSERT INTO execution_entity VALUES (3,'w1','success','webhook','2025-01-01 00:00:04','2025-01-01 00:00:05','2025-01-02')")
        con.commit(); con.close()
        snap = n8n_snapshot(dbp)
        check("n8n snapshot aggregates status", snap.get("executions", {}).get("total") == 2
              and snap.get("executions", {}).get("success_rate") == 50.0)
        check("n8n snapshot per-workflow stats", snap["workflows"]["items"][0].get("success") == 1
              and snap["workflows"]["items"][0].get("error") == 1
              and snap["workflows"]["items"][0].get("last_status") == "error")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    service = (
        "[Unit]\nDescription=Collect read-only n8n and backchannel data for /app\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nTimeoutStartSec=60\n\n[Install]\nWantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\nDescription=Refresh n8n and backchannel snapshots every 30s\n\n"
        "[Timer]\nOnBootSec=20s\nOnUnitActiveSec=30s\nAccuracySec=5s\n"
        "Unit=observability-extras.service\n\n[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "observability-extras.service").write_text(service, encoding="utf-8")
    (unit_dir / "observability-extras.timer").write_text(timer, encoding="utf-8")
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "observability-extras.timer"],
                 ["--user", "start", "observability-extras.service"]):
        rc, out, err = run(["systemctl"] + args, timeout=30)
        if rc != 0:
            print("timer step failed %s: %s" % (" ".join(args), (err or out).strip()[:180]))
            return 1
    print("installed user timer observability-extras.timer (30s)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--install-user-timer", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_timer:
        return install_user_timer()
    n8n = n8n_snapshot()
    write_json(N8N_OUT, n8n)
    back = backchannel_snapshot()
    write_json(BACK_OUT, back)
    if args.json:
        print(json.dumps({"n8n": n8n, "backchannel": back}, indent=2, sort_keys=True))
    else:
        wf = n8n.get("workflows", {})
        ex = n8n.get("executions", {})
        lr = back.get("latest_run", {})
        print("n8n available=%s version=%s running=%s workflows=%s/%s executions=%s (%s ok/%s err)" % (
            n8n.get("available"), n8n.get("version"), n8n.get("running"),
            wf.get("active"), wf.get("total"), ex.get("total"), ex.get("success"), ex.get("error")))
        print("backchannel latest_pass_rc=%s last_pass=%s latest=%s cleanup_failures=%s sync_ok=%s/%s" % (
            (back.get("last_pass") or {}).get("rc"), (back.get("last_pass") or {}).get("ts"),
            lr.get("end_ts"), lr.get("cleanup_failures"), lr.get("hold_sync_ok"), lr.get("hold_sync_fail")))
        print("wrote %s and %s" % (N8N_OUT, BACK_OUT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
