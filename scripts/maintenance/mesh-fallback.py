#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""mesh-fallback.py — staged orchestration for peer direct-link fallback.

DISABLED BY DEFAULT until the manual direct-link validation (A) passes. When
enabled by an operator and run as root:
  * the configured host (Darkhouse rt73usb) keeps the bounded WPA2 fallback AP
    ready on its spare radio (15-minute profile expiry; timer renews);
  * configured clients (Lighthouse zd1211rw / ws24 USB rtl8xxxu) join the
    fallback AP only when their primary gateway probe fails, and leave it when
    the primary path is healthy again.
Every action goes through mesh-direct-link.py (keyfile mode 0600, PSK file
mode 0600, never logged, systemd-run auto-teardown).

Usage:
  python3 scripts/maintenance/mesh-fallback.py --plan
  python3 scripts/maintenance/mesh-fallback.py --status
  python3 scripts/maintenance/mesh-fallback.py --once       # root, active only if config enabled=true
  python3 scripts/maintenance/mesh-fallback.py --install-service  # root staging
  python3 scripts/maintenance/mesh-fallback.py --self-test
"""

import argparse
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


def find_config_path():
    explicit = os.environ.get("MESH_FALLBACK_CONFIG")
    if explicit:
        return Path(explicit)
    candidates = [REPO / "data/observability/mesh-fallback.json", Path("/etc/mesh-fallback.json")]
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user:
        candidates.append(Path("/home") / sudo_user / ".config/mesh-fallback.json")
    candidates.append(Path.home() / ".config/mesh-fallback.json")
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


CONFIG_PATH = find_config_path()
LOG_PATH = Path(os.environ.get("MESH_FALLBACK_LOG") or "/var/log/mesh-fallback.log")
UNIT_PATH = Path("/etc/systemd/system/mesh-fallback.service")
TIMER_PATH = Path("/etc/systemd/system/mesh-fallback.timer")
INSTALL_PATH = Path("/usr/local/sbin/mesh-fallback.py")
INSTALL_CONFIG = Path("/etc/mesh-fallback.json")
FORCE_DOWN = Path(os.environ.get("MESH_FALLBACK_FORCE_FILE") or "/run/mesh-fallback-force-down")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[mesh-fallback] " + msg, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run(argv, timeout=25):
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


def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"enabled": False, "reason": "config missing/invalid: %s" % str(exc)[:120]}


def local_ip():
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=4)
    if rc == 0:
        for tok in out.split():
            if tok.startswith("10.100.0.") and "/" in tok:
                return tok.split("/", 1)[0]
    return ""


def local_identity():
    return {"hostname": socket.gethostname(), "mesh_ip": local_ip()}


def role_for(config, ident):
    host = config.get("host") or {}
    if ident.get("mesh_ip") and ident["mesh_ip"] == host.get("mesh_ip"):
        return "host", host
    if ident.get("hostname") and ident["hostname"].lower() == str(host.get("name", "")).lower():
        return "host", host
    for c in config.get("clients") or []:
        if ident.get("mesh_ip") and ident["mesh_ip"] == c.get("mesh_ip"):
            return "client", c
        if ident.get("hostname") and ident["hostname"].lower() == str(c.get("name", "")).lower():
            return "client", c
    return "none", {}


def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split()
        if "dev" in parts and parts.index("dev") + 1 < len(parts):
            gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
            return parts[parts.index("dev") + 1], gw
    return "", ""


def primary_ok():
    if FORCE_DOWN.exists() or os.environ.get("MESH_FALLBACK_FORCE_PRIMARY_DOWN") == "1":
        return False, {"forced": True, "ping_ok": False, "reason": "forced primary-down simulation"}
    iface, gw = default_route()
    if not iface or not gw:
        return False, {"iface": iface, "gateway": gw, "reason": "no default route"}
    rc, out, err = run(["ping", "-n", "-c", "2", "-i", "0.2", "-W", "1", "-I", iface, gw], timeout=6)
    ok = rc == 0 and "0% packet loss" in out.lower()
    return ok, {"iface": iface, "gateway": gw, "ping_ok": ok}


def direct_state():
    candidates = [Path("/var/lib/mesh-direct-link/mesh-direct-link.json"),
                  Path("/var/lib/syswatch/mesh-direct-link.json"),
                  Path("/mnt/nvme/syswatch/mesh-direct-link.json"),
                  Path.home() / ".local/state/mesh-direct-link.json"]
    # mesh-direct-link.py stores mesh-direct-link.json in its state dir.
    candidates += [Path("/var/lib/syswatch/mesh-direct-link.json"),
                   Path("/mnt/nvme/syswatch/mesh-direct-link.json")]
    for p in candidates:
        try:
            if p.is_file():
                doc = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    doc["_path"] = str(p)
                    return doc
        except (OSError, ValueError):
            continue
    return {}


def decide(config, ident, primary_is_ok, link_state):
    if not config.get("enabled"):
        return {"enabled": False, "actions": [],
                "reason": config.get("reason") or "disabled"}
    role, target = role_for(config, ident)
    if role == "none":
        return {"enabled": True, "role": "none", "actions": [], "reason": "not a configured node"}
    actions = []
    if role == "host":
        if not link_state or link_state.get("role") != "host":
            actions.append({"action": "start_host", "iface": target.get("iface"),
                            "ssid": config.get("ssid"), "channel": config.get("channel"),
                            "duration_s": config.get("duration_s"), "dry_run": False})
        else:
            actions.append({"action": "host_ready", "iface": link_state.get("iface")})
    else:
        if primary_is_ok:
            if link_state and link_state.get("role") == "client":
                actions.append({"action": "stop_join", "iface": link_state.get("iface")})
            else:
                actions.append({"action": "noop_primary_ok"})
        else:
            if link_state and link_state.get("role") == "client":
                actions.append({"action": "join_ready", "iface": link_state.get("iface")})
            else:
                actions.append({"action": "join", "iface": target.get("iface"),
                                "ssid": config.get("ssid"), "duration_s": config.get("duration_s")})
    return {"enabled": True, "role": role, "node": target.get("name"), "actions": actions}


def make_plan(config, ident, primary_doc, link_state):
    role, target = role_for(config, ident)
    decision = decide(config, ident, primary_doc.get("ping_ok"), link_state)
    return {"ts": now_iso(), "config": str(CONFIG_PATH), "local": ident,
            "role": role, "node": target.get("name"),
            "primary": primary_doc, "direct_link_state": {k: v for k, v in link_state.items() if k != "psk"},
            "decision": decision}


def execute_once():
    config = load_config()
    if not config.get("enabled"):
        log("disabled: %s" % (config.get("reason") or "enabled=false"))
        return 0
    if os.geteuid() != 0:
        log("root required for active fallback orchestration")
        return 2
    ident = local_identity()
    ok, pdoc = primary_ok()
    link_state = direct_state()
    decision = decide(config, ident, ok, link_state)
    role = decision.get("role")
    script = config.get("direct_link_script") or "/home/owner/.local/bin/mesh-direct-link.py"
    psk = config.get("psk_file") or "/home/owner/.config/mesh-direct-link.psk"
    extra = ["--allow-open"] if config.get("allow_open") else []
    for action in decision.get("actions") or []:
        name = action.get("action")
        if name == "start_host":
            rc, out, err = run([sys.executable, script, "--start-host",
                                "--iface", action["iface"], "--ssid", config.get("ssid", "opencode-direct"),
                                "--psk-file", psk, "--channel", str(config.get("channel", 6)),
                                "--duration", str(config.get("duration_s", 900))] + extra, timeout=120)
            log("start_host iface=%s rc=%s" % (action["iface"], rc))
        elif name == "join":
            rc, out, err = run([sys.executable, script, "--join",
                                "--iface", action["iface"], "--ssid", config.get("ssid", "opencode-direct"),
                                "--psk-file", psk, "--duration", str(config.get("duration_s", 900))] + extra, timeout=120)
            log("join iface=%s rc=%s" % (action["iface"], rc))
        elif name == "stop_join":
            rc, out, err = run([sys.executable, script, "--stop-join"], timeout=45)
            log("stop_join rc=%s" % rc)
        elif name in ("host_ready", "join_ready", "noop_primary_ok"):
            log("%s role=%s" % (name, role))
    return 0


def install_service():
    if os.geteuid() != 0:
        log("root required for --install-service")
        return 2
    shutil.copy2(str(Path(__file__).resolve()), str(INSTALL_PATH))
    os.chmod(INSTALL_PATH, 0o755)
    if not INSTALL_CONFIG.exists():
        cfg_doc = load_config()
        INSTALL_CONFIG.write_text(json.dumps(cfg_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(INSTALL_CONFIG, 0o600)
    else:
        log("preserving existing %s during install" % INSTALL_CONFIG)
    script = str(INSTALL_PATH)
    cfg = str(INSTALL_CONFIG)
    unit = """[Unit]
Description=Staged mesh fallback direct-link orchestrator
After=NetworkManager.service

[Service]
Type=oneshot
Environment=MESH_FALLBACK_CONFIG=%s
ExecStart=/usr/bin/python3 %s --once
TimeoutStartSec=120
""" % (cfg, script)
    timer = """[Unit]
Description=Run mesh fallback orchestrator every 30s

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=5s
Unit=mesh-fallback.service

[Install]
WantedBy=timers.target
"""
    UNIT_PATH.write_text(unit, encoding="utf-8")
    TIMER_PATH.write_text(timer, encoding="utf-8")
    run(["systemctl", "daemon-reload"], timeout=20)
    log("installed mesh-fallback.service/.timer (not enabled by this command)")
    return 0


def activate_service(allow_open=False):
    if os.geteuid() != 0:
        log("root required for --activate")
        return 2
    cfg = load_config()
    cfg["enabled"] = True
    if allow_open:
        cfg["allow_open"] = True
    cfg["reason"] = "enabled by operator after direct-link validation"
    target = Path("/etc/mesh-fallback.json")
    target.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    log("set enabled=true allow_open=%s in %s" % (bool(cfg.get("allow_open")), target))
    rc = install_service()
    if rc != 0:
        return rc
    rc2, out, err = run(["systemctl", "daemon-reload"], timeout=20)
    rc3, out3, err3 = run(["systemctl", "enable", "--now", "mesh-fallback.timer"], timeout=25)
    rc4, out4, err4 = run(["systemctl", "start", "--no-block", "mesh-fallback.service"], timeout=30)
    log("activate timer enable_rc=%s start_rc=%s" % (rc3, rc4))
    return 0 if rc3 == 0 and rc4 in (0, 1) else 2


def deactivate_service():
    if os.geteuid() != 0:
        log("root required for --deactivate")
        return 2
    rc, out, err = run(["systemctl", "disable", "--now", "mesh-fallback.timer", "mesh-fallback.service"], timeout=30)
    cfg = load_config()
    cfg["enabled"] = False
    cfg["reason"] = "disabled by operator"
    target = Path("/etc/mesh-fallback.json")
    target.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    script = cfg.get("direct_link_script") or "/home/owner/.local/bin/mesh-direct-link.py"
    run([sys.executable, script, "--stop-join"], timeout=45)
    run([sys.executable, script, "--stop-host"], timeout=45)
    log("deactivated mesh-fallback timer/service and stopped direct-link roles (rc=%s)" % rc)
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

    cfg = load_config()
    check("shipped config disabled", cfg.get("enabled") is False)
    disabled = decide(cfg, {"mesh_ip": "10.100.0.25"}, False, {})
    check("disabled yields no actions", disabled["enabled"] is False and not disabled["actions"])
    cfg2 = dict(cfg, enabled=True)
    host = decide(cfg2, {"mesh_ip": "10.100.0.25"}, True, {})
    check("host starts AP", host["role"] == "host" and any(a["action"] == "start_host" for a in host["actions"]))
    client_bad = decide(cfg2, {"mesh_ip": "10.100.0.1"}, False, {})
    check("client joins on primary failure", client_bad["role"] == "client" and any(a["action"] == "join" for a in client_bad["actions"]))
    client_ok = decide(cfg2, {"mesh_ip": "10.100.0.1"}, True, {})
    check("client no-op when primary ok", any(a["action"] == "noop_primary_ok" for a in client_ok["actions"]))
    leave = decide(cfg2, {"mesh_ip": "10.100.0.1"}, True, {"role": "client", "iface": "wlp0s20u1"})
    check("client leaves when primary returns", any(a["action"] == "stop_join" for a in leave["actions"]))
    check("unknown node no-op", decide(cfg2, {"mesh_ip": "10.100.0.99"}, False, {})["role"] == "none")
    os.environ["MESH_FALLBACK_FORCE_PRIMARY_DOWN"] = "1"
    try:
        forced_ok, fdoc = primary_ok()
        check("forced primary-down hook", not forced_ok and fdoc.get("forced") is True)
    finally:
        os.environ.pop("MESH_FALLBACK_FORCE_PRIMARY_DOWN", None)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--install-service", action="store_true")
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--allow-open", action="store_true")
    parser.add_argument("--deactivate", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_service:
        return install_service()
    if args.activate:
        return activate_service(allow_open=args.allow_open)
    if args.deactivate:
        return deactivate_service()
    cfg = load_config()
    ident = local_identity()
    ok, pdoc = primary_ok()
    plan = make_plan(cfg, ident, pdoc, direct_state())
    if args.once:
        return execute_once()
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
