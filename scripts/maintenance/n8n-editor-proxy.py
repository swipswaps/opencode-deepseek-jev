#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""n8n-editor-proxy.py — authenticated bridge from Caddy to loopback n8n editor.

n8n remains bound to 127.0.0.1:5678. This host-side bridge binds the Docker
bridge gateway (default 172.28.0.1:5679), accepts only the Caddy container
source IP, requires the same HTTP Basic auth as the dashboard, strips that
Basic header, and transparently relays HTTP + WebSocket traffic to n8n.

Caddy maps /n8n/* to this bridge with handle_path, so n8n sees root paths while
the browser sees the app's same-origin /n8n/ path (n8n N8N_PATH=/n8n/).

Usage:
  python3 scripts/maintenance/n8n-editor-proxy.py --serve
  python3 scripts/maintenance/n8n-editor-proxy.py --install-service
  python3 scripts/maintenance/n8n-editor-proxy.py --self-test
"""

import argparse
import asyncio
import base64
import hmac
import json
import os
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UNIT_DIR = Path.home() / ".config/systemd/user"
ENV_FILE = REPO / ".env.local"
DEFAULT_BIND = "172.28.0.1"
DEFAULT_PORT = 5679
DEFAULT_ALLOW = "172.28.0.2,172.28.0.3"
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 5678
REALM = 'Basic realm="opencode dashboard", charset="UTF-8"'


def basic_auth_ok(header, password):
    if not password or not header:
        return False
    parts = str(header).strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8", "replace")
    except Exception:
        return False
    if ":" not in decoded:
        return False
    user, supplied = decoded.split(":", 1)
    return hmac.compare_digest(user, "opencode") and hmac.compare_digest(supplied, password)


def rewrite_request(header_bytes, password):
    """Return (forward_bytes or None, is_upgrade, reason)."""
    try:
        text = header_bytes.decode("iso-8859-1")
    except Exception:
        return None, False, "decode"
    if "\r\n\r\n" not in text:
        return None, False, "incomplete"
    head, rest = text.split("\r\n\r\n", 1)
    lines = head.split("\r\n")
    request_line = lines[0] if lines else ""
    headers = []
    auth = None
    upgrade = False
    for line in lines[1:]:
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        if k == "authorization":
            auth = val.strip()
            continue
        if k == "upgrade" and val.strip().lower() == "websocket":
            upgrade = True
        if k in ("connection", "proxy-connection") and not upgrade:
            continue
        headers.append((key.strip(), val.strip()))
    if not basic_auth_ok(auth, password):
        return None, upgrade, "auth"
    out = [request_line]
    for key, val in headers:
        out.append("%s: %s" % (key, val))
    if not upgrade:
        out.append("Connection: close")
    return ("\r\n".join(out) + "\r\n\r\n" + rest).encode("iso-8859-1"), upgrade, "ok"


async def handle_client(reader, writer, bind, port, allow_sources, password):
    peer = writer.get_extra_info("peername")
    peer_ip = peer[0] if peer else ""
    if allow_sources and peer_ip not in allow_sources:
        writer.close()
        return
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    except Exception:
        writer.close()
        return
    forward, upgrade, reason = rewrite_request(header, password)
    if forward is None:
        body = b"authentication required\n" if reason == "auth" else b"bad request\n"
        status = b"401 Unauthorized" if reason == "auth" else b"400 Bad Request"
        extra = ("WWW-Authenticate: %s\r\n" % REALM).encode("ascii") if reason == "auth" else b""
        writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain; charset=utf-8\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n" + extra +
                     b"Connection: close\r\nCache-Control: no-store\r\n\r\n" + body)
        await writer.drain()
        writer.close()
        return
    try:
        up_reader, up_writer = await asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT)
    except Exception:
        body = b"n8n upstream unavailable\n"
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        await writer.drain()
        writer.close()
        return
    try:
        up_writer.write(forward)
        await up_writer.drain()

        async def pipe(src, dst):
            try:
                while True:
                    chunk = await src.read(32768)
                    if not chunk:
                        break
                    dst.write(chunk)
                    await dst.drain()
            except Exception:
                pass
            try:
                dst.close()
            except Exception:
                pass

        t1 = asyncio.create_task(pipe(reader, up_writer))
        t2 = asyncio.create_task(pipe(up_reader, writer))
        await asyncio.gather(t1, t2)
    finally:
        try:
            up_writer.close()
        except Exception:
            pass
        try:
            writer.close()
        except Exception:
            pass


async def run_server(bind, port, allow_sources, password):
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, bind, port, allow_sources, password), bind, port, limit=262144)
    addrs = [sock.getsockname() for sock in server.sockets or []]
    print("n8n-editor-proxy listening %s allow=%s upstream=%s:%s" % (
        addrs, ",".join(sorted(allow_sources)) or "any", UPSTREAM_HOST, UPSTREAM_PORT), flush=True)
    async with server:
        await server.serve_forever()


def render_service():
    script = Path(__file__).resolve()
    return (
        "[Unit]\n"
        "Description=Authenticated Caddy bridge to loopback n8n editor\n"
        "After=network-online.target n8n-metrics.service\n"
        "Wants=n8n-metrics.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        "EnvironmentFile=%s\n"
        "Environment=N8N_PROXY_BIND=%s\n"
        "Environment=N8N_PROXY_PORT=%d\n"
        "Environment=N8N_PROXY_ALLOW=%s\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        "ExecStart=/usr/bin/python3 %s --serve\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "Nice=5\n"
        "MemoryHigh=128M\n"
        "MemoryMax=256M\n\n"
        "[Install]\n"
        "WantedBy=default.target\n" % (ENV_FILE, DEFAULT_BIND, DEFAULT_PORT, DEFAULT_ALLOW, script)
    )


def install_service():
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    path = UNIT_DIR / "n8n-editor-proxy.service"
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(render_service(), encoding="utf-8")
    os.replace(tmp, path)
    import subprocess
    for args in (["--user", "daemon-reload"], ["--user", "enable", "--now", "n8n-editor-proxy.service"],
                 ["--user", "restart", "n8n-editor-proxy.service"]):
        p = subprocess.Popen(["systemctl"] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=30)
        if p.returncode != 0:
            print("FAIL systemctl %s: %s" % (" ".join(args), (err or out)[:200]))
            return 1
    print("installed n8n-editor-proxy.service bind=%s allow=%s" % (DEFAULT_BIND, DEFAULT_ALLOW))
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

    token = base64.b64encode(b"opencode:secret-pass").decode()
    hdr = ("GET /n8n/ HTTP/1.1\r\nHost: 10.100.0.24:5099\r\nAuthorization: Basic %s\r\n"
           "Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n" % token).encode()
    out, upgrade, reason = rewrite_request(hdr, "secret-pass")
    check("accepts dashboard basic auth", out is not None and reason == "ok")
    check("strips Basic header and preserves websocket upgrade", upgrade is True
          and b"Authorization:" not in out and b"Upgrade: websocket" in out)
    bad = ("GET / HTTP/1.1\r\nHost: x\r\nAuthorization: Basic %s\r\n\r\n" %
           base64.b64encode(b"opencode:wrong").decode()).encode()
    check("rejects bad password", rewrite_request(bad, "secret-pass")[0] is None)
    plain = b"GET / HTTP/1.1\r\nHost: x\r\nAuthorization: Basic " + token.encode() + b"\r\n\r\n"
    out2, upgrade2, reason2 = rewrite_request(plain, "secret-pass")
    check("adds Connection close for non-upgrade", out2 is not None and b"Connection: close" in out2
          and b"Authorization:" not in out2)
    unit = render_service()
    check("service renders env file and gateway bind", "EnvironmentFile=" in unit
          and "Environment=N8N_PROXY_BIND=172.28.0.1" in unit and "ExecStart=" in unit
          and "N8N_PROXY_ALLOW=172.28.0.2,172.28.0.3" in unit)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--install-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--bind", default=os.environ.get("N8N_PROXY_BIND", DEFAULT_BIND))
    ap.add_argument("--port", type=int, default=int(os.environ.get("N8N_PROXY_PORT", DEFAULT_PORT)))
    ap.add_argument("--allow", default=os.environ.get("N8N_PROXY_ALLOW", DEFAULT_ALLOW))
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service()
    if args.serve:
        password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
        if not password:
            print("FAIL OPENCODE_SERVER_PASSWORD is not set; refusing unauthenticated n8n bridge")
            return 1
        allow = set(x.strip() for x in args.allow.split(",") if x.strip())
        asyncio.run(run_server(args.bind, args.port, allow, password))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
