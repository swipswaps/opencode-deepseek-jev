#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""mesh-firewall.py — guarded firewalld + Docker port policy reconciliation.

Plan/apply a dedicated `mesh` zone for Nebula/Yggdrasil, a `home` zone for
physical LAN interfaces with SSH + dashboard/agent ports, and a `tailnet` zone
for tailscale0 when present. On ws24/control hosts it also installs a persistent
DOCKER-USER policy restricting Docker-published 443/4096/5099 to mesh/tailnet/
LAN and dropping 9090 from untrusted sources.

Safety: --apply backs up /etc/firewalld, arms a 120s systemd rollback timer, adds
SSH to mesh before switching nebula0, reloads, verifies, then cancels rollback.
Requires root. Use --plan first; --rollback PATH restores a backup manually.

Usage:
  python3 scripts/maintenance/mesh-firewall.py --plan
  sudo python3 scripts/maintenance/mesh-firewall.py --apply
  sudo python3 scripts/maintenance/mesh-firewall.py --rollback /var/backups/mesh-firewall-...
  python3 scripts/maintenance/mesh-firewall.py --self-test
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
from pathlib import Path

ADMIN_PORTS = ["443/tcp", "4096/tcp", "5099/tcp"]
SERVER_PORTS = ["21115/tcp", "21116/tcp", "21117/tcp", "21118/tcp", "21119/tcp", "21116/udp"]
RUSTDESK_PORT = "21120/tcp"
MESH_ALWAYS = ["4242/udp", RUSTDESK_PORT]
DOCKER_POLICY_SRC = Path(__file__).with_name("docker-port-policy.sh")
DOCKER_POLICY_DST = Path("/usr/local/sbin/docker-port-policy.sh")
DOCKER_POLICY_UNIT = Path("/etc/systemd/system/docker-port-policy.service")
STATE_PATH = Path("/mnt/nvme/syswatch/mesh-firewall.json")
FALLBACK_STATE = Path("/var/lib/syswatch/mesh-firewall.json")


def say(msg):
    print("[mesh-firewall] " + msg, flush=True)


def run(argv, timeout=20):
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


def is_root():
    return os.geteuid() == 0


def is_control():
    if socket.gethostname() == "ws24":
        return True
    return Path("/opt/rustdesk-server/hbbs").exists()


def service_active(unit):
    rc, out, err = run(["systemctl", "is-active", unit], timeout=5)
    return (out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown"))


def firewalld_state():
    rc, enabled, _ = run(["systemctl", "is-enabled", "firewalld.service"], timeout=5)
    return {
        "active": service_active("firewalld.service"),
        "enabled": enabled.strip() or "unknown",
        "running_binary": shutil.which("firewall-cmd") is not None,
    }


def active_zones():
    rc, out, err = run(["firewall-cmd", "--get-active-zones"], timeout=8)
    return out.strip() if rc == 0 else (err.strip()[:200] or "unknown")


def all_interfaces():
    root = Path("/sys/class/net")
    if not root.is_dir():
        return []
    names = []
    for path in sorted(root.iterdir()):
        name = path.name
        if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr", "tun", "tap", "p2p-dev")):
            continue
        if name in ("nebula0", "ygg0", "tailscale0"):
            continue
        if re.match(r"^(wl|en|eth|wlan)", name):
            names.append(name)
    return names


def nebula_udp_ports():
    ports = {"4242"}
    rc, out, err = run(["ss", "-lunp"], timeout=8)
    if rc == 0:
        for line in out.splitlines():
            if '("nebula"' not in line:
                continue
            match = re.search(r":(\d+)\s", line)
            if match:
                ports.add(match.group(1))
    return sorted(ports, key=int)


def build_plan(control, ifaces, has_tailscale, has_ygg, nebula_ports):
    mesh_ports = list(MESH_ALWAYS)
    for port in nebula_ports:
        item = "%s/udp" % port
        if item not in mesh_ports:
            mesh_ports.append(item)
    if control:
        for item in SERVER_PORTS:
            if item not in mesh_ports:
                mesh_ports.append(item)
    home_ports = list(ADMIN_PORTS)
    for port in nebula_ports:
        item = "%s/udp" % port
        if item not in home_ports:
            home_ports.append(item)
    zones = {
        "mesh": {"interfaces": ["nebula0"] + (["ygg0"] if has_ygg else []),
                 "services": ["ssh"], "ports": mesh_ports},
        "home": {"interfaces": ifaces, "services": ["ssh"], "ports": home_ports},
    }
    if has_tailscale:
        tail_ports = list(ADMIN_PORTS) + [RUSTDESK_PORT, "4242/udp"]
        for port in nebula_ports:
            item = "%s/udp" % port
            if item not in tail_ports:
                tail_ports.append(item)
        if control:
            tail_ports.extend(SERVER_PORTS)
        zones["tailnet"] = {"interfaces": ["tailscale0"], "services": ["ssh"], "ports": tail_ports}
    return zones


def plan():
    state = firewalld_state()
    control = is_control()
    ifaces = all_interfaces()
    has_ts = Path("/sys/class/net/tailscale0").exists()
    has_ygg = Path("/sys/class/net/ygg0").exists()
    nports = nebula_udp_ports()
    zones = build_plan(control, ifaces, has_ts, has_ygg, nports)
    say("host=%s control=%s firewalld_active=%s firewalld_enabled=%s" % (
        socket.gethostname(), control, state["active"], state["enabled"]))
    say("active_zones=%s" % active_zones().replace("\n", "; "))
    say("physical_ifaces=%s tailscale0=%s ygg0=%s nebula_udp=%s" % (
        ",".join(ifaces) or "none", has_ts, has_ygg, ",".join(nports)))
    for name, cfg in zones.items():
        say("zone %-8s interfaces=%s services=%s ports=%s" % (
            name, ",".join(cfg["interfaces"]) or "-", ",".join(cfg["services"]), ",".join(cfg["ports"])))
    if control:
        say("docker_policy=%s (restrict Docker 443/4096/5099 to mesh/tailnet/LAN; drop 9090; unit %s)" % (
            DOCKER_POLICY_SRC.is_file(), DOCKER_POLICY_UNIT))
    if state["active"] != "active":
        say("prerequisite: firewalld will be enabled/started (after docker when Docker is active)")
    say("rollback: backup /etc/firewalld + 120s timer; --rollback PATH for manual restore")
    return 0


def fw(args, timeout=20, allow_already=True):
    rc, out, err = run(["firewall-cmd"] + args, timeout=timeout)
    text = (out + "\n" + err).strip()
    if rc != 0 and not (allow_already and ("ALREADY_ENABLED" in text or "ALREADY_SET" in text)):
        raise RuntimeError("firewall-cmd %s rc=%d: %s" % (" ".join(args), rc, text[-220:]))
    return text


def ensure_zone(zone):
    rc, out, err = run(["firewall-cmd", "--get-zones"], timeout=8)
    if rc == 0 and zone in out.split():
        return
    fw(["--permanent", "--new-zone=%s" % zone])
    fw(["--permanent", "--zone=%s" % zone, "--set-target=default"])


def ensure_port(zone, port):
    rc, out, err = run(["firewall-cmd", "--permanent", "--zone=%s" % zone, "--query-port=%s" % port], timeout=8)
    if rc == 0:
        return
    fw(["--permanent", "--zone=%s" % zone, "--add-port=%s" % port])


def ensure_service(zone, service):
    rc, out, err = run(["firewall-cmd", "--permanent", "--zone=%s" % zone, "--query-service=%s" % service], timeout=8)
    if rc == 0:
        return
    fw(["--permanent", "--zone=%s" % zone, "--add-service=%s" % service])


def remove_port(zone, port):
    rc, out, err = run(["firewall-cmd", "--permanent", "--zone=%s" % zone, "--query-port=%s" % port], timeout=8)
    if rc != 0:
        return
    fw(["--permanent", "--zone=%s" % zone, "--remove-port=%s" % port])


def assign_interface(iface, zone):
    rc, out, err = run(["firewall-cmd", "--get-zone-of-interface=%s" % iface], timeout=8)
    current = out.strip().splitlines()[-1].strip() if rc == 0 and out.strip() else ""
    if current == zone:
        return
    if current and current != "no zone":
        run(["firewall-cmd", "--permanent", "--zone=%s" % current, "--remove-interface=%s" % iface], timeout=10)
    fw(["--permanent", "--zone=%s" % zone, "--add-interface=%s" % iface])


def repair_firewalld():
    if service_active("firewalld.service") == "active":
        return
    docker_active = service_active("docker.service") == "active"
    say("starting firewalld (docker_active=%s)" % docker_active)
    if docker_active:
        dropin = Path("/etc/systemd/system/firewalld.service.d/after-docker.conf")
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text("[Unit]\nAfter=docker.service\nWants=docker.service\n", encoding="utf-8")
        run(["systemctl", "daemon-reload"], timeout=15)
    run(["systemctl", "enable", "firewalld.service"], timeout=15)
    run(["systemctl", "restart", "firewalld.service"], timeout=70)
    deadline = time.time() + 75
    while time.time() < deadline:
        if service_active("firewalld.service") == "active":
            say("firewalld active")
            return
        time.sleep(2)
    raise RuntimeError("firewalld did not become active (check journalctl -u firewalld)")


def render_rollback_script(backup):
    template = (
        "#!/usr/bin/env python3\n"
        "import json, shutil, subprocess\n"
        "from pathlib import Path\n"
        "b = Path('__BACKUP__')\n"
        "state = json.loads((b / 'state.json').read_text())\n"
        "if Path('/etc/firewalld').exists():\n"
        "    shutil.rmtree('/etc/firewalld')\n"
        "shutil.copytree(b / 'firewalld', '/etc/firewalld')\n"
        "cmd = ['systemctl', 'restart', 'firewalld'] if state.get('was_active') else ['systemctl', 'disable', '--now', 'firewalld']\n"
        "p = subprocess.Popen(cmd)\n"
        "p.wait()\n"
        "Path('/tmp/mesh-firewall-rollback.log').write_text('restored ' + str(b) + '\\n', encoding='utf-8')\n"
    )
    return template.replace("__BACKUP__", str(backup))


def backup_firewalld():
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = Path("/var/backups") / ("mesh-firewall-" + stamp)
    backup.mkdir(parents=True, exist_ok=True)
    os.chmod(backup, 0o700)
    if Path("/etc/firewalld").exists():
        shutil.copytree("/etc/firewalld", backup / "firewalld")
    else:
        (backup / "firewalld").mkdir()
    state = {"was_active": service_active("firewalld.service") == "active",
             "was_enabled": run(["systemctl", "is-enabled", "firewalld.service"], timeout=5)[1].strip()}
    (backup / "state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    rollback = backup / "rollback.py"
    rollback.write_text(render_rollback_script(backup), encoding="utf-8")
    os.chmod(rollback, 0o700)
    rc, out, err = run(["systemd-run", "--on-active=120", "--unit=mesh-firewall-rollback",
                        "--collect", "/usr/bin/python3", str(rollback)], timeout=15)
    if rc != 0:
        say("WARN could not arm systemd rollback timer: %s (manual backup %s)" % (
            (err or out).strip()[-160:], backup))
    else:
        say("armed 120s rollback timer; backup=%s" % backup)
    return backup


def cancel_rollback():
    run(["systemctl", "stop", "mesh-firewall-rollback.timer"], timeout=10)
    run(["systemctl", "stop", "mesh-firewall-rollback.service"], timeout=10)


def install_docker_policy():
    if not DOCKER_POLICY_SRC.is_file():
        raise RuntimeError("missing %s" % DOCKER_POLICY_SRC)
    DOCKER_POLICY_DST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(DOCKER_POLICY_SRC, DOCKER_POLICY_DST)
    os.chmod(DOCKER_POLICY_DST, 0o755)
    unit = (
        "[Unit]\n"
        "Description=Restrict Docker published admin ports to private networks\n"
        "After=docker.service\n"
        "Requires=docker.service\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "RemainAfterExit=yes\n"
        "ExecStart=/bin/bash %s --apply\n"
        "ExecStop=/bin/bash %s --remove\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    ) % (DOCKER_POLICY_DST, DOCKER_POLICY_DST)
    DOCKER_POLICY_UNIT.write_text(unit, encoding="utf-8")
    os.chmod(DOCKER_POLICY_UNIT, 0o644)
    run(["systemctl", "daemon-reload"], timeout=15)
    rc, out, err = run(["systemctl", "enable", "--now", "docker-port-policy.service"], timeout=30)
    if rc != 0:
        raise RuntimeError("docker-port-policy enable failed: %s" % ((err or out).strip()[-200:]))
    say("docker-port-policy service enabled/active")


def apply():
    if not is_root():
        say("root privileges required for --apply")
        say("run in your terminal: sudo python3 %s --apply" % os.path.abspath(__file__))
        return 2
    backup = backup_firewalld()
    try:
        repair_firewalld()
        control = is_control()
        ifaces = all_interfaces()
        has_ts = Path("/sys/class/net/tailscale0").exists()
        has_ygg = Path("/sys/class/net/ygg0").exists()
        zones = build_plan(control, ifaces, has_ts, has_ygg, nebula_udp_ports())
        for name, cfg in zones.items():
            ensure_zone(name)
            for service in cfg["services"]:
                ensure_service(name, service)
            for port in cfg["ports"]:
                ensure_port(name, port)
        remove_port("public", RUSTDESK_PORT)
        remove_port("public", "4242/udp")
        if zones.get("mesh", {}).get("interfaces"):
            for iface in zones["mesh"]["interfaces"]:
                if Path("/sys/class/net/" + iface).exists():
                    assign_interface(iface, "mesh")
        for iface in zones["home"]["interfaces"]:
            assign_interface(iface, "home")
        if "tailnet" in zones:
            assign_interface("tailscale0", "tailnet")
        run(["firewall-cmd", "--reload"], timeout=25)
        if service_active("firewalld.service") != "active":
            raise RuntimeError("firewalld not active after reload")
        if control:
            if service_active("docker.service") == "active":
                install_docker_policy()
            else:
                say("docker not active; skipped DOCKER-USER policy")
        cancel_rollback()
        doc = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": socket.gethostname(),
               "control": control, "backup": str(backup), "zones": zones, "ok": True}
        path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        say("result: PASS zones=%s backup=%s state=%s" % (",".join(zones), backup, path))
        return 0
    except Exception as exc:
        say("FAIL: %s; invoking rollback %s" % (exc, backup))
        run(["/usr/bin/python3", str(backup / "rollback.py")], timeout=90)
        cancel_rollback()
        return 1


def rollback(backup_path):
    if not is_root():
        say("root privileges required for --rollback")
        return 2
    script = Path(backup_path) / "rollback.py"
    if not script.is_file():
        say("FAIL rollback script missing in %s" % backup_path)
        return 1
    rc, out, err = run(["/usr/bin/python3", str(script)], timeout=90)
    say("rollback rc=%d %s" % (rc, (err or out).strip()[-160:]))
    return 0 if rc == 0 else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    zones = build_plan(True, ["wlp5s0"], True, True, ["34140", "4242"])
    check("mesh has nebula0/ygg0", zones["mesh"]["interfaces"] == ["nebula0", "ygg0"])
    check("mesh allows ssh + 4242/udp + 34140/udp + 21120/tcp",
          "ssh" in zones["mesh"]["services"] and "4242/udp" in zones["mesh"]["ports"] and
          "34140/udp" in zones["mesh"]["ports"] and "21120/tcp" in zones["mesh"]["ports"])
    check("control mesh has RustDesk server ports", "21116/udp" in zones["mesh"]["ports"] and "21117/tcp" in zones["mesh"]["ports"])
    check("home has physical iface + admin + nebula ports", zones["home"]["interfaces"] == ["wlp5s0"] and
          "5099/tcp" in zones["home"]["ports"] and "21120/tcp" not in zones["home"]["ports"] and
          "4242/udp" in zones["home"]["ports"])
    check("tailnet has admin + rustdesk + server + nebula ports", "tailnet" in zones and
          "21120/tcp" in zones["tailnet"]["ports"] and "21116/udp" in zones["tailnet"]["ports"] and
          "4242/udp" in zones["tailnet"]["ports"])
    client = build_plan(False, ["wlp5s0"], False, False, ["4242"])
    check("client has no server ports", "21116/tcp" not in client["mesh"]["ports"])
    check("client has no tailnet zone", "tailnet" not in client)
    rollback_text = render_rollback_script("/var/backups/mesh-firewall-test")
    check("rollback script renders", "/var/backups/mesh-firewall-test" in rollback_text)
    try:
        compile(rollback_text, "rollback.py", "exec")
        compiles = True
    except SyntaxError:
        compiles = False
    check("rollback script compiles", compiles)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.rollback:
        return rollback(args.rollback)
    if args.apply:
        return apply()
    return plan()


if __name__ == "__main__":
    sys.exit(main())
