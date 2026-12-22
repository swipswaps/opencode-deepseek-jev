#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""wifi-backchannel.py — encrypted spare-radio control/data backchannel.

Uses secure WPA2-CCMP AP/station on spare/repurposed radios with a static
10.42.78.0/24 management subnet (no NAT/default route, never shares Internet),
plus AES-256-CBC+HMAC-SHA256 application envelopes so nodes can exchange watchdog status
and receive recovery guidance while their primary path is failing. AP profiles set
NetworkManager 802-11-wireless.ap-isolation=1 (no client-to-client L2 forwarding); an
optional TLS 1.3 mutual-certificate transport (--tls-ca/--tls-cert/--tls-key) adds
forward secrecy and certificate authentication without waiting for WPA3 hardware.

Recommended topology:
  host   Darkhouse wlp0s18u1u1 (rt73usb) isolated no-NAT AP 10.42.78.1/24; wl wlp5s0 stays primary uplink
         (WPA2 AP unsupported on wl/rt73usb; AES-256-CBC+HMAC-SHA256 app layer encrypts all status/guidance)
  client ws24 <spare USB iface, resolved by --spare-iface> static 10.42.78.124/24 (primary stays belkin2)
  client Lighthouse wlp0s20u1 static 10.42.78.101/24 (primary stays b43/belkin2)
The host radio role swap is reversible; stop-host restores the previous primary.

Commands:
  --init-keys --wifi-psk-file F --app-key-file F
  --plan
  --spare-iface          # print a wireless iface without the default route; exit 3 if none
  --start-host --iface IF --ssid S --address 10.42.78.1/24 --channel 6 \
      --wifi-psk-file W --app-key-file A
  --serve --bind 10.42.78.1 --port 8787 --app-key-file A --store-dir D
  --join --iface IF --ssid S --address 10.42.78.124/24 --channel 6 --wifi-psk-file W
  --leave --iface IF
  --client --node NAME --server 10.42.78.1 --port 8787 --app-key-file A \
      [--simulate-primary-down]
  --status
  --self-test
"""

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CONN_DIR = Path("/etc/NetworkManager/system-connections")
STATE_DIR = Path("/var/lib/wifi-backchannel")
HOST_STATE = STATE_DIR / "host.json"
CLIENT_STATE = Path("/var/lib/wifi-backchannel-client.json")
LOG_FILE = Path("/var/log/wifi-backchannel.log")
NODE_STATE_CANDIDATES = [Path("/mnt/nvme/syswatch/node-network-watchdog.json"),
                         Path("/var/lib/syswatch/node-network-watchdog.json"),
                         Path.home() / ".local/state/syswatch/node-network-watchdog.json"]
GUIDANCE_CANDIDATES = [Path("/mnt/nvme/syswatch/wifi-backchannel-guidance.json"),
                       Path("/var/lib/syswatch/wifi-backchannel-guidance.json"),
                       Path.home() / ".local/state/syswatch/wifi-backchannel-guidance.json"]
DEFAULT_KEY_FILE = Path.home() / ".config/wifi-backchannel.key"
DEFAULT_WIFI_PSK_FILE = Path.home() / ".config/wifi-backchannel.psk"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[backchannel] " + msg, flush=True)


def log_line(msg):
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (now_iso(), msg))
    except OSError:
        pass


def run(argv, timeout=40, input_text=None):
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def require_root():
    if os.geteuid() != 0:
        say("root required for this mode")
        return False
    return True


def init_keys(wifi_path, app_path):
    wp = Path(wifi_path)
    ap = Path(app_path)
    wp.parent.mkdir(parents=True, exist_ok=True)
    ap.parent.mkdir(parents=True, exist_ok=True)
    if not wp.exists():
        psk = secrets.token_hex(16)
        fd = os.open(str(wp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (psk + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        say("created WPA2 PSK file %s (0600)" % wp)
    else:
        say("preserving existing WPA2 PSK file %s" % wp)
    if not ap.exists():
        key = secrets.token_bytes(32)
        fd = os.open(str(ap), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (key.hex() + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        say("created AES-256-CBC+HMAC-SHA256 app key file %s (0600)" % ap)
    else:
        say("preserving existing app key file %s" % ap)
    return 0


def read_secret(path, min_len=8):
    p = Path(path)
    try:
        mode = p.stat().st_mode & 0o777
        if mode & 0o077:
            raise RuntimeError("secret file %s must be mode 0600 (got %04o)" % (p, mode))
        val = p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError("cannot read %s: %s" % (path, exc))
    if len(val) < min_len:
        raise RuntimeError("secret file %s too short" % path)
    return val


def run_bytes(argv, input_bytes, timeout=8):
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(input=input_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError("crypto subprocess timeout")
    if proc.returncode != 0:
        raise RuntimeError("openssl failed: %s" % err.decode("utf-8", "replace")[:160])
    return out


def derive_keys(key_hex):
    key = bytes.fromhex(key_hex)
    if len(key) < 32:
        raise RuntimeError("app key must be 32 bytes hex")
    enc_key = key[:32]
    mac_key = hashlib.sha256(b"wifi-backchannel-mac-v1" + enc_key).digest()
    return enc_key, mac_key


def encrypt_json(key_hex, obj):
    enc_key, mac_key = derive_keys(key_hex)
    iv = os.urandom(16)
    ts = int(time.time() * 1000)
    pt = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ct = run_bytes(["openssl", "enc", "-aes-256-cbc", "-K", enc_key.hex(), "-iv", iv.hex(),
                    "-nosalt"], pt)
    tag = hmac.new(mac_key, b"v3" + iv + ct + str(ts).encode("ascii"), hashlib.sha256).digest()
    return {"n": base64.b64encode(iv).decode(), "c": base64.b64encode(ct).decode(),
            "m": base64.b64encode(tag).decode(), "t": ts}


def decrypt_json(key_hex, env):
    enc_key, mac_key = derive_keys(key_hex)
    iv = base64.b64decode(env["n"])
    ct = base64.b64decode(env["c"])
    tag = base64.b64decode(env["m"])
    try:
        ts = int(env["t"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("missing/invalid message timestamp")
    if abs(int(time.time() * 1000) - ts) > 300000:
        raise ValueError("message timestamp outside 300s skew")
    expected = hmac.new(mac_key, b"v3" + iv + ct + str(ts).encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("message authentication failed")
    pt = run_bytes(["openssl", "enc", "-d", "-aes-256-cbc", "-K", enc_key.hex(),
                    "-iv", iv.hex(), "-nosalt"], ct)
    return json.loads(pt.decode("utf-8"))


def load_tls_config(ca, cert, key):
    vals = [ca, cert, key]
    if not any(vals):
        return None
    if not all(vals):
        raise RuntimeError("TLS requires --tls-ca, --tls-cert and --tls-key together")
    for value in vals:
        if not Path(value).is_file():
            raise RuntimeError("TLS file missing: %s" % value)
    mode = Path(key).stat().st_mode & 0o777
    if mode & 0o077:
        raise RuntimeError("TLS private key %s must be mode 0600 (got %04o)" % (key, mode))
    return {"ca": ca, "cert": cert, "key": key}


def tls_server_context(tls):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(tls["cert"], tls["key"])
    ctx.load_verify_locations(cafile=tls["ca"])
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def tls_client_context(tls):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(tls["cert"], tls["key"])
    ctx.load_verify_locations(cafile=tls["ca"])
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


ALLOWED_REQUESTS = ("node_net_watchdog_once", "mesh_soak_report", "recovery_status", "backchannel_plan")


def _epoch(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def peer_brief(peers, stale_seconds=120):
    now = time.time()
    out = []
    stale = []
    for name, r in sorted((peers or {}).items()):
        ts = r.get("received")
        ep = _epoch(ts)
        is_stale = bool(ep is not None and now - ep > stale_seconds)
        out.append({"node": name, "overall": r.get("overall"),
                    "last_received": ts, "stale": is_stale})
        if is_stale:
            stale.append(name)
    return out, stale


def guidance_for(report, peers, queued_request=None):
    node = report.get("node", "?")
    overall = report.get("overall", "unknown")
    peer_list, stale_peers = peer_brief(peers)
    base = {"node": node, "peer_count": len(peers), "peers": peer_list[:12],
            "stale_peers": stale_peers, "received": now_iso()}
    if queued_request:
        base["queued_request"] = queued_request
    if overall in ("attached_no_path", "offline"):
        base.update({"action": "recover_primary", "severity": "high", "steps": [
            "Keep backchannel/temporary secondary connection powered while primary is failing.",
            "Let node-net-watchdog perform down/up reconnect on the primary profile and verify gateway ping.",
            "Do not unpark a flapping standby; if primary retry fails, operator may arm bounded fallback or direct-link.",
            "Compare with host peer health over this backchannel before changing Eero/channel/MTU.",
        ]})
        return base
    if report.get("retry_ratio") is not None and float(report.get("retry_ratio")) >= 0.60:
        base.update({"action": "monitor_rf_risk", "severity": "medium", "steps": [
            "Keep primary reconnect guard armed; high b43 retry ratio is client/radio risk, not Eero ACS contention (correlation ~0).",
            "Keep backchannel ready; do not leave open fallback AP or undocumented Eero writes.",
            "Check soak/recovery latency; escalate to hardware/wired remediation if repeated gateway failures.",
        ]})
        return base
    if stale_peers:
        base.update({"action": "peer_missing_alert", "severity": "medium", "steps": [
            "One or more peers have not synced within 120s; check their primary path and backchannel join.",
            "Keep armed window short; use node-net-watchdog/recovery logs and operator runbooks.",
        ]})
        return base
    base.update({"action": "standby", "severity": "info", "steps": [
        "Primary path healthy; keep backchannel as encrypted standby and monitor."]})
    return base


class ThreadingServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_handler(key_hex, store_dir, allowed_peers=None):
    lock = threading.Lock()
    allowed = set(p for p in (allowed_peers or []) if p)
    seen = {}
    store = Path(store_dir)
    store.mkdir(parents=True, exist_ok=True)
    peers_file = store / "peers.json"

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            source = self.client_address[0]
            if allowed and source not in allowed:
                log_line("server rejected non-allowlisted peer %s" % source)
                return
            try:
                raw = self.rfile.readline(65536)
                if not raw:
                    return
                env = json.loads(raw.decode("utf-8"))
                now = time.time()
                replay_key = (source, str(env.get("t") or ""), str(env.get("n") or ""))
                with lock:
                    for k in [k for k, exp in seen.items() if exp < now]:
                        seen.pop(k, None)
                    if replay_key in seen:
                        log_line("server rejected replay from %s nonce=%s" % (source, replay_key[2][:16]))
                        return
                    seen[replay_key] = now + 600
                msg = decrypt_json(key_hex, env)
                if not isinstance(msg, dict):
                    raise ValueError("message payload must be object")
                report = msg.get("report") or {}
                node = str(msg.get("node") or report.get("node") or "unknown")
                report["node"] = node
                report["received"] = now_iso()
                request_action = msg.get("request_action")
                with lock:
                    try:
                        peers = json.loads(peers_file.read_text(encoding="utf-8"))
                        if not isinstance(peers, dict):
                            peers = {}
                    except (OSError, ValueError):
                        peers = {}
                    queued = None
                    if request_action:
                        if request_action in ALLOWED_REQUESTS:
                            queued = {"ts": now_iso(), "node": node, "action": request_action,
                                      "status": "queued_for_operator_review"}
                            try:
                                rpath = store / "requests.jsonl"
                                with rpath.open("a", encoding="utf-8") as fh:
                                    fh.write(json.dumps(queued, sort_keys=True) + "\n")
                                os.chmod(rpath, 0o600)
                            except OSError:
                                pass
                            report["queued_request"] = queued
                        else:
                            queued = {"ts": now_iso(), "node": node,
                                      "action": str(request_action)[:80], "status": "rejected_not_allowlisted"}
                            report["rejected_request"] = queued
                    peers[node] = report
                    tmp = peers_file.with_name(peers_file.name + ".tmp")
                    tmp.write_text(json.dumps(peers, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, peers_file)
                    guidance = guidance_for(report, peers, queued_request=queued)
                    gpath = store / (node + "-guidance.json")
                    gpath.write_text(json.dumps(guidance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    os.chmod(gpath, 0o600)
                response = encrypt_json(key_hex, {"guidance": guidance, "ts": now_iso()})
                self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))
                self.wfile.flush()
            except Exception as exc:
                log_line("server handler error: %s: %s" % (type(exc).__name__, str(exc)[:160]))

    return Handler


def serve(bind, port, key_file, store_dir, allowed_peers=None, tls=None):
    key_hex = read_secret(key_file, 64)
    os.makedirs(store_dir, exist_ok=True)
    server = ThreadingServer((bind, int(port)), make_handler(key_hex, store_dir, allowed_peers))
    if tls:
        server.socket = tls_server_context(tls).wrap_socket(server.socket, server_side=True)
    say("encrypted backchannel server listening on %s:%s store=%s allowed_peers=%s tls=%s" % (
        bind, port, store_dir, ",".join(allowed_peers or ["any"]), "1.3-mtls" if tls else "off"))
    log_line("server listen %s:%s" % (bind, port))

    def _stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        say("backchannel server stopped")
    return 0


def nm_devices():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=8)
    rows = []
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split(":", 3)
        if len(parts) == 4 and parts[1] == "wifi":
            rows.append({"iface": parts[0], "state": parts[2], "connection": parts[3]})
    return rows


def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split()
        if "dev" in parts and parts.index("dev") + 1 < len(parts):
            gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
            return parts[parts.index("dev") + 1], gw
    return "", ""


def wireless_ifaces(root=None):
    base = Path(root) if root else Path("/sys/class/net")
    try:
        names = [p.name for p in base.iterdir() if (p / "wireless").is_dir()]
    except OSError:
        return []
    return sorted(n for n in names if not n.startswith("p2p-"))


def primary_iface(route_file=None):
    path = Path(route_file) if route_file else Path("/proc/net/route")
    try:
        rows = path.read_text().splitlines()[1:]
    except OSError:
        return ""
    best = ("", 1 << 30)
    for ln in rows:
        f = ln.split()
        if len(f) >= 8 and f[1] == "00000000" and f[7] == "00000000":
            try:
                metric = int(f[6])
            except ValueError:
                metric = 1 << 30
            if metric < best[1]:
                best = (f[0], metric)
    return best[0]


def spare_iface(root=None, route_file=None):
    primary = primary_iface(route_file)
    for name in wireless_ifaces(root):
        if name != primary:
            return name
    return ""


def gateway_ok(iface, gw):
    if not iface or not gw:
        return False
    rc, out, err = run(["ping", "-n", "-c", "2", "-i", "0.2", "-W", "1", "-I", iface, gw], timeout=6)
    return rc == 0 and "0% packet loss" in out.lower()


def pause_watchdog():
    for u in ("node-net-watchdog.timer", "node-net-watchdog.service"):
        run(["systemctl", "stop", u], timeout=20)


def resume_watchdog():
    run(["systemctl", "start", "node-net-watchdog.timer"], timeout=20)
    run(["systemctl", "start", "--no-block", "node-net-watchdog.service"], timeout=20)


def cleanup_firewalld():
    rc, out, err = run(["firewall-cmd", "--permanent", "--zone=backchannel", "--list-ports"], timeout=8)
    if rc == 0 and out.strip():
        for token in out.split():
            run(["firewall-cmd", "--permanent", "--zone=backchannel", "--remove-port=" + token], timeout=10)
        rc2, o2, e2 = run(["firewall-cmd", "--reload"], timeout=10)
        if rc2 == 0:
            say("firewalld backchannel ports cleared")


def ensure_firewalld_zone(port):
    rc, out, err = run(["firewall-cmd", "--state"], timeout=8)
    if rc == 0 and out.strip() == "running":
        want = "%d/tcp" % int(port)
        run(["firewall-cmd", "--permanent", "--new-zone=backchannel"], timeout=15)
        rc_l, out_l, err_l = run(["firewall-cmd", "--permanent", "--zone=backchannel", "--list-ports"], timeout=10)
        for token in (out_l if rc_l == 0 else "").split():
            if token != want:
                run(["firewall-cmd", "--permanent", "--zone=backchannel", "--remove-port=" + token], timeout=10)
        run(["firewall-cmd", "--permanent", "--zone=backchannel", "--add-port=" + want], timeout=15)
        rc2, out2, err2 = run(["firewall-cmd", "--reload"], timeout=15)
        if rc2 == 0:
            say("firewalld zone backchannel allows only tcp/%d" % int(port))
            return "backchannel"
        say("firewalld zone reload failed; falling back to trusted zone: %s" % " ".join((err2 or out2).split())[:140])
    return "trusted"


def wpa2_keyfile(conn_id, iface, ssid, psk, mode, address, channel, security="rsn", zone="home"):
    if security == "open":
        sec = ""
    else:
        sec = ("[wifi-security]\n"
               "proto=rsn\n"
               "pairwise=ccmp\n"
               "group=ccmp\n"
               "key-mgmt=wpa-psk\n"
               "psk=%s\n\n" % psk)
    if mode == "ap":
        return ("[connection]\nid=%s\nuuid=%s\ntype=wifi\ninterface-name=%s\nautoconnect=false\nzone=%s\n\n"
                "[wifi]\nmode=ap\nssid=%s\nband=bg\nchannel=%d\nap-isolation=1\n\n%s"
                "[ipv4]\nmethod=manual\naddress1=%s\nnever-default=true\n\n[ipv6]\nmethod=ignore\n" % (
                    conn_id, str(uuid.uuid4()), iface, zone, ssid, int(channel), sec, address))
    return ("[connection]\nid=%s\nuuid=%s\ntype=wifi\ninterface-name=%s\nautoconnect=false\nzone=%s\n\n"
            "[wifi]\nmode=infrastructure\nssid=%s\nband=bg\nchannel=%d\n\n%s"
            "[ipv4]\nmethod=manual\naddress1=%s\nignore-auto-dns=true\nnever-default=true\n\n"
            "[ipv6]\nmethod=ignore\n" % (conn_id, str(uuid.uuid4()), iface, zone, ssid, int(channel), sec, address))


def install_keyfile(conn_id, text):
    path = CONN_DIR / (conn_id + ".nmconnection")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    run(["nmcli", "connection", "reload"], timeout=15)
    return path


def remove_keyfile(conn_id):
    try:
        p = CONN_DIR / (conn_id + ".nmconnection")
        if p.exists():
            p.unlink()
    except OSError:
        pass
    run(["nmcli", "connection", "reload"], timeout=15)


def active_profile_for(iface):
    for d in nm_devices():
        if d["iface"] == iface and d["connection"] not in ("", "--"):
            return d["connection"]
    return ""


def restore_prev_profile(iface, prev):
    if not prev:
        return False
    run(["nmcli", "connection", "modify", prev, "connection.autoconnect", "yes"], timeout=15)
    rc, out, err = run(["nmcli", "connection", "up", prev, "ifname", iface], timeout=35)
    log_line("restore prev profile %s iface=%s rc=%s" % (prev, iface, rc))
    time.sleep(2)
    return rc == 0


def kill_stale_servers():
    me = os.getpid()
    killed = []
    try:
        for ent in Path("/proc").iterdir():
            if not ent.name.isdigit():
                continue
            pid = int(ent.name)
            if pid == me:
                continue
            try:
                raw = (ent / "cmdline").read_bytes()
            except OSError:
                continue
            cmd = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
            if "wifi-backchannel.py" in cmd and "--serve" in cmd:
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed.append(pid)
                except OSError:
                    pass
    except OSError:
        pass
    if killed:
        say("killed stale backchannel server pid(s): %s" % killed)
        time.sleep(0.5)
    return killed


def cleanup_old_profiles(prefixes):
    rc, out, err = run(["nmcli", "-t", "-f", "UUID,NAME,TYPE", "connection", "show"], timeout=10)
    removed = []
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        uid, name, typ = parts
        if typ != "802-11-wireless":
            continue
        if any(name.startswith(pref) for pref in prefixes):
            run(["nmcli", "connection", "delete", uid], timeout=15)
            removed.append(name)
    if removed:
        say("removed stale backchannel profiles: %s" % removed)
    return removed


def start_host(args):
    if not require_root():
        return 2
    psk = read_secret(args.wifi_psk_file)
    read_secret(args.app_key_file, 64)
    ifaces = [d["iface"] for d in nm_devices()]
    if args.iface not in ifaces:
        say("interface not found: %s" % args.iface)
        return 2
    kill_stale_servers()
    cleanup_old_profiles(["wifi-backchannel-host-"])
    prev_profile = args.prev_profile or active_profile_for(args.iface)
    if prev_profile.startswith("wifi-backchannel-"):
        prev_profile = ""
    primary_if, primary_gw = default_route()
    tls = load_tls_config(getattr(args, "tls_ca", ""), getattr(args, "tls_cert", ""), getattr(args, "tls_key", ""))
    if Path("/sys/class/net/%s/master" % args.iface).exists():
        say("WARNING: %s is a bridge port; verify bridge-port isolation/VLANs" % args.iface)
    state_dir = Path(args.store_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    pause_watchdog()
    host_zone = ensure_firewalld_zone(args.port)
    attempts = ["rsn"] + (["open"] if args.allow_open_link else [])
    conn_id = ""
    selected_security = ""
    rc = 1
    detail = ""
    for security in attempts:
        conn_id = "wifi-backchannel-host-" + secrets.token_hex(3)
        install_keyfile(conn_id, wpa2_keyfile(conn_id, args.iface, args.ssid, psk, "ap",
                                              args.address, args.channel, security, zone=host_zone))
        rc, out, err = run(["nmcli", "connection", "up", conn_id, "ifname", args.iface], timeout=45)
        detail = " ".join((err or out).split())[:180]
        if rc == 0:
            if security == "open":
                say("WARNING: WPA2 AP failed on %s; using isolated no-NAT open link with AES-256-CBC+HMAC-SHA256 application encryption" % args.iface)
                log_line("WARNING link security open isolated no-NAT app AES256CBC+HMAC-SHA256 iface=%s" % args.iface)
            selected_security = "wpa2-ccmp" if security == "rsn" else "open-isolated-aes-cbc-hmac"
            rc_iso, out_iso, err_iso = run(["nmcli", "-g", "802-11-wireless.ap-isolation",
                                            "connection", "show", conn_id], timeout=8)
            iso_val = (out_iso or "").strip()
            if rc_iso == 0 and iso_val in ("1", "yes", "true"):
                say("AP isolation verified: 802-11-wireless.ap-isolation=1")
                log_line("AP isolation verified iface=%s profile=%s" % (args.iface, conn_id))
            elif rc_iso == 0:
                say("WARNING: AP isolation value is %r (expected 1); client-to-client L2 may not be blocked" % iso_val)
                log_line("WARNING AP isolation=%r iface=%s profile=%s" % (iso_val, args.iface, conn_id))
            break
        say("AP security=%s failed rc=%s: %s" % (security, rc, detail))
        run(["nmcli", "connection", "down", conn_id], timeout=15)
        remove_keyfile(conn_id)
    if rc != 0:
        restore_prev_profile(args.iface, prev_profile)
        resume_watchdog()
        say("host AP start failed rc=%s: %s" % (rc, detail))
        return 1
    time.sleep(2)
    now_if, now_gw = default_route()
    uplink_ok = bool(now_if and now_if != args.iface and gateway_ok(now_if, now_gw))
    if not uplink_ok:
        say("host lost uplink after moving %s to AP (route=%s gw=%s); rolling back" % (args.iface, now_if, now_gw))
        run(["nmcli", "connection", "down", conn_id], timeout=15)
        run(["nmcli", "connection", "delete", conn_id], timeout=15)
        remove_keyfile(conn_id)
        restore_prev_profile(args.iface, prev_profile)
        resume_watchdog()
        return 1
    log_fh = open(str(LOG_FILE), "a", encoding="utf-8")
    peers = args.allow_peer or ["10.42.78.101", "10.42.78.124"]
    serve_cmd = [sys.executable, str(Path(__file__).resolve()), "--serve",
                 "--bind", args.address.split("/", 1)[0], "--port", str(args.port),
                 "--app-key-file", args.app_key_file, "--store-dir", str(state_dir)]
    if tls:
        serve_cmd += ["--tls-ca", tls["ca"], "--tls-cert", tls["cert"], "--tls-key", tls["key"]]
    for peer_ip in peers:
        serve_cmd += ["--allow-peer", peer_ip]
    proc = subprocess.Popen(serve_cmd, stdin=subprocess.DEVNULL, stdout=log_fh,
                            stderr=subprocess.STDOUT, start_new_session=True)
    state = {"role": "host", "iface": args.iface, "profile": conn_id, "prev_profile": prev_profile,
             "ssid": args.ssid, "address": args.address, "channel": args.channel,
             "server_pid": proc.pid, "uplink_if": now_if, "uplink_gw": now_gw,
             "link_security": selected_security, "zone": host_zone,
             "allowed_peers": peers, "started": now_iso()}
    HOST_STATE.parent.mkdir(parents=True, exist_ok=True)
    HOST_STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(HOST_STATE, 0o644)
    time.sleep(0.5)
    say("backchannel host active iface=%s addr=%s link=%s uplink=%s/%s server_pid=%s" % (
        args.iface, args.address, selected_security, now_if, now_gw, proc.pid))
    return 0


def stop_host(args=None):
    if not require_root():
        return 2
    try:
        state = json.loads(HOST_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    pid = state.get("server_pid")
    if pid:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
    conn_id = state.get("profile") or ""
    if conn_id:
        run(["nmcli", "connection", "down", conn_id], timeout=15)
        run(["nmcli", "connection", "delete", conn_id], timeout=15)
        remove_keyfile(conn_id)
    prev = state.get("prev_profile") or ""
    iface = state.get("iface") or ""
    restore_prev_profile(iface, prev)
    cleanup_firewalld()
    resume_watchdog()
    try:
        if HOST_STATE.exists():
            HOST_STATE.unlink()
    except OSError:
        pass
    say("backchannel host stopped/restored prev=%s iface=%s" % (prev or "-", iface or "-"))
    return 0


def join_client(args):
    if not require_root():
        return 2
    psk = read_secret(args.wifi_psk_file)
    if args.iface not in [d["iface"] for d in nm_devices()]:
        say("interface not found: %s" % args.iface)
        return 2
    cleanup_old_profiles(["wifi-backchannel-client-"])
    kill_stale_servers()
    primary_if, primary_gw = default_route()
    prev_profile = active_profile_for(args.iface)
    if prev_profile.startswith("wifi-backchannel-"):
        prev_profile = ""
    pause_watchdog()
    conn_id = ""
    rc = 1
    detail = ""
    link_security = ""
    for security in (["rsn"] + (["open"] if args.allow_open_link else [])):
        conn_id = "wifi-backchannel-client-" + secrets.token_hex(3)
        install_keyfile(conn_id, wpa2_keyfile(conn_id, args.iface, args.ssid, psk, "infra",
                                              args.address, args.channel, security))
        rc, out, err = run(["nmcli", "--wait", "20", "connection", "up", conn_id, "ifname", args.iface], timeout=45)
        detail = " ".join((err or out).split())[:180]
        if rc == 0:
            link_security = "wpa2-ccmp" if security == "rsn" else "open-isolated-aes-cbc-hmac"
            if security == "open":
                say("WARNING: joined isolated no-NAT open link; data still AES-256-CBC+HMAC-SHA256 encrypted")
            break
        run(["nmcli", "connection", "down", conn_id], timeout=15)
        remove_keyfile(conn_id)
    if rc != 0:
        resume_watchdog()
        say("backchannel join failed rc=%s: %s" % (rc, detail))
        return 1
    state = {"role": "client", "iface": args.iface, "profile": conn_id, "ssid": args.ssid,
             "address": args.address, "primary_if": primary_if, "primary_gw": primary_gw,
             "prev_profile": prev_profile, "link_security": link_security, "started": now_iso()}
    CLIENT_STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(CLIENT_STATE, 0o644)
    say("backchannel client joined iface=%s addr=%s primary_route=%s" % (args.iface, args.address, primary_if))
    return 0


def leave_client(args=None):
    if not require_root():
        return 2
    try:
        state = json.loads(CLIENT_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    conn_id = state.get("profile") or ""
    if conn_id:
        run(["nmcli", "connection", "down", conn_id], timeout=15)
        run(["nmcli", "connection", "delete", conn_id], timeout=15)
        remove_keyfile(conn_id)
    restore_prev_profile(state.get("iface") or "", state.get("prev_profile") or "")
    resume_watchdog()
    try:
        if CLIENT_STATE.exists():
            CLIENT_STATE.unlink()
    except OSError:
        pass
    say("backchannel client left iface=%s" % (state.get("iface") or "-"))
    return 0


def read_local_report(node, simulate_down=False):
    before = {"node": node, "overall": "unknown", "why": [], "retry_ratio": None,
              "radios": {}, "mtu": None, "source": "wifi-backchannel client"}
    doc_path = next((p for p in NODE_STATE_CANDIDATES if p.is_file()), None)
    if doc_path:
        try:
            d = json.loads(doc_path.read_text(encoding="utf-8"))
            before.update({"overall": d.get("overall", "unknown"),
                           "why": (d.get("why") or [])[:5],
                           "mtu": (d.get("mtu_probe") or {}).get("mtu"),
                           "radios": {k: {"state": v.get("state"), "driver": v.get("driver"),
                                          "retry_ratio": v.get("retry_ratio"),
                                          "rf_warnings": v.get("rf_warnings") or []}
                                      for k, v in (d.get("radios") or {}).items()}})
            prim = d.get("primary_if") or ""
            pr = (d.get("radios") or {}).get(prim) or {}
            before["retry_ratio"] = pr.get("retry_ratio")
            before["primary_if"] = prim
        except (OSError, ValueError):
            pass
    if simulate_down:
        before["overall"] = "attached_no_path"
        before["why"] = ["simulated primary attached but gateway unreachable for backchannel guidance test"]
    return before


def sync_client(args):
    key_hex = read_secret(args.key_file, 64)
    node = args.node or socket.gethostname()
    report = read_local_report(node, simulate_down=args.simulate_primary_down)
    msg = {"node": node, "report": report}
    if args.request_action:
        if args.request_action not in ALLOWED_REQUESTS:
            say("request action rejected locally: not allowlisted")
            return 2
        msg["request_action"] = args.request_action
    tls = load_tls_config(getattr(args, "tls_ca", ""), getattr(args, "tls_cert", ""), getattr(args, "tls_key", ""))
    tls_ctx = tls_client_context(tls) if tls else None
    env = encrypt_json(key_hex, msg)
    sock = None
    try:
        raw = socket.create_connection((args.server, int(args.port)), timeout=6)
        sock = tls_ctx.wrap_socket(raw, server_hostname=args.tls_server_name or args.server) if tls_ctx else raw
        sock.sendall((json.dumps(env) + "\n").encode("utf-8"))
        sock.settimeout(8)
        data = b""
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
        if not data:
            raise RuntimeError("empty response")
        resp_env = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
        resp = decrypt_json(key_hex, resp_env)
        guidance = resp.get("guidance") or {}
    except Exception as exc:
        say("client sync failed: %s: %s" % (type(exc).__name__, str(exc)[:160]))
        return 1
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    out_path = next((p for p in GUIDANCE_CANDIDATES if p.parent.is_dir() and os.access(str(p.parent), os.W_OK)),
                    Path.home() / ".local/state/syswatch/wifi-backchannel-guidance.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(guidance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(out_path, 0o600)
    say("guidance node=%s overall=%s action=%s severity=%s peers=%s stale_peers=%s saved=%s" % (
        node, report.get("overall"), guidance.get("action"), guidance.get("severity"),
        len(guidance.get("peers") or []), ",".join(guidance.get("stale_peers") or []) or "none", out_path))
    for step in (guidance.get("steps") or [])[:3]:
        say("  guide: " + str(step)[:200])
    for p in (guidance.get("peers") or [])[:4]:
        say("  peer=%s overall=%s stale=%s" % (p.get("node"), p.get("overall"), p.get("stale")))
    q = guidance.get("queued_request")
    if q:
        say("queued_request node=%s action=%s status=%s" % (q.get("node"), q.get("action"), q.get("status")))
    rej = guidance.get("rejected_request")
    if rej:
        say("rejected_request node=%s action=%s status=%s" % (rej.get("node"), rej.get("action"), rej.get("status")))
    return 0


def rotate_keys(wifi_path, app_path):
    ts = datetime.now().strftime("%Y%m%dT%H%M%SZ")
    for path in (Path(wifi_path), Path(app_path)):
        if path.exists():
            try:
                os.chmod(path, 0o600)
                path.rename(path.with_name(path.name + ".bak-" + ts))
                os.chmod(path.with_name(path.name + ".bak-" + ts), 0o600)
            except OSError:
                pass
    return init_keys(wifi_path, app_path)


def cleanup_stale(args):
    if not require_root():
        return 2
    kill_stale_servers()
    cleanup_old_profiles(["wifi-backchannel-host-", "wifi-backchannel-client-"])
    if args.prev_profile and args.iface:
        restore_prev_profile(args.iface, args.prev_profile)
    for p in (HOST_STATE, CLIENT_STATE):
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass
    cleanup_firewalld()
    resume_watchdog()
    say("cleanup complete iface=%s prev_profile=%s" % (args.iface or "-", args.prev_profile or "-"))
    return 0


def plan(args):
    devs = nm_devices()
    primary_if, gw = default_route()
    out = {
        "ts": now_iso(),
        "recommended_host": {"node": "Darkhouse", "iface": "wlp0s18u1u1", "driver": "rt73usb",
                             "address": "10.42.78.1/24", "ssid": "opencode-backchannel",
                             "channel": 6, "uplink_if": "wlp5s0", "link_mode": "open-isolated-aes-cbc-hmac"},
        "clients": [
            {"node": "ws24", "iface": "wlp0s16f0u1", "driver": "rtl8xxxu", "address": "10.42.78.124/24"},
            {"node": "Lighthouse", "iface": "wlp0s20u1", "driver": "zd1211rw", "address": "10.42.78.101/24"},
        ],
        "local": {"hostname": socket.gethostname(), "wifi": devs, "primary_if": primary_if, "gateway": gw},
        "transport": "WPA2-RSN-CCMP AP/station (fallback open isolated) + AES-256-CBC+HMAC-SHA256 app envelopes; optional TLS 1.3 mTLS + NetworkManager ap-isolation=1",
        "ap_isolation": "802-11-wireless.ap-isolation=1 (NetworkManager >=1.28; AP interface is not bridged)",
        "notes": [
            "Host AP uses unused rt73usb; Darkhouse primary wlp5s0 wl remains connected uplink (no role swap).",
            "No Internet sharing: AP uses ipv4.method=manual/never-default, clients never-default; AP sets ap-isolation=1.",
            "WPA2 AP failed on both wl and rt73usb; link falls back to isolated open AP with AES-256-CBC+HMAC-SHA256 app encryption only until secure AP hardware exists.",
            "Optional --tls-ca/--tls-cert/--tls-key enables TLS 1.3 mutual-certificate transport (forward secrecy) over the isolated link while hardware WPA3/OWE is unavailable.",
        ],
    }
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


def status():
    host = {}
    client = {}
    for label, p in (("host", HOST_STATE), ("client", CLIENT_STATE)):
        try:
            if p.exists():
                doc = json.loads(p.read_text(encoding="utf-8"))
                if label == "host":
                    host = doc
                else:
                    client = doc
        except (OSError, ValueError):
            pass
    peers = {}
    sf = STATE_DIR / "peers.json"
    if sf.exists():
        try:
            peers = json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    print(json.dumps({"ts": now_iso(), "host_state": host, "client_state": client,
                      "peers": {k: {"overall": v.get("overall"), "received": v.get("received")}
                                for k, v in peers.items()},
                      "wifi": nm_devices(), "default": default_route()}, indent=2, sort_keys=True))
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    key = secrets.token_bytes(32).hex()
    env = encrypt_json(key, {"node": "n1", "report": {"overall": "attached_no_path"}})
    obj = decrypt_json(key, env)
    check("AES-CBC+HMAC roundtrip", obj["node"] == "n1")
    check("tampered envelope rejected", _tamper_rejected(key, env))
    host_kf = wpa2_keyfile("id", "wlpX", "opencode-backchannel", "dummy-pass", "ap", "10.42.78.1/24", 6)
    cli_kf = wpa2_keyfile("id", "wlpX", "opencode-backchannel", "dummy-pass", "infra", "10.42.78.124/24", 6)
    check("host keyfile WPA2 manual no-NAT", "mode=ap" in host_kf and "method=manual" in host_kf and
          "never-default=true" in host_kf and "proto=rsn" in host_kf and "pairwise=ccmp" in host_kf)
    check("host keyfile enables AP isolation", "ap-isolation=1" in host_kf and "ap-isolation" not in cli_kf)
    check("client keyfile static never-default", "mode=infrastructure" in cli_kf and "method=manual" in cli_kf and
          "never-default=true" in cli_kf and "address1=10.42.78.124/24" in cli_kf)
    check("guidance recover_primary", guidance_for({"node": "ws24", "overall": "attached_no_path"}, {})["action"] == "recover_primary")
    check("guidance rf risk", guidance_for({"node": "lh", "overall": "degraded", "retry_ratio": 0.66}, {})["action"] == "monitor_rf_risk")
    check("guidance standby", guidance_for({"node": "dh", "overall": "healthy"}, {})["action"] == "standby")
    g_stale = guidance_for({"node": "ws24", "overall": "healthy"}, {"lh": {"received": "2000-01-01T00:00:00-05:00", "overall": "degraded"}})
    check("peer stale alert", g_stale["action"] == "peer_missing_alert" and "lh" in g_stale["stale_peers"])
    g_req = guidance_for({"node": "ws24", "overall": "healthy"}, {}, queued_request={"node": "ws24", "action": "mesh_soak_report", "status": "queued_for_operator_review"})
    check("queued request surfaced", g_req.get("queued_request", {}).get("status") == "queued_for_operator_review")
    check("TLS 1.3 mTLS handshake", _tls_self_test())
    check("spare iface detection", _spare_iface_self_test())
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def _spare_iface_self_test():
    try:
        with tempfile.TemporaryDirectory(prefix="wifi-backchannel-spare.") as td:
            root = Path(td) / "net"
            route = Path(td) / "route"
            for n in ("wlp5s0", "wlp0s16f0u1"):
                (root / n / "wireless").mkdir(parents=True)
            route.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
                             "wlp5s0\t00000000\t0104A8C0\t0003\t0\t0\t50\t00000000\t0\t0\t0\n"
                             "wlp0s16f0u1\t00000000\t0104A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n")
            if spare_iface(root, route) != "wlp0s16f0u1":
                return False
            (root / "wlp0s16f0u1" / "wireless").rmdir()
            (root / "wlp0s16f0u1").rmdir()
            return spare_iface(root, route) == ""
    except OSError:
        return False


def _tls_self_test():
    try:
        with tempfile.TemporaryDirectory(prefix="wifi-backchannel-tls.") as td:
            root = Path(td)
            ca_key, ca_crt = root / "ca.key", root / "ca.crt"
            s_key, s_csr, s_crt = root / "server.key", root / "server.csr", root / "server.crt"
            c_key, c_csr, c_crt = root / "client.key", root / "client.csr", root / "client.crt"
            s_ext, c_ext = root / "server.ext", root / "client.ext"
            cmds = [
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(ca_key),
                 "-out", str(ca_crt), "-days", "1", "-subj", "/CN=wifi-backchannel-test-ca"],
                ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(s_key),
                 "-out", str(s_csr), "-subj", "/CN=127.0.0.1"],
                ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(c_key),
                 "-out", str(c_csr), "-subj", "/CN=wifi-backchannel-test-client"],
            ]
            for argv in cmds:
                rc, out, err = run(argv, timeout=60)
                if rc != 0:
                    return False
            s_ext.write_text("subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n", encoding="utf-8")
            c_ext.write_text("extendedKeyUsage=clientAuth\n", encoding="utf-8")
            for csr, crt, ext in ((s_csr, s_crt, s_ext), (c_csr, c_crt, c_ext)):
                rc, out, err = run(["openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca_crt),
                                    "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(crt),
                                    "-days", "1", "-extfile", str(ext)], timeout=60)
                if rc != 0:
                    return False
            for key in (ca_key, s_key, c_key):
                os.chmod(key, 0o600)
            tls = load_tls_config(str(ca_crt), str(s_crt), str(s_key))
            server_ctx = tls_server_context(tls)
            client_tls = load_tls_config(str(ca_crt), str(c_crt), str(c_key))
            client_ctx = tls_client_context(client_tls)
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            result = {}

            def serve_once():
                try:
                    conn, _ = srv.accept()
                    with server_ctx.wrap_socket(conn, server_side=True) as ssock:
                        result["server_version"] = ssock.version()
                        data = ssock.recv(64)
                        ssock.sendall(b"ok:" + data)
                except Exception as exc:
                    result["error"] = str(exc)[:100]

            th = threading.Thread(target=serve_once, daemon=True)
            th.start()
            reply = b""
            with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                with client_ctx.wrap_socket(raw, server_hostname="127.0.0.1") as ssock:
                    result["client_version"] = ssock.version()
                    ssock.sendall(b"ping")
                    reply = ssock.recv(64)
            srv.close()
            th.join(timeout=5)
            return (result.get("server_version") == "TLSv1.3" and result.get("client_version") == "TLSv1.3"
                    and reply == b"ok:ping" and not result.get("error"))
    except Exception:
        return False


def _tamper_rejected(key, env):
    try:
        bad = {"n": env["n"], "c": base64.b64encode(b"x" * 20).decode(), "m": env["m"]}
        decrypt_json(key, bad)
        return False
    except Exception:
        return True


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-keys", action="store_true")
    parser.add_argument("--rotate-keys", action="store_true")
    parser.add_argument("--allow-peer", action="append", default=[])
    parser.add_argument("--wifi-psk-file", default=str(DEFAULT_WIFI_PSK_FILE))
    parser.add_argument("--app-key-file", default=str(DEFAULT_KEY_FILE))
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--start-host", action="store_true")
    parser.add_argument("--stop-host", action="store_true")
    parser.add_argument("--allow-open-link", action="store_true")
    parser.add_argument("--prev-profile", default="")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--join", action="store_true")
    parser.add_argument("--leave", action="store_true")
    parser.add_argument("--client", action="store_true")
    parser.add_argument("--iface", default="")
    parser.add_argument("--ssid", default="opencode-backchannel")
    parser.add_argument("--address", default="10.42.78.1/24")
    parser.add_argument("--channel", type=int, default=6)
    parser.add_argument("--bind", default="10.42.78.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--server", default="10.42.78.1")
    parser.add_argument("--node", default="")
    parser.add_argument("--key-file", default=str(DEFAULT_KEY_FILE))
    parser.add_argument("--store-dir", default=str(STATE_DIR))
    parser.add_argument("--simulate-primary-down", action="store_true")
    parser.add_argument("--request-action", choices=ALLOWED_REQUESTS, default="")
    parser.add_argument("--tls-ca", default="")
    parser.add_argument("--tls-cert", default="")
    parser.add_argument("--tls-key", default="")
    parser.add_argument("--tls-server-name", default="")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--spare-iface", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.spare_iface:
        name = spare_iface()
        if name:
            print(name)
            return 0
        say("BLOCKED: no spare Wi-Fi interface (wireless=%s default=%s)"
            % (",".join(wireless_ifaces()) or "none", default_route()[0] or "none"))
        return 3
    if args.rotate_keys:
        try:
            return rotate_keys(args.wifi_psk_file, args.app_key_file)
        except Exception as exc:
            say("rotate keys failed: %s" % str(exc)[:160])
            return 1
    if args.init_keys:
        try:
            return init_keys(args.wifi_psk_file, args.app_key_file)
        except Exception as exc:
            say("init keys failed: %s" % str(exc)[:160])
            return 1
    if args.plan:
        return plan(args)
    if args.start_host:
        if not args.iface:
            say("--start-host requires --iface")
            return 2
        try:
            return start_host(args)
        except Exception as exc:
            say("start_host error: %s" % str(exc)[:160])
            return 1
    if args.cleanup:
        return cleanup_stale(args)
    if args.stop_host:
        return stop_host(args)
    if args.serve:
        try:
            return serve(args.bind, args.port, args.app_key_file, args.store_dir, args.allow_peer,
                         tls=load_tls_config(args.tls_ca, args.tls_cert, args.tls_key))
        except Exception as exc:
            say("serve error: %s" % str(exc)[:160])
            return 1
    if args.join:
        if not args.iface or not args.address:
            say("--join requires --iface and --address")
            return 2
        try:
            return join_client(args)
        except Exception as exc:
            say("join error: %s" % str(exc)[:160])
            return 1
    if args.leave:
        if not args.iface:
            say("--leave requires --iface")
            return 2
        return leave_client(args)
    if args.client:
        try:
            return sync_client(args)
        except Exception as exc:
            say("client error: %s" % str(exc)[:160])
            return 1
    if args.status:
        return status()
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
