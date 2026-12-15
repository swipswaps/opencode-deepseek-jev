#!/usr/bin/env python3
"""fedora_mesh.py — self-contained Nebula bundle mint/join helpers for this repo.

Used by scripts/onboard-client.py and provision-fedora-client.py. No dependency
on the separate proxmox-dual-plane-mesh checkout.
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

MESH_IP_RE = re.compile(r"^10\.100\.0\.([1-9]|1[0-9]|2[0-4]|2[5-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-4])$")
RESERVED_IPS = {"10.100.0.1", "10.100.0.24"}
OFFER_ROOT = Path("/var/lib/mesh-onboard/offers")
NEBULA_CONF_DIR = Path("/etc/nebula")


def say(msg):
    print("[mesh] " + msg, flush=True)


def run(argv, timeout=60, env=None, stdin_data=None):
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.PIPE if stdin_data is not None else None,
                                text=stdin_data is None, env=env)
        if stdin_data is not None:
            out, err = proc.communicate(stdin_data, timeout=timeout)
            out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
            err = err.decode("utf-8", "replace") if isinstance(err, bytes) else err
        else:
            out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def valid_mesh_ip(value, allow_reserved=False):
    value = (value or "").strip()
    if not MESH_IP_RE.match(value):
        return False, "mesh IP must be a valid 10.100.0.2-254 address"
    if not allow_reserved and value in RESERVED_IPS:
        return False, "%s is reserved (10.100.0.1 lighthouse, 10.100.0.24 ws24)" % value
    return True, "ok"


def next_free_ip(used=None):
    used = set(used or []) | RESERVED_IPS
    for last in range(2, 255):
        candidate = "10.100.0.%d" % last
        if candidate not in used:
            return candidate
    return ""


def detect_iface_ip(iface="nebula0"):
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", iface], timeout=5)
    if rc != 0:
        return ""
    for token in out.split():
        if token.startswith("10.100.0.") and "/" in token:
            return token.split("/")[0]
    return ""


def detect_lan_ip():
    rc, out, err = run(["ip", "-brief", "addr", "show", "scope", "global"], timeout=5)
    if rc != 0:
        return ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] == "nebula0":
            continue
        for token in parts[2:]:
            if re.match(r"^\d+\.\d+\.\d+\.\d+/\d+$", token):
                return token.split("/")[0]
    return ""


def detect_public_ip():
    if not shutil.which("curl"):
        return ""
    for url in ("https://ifconfig.me", "https://icanhazip.com"):
        rc, out, err = run(["curl", "-fsS", "--max-time", "4", url], timeout=8)
        if rc == 0 and out.strip():
            return out.strip()
    return ""


def ensure_lighthouse_firewall(port="4242/udp"):
    if not shutil.which("firewall-cmd"):
        return "firewall-cmd not installed (skipped)"
    rc, out, err = run(["firewall-cmd", "--state"], timeout=5)
    if rc != 0 or "running" not in out:
        return "firewalld not running (skipped)"
    rc, out, err = run(["firewall-cmd", "--get-active-zones"], timeout=5)
    zones = []
    for line in out.splitlines():
        if line and not line[0].isspace():
            zone = line.strip().split()[0]
            if zone not in ("docker", "mesh", "trusted") and zone not in zones:
                zones.append(zone)
    changed = []
    for zone in zones:
        rc, out, err = run(["firewall-cmd", "--zone", zone, "--query-port", port], timeout=5)
        if rc == 0:
            continue
        rc, out, err = run(["firewall-cmd", "--permanent", "--zone", zone, "--add-port", port], timeout=10)
        if rc == 0:
            changed.append(zone)
    if changed:
        run(["firewall-cmd", "--reload"], timeout=10)
        return "opened %s in zone(s) %s" % (port, ",".join(changed))
    return "already open or no LAN zone needed changes"


def read_offer_env(path):
    offer = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.strip().split("=", 1)
                offer[key.strip()] = value.strip()
    return offer


def mint_bundle_local(node_name, mesh_ip, groups="agents,telemetry", out_dir=None, lighthouse_ip=None):
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$", node_name):
        raise ValueError("invalid node name")
    ok, why = valid_mesh_ip(mesh_ip)
    if not ok:
        raise ValueError(why)
    ca_crt = NEBULA_CONF_DIR / "ca.crt"
    ca_key = NEBULA_CONF_DIR / "ca.key"
    if not (ca_crt.is_file() and ca_key.is_file()):
        raise ValueError("not a Lighthouse: /etc/nebula/ca.crt and ca.key are required")
    nebula_cert = shutil.which("nebula-cert")
    if not nebula_cert:
        raise ValueError("nebula-cert binary not found")
    mesh_ip_arg = mesh_ip if "/" in mesh_ip else mesh_ip + "/24"
    lighthouse_mesh = lighthouse_ip or detect_iface_ip("nebula0") or "10.100.0.1"
    lighthouse_lan = detect_lan_ip()
    lighthouse_public = detect_public_ip()
    stage = Path(tempfile.mkdtemp(prefix="mesh-onboard-stage."))
    try:
        os.chmod(stage, 0o700)
        rc, out, err = run([
            nebula_cert, "sign", "-name", node_name, "-ip", mesh_ip_arg,
            "-groups", groups, "-ca-crt", str(ca_crt), "-ca-key", str(ca_key),
            "-out-crt", str(stage / "host.crt"), "-out-key", str(stage / "host.key"),
        ], timeout=30)
        if rc != 0:
            raise RuntimeError("nebula-cert sign failed: %s" % ((err or out).strip()[:300]))
        shutil.copy2(ca_crt, stage / "ca.crt")
        os.chmod(stage / "ca.crt", 0o644)
        os.chmod(stage / "host.crt", 0o644)
        os.chmod(stage / "host.key", 0o600)
        offer = "\n".join([
            "NODE_NAME=%s" % node_name,
            "NODE_IP=%s" % mesh_ip_arg,
            "NODE_GROUPS=%s" % groups,
            "LIGHTHOUSE_MESH=%s" % lighthouse_mesh,
            "LIGHTHOUSE_LAN=%s" % lighthouse_lan,
            "LIGHTHOUSE_PUBLIC=%s" % lighthouse_public,
            "GENERATED_AT=%s" % datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
            "",
        ])
        (stage / "offer.env").write_text(offer, encoding="utf-8")
        os.chmod(stage / "offer.env", 0o600)
        target_dir = OFFER_ROOT if (os.geteuid() == 0 or (OFFER_ROOT.is_dir() and os.access(OFFER_ROOT, os.W_OK))) else Path(out_dir or Path.cwd())
        target_dir.mkdir(parents=True, exist_ok=True)
        tgz = target_dir / (node_name + ".tar.gz")
        with tarfile.open(tgz, "w:gz") as tar:
            for name in ("ca.crt", "host.crt", "host.key", "offer.env"):
                tar.add(stage / name, arcname=name)
        os.chmod(tgz, 0o600)
        b64 = tgz.with_suffix(".b64")
        b64.write_text(__import__("base64").b64encode(tgz.read_bytes()).decode("ascii"), encoding="ascii")
        os.chmod(b64, 0o600)
        firewall = ensure_lighthouse_firewall("4242/udp")
        return {"node_name": node_name, "mesh_ip": mesh_ip_arg, "groups": groups,
                "bundle": str(tgz), "b64": str(b64),
                "lighthouse_mesh": lighthouse_mesh, "lighthouse_lan": lighthouse_lan,
                "lighthouse_public": lighthouse_public, "firewall": firewall}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def read_bundle(bundle_path):
    bundle_path = Path(bundle_path)
    if not bundle_path.is_file():
        raise ValueError("bundle not found: %s" % bundle_path)
    with tarfile.open(bundle_path, "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers()}
        for name in ("ca.crt", "host.crt", "host.key", "offer.env"):
            if name not in members:
                raise ValueError("bundle missing %s" % name)
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("unsafe bundle member %s" % name)
        offer = tar.extractfile(members["offer.env"]).read().decode("utf-8")
        data = {}
        for line in offer.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()
        return data


def valid_host_or_ip(value):
    return bool(re.match(r"^[A-Za-z0-9_.:-]{1,253}$", value or ""))


def join_bundle(bundle_path, dry_run=False):
    offer = read_bundle(bundle_path)
    node_name = offer.get("NODE_NAME", "")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$", node_name):
        raise ValueError("invalid NODE_NAME in offer.env")
    node_ip = offer.get("NODE_IP", "")
    ok_ip, why = valid_mesh_ip(node_ip.split("/")[0] if "/" in node_ip else node_ip)
    if not ok_ip:
        raise ValueError("invalid NODE_IP in offer.env: %s" % why)
    lighthouse = offer.get("LIGHTHOUSE_MESH", "10.100.0.1")
    if not valid_host_or_ip(lighthouse):
        raise ValueError("invalid LIGHTHOUSE_MESH in offer.env")
    lantern = offer.get("LIGHTHOUSE_LAN", "")
    public = offer.get("LIGHTHOUSE_PUBLIC", "")
    if lantern and not valid_host_or_ip(lantern):
        raise ValueError("invalid LIGHTHOUSE_LAN in offer.env")
    if public and not valid_host_or_ip(public):
        raise ValueError("invalid LIGHTHOUSE_PUBLIC in offer.env")
    use = lighthouse
    if lantern and lantern != lighthouse:
        rc, out, err = run(["ip", "route", "get", lantern], timeout=4)
        if rc == 0:
            use = lantern
    elif public:
        use = public
    say("join node=%s ip=%s lighthouse=%s via=%s" % (
        offer.get("NODE_NAME"), node_ip, lighthouse, use))
    if dry_run:
        say("dry-run: would install /etc/nebula certs + config, start nebula.service")
        return True
    if os.geteuid() != 0:
        raise ValueError("join requires root (sudo)")
    nebula_bin = shutil.which("nebula") or "/usr/local/bin/nebula"
    if not Path(nebula_bin).is_file():
        raise ValueError("nebula binary not found at /usr/local/bin/nebula or PATH")
    NEBULA_CONF_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(NEBULA_CONF_DIR, 0o700)
    with tarfile.open(bundle_path, "r:gz") as tar:
        for name, mode in (("ca.crt", 0o644), ("host.crt", 0o644), ("host.key", 0o600)):
            data = tar.extractfile(name).read()
            target = NEBULA_CONF_DIR / name
            target.write_bytes(data)
            os.chmod(target, mode)
    config = """pki:
  ca: /etc/nebula/ca.crt
  cert: /etc/nebula/host.crt
  key: /etc/nebula/host.key

static_host_map:
  "%s": ["%s:4242"]

lighthouse:
  am_lighthouse: false
  interval: 10
  hosts:
    - "%s"

listen:
  host: 0.0.0.0
  port: 0

punchy:
  punch: true

tun:
  dev: nebula0
  drop_local_broadcast: true
  drop_multicast: true
  tx_queue: 500
  mtu: 1300

logging:
  level: info
  format: text

firewall:
  conntrack:
    tcp_timeout: 12m
    udp_timeout: 3m
    default_timeout: 10m
  outbound:
    - port: any
      proto: any
      host: any
  inbound:
    - port: any
      proto: any
      group: telemetry
""" % (lighthouse, use, lighthouse)
    conf = NEBULA_CONF_DIR / "config.yml"
    conf.write_text(config, encoding="utf-8")
    os.chmod(conf, 0o600)
    unit = Path("/etc/systemd/system/nebula.service")
    if not unit.exists():
        unit.write_text(
            "[Unit]\nDescription=Nebula Mesh Overlay Network Node\n"
            "After=network-online.target\nWants=network-online.target\n\n"
            "[Service]\nType=simple\nExecStart=%s -config /etc/nebula/config.yml\n"
            "Restart=always\nRestartSec=5s\n\n"
            "[Install]\nWantedBy=multi-user.target\n" % nebula_bin,
            encoding="utf-8",
        )
        os.chmod(unit, 0o644)
    run(["systemctl", "stop", "nebula"], timeout=10)
    run(["systemctl", "daemon-reload"], timeout=10)
    rc, out, err = run(["systemctl", "enable", "--now", "nebula"], timeout=20)
    if rc != 0:
        raise RuntimeError("nebula start failed: %s" % ((err or out).strip()[:250]))
    expected = node_ip.split("/")[0]
    deadline = time.time() + 15
    while time.time() < deadline:
        rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=4)
        if expected in out:
            say("joined: nebula0 has %s" % expected)
            rc2, out2, err2 = run(["ping", "-c", "1", "-W", "2", lighthouse], timeout=5)
            say("ping lighthouse %s: %s" % (lighthouse, "ok" if rc2 == 0 else "warn"))
            return True
        say("waiting for nebula0 to acquire %s status=pending" % expected)
        time.sleep(1)
    raise RuntimeError("nebula0 did not acquire %s" % expected)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--mint-local", action="store_true")
    ap.add_argument("--join", default="")
    ap.add_argument("--node-name", default="")
    ap.add_argument("--mesh-ip", default="")
    ap.add_argument("--groups", default="agents,telemetry")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--lighthouse-ip", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test if hasattr(args, "self_test") else False:
        return 0
    try:
        if args.mint_local:
            res = mint_bundle_local(args.node_name, args.mesh_ip, args.groups,
                                    out_dir=args.out_dir or None,
                                    lighthouse_ip=args.lighthouse_ip or None)
            print(json.dumps(res))
            return 0
        if args.join:
            join_bundle(args.join, dry_run=args.dry_run)
            return 0
    except Exception as exc:  # noqa: BLE001
        print("FAIL: %s" % exc, file=sys.stderr)
        return 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
