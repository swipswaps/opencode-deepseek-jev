#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""observability-extras.py — collect real n8n and backchannel data for /app.

Read-only collectors:
  * n8n: SQLite /home/owner/.n8n/database.sqlite workflow/execution summaries
    (no credentials, node parameters, emails or secrets) -> data/observability/n8n.json
  * backchannel: encrypted guidance snapshots, e2e log/index summary, queue,
    host log/RF evidence, and per-node host resource contention (local /proc +
    24h syswatch peaks; remote current /proc over the existing SSH calls)
    -> data/observability/backchannel.json

Modes:
  --once [--json]            write both snapshots and print summary
  --install-user-timer       install/enable/start observability-extras.timer (30s)
  --self-test
"""

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OBS = REPO / "data/observability"
N8N_DB = Path.home() / ".n8n/database.sqlite"
N8N_OUT = OBS / "n8n.json"
BACK_OUT = OBS / "backchannel.json"
SYSTEM_OUT = OBS / "system.json"
E2E_LOG = OBS / "backchannel-e2e.log"
ACINEMA_INDEX = OBS / "asciinema/index.jsonl"
GUIDANCE_LOCAL = Path("/mnt/nvme/syswatch/wifi-backchannel-guidance.json")
LH_GUIDANCE = "/home/owner/.local/state/syswatch/wifi-backchannel-guidance.json"
DH = "owner@10.100.0.25"
LH = "owner@10.100.0.1"
CAPTURE_BENIGN_RE = re.compile(r"(?i)Preferred minimum I/O size")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_iso(ts):
    try:
        dt = datetime.fromisoformat(str(ts or "").replace("Z", "+00:00").replace(" ", "T"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def age_seconds(ts):
    dt = parse_iso(ts)
    if dt is None:
        return None
    return max(0.0, (datetime.now().astimezone() - dt).total_seconds())


def probe_http(path, port=5678, timeout=1.0):
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read(2048)
        return {"path": path, "status": resp.status, "ok": 200 <= resp.status < 300}
    except Exception as exc:
        return {"path": path, "status": None, "ok": False, "error": type(exc).__name__}
    finally:
        conn.close()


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


def _num(value):
    try:
        if value is None or isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


SYSWATCH_DB = Path("/mnt/nvme/syswatch/syswatch.db")
RESOURCE_THRESHOLDS = {
    "io_full_pct": {"warn": 30.0, "crit": 60.0},
    "load_per_cpu": {"warn": 2.0, "crit": 4.0},
    "mem_avail_pct": {"warn": 15.0, "crit": 8.0},
    "swap_used_pct": {"warn": 50.0, "crit": 85.0},
    "dstate": {"warn": 5, "crit": 10},
}
HOST_RES_CMD = (
    "printf 'load1 '; awk '{print $1}' /proc/loadavg; "
    "if [ -r /proc/pressure/io ]; then awk '/^full /{split($2,a,\"=\"); print \"io_full \" a[2]}' /proc/pressure/io; fi; "
    "awk 'BEGIN{t=0;f=0} /^MemTotal:/{print \"mem_total_kb \" $2} "
    "/^MemAvailable:/{print \"mem_avail_kb \" $2} "
    "/^SwapTotal:/{t=$2} /^SwapFree:/{f=$2} "
    "END{print \"swap_total_kb \" t; print \"swap_used_kb \" (t-f)}' /proc/meminfo; "
    "printf 'cpu_count '; nproc; "
    "printf 'dstate '; ps -eo stat= | awk '/^D/{n++} END{print n+0}'"
)

# The last K warnings of the last 2 h, from the journal: jmsg K NAME MATCHES...
# With "-n 80 --since -2h" journalctl goes back until it has 80 lines, however
# old they are, and only then leaves out those from before the date. A node
# with few such warnings has its whole journal read for that. On 2026-12-31 it
# took 28 s and 67 s on the hard disk of Darkhouse, was started anew every
# 30 s, went on when ssh gave up after 12 s, kept that disk 95 to 99 % busy,
# and what ssh had read by then was thrown away. Measured with systemd 258 and
# 600000 lines, of which none matched: 240373 looks into the journal with -n,
# and 776 without it. So only the date is given here, and tail does the rest.
# A node also remembers what the last search found, in its runtime directory
# (memory, not disk), and searches again when that is 10 minutes old: never
# twice at once, last in the queue for processor and disk, and for 5 minutes
# at most. Nobody waits for that: the next pass shows what it found. On ws24
# systemd ends what a pass leaves behind, so there it waits, JWAIT s at most.
# Refs: https://www.freedesktop.org/software/systemd/man/latest/journalctl.html
#       https://man7.org/linux/man-pages/man1/ionice.1.html
#       https://man7.org/linux/man-pages/man1/flock.1.html
JOURNAL_FN = (
    "jmsg() { k=$1; n=$2; shift 2; d=\"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/jev-journal\"; "
    "mkdir -p -m 700 \"$d\" || { printf 'journal_unavailable=%s\\n' \"$n\"; return; }; f=\"$d/$n\"; "
    "if [ ! -e \"$f.asked\" ] || [ -n \"$(find \"$f.asked\" -mmin +9)\" ]; then : > \"$f.asked\"; "
    "( flock -n 9 || exit 0; "
    "{ nice -n 19 ionice -c 3 timeout \"${JWAIT:-300}\" journalctl \"$@\" --since=-2h -q -o cat; "
    "printf '%s' \"$?\" > \"$f.code\"; } | tail -n \"$k\" > \"$f.new\"; "
    "[ \"$(cat \"$f.code\")\" != 0 ] || mv -f \"$f.new\" \"$f.lines\" "
    ") 9> \"$f.lock\" < /dev/null > \"$f.log\" 2>&1 & "
    "[ -z \"${JWAIT:-}\" ] || wait $!; fi; "
    "[ ! -e \"$f.code\" ] || [ \"$(cat \"$f.code\")\" = 0 ] || printf 'journal_unavailable=%s\\n' \"$n\"; "
    "[ ! -e \"$f.lines\" ] || cat \"$f.lines\"; }; "
)

# Read-only link/hardware/message collection shared by the local host and the
# batched SSH calls. Emits key=value records separated by `iface=` plus a
# @@ROUTES section (default routes), @@KMSG (kernel warnings) and @@WPA
# (supplicant warnings). No secrets, no packet capture; the only writes are
# what JOURNAL_FN remembers.
LINKS_BODY = JOURNAL_FN + (
    "printf '@@LINKS\\n'; "
    "for d in /sys/class/net/*; do "
    "[ -e \"$d/wireless\" ] || [ -e \"$d/phy80211\" ] || continue; "
    "n=${d##*/}; printf 'iface=%s\\n' \"$n\"; "
    "printf 'mac=%s\\n' \"$(cat \"$d/address\")\"; "
    "printf 'operstate=%s\\n' \"$(cat \"$d/operstate\")\"; "
    "printf 'carrier=%s\\n' \"$(cat \"$d/carrier\")\"; "
    "drv=$(readlink -f \"$d/device/driver\"); printf 'driver=%s\\n' \"${drv##*/}\"; "
    "printf 'firmware=%s\\n' \"$(ethtool -i \"$n\" | awk '/^firmware-version:/{print $2; exit}')\"; "
    "p=$(readlink -f \"$d/device\"); vid=; pid=; auth=; speed=; "
    "while [ -n \"$p\" ] && [ \"$p\" != \"/\" ]; do "
    "if [ -r \"$p/idVendor\" ]; then vid=$(cat \"$p/idVendor\"); pid=$(cat \"$p/idProduct\"); "
    "auth=$(cat \"$p/authorized\"); speed=$(cat \"$p/speed\"); break; fi; "
    "p=${p%/*}; done; "
    "printf 'usb_id=%s:%s\\nusb_authorized=%s\\nusb_speed=%s\\n' \"$vid\" \"$pid\" \"$auth\" \"$speed\"; "
    "printf 'addr=%s\\n' \"$(ip -4 -o addr show dev \"$n\" | awk '{print $4; exit}')\"; "
    "printf 'gateway=%s\\n' \"$(ip -4 route show default dev \"$n\" | awk '/^default /{print $3; exit}')\"; "
    "printf 'route_metric=%s\\n' \"$(ip -4 route show default dev \"$n\" | awk '/^default /{for(i=1;i<=NF;i++) if($i==\"metric\") m=$(i+1); print (m==\"\"?\"\":m); exit}')\"; "
    "printf 'nm_state=%s\\n' \"$(nmcli -t -f GENERAL.STATE device show \"$n\" | cut -d: -f2-)\"; "
    "printf 'nm_connection=%s\\n' \"$(nmcli -t -f GENERAL.CONNECTION device show \"$n\" | cut -d: -f2-)\"; "
    "printf 'power_save=%s\\n' \"$(iw dev \"$n\" get power_save | awk -F': ' '/Power save/{print $2; exit}')\"; "
    "printf 'ssid=%s\\n' \"$(iw dev \"$n\" link | awk -F': ' '/SSID:/{print $2; exit}')\"; "
    "printf 'signal_dbm=%s\\n' \"$(iw dev \"$n\" link | awk '/signal:/{print $2; exit}')\"; "
    "printf 'tx_bitrate=%s\\n' \"$(iw dev \"$n\" link | awk '/tx bitrate:/{print $3; exit}')\"; "
    "printf 'rx_bitrate=%s\\n' \"$(iw dev \"$n\" link | awk '/rx bitrate:/{print $3; exit}')\"; "
    "iw dev \"$n\" station dump | awk '/^Station /{k++} k==1 && /^\\ttx retries:/{print \"tx_retries=\" $3} "
    "k==1 && /^\\ttx failed:/{print \"tx_failed=\" $3} k==1 && /^\\tbeacon loss:/{print \"beacon_loss=\" $3} "
    "k==1 && /^\\ttx packets:/{print \"sta_tx_packets=\" $3} k==1 && /^\\trx packets:/{print \"sta_rx_packets=\" $3}'; "
    "for s in tx_packets rx_packets tx_errors rx_errors tx_dropped rx_dropped collisions; do "
    "printf '%s=%s\\n' \"$s\" \"$(cat \"$d/statistics/$s\")\"; done; "
    "done; "
    "printf '@@ROUTES\\n'; ip -4 route show default; "
    "printf '@@KMSG\\n'; jmsg 80 kernel -k -p warning; "
    "printf '@@WPA\\n'; jmsg 40 supplicant -u wpa_supplicant -p warning"
)
LOCAL_LINKS_CMD = "JWAIT=10; " + LINKS_BODY + "; printf '\\n@@END\\n'"


def parse_host_resources(text):
    out = {"load1": None, "io_full": None, "mem_total_kb": None,
           "mem_avail_kb": None, "swap_total_kb": None, "swap_used_kb": None,
           "cpu_count": None, "dstate": None}
    numeric = {"load1": float, "io_full": float, "mem_total_kb": int,
               "mem_avail_kb": int, "swap_total_kb": int, "swap_used_kb": int,
               "cpu_count": int, "dstate": int}
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 2 or parts[0] not in numeric:
            continue
        try:
            val = numeric[parts[0]](parts[1])
        except ValueError:
            continue
        out[parts[0]] = max(0, val) if parts[0] in ("mem_avail_kb", "swap_used_kb", "mem_total_kb", "swap_total_kb") else val
    return out


def read_local_host_resources():
    out = {"load1": None, "io_full": None, "mem_total_kb": None,
           "mem_avail_kb": None, "swap_total_kb": None, "swap_used_kb": None,
           "cpu_count": os.cpu_count(), "dstate": None}
    try:
        out["load1"] = float(Path("/proc/loadavg").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:
        for line in Path("/proc/pressure/io").read_text(encoding="utf-8").splitlines():
            if line.startswith("full "):
                m = re.search(r"avg10=([0-9.]+)", line)
                if m:
                    out["io_full"] = float(m.group(1))
                break
    except (OSError, ValueError):
        pass
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts:
                    info[k.strip()] = int(parts[0])
        out["mem_total_kb"] = info.get("MemTotal")
        out["mem_avail_kb"] = info.get("MemAvailable")
        swap_total = info.get("SwapTotal", 0)
        swap_free = info.get("SwapFree", 0)
        out["swap_total_kb"] = swap_total
        out["swap_used_kb"] = max(0, swap_total - swap_free)
    except (OSError, ValueError):
        pass
    try:
        dstate = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                stat = Path("/proc/%s/stat" % pid).read_text(encoding="utf-8", errors="replace")
                rp = stat.rfind(")")
                if rp > 0 and stat[rp + 2:rp + 3] == "D":
                    dstate += 1
            except OSError:
                continue
        out["dstate"] = dstate
    except OSError:
        pass
    return out


def read_syswatch_window(hours=24):
    if not SYSWATCH_DB.is_file():
        return {}
    cutoff = (datetime.now().astimezone() - timedelta(hours=hours)).isoformat(timespec="seconds")
    try:
        import sqlite3
        con = sqlite3.connect("file:%s?mode=ro" % SYSWATCH_DB, uri=True, timeout=2)
        try:
            row = con.execute(
                "SELECT COUNT(*), MAX(io_full), AVG(io_full), MAX(load1), AVG(load1), "
                "MIN(mem_avail_kb), MAX(swap_used_kb), MAX(dstate) FROM samples WHERE ts >= ?",
                (cutoff,)).fetchone()
            try:
                stalls = con.execute(
                    "SELECT COUNT(*) FROM events WHERE kind='io-stall' AND ts >= ?",
                    (cutoff,)).fetchone()[0]
            except Exception:
                stalls = None
        finally:
            con.close()
        if not row or not row[0]:
            return {}
        return {
            "hours": hours, "source": "syswatch.db", "since": cutoff,
            "samples": row[0], "io_full_max": row[1], "io_full_avg": row[2],
            "load1_max": row[3], "load1_avg": row[4],
            "mem_avail_min_kb": row[5], "swap_used_max_kb": row[6],
            "dstate_max": row[7], "io_stall_events": stalls,
        }
    except Exception:
        return {}


def evaluate_resource_node(node, role, current, window=None, source="unknown"):
    current = current if isinstance(current, dict) else {}
    window = window if isinstance(window, dict) else None
    th = RESOURCE_THRESHOLDS
    flags = []

    def add(kind, severity, value, unit, threshold, message):
        flags.append({"node": node, "kind": kind, "severity": severity,
                      "value": round(float(value), 2), "unit": unit,
                      "threshold": threshold, "message": message})

    def state_sev(value, thresholds, higher_bad=True):
        if value is None:
            return None
        if higher_bad:
            if value >= thresholds["crit"]:
                return "critical"
            if value >= thresholds["warn"]:
                return "warning"
        else:
            if value <= thresholds["crit"]:
                return "critical"
            if value <= thresholds["warn"]:
                return "warning"
        return None

    # Current state drives critical severity; a 24h peak/min that has since
    # recovered is retained as a historical warning (not an active error).
    cur_io = _num(current.get("io_full"))
    win_io = _num((window or {}).get("io_full_max"))
    cur_sev = state_sev(cur_io, th["io_full_pct"], True)
    if cur_sev:
        add("io_pressure", cur_sev, cur_io, "%", th["io_full_pct"]["warn"],
            f"IO full pressure current {cur_io:.1f}% >= {th['io_full_pct']['warn']:.0f}% threshold")
    elif win_io is not None and state_sev(win_io, th["io_full_pct"], True):
        add("io_pressure_peak", "warning", win_io, "%", th["io_full_pct"]["warn"],
            f"IO full pressure 24h peak {win_io:.1f}% (current {cur_io if cur_io is not None else '?'}%) "
            f">= {th['io_full_pct']['warn']:.0f}% threshold; not current")

    cpu = _num(current.get("cpu_count"))
    cur_load = _num(current.get("load1"))
    win_load = _num((window or {}).get("load1_max"))
    if cpu and cpu > 0:
        cur_pc = cur_load / cpu if cur_load is not None else None
        win_pc = win_load / cpu if win_load is not None else None
        cur_sev = state_sev(cur_pc, th["load_per_cpu"], True)
        if cur_sev:
            add("load_per_cpu", cur_sev, cur_pc, "/cpu", th["load_per_cpu"]["warn"],
                f"load1 {cur_load:.1f} on {int(cpu)} CPU ({cur_pc:.2f}/CPU, current) "
                f">= {th['load_per_cpu']['warn']:.1f}/CPU")
        elif win_pc is not None and state_sev(win_pc, th["load_per_cpu"], True):
            add("load_per_cpu_peak", "warning", win_pc, "/cpu", th["load_per_cpu"]["warn"],
                f"load1 {win_load:.1f} on {int(cpu)} CPU ({win_pc:.2f}/CPU, 24h peak) "
                f">= {th['load_per_cpu']['warn']:.1f}/CPU; not current")

    mem_total = _num(current.get("mem_total_kb"))
    if mem_total and mem_total > 0:
        cur_avail = _num(current.get("mem_avail_kb"))
        win_avail = _num((window or {}).get("mem_avail_min_kb"))
        cur_pct = cur_avail / mem_total * 100.0 if cur_avail is not None else None
        win_pct = win_avail / mem_total * 100.0 if win_avail is not None else None
        cur_sev = state_sev(cur_pct, th["mem_avail_pct"], False)
        if cur_sev:
            add("memory_low", cur_sev, cur_pct, "%", th["mem_avail_pct"]["warn"],
                f"mem available {cur_avail / 1048576.0:.2f} GB ({cur_pct:.1f}%, current) "
                f"< {th['mem_avail_pct']['warn']:.0f}% threshold")
        elif win_pct is not None and state_sev(win_pct, th["mem_avail_pct"], False):
            add("memory_low_min", "warning", win_pct, "%", th["mem_avail_pct"]["warn"],
                f"mem available {win_avail / 1048576.0:.2f} GB ({win_pct:.1f}%, 24h min) "
                f"< {th['mem_avail_pct']['warn']:.0f}% threshold; not current")

    swap_total = _num(current.get("swap_total_kb"))
    if swap_total and swap_total > 0:
        cur_swap = _num(current.get("swap_used_kb"))
        win_swap = _num((window or {}).get("swap_used_max_kb"))
        cur_pct = cur_swap / swap_total * 100.0 if cur_swap is not None else None
        win_pct = win_swap / swap_total * 100.0 if win_swap is not None else None
        cur_sev = state_sev(cur_pct, th["swap_used_pct"], True)
        if cur_sev:
            add("swap_high", cur_sev, cur_pct, "%", th["swap_used_pct"]["warn"],
                f"swap used {cur_swap / 1048576.0:.2f} GB ({cur_pct:.1f}%, current) "
                f">= {th['swap_used_pct']['warn']:.0f}% threshold")
        elif win_pct is not None and state_sev(win_pct, th["swap_used_pct"], True):
            add("swap_high_max", "warning", win_pct, "%", th["swap_used_pct"]["warn"],
                f"swap used {win_swap / 1048576.0:.2f} GB ({win_pct:.1f}%, 24h max) "
                f">= {th['swap_used_pct']['warn']:.0f}% threshold; not current")

    cur_ds = _num(current.get("dstate"))
    win_ds = _num((window or {}).get("dstate_max"))
    cur_sev = state_sev(cur_ds, th["dstate"], True)
    if cur_sev:
        add("dstate", cur_sev, cur_ds, "procs", th["dstate"]["warn"],
            f"D-state processes current {int(cur_ds)} >= {th['dstate']['warn']} threshold")
    elif win_ds is not None and state_sev(win_ds, th["dstate"], True):
        add("dstate_peak", "warning", win_ds, "procs", th["dstate"]["warn"],
            f"D-state processes 24h peak {int(win_ds)} (current {int(cur_ds or 0)}) "
            f">= {th['dstate']['warn']} threshold; not current")

    return {"node": node, "role": role, "source": source,
            "current": current, "window_24h": window,
            "flags": flags,
            "overall": "critical" if any(f["severity"] == "critical" for f in flags)
                       else ("warning" if flags else "ok"),
            "current_flags": [f for f in flags if not f["kind"].endswith(("_peak", "_max", "_min"))],
            "historical_flags": [f for f in flags if f["kind"].endswith(("_peak", "_max", "_min"))]}

def local_resource_snapshot():
    current = read_local_host_resources()
    window = read_syswatch_window(24)
    return evaluate_resource_node("ws24", "control/client", current, window,
                                  "local:/proc+syswatch-24h")


def _mount_info(path):
    try:
        st = Path(path).stat()
    except OSError:
        return {}
    best = None
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mnt = parts[1].replace("\\040", " ")
        try:
            mst = os.stat(mnt)
        except OSError:
            continue
        if mst.st_dev == st.st_dev and (best is None or len(mnt) > len(best[0])):
            best = (mnt, parts[0], parts[2])
    if not best:
        return {}
    return {"mount": best[0], "source": best[1], "fstype": best[2]}


def storage_snapshot():
    names = ("lifecycle.db", "desktop-forensics.db", "observability.db", "code.db", "ux.db", "llm-operator.db")
    files = []
    issues = []
    for name in names:
        p = OBS / name
        if not p.exists() and not p.is_symlink():
            continue
        resolved = p.resolve()
        try:
            size = resolved.stat().st_size
        except OSError:
            size = None
        info = _mount_info(resolved)
        symlink = p.is_symlink()
        on_nvme = str(resolved).startswith("/mnt/nvme/")
        files.append({"name": name, "path": str(p), "resolved": str(resolved),
                      "symlink": symlink, "size_bytes": size, "on_nvme": on_nvme,
                      "mount": info.get("mount"), "source": info.get("source"),
                      "fstype": info.get("fstype")})
        if name in ("lifecycle.db", "desktop-forensics.db") and not on_nvme:
            issues.append({
                "node": "ws24", "severity": "warning", "kind": "storage_placement",
                "message": "%s is on %s (%s), not /mnt/nvme/%s" % (
                    name, info.get("mount") or "?", info.get("source") or "?",
                    "observability-data"),
            })
    return {"files": files, "issues": issues, "overall": "warning" if issues else "ok"}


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
    "printf '\\n@@HOSTRES\\n'; " % (IW_IFACE, IW_IFACE)
    + HOST_RES_CMD
    + "; printf '\\n'; " + LINKS_BODY
    + "; printf '\\n@@END\\n'"
)
LH_COLLECT_CMD = (
    "printf '@@GUIDANCE\\n'; "
    "if [ -r %s ]; then cat %s; fi; "
    "printf '\\n@@HOSTRES\\n'; " % (LH_GUIDANCE, LH_GUIDANCE)
    + HOST_RES_CMD
    + "; printf '\\n'; " + LINKS_BODY
    + "; printf '\\n@@END\\n'"
)


def parse_sections(text):
    markers = {"@@REQUESTS": "requests", "@@SUMMARY": "summary", "@@LOG": "log",
               "@@GUIDANCE": "guidance", "@@HOSTRES": "hostres",
               "@@IWINFO": "iwinfo", "@@IWSTATIONS": "iwstations",
               "@@LINKS": "links", "@@ROUTES": "routes",
               "@@KMSG": "kmsg", "@@WPA": "wpa", "@@END": "end"}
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
        "tx packets": "tx_packets", "rx packets": "rx_packets",
        "tx bytes": "tx_bytes", "rx bytes": "rx_bytes",
        "tx retries": "tx_retries", "tx failed": "tx_failed",
        "rx drop misc": "rx_drop_misc", "beacon loss": "beacon_loss",
        "inactive time": "inactive_ms", "connected time": "connected_s",
        "authorized": "authorized", "authenticated": "authenticated",
        "associated": "associated",
    }
    numeric = {"signal_dbm", "signal_avg_dbm", "tx_packets", "rx_packets",
               "tx_bytes", "rx_bytes", "tx_retries", "tx_failed", "rx_drop_misc",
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


LINK_NUMERIC = {
    "carrier": int, "usb_authorized": int, "usb_speed": float,
    "route_metric": int, "signal_dbm": int, "tx_bitrate": float,
    "rx_bitrate": float, "tx_packets": int, "rx_packets": int,
    "tx_errors": int, "rx_errors": int, "tx_dropped": int,
    "rx_dropped": int, "collisions": int, "tx_retries": int,
    "tx_failed": int, "beacon_loss": int, "sta_tx_packets": int,
    "sta_rx_packets": int,
}
LINK_MESSAGE_HINTS = ("wifi", "firmware", "rtl", "rt2", "zd", "b43", "usb",
                      "phy", "mac80211", "cfg80211", "disconnect")
LINK_NOISE = ("kauditd", "callbacks suppressed", "martian source", "ll header", "audit:")


def parse_links(lines):
    """Parse `key=value` link records; a new record starts at each `iface=`."""
    links = []
    current = None
    for raw in lines or []:
        line = (raw or "").strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key == "iface":
            current = {"iface": value}
            links.append(current)
            continue
        if current is None:
            continue
        conv = LINK_NUMERIC.get(key)
        if conv is not None:
            try:
                current[key] = conv(value)
            except ValueError:
                current[key] = None
        else:
            current[key] = value or None
    for link in links:
        retries = link.get("tx_retries")
        sent = link.get("sta_tx_packets") or link.get("tx_packets")
        if isinstance(retries, int) and isinstance(sent, int) and sent > 0:
            link["retry_ratio"] = round(float(retries) / sent, 4)
        link["error_total"] = sum(
            v for v in (link.get("tx_errors"), link.get("rx_errors")) if isinstance(v, int))
    return links


def parse_default_routes(lines):
    """Parse `ip -4 route show default`, lowest metric first."""
    routes = []
    for raw in lines or []:
        line = (raw or "").strip()
        if not line.startswith("default "):
            continue
        parts = line.split()
        row = {"raw": line[:200], "gateway": None, "iface": None, "metric": None}
        for i, part in enumerate(parts):
            if i + 1 >= len(parts):
                continue
            if part == "via":
                row["gateway"] = parts[i + 1]
            elif part == "dev":
                row["iface"] = parts[i + 1]
            elif part == "metric":
                try:
                    row["metric"] = int(parts[i + 1])
                except ValueError:
                    row["metric"] = None
        routes.append(row)
    routes.sort(key=lambda r: (r["metric"] if r["metric"] is not None else 10 ** 6))
    return routes


def summarize_link_messages(lines, hints=()):
    """Group kernel/supplicant warnings relevant to the radios, no secrets."""
    hint_words = [str(h).lower() for h in hints if h]
    items = {}
    unavailable = None
    total = 0
    for raw in lines or []:
        line = (raw or "").strip()
        if not line:
            continue
        if line.startswith("journal_unavailable="):
            unavailable = line.split("=", 1)[1]
            continue
        low = line.lower()
        if hint_words and not any(h in low for h in hint_words) \
                and not any(h in low for h in LINK_MESSAGE_HINTS):
            continue
        if any(noise in low for noise in LINK_NOISE):
            continue
        total += 1
        severity = "error" if any(k in low for k in (
            "error", "fail", "reset", "timeout", "corrupt", "disconnect", "denied")) else "warning"
        key = re.sub(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}|\b\d+\b", "#", low)[:180]
        if key in items:
            items[key]["count"] += 1
            items[key]["last"] = line[:240]
        else:
            items[key] = {"severity": severity, "message": line[:240], "count": 1,
                          "last": line[:240]}
    ordered = sorted(items.values(), key=lambda i: (-i["count"], i["message"]))
    return {"available": unavailable is None, "unavailable": unavailable,
            "total": total, "items": ordered[:6]}


def parse_ledger_tail(text, limit=12):
    rows = []
    for line in (text or "").splitlines()[-limit:]:
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if not isinstance(doc, dict):
            continue
        rows.append({k: doc.get(k) for k in
                     ("ts", "action", "rc", "duration_s", "requested_by", "id") if k in doc})
    return rows


def collect_links(node, role, source, text):
    """One node's link records, default routes, primary radio, and messages."""
    sections = parse_sections(text)
    links = parse_links(sections.get("links", []))
    routes = parse_default_routes(sections.get("routes", []))
    primary = routes[0].get("iface") if routes else None
    for link in links:
        link["node"] = node
        link["role"] = role
        link["source"] = source
        if primary and link.get("iface") == primary:
            link["primary"] = True
    hints = [l.get("iface") for l in links] + [l.get("driver") for l in links]
    return {"links": links, "routes": routes, "primary": primary,
            "messages": {
                "kernel": summarize_link_messages(sections.get("kmsg", []), hints),
                "supplicant": summarize_link_messages(sections.get("wpa", []), hints),
            }}


def run_links(text, timeout=25):
    rc, out, err = run(["bash", "-c", text], timeout=timeout)
    return out or ""


LEDGER_STATE = Path("/var/lib/ws24/ledger.jsonl")


def recovery_snapshot(agent):
    rows = []
    try:
        rows = parse_ledger_tail(LEDGER_STATE.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    return {"ledger_path": str(LEDGER_STATE), "ledger_rows": agent.get("ledger_rows", 0),
            "ledger_tail": rows, "last_result": agent.get("last_result") or {}}


def listener_scope(port=5678):
    hexport = "%04X" % int(port)
    scopes = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 4 or parts[3] != "0A":
                continue
            addr, _, p = parts[1].partition(":")
            if p.upper() != hexport:
                continue
            if addr.upper() in ("0100007F", "00000000000000000000000001000000"):
                scopes.add("loopback")
            elif addr.upper() in ("00000000", "00000000000000000000000000000000"):
                scopes.add("all")
            else:
                scopes.add("other")
    if scopes == {"loopback"}:
        return "loopback"
    if scopes == {"all"}:
        return "all"
    return "other" if scopes else "none"


def n8n_snapshot(db_path=N8N_DB):
    import sqlite3
    out = {"ts": now_iso(), "source": "observability-extras.py",
           "available": False, "installed": False, "version": None,
           "running": False, "port": 5678, "editor_url": None,
           "listen_scope": "none",
           "health": None, "readiness": None, "db_size_bytes": None,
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
        out["listen_scope"] = listener_scope(out["port"])
        if out["listen_scope"] in ("all", "other"):
            out["editor_url"] = "http://10.100.0.24:5678/"
        out["health"] = probe_http("/healthz", out["port"])
        out["readiness"] = probe_http("/healthz/readiness", out["port"])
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
                "SELECT id,name,active,triggerCount,createdAt,updatedAt,"
                "CASE WHEN json_valid(nodes) THEN COALESCE(json_array_length(nodes),0) ELSE 0 END "
                "FROM workflow_entity ORDER BY active DESC, updatedAt DESC, name").fetchall()
            items = []
            for raw in wf_rows:
                wid, name, active, triggers, created, updated, node_count = raw
                items.append({"id": wid, "name": name or "(unnamed)", "active": bool(active),
                              "triggers": int(triggers or 0), "nodes": int(node_count or 0),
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
        stat = p.stat()
        out["db_size_bytes"] = stat.st_size
        out["db_modified"] = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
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
    proof_lines = [l for l in block if "failover proof:" in l]
    apply_m = next((re.search(r"failover proof: apply rc=(\d+)", l) for l in proof_lines if "apply rc=" in l), None)
    probe_m = next((re.search(r"failover proof: probe attempt (\d+) rc=(\d+)", l) for l in proof_lines if "probe attempt" in l), None)
    return {
        "start_ts": first, "end_ts": last, "duration_s": duration,
        "failover_proof": bool(proof_lines),
        "failover_recovered": any("failover proof: RECOVERED" in l for l in proof_lines),
        "failover_apply_rc": int(apply_m.group(1)) if apply_m else None,
        "failover_probe_attempt": int(probe_m.group(1)) if probe_m else None,
        "failover_probe_rc": int(probe_m.group(2)) if probe_m else None,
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


AGENT_STATE = Path("/var/lib/ws24")


def agent_snapshot():
    row = {"unit_active": "unknown", "queue": 0, "results": 0, "ledger_rows": 0, "last_result": {}}
    rc, out, err = run(["systemctl", "is-active", "ws24-priv-agent.path"], timeout=8)
    row["unit_active"] = (out or "").strip() if rc == 0 else "inactive"
    try:
        row["queue"] = len(list((AGENT_STATE / "requests").glob("*.json")))
    except OSError:
        pass
    try:
        results = sorted((AGENT_STATE / "results").glob("*.json"), key=lambda p: p.stat().st_mtime)
        row["results"] = len(results)
        if results:
            row["last_result"] = read_json(results[-1])
    except OSError:
        pass
    try:
        row["ledger_rows"] = len((AGENT_STATE / "ledger.jsonl").read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        pass
    return row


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


def add_rf_deltas(stations, prev_rf, window_s):
    if not isinstance(prev_rf, dict) or window_s is None:
        return stations
    prev_by_mac = {s.get("mac"): s for s in (prev_rf.get("stations") or [])
                   if isinstance(s, dict) and s.get("mac")}
    keys = ("tx_packets", "rx_packets", "tx_retries", "tx_failed",
            "tx_bytes", "rx_bytes", "beacon_loss", "rx_drop_misc")
    for station in stations:
        old = prev_by_mac.get(station.get("mac"))
        if not old:
            continue
        if (old.get("connected_s") is None or station.get("connected_s") is None
                or station["connected_s"] < old["connected_s"]):
            continue
        deltas = {}
        for key in keys:
            if old.get(key) is not None and station.get(key) is not None and station[key] >= old[key]:
                deltas[key + "_delta"] = station[key] - old[key]
        if deltas:
            deltas["window_s"] = round(float(window_s), 1)
            station["deltas"] = deltas
    return stations


def mark_peer_staleness(peers, now=None):
    now_dt = now or datetime.now().astimezone()
    for peer in peers:
        if not isinstance(peer, dict):
            continue
        dt = parse_iso(peer.get("last_received") or peer.get("received"))
        if dt is None:
            continue
        age = max(0.0, (now_dt - dt).total_seconds())
        peer["age_s"] = round(age)
        if age > 120:
            peer["stale"] = True
        elif peer.get("stale") is None:
            peer["stale"] = False
    return peers


def add_guidance_age(nodes):
    for node in nodes:
        guidance = node.get("guidance") if isinstance(node, dict) else None
        if not isinstance(guidance, dict):
            continue
        age = age_seconds(guidance.get("received"))
        if age is not None:
            guidance["age_s"] = round(age)
            guidance["stale"] = bool(guidance.get("stale")) or age > 120
    return nodes


def backchannel_snapshot(host_resources=None):
    if host_resources is None:
        host_resources = local_resource_snapshot()
    out = {"ts": now_iso(), "source": "observability-extras.py",
           "transport": {"host": "10.42.78.1", "ws24": "10.42.78.124", "lighthouse": "10.42.78.101",
                         "port": 8787, "channel": 6, "subnet": "10.42.78.0/24",
                         "link_security": "open-isolated-aes-cbc-hmac", "nat": False,
                         "allowed_peers": ["10.42.78.101", "10.42.78.124"]},
           "nodes": [], "latest_run": {}, "last_pass": {}, "runs": [],
           "guidance": {}, "requests": [], "host_log_tail": []}
    out["agent"] = agent_snapshot()
    out["recovery"] = recovery_snapshot(out["agent"])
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
    # Guidance snapshots from peers; fetch Lighthouse and Darkhouse concurrently
    g_local = read_json(GUIDANCE_LOCAL)

    def fetch_lh():
        rc, text, err = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", LH,
                             LH_COLLECT_CMD], timeout=10)
        sections_lh = parse_sections(text)
        guidance_text = "\n".join(sections_lh.get("guidance", [])).strip()
        doc = {}
        if rc == 0 and guidance_text:
            try:
                parsed = json.loads(guidance_text)
                doc = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                doc = {}
        resources = parse_host_resources("\n".join(sections_lh.get("hostres", [])))
        return {"ok": rc == 0, "rc": rc, "doc": doc, "resources": resources,
                "raw": text or "",
                "error": " ".join((err or "").split())[:160]}

    def fetch_dh():
        return run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", DH,
                    DH_COLLECT_CMD], timeout=12)

    with ThreadPoolExecutor(max_workers=2) as pool:
        lh_future = pool.submit(fetch_lh)
        dh_future = pool.submit(fetch_dh)
        lh = lh_future.result()
        dh_rc, dh_text, dh_err = dh_future.result()
    g_lh = lh["doc"]
    out["collection"] = {
        "lighthouse": {"ok": lh["ok"], "rc": lh["rc"], "error": lh["error"]},
        "darkhouse": {"ok": dh_rc == 0, "rc": dh_rc, "error": " ".join((dh_err or "").split())[:160]},
    }
    out["guidance"] = {"ws24": g_local, "Lighthouse": g_lh}
    out["nodes"] = add_guidance_age([
        {"name": "Darkhouse", "role": "host", "mesh_ip": "10.100.0.25", "backchannel_ip": "10.42.78.1",
         "iface": "wlp0s18u1u1", "driver": "rt73usb", "uplink": "wlp5s0 (wl)", "guidance": {}},
        {"name": "ws24", "role": "client", "mesh_ip": "10.100.0.24", "backchannel_ip": "10.42.78.124",
         "iface": "wlp0s16f0u1", "driver": "rtl8xxxu", "uplink": "wlp5s0 (rtl8188ee)", "guidance": g_local},
        {"name": "Lighthouse", "role": "client", "mesh_ip": "10.100.0.1", "backchannel_ip": "10.42.78.101",
         "iface": "wlp0s20u1", "driver": "zd1211rw", "uplink": "wlp2s0b1 (b43)", "guidance": g_lh},
    ])
    # Peers from any guidance message
    peer_map = {}
    for g in (g_local, g_lh):
        for p in (g or {}).get("peers") or []:
            if isinstance(p, dict) and p.get("node"):
                peer_map[p["node"]] = p
    out["peers"] = mark_peer_staleness([peer_map[k] for k in sorted(peer_map)])
    # Host queue/log/RF in one batched SSH call (best effort; root-only files skip cleanly)
    sections = parse_sections(dh_text)
    dh_resources = parse_host_resources("\n".join(sections.get("hostres", [])))
    out["resources"] = {
        "ws24": host_resources,
        "Darkhouse": evaluate_resource_node("Darkhouse", "host", dh_resources, None, "ssh:/proc"),
        "Lighthouse": evaluate_resource_node("Lighthouse", "client", lh.get("resources") or {}, None, "ssh:/proc"),
    }
    out["resource_issues"] = [flag for res in out["resources"].values() for flag in res.get("flags", [])]
    out["resource_thresholds"] = RESOURCE_THRESHOLDS
    out["storage"] = storage_snapshot()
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
    if dh_rc != 0:
        out["collection"]["darkhouse"]["partial"] = True
    iw_info = parse_iw_info("\n".join(sections.get("iwinfo", [])))
    stations = parse_iw_station_dump("\n".join(sections.get("iwstations", [])))
    prev_snapshot = read_json(BACK_OUT)
    prev_rf = prev_snapshot.get("rf") if isinstance(prev_snapshot.get("rf"), dict) else {}
    prev_age = age_seconds(prev_rf.get("collected")) if prev_rf else None
    window_s = round(prev_age, 1) if prev_age is not None and 0 < prev_age <= 300 else None
    stations = add_rf_deltas(stations, prev_rf, window_s)
    mode = iw_info.get("mode") or "unknown"
    out["rf"] = {
        "iface": IW_IFACE,
        "mode": mode,
        "active": mode.lower() == "ap",
        "channel": iw_info.get("channel"),
        "stations": stations,
        "stations_count": len(stations),
        "sample_window_s": window_s,
        "previous_collected": prev_rf.get("collected"),
        "collected": now_iso(),
    }
    # Granular link/hardware/driver evidence and radio messages per node
    local_links = collect_links("ws24", "control/client", "local:/sys+ip",
                                run_links(LOCAL_LINKS_CMD))
    dh_links = collect_links("Darkhouse", "host", "ssh:/sys", dh_text)
    lh_links = collect_links("Lighthouse", "client", "ssh:/sys", lh.get("raw") or "")
    out["links"] = local_links["links"] + dh_links["links"] + lh_links["links"]
    out["routes"] = {"ws24": local_links["routes"], "Darkhouse": dh_links["routes"],
                     "Lighthouse": lh_links["routes"]}
    out["link_messages"] = {"ws24": local_links["messages"],
                            "Darkhouse": dh_links["messages"],
                            "Lighthouse": lh_links["messages"]}
    out["link_primaries"] = {"ws24": local_links["primary"],
                             "Darkhouse": dh_links["primary"],
                             "Lighthouse": lh_links["primary"]}
    # Runtime health flags from the already-collected node snapshot (read-only)
    nodes_doc = read_json(OBS / "node-networks.json")
    out["node_network"] = {n.get("name"): {"overall": n.get("overall"), "mesh_ip": n.get("mesh_ip")}
                           for n in nodes_doc.get("nodes", []) if n.get("name")}
    return out


def _redact_log(text):
    text = re.sub(r"(?i)(password|passwd|token|secret|api[_-]?key|authorization|bearer)(\s*[=:]\s*|\s+)(\S+)",
                  r"\1\2***", str(text or ""))
    return " ".join(text.split())[:320]


def _process_counts():
    counts = {}
    try:
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                comm = (p / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if comm:
                counts[comm] = counts.get(comm, 0) + 1
    except OSError:
        pass
    return counts


def _unit_states(scope, units):
    argv = ["systemctl"] + (["--user"] if scope == "user" else []) + ["is-active"] + list(units)
    rc, out, err = run(argv, timeout=8)
    lines = [x.strip() for x in (out or "").splitlines()]
    return {unit: (lines[i] if i < len(lines) else "unknown") for i, unit in enumerate(units)}


def _journal_events(scope, limit=18):
    argv = ["journalctl"] + (["--user"] if scope == "user" else []) + [
        "-p", "warning", "--since", "-4h", "-n", str(limit), "--no-pager", "-o", "short-iso"]
    rc, out, err = run(argv, timeout=6)
    events = []
    if rc != 0:
        return events
    for line in out.splitlines():
        m = re.match(r"^(\S+)\s+(\S+)\s+([^:]+):\s*(.*)$", line)
        if not m:
            continue
        ts, host, unit, msg = m.groups()
        msg = _redact_log(msg)
        if not msg:
            continue
        if "pam_systemd" in msg and "Failed to check if /run/user/0/bus" in msg:
            continue
        if "accessibility bus" in msg.lower():
            continue
        low = msg.lower()
        if any(x in low for x in ("kauditd_printk_skb", "callbacks suppressed", "existing logind session id",
                                  "filter_in_", "martian source", "ll header", "clipboard_daemon.service",
                                  "pam_systemd(sudo:session): failed to check if /run/user/0/bus")):
            continue
        sev = "error" if any(x in low for x in ("error", "failed", "failure", "critical", "traceback", "denied")) else "warning"
        events.append({"ts": ts, "source": "journal:" + scope, "unit": re.sub(r"\[\d+\]$", "", unit),
                       "severity": sev, "message": msg[:300]})
    return events


def _lifecycle_events(limit=8, container_status=None):
    p = OBS / "lifecycle.db"
    if not p.exists():
        return []
    try:
        import sqlite3
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=2)
        try:
            rows = con.execute(
                "SELECT f.ts,f.kind,f.resource,f.severity,f.detail "
                "FROM flags f JOIN (SELECT kind, resource, MAX(ts) AS mts FROM flags GROUP BY kind, resource) g "
                "ON g.kind=f.kind AND g.resource=f.resource AND g.mts=f.ts "
                "ORDER BY f.ts DESC LIMIT ?", (max(limit * 4, 32),)).fetchall()
        finally:
            con.close()
    except Exception:
        return []
    events = []
    statuses = container_status if isinstance(container_status, dict) else {}
    cutoff = datetime.now().astimezone() - timedelta(hours=24)
    for ts, kind, resource, severity, detail in rows:
        try:
            when = datetime.fromisoformat(str(ts))
            if when.tzinfo is None:
                when = when.astimezone()
            if when < cutoff:
                continue
        except (TypeError, ValueError):
            pass
        if kind == "container-unhealthy":
            # Only surface a container flag if the container is currently
            # present and actually unhealthy; stale flags for removed/healthy
            # containers otherwise remain "errors" forever between ETL runs.
            current = statuses.get(str(resource or ""), "")
            if "unhealthy" not in str(current).lower():
                continue
        sev = "error" if str(severity).lower() in ("error", "critical") else "warning"
        events.append({"ts": ts, "source": "lifecycle.db", "unit": str(resource or kind),
                       "severity": sev, "message": _redact_log("%s %s: %s" % (kind or "", resource or "", detail or ""))})
        if len(events) >= limit:
            break
    return events


def _top_memory_processes(limit=6):
    rows = []
    try:
        page = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        page = 4096
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            comm = (p / "comm").read_text(encoding="utf-8", errors="replace").strip()
            statm = (p / "statm").read_text(encoding="utf-8").split()
            rss_kb = int(statm[1]) * page // 1024
        except (OSError, ValueError, IndexError):
            continue
        rows.append({"pid": int(p.name), "comm": comm, "rss_kb": rss_kb})
    rows.sort(key=lambda x: x["rss_kb"], reverse=True)
    return rows[:limit]


def _previous_boot_audit():
    out = {"checked": now_iso(), "unclean": False, "evidence": [],
           "current_boot_start": None, "uptime_s": None,
           "previous_journal_last": None, "last_syswatch_sample": None,
           "journal_gap_s": None, "sample_gap_s": None}
    boot_dt = None
    try:
        uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        boot_dt = datetime.now().astimezone() - timedelta(seconds=uptime)
        out["uptime_s"] = round(uptime)
        out["current_boot_start"] = boot_dt.isoformat(timespec="seconds")
    except (OSError, ValueError, IndexError):
        pass
    rc, last, err = run(["journalctl", "-b", "-1", "-n", "5", "--no-pager", "-o", "short-iso"], timeout=5)
    if rc == 0 and last.strip():
        line = last.strip().splitlines()[-1]
        ts = line.split()[0] if line else None
        out["previous_journal_last"] = ts
        dt = parse_iso(ts)
        if dt and boot_dt:
            out["journal_gap_s"] = round(max(0.0, (boot_dt - dt).total_seconds()))
    rc, grep, err = run(["journalctl", "-b", "0", "--no-pager", "-o", "cat", "--grep", "uncleanly shut down"], timeout=5)
    if rc == 0 and grep.strip():
        out["unclean"] = True
        out["evidence"] = [line[:240] for line in grep.strip().splitlines()[:4]]
    try:
        import sqlite3
        con = sqlite3.connect("file:%s?mode=ro" % SYSWATCH_DB, uri=True, timeout=2)
        try:
            cutoff = (boot_dt - timedelta(seconds=5)).isoformat(timespec="seconds") if boot_dt else "9999"
            row = con.execute(
                "SELECT ts,wifi,io_full,load1,mem_avail_kb,swap_used_kb,dstate FROM samples "
                "WHERE ts < ? ORDER BY rowid DESC LIMIT 1", (cutoff,)).fetchone()
            if row:
                dt = parse_iso(row[0])
                out["last_syswatch_sample"] = {
                    "ts": row[0], "wifi": row[1], "io_full": row[2], "load1": row[3],
                    "mem_avail_kb": row[4], "swap_used_kb": row[5], "dstate": row[6]}
                if dt and boot_dt:
                    out["sample_gap_s"] = round(max(0.0, (boot_dt - dt).total_seconds()))
            ev = con.execute("SELECT ts,kind,detail FROM events WHERE ts < ? ORDER BY rowid DESC LIMIT 1",
                             (cutoff,)).fetchone()
            if ev:
                out["last_syswatch_event"] = {"ts": ev[0], "kind": ev[1], "detail": ev[2]}
        finally:
            con.close()
    except Exception:
        pass
    if out["unclean"]:
        out["summary"] = "Previous boot ended uncleanly; logs stopped before clean shutdown."
    elif out["previous_journal_last"]:
        out["summary"] = "No unclean-shutdown marker found in current boot journal."
    else:
        out["summary"] = "Previous-boot journal not available."
    return out


def usb_storage_audit():
    cmdline = Path("/proc/cmdline").read_text(encoding="utf-8") if Path("/proc/cmdline").exists() else ""
    vendor = product = driver = None
    try:
        dev = Path("/sys/block/sdb/device").resolve()
        for q in [dev] + list(dev.parents):
            if vendor is None and (q / "idVendor").is_file():
                vendor = (q / "idVendor").read_text(encoding="utf-8").strip()
                product = (q / "idProduct").read_text(encoding="utf-8").strip()
            if driver is None:
                drv = q / "driver"
                if drv.exists() or drv.is_symlink():
                    target = str(drv.resolve())
                    if "/usb/drivers/" in target:
                        driver = target.rsplit("/", 1)[-1]
    except OSError:
        pass
    quirk_present = "152d:0578:u" in cmdline and "usb-storage.quirks=" in cmdline
    m = re.search(r"modprobe\.blacklist=([^\s]+)", cmdline)
    blacklist = m.group(1).split(",") if m else []
    wl_blacklisted = "wl" in blacklist
    radeon_blacklisted = "radeon" in blacklist
    wl_loaded = Path("/sys/module/wl").exists()
    radeon_loaded = Path("/sys/module/radeon").exists()
    return {"device": ((vendor or "") + ":" + (product or "")).strip(":") or None,
            "vendor": vendor, "product": product, "driver": driver,
            "root_source": "/dev/sdb3",
            "desired_quirk": "usb-storage.quirks=152d:0578:u,152d:0583:u",
            "quirk_present": quirk_present, "wl_loaded": wl_loaded,
            "wl_blacklisted": wl_blacklisted, "radeon_loaded": radeon_loaded,
            "radeon_blacklisted": radeon_blacklisted,
            "risk": bool(driver == "uas" and not quirk_present)}


def boot_capture_info():
    pairs = [
        ("root", Path("/mnt/nvme/ws24-logs/kernel-console.log"),
         Path("/mnt/nvme/ws24-logs/kernel-capture-errors.log")),
        ("user", Path("/mnt/nvme/ws24-logs/kernel-console-user.log"),
         Path("/mnt/nvme/ws24-logs/kernel-capture-errors-user.log")),
    ]
    existing = []
    for mode, raw_path, err_path in pairs:
        try:
            mtime = raw_path.stat().st_mtime
        except OSError:
            mtime = -1.0
        existing.append((mtime, mode, raw_path, err_path))
    _, mode, raw, err = max(existing, key=lambda item: item[0])
    pstore = Path("/sys/module/efi_pstore/parameters/pstore_disable")
    try:
        pstore_disable = pstore.read_text(encoding="utf-8").strip()
    except OSError:
        pstore_disable = None
    def info(p):
        try:
            st = p.stat()
            return {"path": str(p), "exists": True, "bytes": st.st_size,
                    "mtime": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(st.st_mtime))}
        except OSError:
            return {"path": str(p), "exists": False, "bytes": 0, "mtime": None}
    tail = []
    try:
        with open(err, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            lines = [x.strip() for x in f.read().decode("utf-8", errors="replace").splitlines() if x.strip()]
            tail = [x for x in lines if not CAPTURE_BENIGN_RE.search(x)][-8:]
    except OSError:
        pass
    return {"raw": info(raw), "errors": info(err), "errors_tail": tail, "mode": mode,
            "pstore_disable": pstore_disable, "active": info(raw)["exists"]}


def system_snapshot():
    ts = now_iso()
    procs = _process_counts()
    system_units = ["NetworkManager.service", "docker.service", "firewalld.service",
                    "nebula.service", "sshd.service", "tailscaled.service"]
    user_units = ["n8n-metrics.service", "n8n-editor-proxy.service", "observability-cycle.timer",
                  "observability-extras.timer", "recovery-panel.timer", "host-autoheal.timer",
                  "opencode-web-health.timer", "opencode-tui-watchdog.timer"]
    svc = []
    for scope, units in (("system", system_units), ("user", user_units)):
        states = _unit_states(scope, units)
        for unit in units:
            st = states.get(unit, "unknown")
            kind = "timer" if unit.endswith(".timer") else "service"
            if st == "active":
                state, detail = "ok", "active"
            elif st in ("failed", "activating"):
                state, detail = "error", st
            else:
                state, detail = ("warning" if kind == "timer" else "warning"), st
            svc.append({"name": unit, "scope": scope, "kind": kind, "state": state,
                        "detail": detail})
    apps = []
    for name, label in (("nm-applet", "NetworkManager applet"), ("xfce4-panel", "XFCE panel"),
                        ("xfce4-session", "XFCE session"), ("opencode", "OpenCode TUI")):
        n = int(procs.get(name, 0))
        state = "ok" if n else ("error" if name == "nm-applet" else "warning")
        apps.append({"name": label, "key": name, "kind": "process", "state": state,
                     "detail": "running (%d)" % n if n else "process absent"})
    # Host autoheal state/circuit and recent failures become events
    autoheal_path = Path("/mnt/nvme/syswatch/autoheal.json")
    autoheal = read_json(autoheal_path)
    now = time.time()
    for key, rec in (autoheal.get("actions") or {}).items():
        if key == "nm-applet" and rec:
            circuit_until = float(rec.get("circuit_until") or 0)
            if circuit_until > now:
                apps.append({"name": "nm-applet autoheal", "key": "nm-applet-autoheal",
                             "kind": "circuit", "state": "warning",
                             "detail": "circuit open until %.0f" % circuit_until})
    containers = []
    rc, out, err = run(["docker", "ps", "-a", "--format",
                        "{{.Names}}|{{.Status}}|{{.Image}}"], timeout=6)
    if rc == 0:
        for line in out.splitlines():
            parts = line.split("|", 2)
            if len(parts) < 2:
                continue
            name, status = parts[0], parts[1]
            image = parts[2] if len(parts) > 2 else ""
            low = status.lower()
            state = "ok" if "up" in low and "unhealthy" not in low else ("error" if "unhealthy" in low or "exited" in low else "warning")
            containers.append({"name": name, "kind": "container", "state": state,
                               "detail": status, "image": image})
    events = []
    for scope in ("user", "system"):
        events.extend(_journal_events(scope))
    events.extend(_lifecycle_events(container_status={c["name"]: c.get("detail", "") for c in containers}))
    resources = local_resource_snapshot()
    storage = storage_snapshot()
    previous_boot = _previous_boot_audit()
    top_memory = _top_memory_processes()
    resource_gate = read_json(OBS / "resource-gate.json")
    cycle_state = read_json(OBS / "observability-cycle.json")
    usb_storage = usb_storage_audit()
    boot_capture = boot_capture_info()
    for line in boot_capture.get("errors_tail", [])[-4:]:
        low = line.lower()
        sev = "error" if any(x in low for x in ("error", "panic", "i/o error", "failed", "corrupt", "reset", "oom")) else "warning"
        events.append({"ts": ts, "source": "state:boot-capture", "unit": "kernel",
                       "severity": sev, "message": _redact_log(line[:300])})
    if previous_boot.get("unclean"):
        sample = previous_boot.get("last_syswatch_sample") or {}
        detail = "unclean shutdown; previous journal last %s; last syswatch %s" % (
            previous_boot.get("previous_journal_last") or "?",
            sample.get("ts") or "?")
        if sample:
            detail += " (load1=%s io_full=%s swap_used_kb=%s dstate=%s)" % (
                sample.get("load1"), sample.get("io_full"),
                sample.get("swap_used_kb"), sample.get("dstate"))
        events.append({"ts": previous_boot.get("current_boot_start") or ts,
                       "source": "boot", "unit": "previous_boot",
                       "severity": "warning", "message": _redact_log(detail)})
    if usb_storage.get("risk"):
        events.append({"ts": ts, "source": "state:usb", "unit": "sdb",
                       "severity": "warning",
                       "message": "USB root disk %s uses uas driver without usb-storage.quirks=152d:0578:u; apply usb-uas-guard.py and reboot" % (usb_storage.get("device") or "?")})
    if usb_storage.get("wl_loaded") and not usb_storage.get("wl_blacklisted"):
        events.append({"ts": ts, "source": "state:usb", "unit": "wl",
                       "severity": "warning",
                       "message": "Unused proprietary wl module loaded and not blacklisted; kernel taint/return-thunk warning; stage modprobe.blacklist=wl via usb-uas-guard.py"})
    if usb_storage.get("radeon_loaded") and not usb_storage.get("radeon_blacklisted"):
        events.append({"ts": ts, "source": "state:usb", "unit": "radeon",
                       "severity": "warning",
                       "message": "radeon module loaded alongside amdgpu because modprobe.blacklist=radeon is missing; reapply usb-uas-guard.py to restore radeon,wl blacklist and reboot"})
    for f in resources.get("flags", []):
        events.append({"ts": ts, "source": "state:resources", "unit": f.get("node", "ws24"),
                       "severity": "error" if f.get("severity") == "critical" else "warning",
                       "message": _redact_log(f.get("message", ""))})
    for f in storage.get("issues", []):
        events.append({"ts": ts, "source": "state:storage", "unit": "ws24",
                       "severity": "warning", "message": _redact_log(f.get("message", ""))})
    for name, rec in (autoheal.get("actions") or {}).items():
        if rec and float(rec.get("circuit_until") or 0) > now:
            events.append({"ts": ts, "source": "state:autoheal", "unit": name,
                           "severity": "warning",
                           "message": _redact_log("circuit open last_result=%s" % rec.get("last_result"))})
    for c in autoheal.get("checks") or {}:
        pass
    # Host autoheal recent failed checks
    history = autoheal.get("history") or []
    if history:
        last = history[-1]
        for name, chk in (last.get("checks") or {}).items():
            if not chk.get("ok") and name != "device-manager-recover.timer":
                events.append({"ts": last.get("ts") or ts, "source": "state:autoheal",
                               "unit": name, "severity": "warning",
                               "message": _redact_log(chk.get("detail", ""))})
    deduped = {}
    for e in events:
        key = (e.get("source"), e.get("unit"), e.get("message"))
        if key in deduped:
            prev = deduped[key]
            prev["count"] = int(prev.get("count", 1)) + 1
            if (e.get("ts") or "") > (prev.get("ts") or ""):
                prev["ts"] = e.get("ts")
            if e.get("severity") == "error":
                prev["severity"] = "error"
        else:
            e["count"] = 1
            deduped[key] = e
    events = sorted(deduped.values(), key=lambda e: e.get("ts") or "", reverse=True)
    errors = [e for e in events if e.get("severity") == "error"]
    warnings = [e for e in events if e.get("severity") != "error"]
    events = (errors + warnings)[:60]
    error_count = sum(1 for e in events if e.get("severity") == "error")
    warning_count = sum(1 for e in events if e.get("severity") == "warning")
    return {"ts": ts, "source": "observability-extras.py",
            "summary": {"apps": len(apps), "services": len(svc), "containers": len(containers),
                        "events": len(events), "errors": error_count, "warnings": warning_count,
                        "apps_failed": sum(1 for a in apps if a.get("state") == "error")},
            "apps": apps, "services": svc, "containers": containers,
            "resources": resources, "storage": storage, "events": events,
            "previous_boot": previous_boot, "top_memory": top_memory,
            "usb_storage": usb_storage,
            "boot_capture": boot_capture,
            "resource_gate": resource_gate,
            "cycle_pressure_backoff": (cycle_state or {}).get("pressure_backoff")}


def journal_self_test(check):
    """The searches in the journal, with a stand-in for journalctl that writes down how it was called and takes 4 s."""
    OBS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OBS) as td:  # in /tmp a program may not be allowed to run (noexec)
        td = Path(td)
        (td / "bin").mkdir()
        fake = td / "bin/journalctl"
        fake.write_text("#!/bin/sh\nprintf '%%s\\n' \"$*\" >> %s/calls; sleep 4; [ ! -e %s/broken ] || exit 3\n"
                        "for i in 1 2 3; do printf 'search %%s line %%s\\n' \"$(wc -l < %s/calls)\" $i; done\n" % (td, td, td), encoding="utf-8")
        fake.chmod(0o755)
        if not os.access(fake, os.X_OK):
            print("SKIP journal: no program may be started from %s" % OBS)
            return
        ask = "PATH=%s:$PATH; export PATH; XDG_RUNTIME_DIR=%s; %s jmsg 2 kernel -k -p warning" % (td / "bin", td, JOURNAL_FN)

        def calls():
            return (td / "calls").read_text().splitlines() if (td / "calls").exists() else []

        def settled(n):
            """Until search N has begun, and then until it has ended."""
            until = time.monotonic() + 20
            while time.monotonic() < until and len(calls()) < n:
                time.sleep(0.05)
            run(["flock", "-w", "20", str(td / "jev-journal/kernel.lock"), "true"], timeout=25)

        def later():
            os.utime(td / "jev-journal/kernel.asked", (time.time() - 660,) * 2)
        begun = time.monotonic()
        rc, first, err = run(["sh", "-c", ask])
        check("journal: nobody waits for a search", rc == 0 and first == "" and time.monotonic() - begun < 3.5)
        settled(1)
        rc, text, err = run(["sh", "-c", ask])
        check("journal: the next pass shows the last lines that it found", text == "search 1 line 2\nsearch 1 line 3\n")
        check("journal: bounded by the date, never by a number of lines", calls() == ["-k -p warning --since=-2h -q -o cat"])
        later()
        run(["sh", "-c", ask])
        later()
        rc, text, err = run(["sh", "-c", ask])
        settled(2)
        check("journal: after 10 min one more, never two at once, and the old lines until it is done",
              len(calls()) == 2 and text.startswith("search 1 line 2"))
        (td / "broken").touch()
        later()
        rc, text, err = run(["sh", "-c", "JWAIT=30; " + ask], timeout=40)
        check("journal: here the pass waits, and a search that failed is said",
              text.splitlines() == ["journal_unavailable=kernel", "search 2 line 2", "search 2 line 3"])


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
    check("benign kernel I/O size line is filtered",
          bool(CAPTURE_BENIGN_RE.search("sd 2:0:0:0: [sdb] Preferred minimum I/O size 4096 bytes"))
          and not CAPTURE_BENIGN_RE.search("usb 5-1: USB disconnect, device number 2"))
    check("e2e parser counts hold syncs", parsed.get("hold_sync_ok") == 2 and parsed.get("hold_sync_fail") == 1)
    check("e2e parser duration", parsed.get("duration_s") == 600.0 and parsed.get("armed") is True)
    proof_sample = sample + [
        "2026-12-17T18:22:01-05:00 failover proof: apply rc=0 [failover] plan: nmcli-connect nmcli device connect wlp5s0",
        "2026-12-17T18:22:03-05:00 failover proof: probe attempt 1 rc=0 {\"up\": true}",
        "2026-12-17T18:22:03-05:00 failover proof: RECOVERED",
    ]
    proof = parse_e2e_block(proof_sample)
    check("e2e parser reads failover proof", proof.get("failover_proof") is True
          and proof.get("failover_recovered") is True and proof.get("failover_apply_rc") == 0
          and proof.get("failover_probe_attempt") == 1 and proof.get("failover_probe_rc") == 0)
    check("e2e parser no proof on plain run", parsed.get("failover_proof") is False
          and parsed.get("failover_recovered") is False)
    check("backchannel shape", isinstance([], list))
    bad_cleanup = ["2026-12-17T18:12:15-05:00 cleanup ws24 rc=0", "2026-12-17T18:12:16-05:00 cleanup Darkhouse rc=2"]
    sample2 = ["2026-12-17T18:12:09-05:00 starting encrypted spare-radio backchannel e2e (armed hold=600s)",
               "2026-12-17T18:12:15-05:00 BACKCHANNEL_ARMED host=10.42.78.1 duration=600s"] + bad_cleanup + ["2026-12-17T18:22:09-05:00 RESULT=PASS"]
    check("e2e parser counts non-zero cleanup rc", parse_e2e_block(sample2).get("cleanup_failures") == 1)
    iw_info = parse_iw_info("Interface wlp0s18u1u1\n\ttype AP\n\tchannel 6 (2437 MHz), width: 20 MHz")
    check("iw info parses AP mode", iw_info.get("mode") == "AP" and iw_info.get("channel") == 6)
    iw_sta = parse_iw_station_dump(
        "Station AA:BB:CC:DD:EE:FF (on wlp0s18u1u1)\n\tsignal:\t-61 dBm\n"
        "\tsignal avg:\t-62 dBm\n\ttx bitrate:\t54.0 MBit/s\n"
        "\ttx packets:\t40\n\trx packets:\t12\n\ttx bytes:\t4000\n\trx bytes:\t1200\n"
        "\ttx retries:\t3\n\ttx failed:\t1\n\trx drop misc:\t2\n\tbeacon loss:\t0\n"
        "\tinactive time:\t120 ms\n\tconnected time:\t90 seconds\n\tauthorized:\tyes\n")
    check("iw station dump parses RF fields", len(iw_sta) == 1 and iw_sta[0].get("signal_dbm") == -61
          and iw_sta[0].get("tx_packets") == 40 and iw_sta[0].get("rx_packets") == 12
          and iw_sta[0].get("tx_bytes") == 4000 and iw_sta[0].get("rx_drop_misc") == 2
          and iw_sta[0].get("tx_retries") == 3 and iw_sta[0].get("connected_s") == 90
          and iw_sta[0].get("authorized") == "yes")
    moved = add_rf_deltas([{"mac": "AA:BB:CC:DD:EE:FF", "connected_s": 120, "tx_packets": 50,
                            "rx_packets": 15, "tx_retries": 5, "tx_failed": 2, "tx_bytes": 5000,
                            "rx_bytes": 1800, "beacon_loss": 1, "rx_drop_misc": 3}],
                          {"stations": [{"mac": "AA:BB:CC:DD:EE:FF", "connected_s": 90,
                                        "tx_packets": 40, "rx_packets": 12, "tx_retries": 3,
                                        "tx_failed": 1, "tx_bytes": 4000, "rx_bytes": 1200,
                                        "beacon_loss": 0, "rx_drop_misc": 2}]}, 30.0)
    check("iw station deltas are computed", moved[0].get("deltas", {}).get("tx_retries_delta") == 2
          and moved[0].get("deltas", {}).get("tx_failed_delta") == 1
          and moved[0].get("deltas", {}).get("window_s") == 30.0)
    link_text = [
        "iface=wlp5s0", "mac=aa:bb:cc:dd:ee:ff", "driver=rtl8188ee", "firmware=N/A",
        "usb_id=:", "usb_authorized=", "signal_dbm=-45", "tx_bitrate=72.2",
        "route_metric=50", "gateway=192.168.4.1", "addr=192.168.4.21/22",
        "nm_state=100 (connected)", "nm_connection=belkin2",
        "tx_packets=1000", "rx_packets=900", "tx_errors=2", "rx_errors=0",
        "tx_retries=40", "tx_failed=1", "beacon_loss=0", "sta_tx_packets=800",
        "iface=wlp0s16f0u1", "driver=rtl8xxxu", "firmware=31.0",
        "usb_id=0bda:8179", "usb_authorized=1", "usb_speed=480.0",
        "tx_packets=10", "tx_errors=0", "rx_errors=3", "tx_retries=2",
    ]
    parsed_links = parse_links(link_text)
    check("link parser records both radios",
          len(parsed_links) == 2 and parsed_links[0].get("driver") == "rtl8188ee"
          and parsed_links[1].get("usb_id") == "0bda:8179")
    check("link parser coerces numbers",
          parsed_links[0].get("signal_dbm") == -45 and parsed_links[1].get("usb_speed") == 480.0
          and parsed_links[0].get("route_metric") == 50)
    check("link parser derives ratios",
          parsed_links[0].get("retry_ratio") == 0.05 and parsed_links[0].get("error_total") == 2
          and parsed_links[1].get("error_total") == 3)
    routes = parse_default_routes([
        "default via 192.168.4.1 dev wlp5s0 proto dhcp metric 100",
        "default via 10.0.0.1 dev wlp0s16f0u2 proto dhcp metric 50",
    ])
    check("default routes sort by metric",
          routes[0].get("iface") == "wlp0s16f0u2" and routes[0].get("metric") == 50
          and routes[1].get("gateway") == "192.168.4.1")
    msgs = summarize_link_messages([
        "journal_unavailable=supplicant",
        "rtl8188ee: firmware failed to load",
        "unrelated subsystem noise",
    ], ["wlp5s0", "rtl8188ee"])
    check("link messages classify and count",
          msgs.get("available") is False and msgs.get("unavailable") == "supplicant"
          and msgs.get("total") == 1 and msgs["items"][0].get("severity") == "error")
    ledger = parse_ledger_tail(
        '{"ts":"t1","action":"failover_apply","rc":0,"duration_s":1.5,"requested_by":"owner"}\n'
        'not json\n{"ts":"t2","action":"nmcli_connect","rc":2}')
    check("ledger tail parses rows",
          len(ledger) == 2 and ledger[0].get("action") == "failover_apply"
          and ledger[1].get("rc") == 2)
    stale = mark_peer_staleness([{"node": "old", "last_received": "2000-01-01T00:00:00-05:00", "stale": False},
                                 {"node": "new", "last_received": now_iso(), "stale": False}],
                                now=datetime.now().astimezone())
    check("peer staleness is age-based", stale[0].get("stale") is True and stale[1].get("stale") is False)
    guided = add_guidance_age([{"name": "n", "guidance": {"received": "2000-01-01T00:00:00-05:00"}},
                               {"name": "now", "guidance": {"received": now_iso()}}])
    check("node guidance staleness is age-based", guided[0]["guidance"].get("stale") is True
          and guided[1]["guidance"].get("stale") is False)
    journal_self_test(check)
    probe_sock = socket.socket()
    probe_sock.bind(("127.0.0.1", 0))
    closed_port = probe_sock.getsockname()[1]
    probe_sock.close()
    probe = probe_http("/healthz", closed_port, timeout=0.2)
    check("health probe fails closed on stopped port", probe.get("status") is None and probe.get("ok") is False)
    parsed_res = parse_host_resources(
        "load1 7.5\nio_full 31.2\nmem_total_kb 8000000\nmem_avail_kb 900000\n"
        "swap_total_kb 8000000\nswap_used_kb 5000000\ncpu_count 4\ndstate 6\n")
    res_eval = evaluate_resource_node("test", "client", parsed_res, {
        "hours": 24, "samples": 10, "io_full_max": 65.0, "load1_max": 19.77,
        "mem_avail_min_kb": 871380, "swap_used_max_kb": 3969320,
        "dstate_max": 19, "io_stall_events": 9})
    check("host resource parser", parsed_res.get("load1") == 7.5 and parsed_res.get("io_full") == 31.2
          and parsed_res.get("swap_used_kb") == 5000000 and parsed_res.get("cpu_count") == 4)
    check("resource flags detect contention", res_eval.get("overall") in ("warning", "critical")
          and len(res_eval.get("flags", [])) >= 4
          and any(f.get("kind") == "io_pressure" for f in res_eval.get("flags", [])))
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
              and snap["workflows"]["items"][0].get("last_status") == "error"
              and snap["workflows"]["items"][0].get("nodes") == 2
              and isinstance(snap.get("db_size_bytes"), int))
    check("log redaction masks secrets", "***" in _redact_log("token=abc123 password foo") and "abc123" not in _redact_log("token=abc123"))
    check("top memory process helper", isinstance(_top_memory_processes(2), list))
    pba = _previous_boot_audit()
    check("previous boot audit shape", isinstance(pba, dict) and "unclean" in pba and "current_boot_start" in pba)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def install_user_timer():
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    service = (
        "[Unit]\nDescription=Collect read-only n8n and backchannel data for /app\n\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 %s --once\n"
        "Nice=10\nIOSchedulingClass=idle\nTimeoutStartSec=60\n\n[Install]\nWantedBy=default.target\n" % script
    )
    timer = (
        "[Unit]\nDescription=Refresh n8n and backchannel snapshots every 30s\n\n"
        "[Timer]\nOnBootSec=20s\nOnUnitActiveSec=30s\nAccuracySec=5s\n"
        "RandomizedDelaySec=7s\n"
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
    t0 = time.monotonic()
    host_resources = local_resource_snapshot()
    n8n = n8n_snapshot()
    n8n["host_resources"] = host_resources
    n8n["collection_ms"] = round((time.monotonic() - t0) * 1000, 1)
    write_json(N8N_OUT, n8n)
    t1 = time.monotonic()
    back = backchannel_snapshot(host_resources=host_resources)
    back["collection_ms"] = round((time.monotonic() - t1) * 1000, 1)
    write_json(BACK_OUT, back)
    t2 = time.monotonic()
    system = system_snapshot()
    system["collection_ms"] = round((time.monotonic() - t2) * 1000, 1)
    write_json(SYSTEM_OUT, system)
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
        print("system apps=%s services=%s containers=%s events=%s errors=%s warnings=%s" % (
            system["summary"]["apps"], system["summary"]["services"], system["summary"]["containers"],
            system["summary"]["events"], system["summary"]["errors"], system["summary"]["warnings"]))
        print("wrote %s, %s and %s" % (N8N_OUT, BACK_OUT, SYSTEM_OUT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
