#!/usr/bin/env python3
"""topology-collect.py — collect mesh node/radio inventory over SSH.

Reads local live.json plus SSH queries to mesh peers listed in
/mnt/nvme/syswatch/topology-peers.json (fallback: Lighthouse 10.100.0.1 and
Darkhouse 10.100.0.25), writes /mnt/nvme/syswatch/topology.json atomically for
the dashboard Network page.

Usage:
  python3 scripts/maintenance/topology-collect.py --once
  python3 scripts/maintenance/topology-collect.py --install-service
  python3 scripts/maintenance/topology-collect.py --uninstall-service
  python3 scripts/maintenance/topology-collect.py --self-test
"""

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = Path("/mnt/nvme/syswatch/topology.json")
DEFAULT_PEERS = Path("/mnt/nvme/syswatch/topology-peers.json")
DEFAULT_PEER_LIST = [
    {"name": "Lighthouse", "mesh_ip": "10.100.0.1"},
    {"name": "Darkhouse", "mesh_ip": "10.100.0.25"},
]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=4"]
RUSTDESK_PORT = 21120


def probe_port(host, port=RUSTDESK_PORT, timeout=2.5):
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def parse_rustdesk_text(text):
    version = ""
    service = "unknown"
    listening = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("version="):
            candidate = line.split("=", 1)[1].strip()
            version = candidate if re.fullmatch(r"\d+(?:\.\d+)+", candidate) else ""
        elif line.startswith("service="):
            service = line.split("=", 1)[1].strip() or "unknown"
        elif ":%d " % RUSTDESK_PORT in line:
            listening = True
    return {
        "installed": bool(version),
        "version": version,
        "service": service,
        "listening": listening,
    }


def local_rustdesk():
    rc, out, err = run(["rpm", "-q", "--qf", "%{VERSION}", "rustdesk"], timeout=5)
    version = out.strip().splitlines()[0].strip() if rc == 0 and out.strip() else ""
    rc, out, err = run(["systemctl", "is-active", "rustdesk.service"], timeout=5)
    service = out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown")
    rc, out, err = run(["ss", "-lnt"], timeout=5)
    listening = rc == 0 and any(":%d " % RUSTDESK_PORT in line for line in out.splitlines())
    return {
        "installed": bool(version),
        "version": version,
        "service": service,
        "listening": listening,
    }


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[topology] " + msg, flush=True)


def run(argv, timeout=12):
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def local_mesh_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=5)
    if rc != 0:
        return ""
    for token in out.split():
        if token.startswith("10.100.0.") and "/" in token:
            return token.split("/")[0]
    return ""


def read_live_json(paths):
    for path in paths:
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                return doc
        except (OSError, ValueError):
            continue
    return None


def radios_from_live(live):
    radios = []
    if not live:
        return radios
    for iface, info in (live.get("ifaces") or {}).items():
        if not isinstance(info, dict):
            continue
        radios.append({
            "iface": iface,
            "state": info.get("state", ""),
            "connected": bool(info.get("connected")),
            "connection": info.get("connection", ""),
            "ssid": info.get("ssid", ""),
            "signal_dbm": info.get("signal_dbm"),
            "rtt_ms": info.get("rtt_ms"),
            "gw_up": info.get("gw_up"),
            "power_save": info.get("power_save"),
            "tx_bitrate_mbps": info.get("tx_bitrate_mbps"),
            "tx_retries": info.get("tx_retries"),
            "beacon_loss": info.get("beacon_loss"),
        })
    return sorted(radios, key=lambda r: r["iface"])


def parse_nmcli_wifi(text):
    radios = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split(":", 3)]
        if len(parts) < 4 or parts[1] != "wifi":
            continue
        iface, _, state, connection = parts
        radios.append({
            "iface": iface,
            "state": state,
            "connected": state.startswith("connected"),
            "connection": connection,
            "ssid": connection,
        })
    return radios


def parse_remote_output(out):
    live = None
    head = out
    if "===LIVEJSON===" in out:
        head, live_text = out.split("===LIVEJSON===", 1)
        try:
            live = json.loads(live_text.strip())
        except ValueError:
            live = None
    rustdesk_text = ""
    if "===RUSTDESK===" in head:
        head, rustdesk_text = head.split("===RUSTDESK===", 1)
    hostname = ""
    mesh_ip = ""
    nmcli_text = []
    for line in head.splitlines():
        line = line.strip()
        if not line:
            continue
        if not hostname and "nebula0" not in line and ":" not in line and " " not in line:
            hostname = line
            continue
        if line.startswith("nebula0"):
            tokens = line.split()
            if len(tokens) >= 3:
                mesh_ip = tokens[2].split("/")[0]
            continue
        if ":wifi:" in line:
            nmcli_text.append(line)
    radios = radios_from_live(live)
    if not radios:
        radios = parse_nmcli_wifi("\n".join(nmcli_text))
    return hostname, mesh_ip, radios, parse_rustdesk_text(rustdesk_text)


def local_node():
    hostname = os.uname().nodename
    mesh_ip = local_mesh_ip()
    live = read_live_json([
        "/mnt/nvme/syswatch/live.json",
        str(Path.home() / ".local/state/syswatch/live.json"),
    ])
    radios = radios_from_live(live)
    if not radios:
        rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=8)
        if rc == 0:
            radios = parse_nmcli_wifi(out)
    return {
        "name": "ws24" if hostname == "ws24" else hostname,
        "hostname": hostname,
        "mesh_ip": mesh_ip,
        "online": True,
        "source": "local",
        "radios": radios,
        "rustdesk": local_rustdesk(),
    }


def remote_node(peer):
    ip = peer.get("mesh_ip", "")
    name = peer.get("name") or ip
    if peer.get("planned"):
        return {
            "name": name, "hostname": "", "mesh_ip": ip, "online": False,
            "source": "planned", "planned": True,
            "error": peer.get("note") or "planned (not enrolled)", "radios": [],
            "rustdesk": parse_rustdesk_text(""),
        }
    user = peer.get("user", "owner")
    remote_cmd = (
        "hostname; ip -4 -brief addr show nebula0; "
        "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status; "
        "echo ===RUSTDESK===; printf 'version='; rpm -q --qf '%{VERSION}' rustdesk || true; "
        "printf '\\nservice='; systemctl is-active rustdesk.service || true; "
        "ss -lnt | grep ':21120 ' || true; "
        "for p in /home/owner/.local/state/syswatch/live.json /mnt/nvme/syswatch/live.json; do "
        "if [ -r \"$p\" ]; then echo ===LIVEJSON===; cat \"$p\"; break; fi; done"
    )
    rc, out, err = run(["ssh"] + SSH_OPTS + ["%s@%s" % (user, ip), remote_cmd], timeout=8)
    if rc != 0:
        return {
            "name": name, "hostname": "", "mesh_ip": ip, "online": False,
            "source": "ssh", "error": (err or out).strip()[-160:], "radios": [],
            "rustdesk": parse_rustdesk_text(""),
        }
    hostname, node_ip, radios, rustdesk = parse_remote_output(out)
    if not node_ip:
        node_ip = ip
    return {
        "name": name,
        "hostname": hostname,
        "mesh_ip": node_ip,
        "online": True,
        "source": "ssh",
        "radios": radios,
        "rustdesk": rustdesk,
    }


def load_peers(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return [p for p in doc if isinstance(p, dict) and p.get("mesh_ip")]
    except (OSError, ValueError):
        pass
    return list(DEFAULT_PEER_LIST)


def collect(out_path):
    out_path = Path(out_path)
    local = local_node()
    local_ip = local.get("mesh_ip", "")
    peers = [p for p in load_peers(DEFAULT_PEERS) if p.get("mesh_ip") != local_ip]
    nodes = [local]
    if peers:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(peers))) as pool:
            for node in pool.map(remote_node, peers):
                if node.get("mesh_ip") != local_ip:
                    nodes.append(node)
    checked_at = now_iso()
    for node in nodes:
        rd = dict(node.get("rustdesk") or {})
        ip = node.get("mesh_ip") or ""
        rd.setdefault("installed", bool(rd.get("version")))
        rd.setdefault("version", "")
        rd.setdefault("service", "unknown")
        rd.setdefault("listening", False)
        rd["port"] = RUSTDESK_PORT
        rd["address"] = "%s:%d" % (ip, RUSTDESK_PORT) if ip else ""
        rd["reachable"] = bool(ip and node.get("online") and not node.get("planned") and probe_port(ip))
        rd["checked_at"] = checked_at
        node["rustdesk"] = rd
    doc = {
        "ts": now_iso(),
        "ts_ms": int(time.time() * 1000),
        "source": "topology-collect.py",
        "local_mesh_ip": local_ip,
        "node_count": len(nodes),
        "planned_count": sum(1 for n in nodes if n.get("planned")),
        "online_count": sum(1 for n in nodes if n.get("online")),
        "nodes": nodes,
    }
    if out_path.parent.is_dir() and os.access(out_path.parent, os.W_OK):
        tmp = out_path.with_name(out_path.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_path)
    return doc


def install_service():
    script = os.path.abspath(__file__)
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    service = (
        "[Unit]\nDescription=Collect multi-node mesh topology snapshot\n\n"
        "[Service]\nType=oneshot\nNice=10\nIOSchedulingClass=idle\n"
        "ExecStart=%s %s --once\n" % (sys.executable, script)
    )
    timer = (
        "[Unit]\nDescription=Refresh mesh topology every 15s\n\n"
        "[Timer]\nOnBootSec=10s\nOnUnitActiveSec=15s\nAccuracySec=5s\nRandomizedDelaySec=5s\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    (unit_dir / "topology-collect.service").write_text(service, encoding="utf-8")
    (unit_dir / "topology-collect.timer").write_text(timer, encoding="utf-8")
    run(["systemctl", "--user", "daemon-reload"], timeout=15)
    rc, out, err = run(["systemctl", "--user", "enable", "--now", "topology-collect.timer"], timeout=20)
    rc2, active, err2 = run(["systemctl", "--user", "is-active", "topology-collect.timer"], timeout=5)
    say("service installed; timer active=%s" % (active.strip() or "unknown"))
    return 0 if rc == 0 and active.strip() == "active" else 1


def uninstall_service():
    run(["systemctl", "--user", "disable", "--now", "topology-collect.timer"], timeout=15)
    unit_dir = Path.home() / ".config/systemd/user"
    for name in ("topology-collect.timer", "topology-collect.service"):
        try:
            (unit_dir / name).unlink()
        except OSError:
            pass
    run(["systemctl", "--user", "daemon-reload"], timeout=10)
    say("service removed")
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    sample = "laptop-host\nnebula0 UNKNOWN 10.100.0.25/24\nwlp5s0:wifi:connected:belkin2-10df-18\nwlp0s18u1u1:wifi:connected:belkin2\nlo:loopback:connected:lo\n"
    host, ip, radios, rd = parse_remote_output(sample)
    check("parse remote head", host == "laptop-host" and ip == "10.100.0.25")
    check("parse remote radios", len(radios) == 2 and radios[0]["connected"])
    check("missing rustdesk block is safe", rd["installed"] is False and rd["service"] == "unknown")
    live_sample = sample + "===RUSTDESK===\nversion=1.5.5\nservice=active\nLISTEN 0 128 *:21120 *:*\n===LIVEJSON===\n{\"ifaces\":{\"wlpx\":{\"state\":\"connected\",\"connected\":true,\"connection\":\"belkin2\",\"signal_dbm\":-42}}}\n"
    host2, ip2, radios2, rd2 = parse_remote_output(live_sample)
    check("parse live json preferred", len(radios2) == 1 and radios2[0]["iface"] == "wlpx" and
          radios2[0]["signal_dbm"] == -42)
    check("parse rustdesk block", rd2["installed"] and rd2["version"] == "1.5.5" and
          rd2["service"] == "active" and rd2["listening"])
    check("peers fallback", len(load_peers("/nonexistent/topology-peers.json")) >= 2)
    with __import__("tempfile").TemporaryDirectory(prefix="topology-selftest.") as tmp:
        out = Path(tmp) / "topology.json"
        # Avoid live SSH in self-test: exercise atomic write shape directly.
        doc = {"ts": now_iso(), "nodes": [{"name": "x", "mesh_ip": "10.100.0.9", "online": True, "radios": []}]}
        out.write_text(json.dumps(doc), encoding="utf-8")
        check("topology JSON roundtrip", json.loads(out.read_text())["nodes"][0]["mesh_ip"] == "10.100.0.9")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--uninstall-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service()
    if args.uninstall_service:
        return uninstall_service()
    if args.once:
        doc = collect(args.out)
        say("wrote %s nodes=%d online=%d" % (args.out, doc["node_count"], doc["online_count"]))
        for node in doc["nodes"]:
            say("  %-12s %-14s online=%s radios=%d" % (
                node.get("name"), node.get("mesh_ip"), node.get("online"),
                len(node.get("radios") or [])))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
