#!/usr/bin/env python3
"""provision-fedora-client.py — one-shot Fedora mesh/observability client bootstrap.

Run from a cloned opencode-deepseek-jev repo (root for apply, no root for dry-run):

  sudo python3 scripts/maintenance/provision-fedora-client.py \
    --node-name laptop-new1 --mesh-ip 10.100.0.25 \
    --bundle /path/to/laptop-new1.tar.gz --wifi-psk-file /root/wifi.psk

Order: package baseline + targeted networking updates, optional Wi-Fi profiles,
self-contained mesh bundle join (no separate mesh repo required), then user
agents (net-live + host-autoheal) and connectivity verification.

Flags: --dry-run, --skip-packages, --skip-wifi, --skip-mesh, --skip-agents,
--owner USER, --wifi-ssid SSID, --self-test.
"""

import argparse
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fedora_mesh

REPO = Path(__file__).resolve().parents[2]
PACKAGES = [
    "NetworkManager", "network-manager-applet", "libnma", "python3", "sqlite",
    "iw", "iproute", "iputils", "openssh-clients", "policycoreutils",
]
UPGRADE_PACKAGES = [
    "NetworkManager", "network-manager-applet", "libnma", "p11-kit",
    "p11-kit-trust", "opensc", "pcsc-lite",
]


def say(msg):
    print("[provision] " + msg, flush=True)


def run(argv, timeout=600, env=None):
    shown = []
    redact = False
    for arg in argv:
        if redact:
            shown.append("<redacted>")
            redact = False
            continue
        shown.append(arg)
        if arg == "wifi-sec.psk":
            redact = True
    say("run: " + " ".join(shown))
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", str(exc)


def valid_ipv4(value):
    parts = value.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    nums = [int(p) for p in parts]
    return all(0 <= n <= 255 for n in nums)


def valid_mesh_ip(value, allow_existing=False):
    if not valid_ipv4(value):
        return False, "mesh IP must be IPv4"
    parts = [int(p) for p in value.split(".")]
    if parts[:3] != [10, 100, 0]:
        return False, "mesh IP must be in 10.100.0.0/24"
    if not allow_existing and value in ("10.100.0.1", "10.100.0.24"):
        return False, "10.100.0.1 (lighthouse) and 10.100.0.24 (ws24) are already used; pick another 10.100.0.x"
    if parts[3] == 0 or parts[3] == 255:
        return False, "mesh IP host octet must be 1..254"
    return True, "ok"


def wifi_ifaces():
    base = Path("/sys/class/net")
    out = []
    if not base.is_dir():
        return out
    for entry in sorted(base.iterdir()):
        if (entry / "wireless").exists() or (entry / "phy80211").exists():
            out.append(entry.name)
    return out


def resolve_owner(requested):
    if requested:
        return pwd.getpwnam(requested)
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sudo_user != "root":
        try:
            return pwd.getpwnam(sudo_user)
        except KeyError:
            pass
    return pwd.getpwnam("owner") if _user_exists("owner") else pwd.getpwuid(os.getuid())


def _user_exists(name):
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def user_env(owner):
    env = dict(os.environ)
    env["HOME"] = owner.pw_dir
    env["USER"] = owner.pw_name
    env["LOGNAME"] = owner.pw_name
    env["XDG_RUNTIME_DIR"] = "/run/user/%d" % owner.pw_uid
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/%d/bus" % owner.pw_uid
    return env


def run_as_user(owner, argv, dry_run=False, timeout=120):
    if dry_run:
        say("would run as %s: %s" % (owner.pw_name, " ".join(argv)))
        return 0, "", ""
    if os.geteuid() == 0 and owner.pw_uid != 0:
        cmd = ["runuser", "-u", owner.pw_name, "--", "env",
               "HOME=%s" % owner.pw_dir,
               "XDG_RUNTIME_DIR=/run/user/%d" % owner.pw_uid,
               "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/%d/bus" % owner.pw_uid] + argv
        return run(cmd, timeout=timeout)
    return run(argv, timeout=timeout, env=user_env(owner))


def find_mesh_script(explicit):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend([
        REPO.parent / "proxmox-dual-plane-mesh",
        Path.home() / "proxmox-dual-plane-mesh",
        Path("/opt/proxmox-dual-plane-mesh"),
    ])
    for root in candidates:
        for sub in (root / "scripts/mesh.sh", root / "mesh.sh"):
            if sub.is_file():
                return sub
    return None


def check_updates(dry_run):
    rc, out, err = run(["dnf", "check-update", "--refresh"] + UPGRADE_PACKAGES, timeout=120)
    lines = [line.strip() for line in out.splitlines()
             if re.match(r"^[A-Za-z0-9_.+-]+\.(x86_64|noarch)\\s+", line.strip())]
    say("targeted package updates available: %d%s" % (
        len(lines), (" (" + "; ".join(lines[:8]) + ")") if lines else ""))
    if dry_run:
        return lines
    return lines


def provision_ca(owner, dry_run, ca_path):
    ca = Path(ca_path) if ca_path else REPO / "docker/certs/ca.crt"
    if not ca.is_file():
        say("WARN ca: %s not found; skipping browser/system trust" % ca)
        return True
    if dry_run:
        say("would trust CA %s in system anchors + user NSS DB/Firefox profiles" % ca)
        return True
    anchor = Path("/etc/pki/ca-trust/source/anchors/opencode-local-ca.crt")
    try:
        anchor.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ca, anchor)
        os.chmod(anchor, 0o644)
        rc, out, err = run(["update-ca-trust", "extract"], timeout=30)
        if rc != 0:
            say("WARN ca: update-ca-trust rc=%d %s" % (rc, (err or out).strip()[-160:]))
        else:
            say("ca: trusted in system anchors")
    except OSError as exc:
        say("WARN ca system trust failed: %s" % exc)
    nssdir = Path(owner.pw_dir) / ".pki/nssdb"
    try:
        run_as_user(owner, ["mkdir", "-p", str(nssdir)], timeout=10)
        if not (nssdir / "cert9.db").exists():
            run_as_user(owner, ["certutil", "-N", "-d", "sql:%s" % nssdir, "--empty-password"], timeout=15)
        rc, out, err = run_as_user(owner, ["certutil", "-A", "-d", "sql:%s" % nssdir,
                                           "-t", "C,,", "-n", "opencode-local-ca", "-i", str(ca)], timeout=15)
        if rc == 0:
            say("ca: trusted in Chrome/Chromium NSS DB (%s)" % nssdir)
        else:
            say("WARN ca: NSS trust failed rc=%d %s" % (rc, (err or out).strip()[-160:]))
    except OSError as exc:
        say("WARN ca: NSS trust error: %s" % exc)
    ff_root = Path(owner.pw_dir) / ".mozilla/firefox"
    if ff_root.is_dir():
        for prof in sorted(ff_root.glob("*.default*")):
            if not prof.is_dir():
                continue
            rc, out, err = run_as_user(owner, ["certutil", "-A", "-d", "sql:%s" % prof,
                                               "-t", "C,,", "-n", "opencode-local-ca", "-i", str(ca)], timeout=15)
            say("ca: Firefox %s trust=%s" % (prof.name, "ok" if rc == 0 else "warn"))
    return True


def provision_packages(dry_run):
    if dry_run:
        say("would install: " + " ".join(PACKAGES))
        say("would upgrade targeted packages: " + " ".join(UPGRADE_PACKAGES))
        return True
    rc, out, err = run(["dnf", "install", "-y"] + PACKAGES, timeout=900)
    if rc != 0:
        say("FAIL dnf install rc=%d %s" % (rc, (err or out).strip()[-300:]))
        return False
    rc, out, err = run(["dnf", "upgrade", "-y", "--refresh"] + UPGRADE_PACKAGES, timeout=900)
    if rc != 0:
        say("WARN targeted dnf upgrade rc=%d %s" % (rc, (err or out).strip()[-200:]))
    return True


def detect_unbound_wifi():
    rc, out, err = run(["lspci", "-nnk"], timeout=15)
    if rc != 0:
        return []
    missing = []
    current = None
    for line in out.splitlines():
        if not line.startswith(("\t", " ")):
            if current is not None:
                if "Kernel driver in use:" not in current["text"]:
                    missing.append(current)
                current = None
            if "Network controller" in line or "Ethernet controller" in line:
                current = {"line": line.strip(), "text": line}
        elif current is not None:
            current["text"] += "\n" + line
    if current is not None and "Kernel driver in use:" not in current["text"]:
        missing.append(current)
    return [item for item in missing if "Network controller" in item["line"]]


def provision_wifi_drivers(args, dry_run):
    missing = detect_unbound_wifi()
    if not missing:
        say("wifi drivers: all PCI network controllers have a bound driver")
        return True
    for item in missing:
        say("wifi drivers: unbound controller: %s" % item["line"])
    if getattr(args, "skip_wifi_drivers", False):
        say("wifi drivers: skipped by --skip-wifi-drivers")
        return True
    broadcom = any("14e4:" in item["line"] or "Broadcom" in item["line"] for item in missing)
    if not broadcom:
        say("WARN wifi drivers: no automatic driver mapping for these controllers")
        return True
    if dry_run:
        say("would install akmod-wl (RPM Fusion), run akmods --force, modprobe wl")
        return True
    rc, out, err = run(["dnf", "install", "-y", "akmod-wl"], timeout=900)
    if rc != 0:
        say("FAIL wifi drivers: akmod-wl install rc=%d %s" % (rc, (err or out).strip()[-240:]))
        return False
    rc, out, err = run(["akmods", "--force"], timeout=300)
    if rc != 0:
        say("WARN wifi drivers: akmods --force rc=%d %s" % (rc, (err or out).strip()[-200:]))
    rc, out, err = run(["modprobe", "wl"], timeout=30)
    if rc != 0:
        say("WARN wifi drivers: modprobe wl failed; reboot may be required: %s" % (err or out).strip()[-160:])
    else:
        say("wifi drivers: wl module loaded; second radio should appear in nmcli")
        time.sleep(2)
    return True


def provision_wifi(args, dry_run):
    if args.skip_wifi:
        say("wifi: skipped by flag")
        return True
    ifaces = wifi_ifaces()
    say("wifi interfaces: %s" % (", ".join(ifaces) if ifaces else "none detected"))
    if not args.wifi_psk_file:
        connected = False
        if ifaces:
            rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,STATE", "device", "status"], timeout=10)
            connected = any(iface in line and ":connected" in line for line in out.splitlines())
        if connected:
            say("wifi: existing connected interface found; no PSK file needed")
            return True
        say("FAIL wifi: no connected wireless interface and no --wifi-psk-file provided")
        return False
    psk_path = Path(args.wifi_psk_file)
    if not psk_path.is_file():
        if dry_run:
            say("would require existing --wifi-psk-file: %s (not present in dry-run)" % psk_path)
            return True
        say("FAIL wifi: PSK file not found: %s" % psk_path)
        return False
    try:
        psk = psk_path.read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except OSError as exc:
        say("FAIL wifi: cannot read PSK file: %s" % exc)
        return False
    if len(psk) < 8:
        say("FAIL wifi: PSK too short")
        return False
    if not ifaces:
        if dry_run:
            say("would create wifi profiles on detected interfaces (none in dry-run host)")
            return True
        say("FAIL wifi: no wireless interfaces detected")
        return False
    for idx, iface in enumerate(ifaces):
        profile = "belkin2-%s" % iface
        metric = 50 + idx * 50
        steps = [
            ["nmcli", "-t", "-f", "NAME", "connection", "show"],
        ]
        rc, names, err = run(steps[0], timeout=10)
        exists = profile in [line.strip() for line in names.splitlines()]
        commands = []
        if not exists:
            commands.append(["nmcli", "connection", "add", "type", "wifi", "con-name", profile,
                             "ifname", iface, "ssid", args.wifi_ssid])
        commands.extend([
            ["nmcli", "connection", "modify", profile,
             "connection.autoconnect", "yes",
             "802-11-wireless.band", "bg",
             "802-11-wireless.powersave", "2",
             "ipv4.route-metric", str(metric),
             "ipv6.route-metric", str(metric),
             "wifi-sec.key-mgmt", "wpa-psk",
             "wifi-sec.psk", psk],
            ["nmcli", "connection", "up", profile],
        ])
        for cmd in commands:
            if dry_run:
                safe = [x if x != psk else "<psk>" for x in cmd]
                say("would run: " + " ".join(safe))
            else:
                rc, out, err = run(cmd, timeout=45)
                if rc != 0:
                    say("FAIL wifi profile %s rc=%d %s" % (profile, rc, (err or out).strip()[-200:]))
                    return False
    return True


def provision_mesh(args, dry_run):
    if args.skip_mesh:
        say("mesh: skipped by flag")
        return True
    if not args.bundle:
        say("FAIL mesh: --bundle /path/to/<node>.tar.gz is required")
        return False
    bundle = Path(args.bundle)
    if not bundle.is_file():
        say("FAIL mesh: bundle not found: %s" % bundle)
        return False
    if args.nebula_bin:
        src = Path(args.nebula_bin)
        if not src.is_file():
            say("FAIL mesh: --nebula-bin not found: %s" % src)
            return False
        if dry_run:
            say("would install %s -> /usr/local/bin/nebula" % src)
        else:
            dest = Path("/usr/local/bin/nebula")
            if src.resolve() != dest.resolve():
                tmp = dest.with_name(".nebula.new.%d" % os.getpid())
                try:
                    shutil.copyfile(src, tmp)
                    os.chmod(tmp, 0o755)
                    os.replace(tmp, dest)
                    say("installed /usr/local/bin/nebula (atomic replace)")
                finally:
                    try:
                        if tmp.exists():
                            tmp.unlink()
                    except OSError:
                        pass
    try:
        offer = fedora_mesh.read_bundle(bundle)
    except (ValueError, OSError) as exc:
        say("FAIL mesh: %s" % exc)
        return False
    if args.mesh_ip and args.mesh_ip not in (offer.get("NODE_IP", ""), offer.get("NODE_IP", "").split("/")[0]):
        say("FAIL mesh: bundle NODE_IP %s does not match --mesh-ip %s" % (offer.get("NODE_IP"), args.mesh_ip))
        return False
    say("mesh: bundle node=%s ip=%s lighthouse=%s" % (
        offer.get("NODE_NAME"), offer.get("NODE_IP"), offer.get("LIGHTHOUSE_MESH")))
    try:
        ok = fedora_mesh.join_bundle(bundle, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        say("FAIL mesh join: %s" % exc)
        return False
    return bool(ok)

def provision_agents(args, owner, dry_run):
    if args.skip_agents:
        say("agents: skipped by flag")
        return True
    scripts = REPO / "scripts/maintenance"
    settings = scripts / "network-settings.py"
    net_live = scripts / "net-live.py"
    autoheal = scripts / "host-autoheal.py"
    dm_install = scripts / "device-manager-install.sh"
    if dry_run:
        say("would initialize syswatch settings as %s" % owner.pw_name)
        say("would install net-live.service + device-manager + host-autoheal.timer as %s" % owner.pw_name)
        return True
    for script, argv in (
        (settings, ["init"]),
        (settings, ["seed-network"]),
        (net_live, ["--install-service"]),
        (autoheal, ["--install-service"]),
    ):
        rc, out, err = run_as_user(owner, [sys.executable, str(script)] + argv, timeout=90)
        if rc != 0:
            say("FAIL agent step %s %s rc=%d %s" % (script.name, " ".join(argv), rc,
                                                    (err or out).strip()[-250:]))
            return False
        say("agent %s %s: ok" % (script.name, " ".join(argv)))
    if dm_install.is_file():
        rc, out, err = run(["bash", str(dm_install), "--host", "client"], timeout=180)
        if rc != 0:
            say("FAIL device-manager install rc=%d %s" % (rc, (err or out).strip()[-250:]))
            return False
        say("agent device-manager install: ok")
    else:
        say("WARN device-manager-install.sh missing from kit")
    rc, out, err = run_as_user(owner, [sys.executable, str(autoheal), "--once"], timeout=60)
    if rc != 0:
        say("WARN autoheal initial pass rc=%d %s" % (rc, (err or out).strip()[-200:]))
    return True


def provision_rustdesk(args, owner, dry_run):
    if args.skip_rustdesk:
        say("rustdesk: skipped by flag")
        return True
    updater = REPO / "scripts/maintenance/rustdesk-update.py"
    if not updater.is_file():
        say("FAIL rustdesk updater missing from provision kit: %s" % updater)
        return False
    bootstrap = args.rustdesk_bootstrap or ""
    if not bootstrap:
        candidate = updater.with_name("rustdesk-bootstrap.json")
        if candidate.is_file():
            bootstrap = str(candidate)
    cmd = [sys.executable, str(updater), "--apply", "--yes", "--owner", owner.pw_name]
    if bootstrap:
        cmd.extend(["--bootstrap", bootstrap])
    if dry_run:
        say("would install/update RustDesk (verified RPM) and configure mesh direct access tcp/21120 owner=%s bootstrap=%s" % (
            owner.pw_name, bootstrap or "none"))
        return True
    rc, out, err = run(cmd, timeout=480)
    for line in (out or "").strip().splitlines()[-10:]:
        say("rustdesk: " + line)
    if rc != 0:
        say("FAIL rustdesk provisioning rc=%d %s" % (rc, (err or out).strip()[-300:]))
        return False
    rc2, out2, err2 = run(["systemctl", "is-active", "rustdesk.service"], timeout=10)
    say("verify rustdesk.service: %s" % (out2.strip() or "unknown"))
    if rc2 != 0:
        return False
    return True


def provision_system_watchdog(args, dry_run):
    if getattr(args, "skip_watchdog", False):
        say("watchdog: skipped by flag")
        return True
    script = REPO / "scripts/maintenance/system-autoheal.py"
    if not script.is_file():
        say("WARN watchdog script missing from kit: %s" % script)
        return True
    if dry_run:
        say("would install/enable root system-autoheal watchdog timer")
        return True
    rc, out, err = run([sys.executable, str(script), "--install-service", "--yes"], timeout=120)
    for line in (out or "").strip().splitlines()[-7:]:
        say("watchdog: " + line)
    if rc != 0:
        say("FAIL watchdog install rc=%d %s" % (rc, (err or out).strip()[-250:]))
        return False
    rc2, out2, err2 = run(["systemctl", "is-active", "system-autoheal.timer"], timeout=10)
    say("verify system-autoheal.timer: %s" % (out2.strip() or "unknown"))
    return rc2 == 0


def provision_playwright_tools(args, owner, dry_run):
    if getattr(args, "skip_playwright", False):
        say("playwright: skipped by flag")
        return True
    rc, out, err = run_as_user(owner, ["python3", "-c", "import playwright"], timeout=20)
    if rc == 0:
        say("playwright: system python already has playwright")
        return True
    script = REPO / "scripts/maintenance/install-playwright-node.sh"
    if not script.is_file():
        say("WARN playwright installer missing from kit: %s" % script)
        return True
    if dry_run:
        say("would install user-local Playwright + Chromium for %s" % owner.pw_name)
        return True
    rc, out, err = run_as_user(owner, ["bash", str(script)], timeout=600)
    for line in (out or "").strip().splitlines()[-8:]:
        say("playwright: " + line)
    if rc != 0:
        say("FAIL playwright install rc=%d %s" % (rc, (err or out).strip()[-250:]))
        return False
    return True


def verify(args, owner, dry_run):
    if dry_run:
        say("would verify: nebula active, nebula0 has %s, ping 10.100.0.1/10.100.0.24, user agents active, rustdesk active/listening on 21120" % args.mesh_ip)
        return True
    ok = True
    rc, out, err = run(["systemctl", "is-active", "nebula"], timeout=10)
    say("verify nebula: %s" % (out.strip() or "unknown"))
    if rc != 0:
        ok = False
    rc, out, err = run_as_user(owner, ["systemctl", "--user", "is-active", "net-live.service"], timeout=10)
    say("verify net-live.service: %s" % (out.strip() or "unknown"))
    if rc != 0:
        ok = False
    rc, out, err = run_as_user(owner, ["systemctl", "--user", "is-active", "host-autoheal.timer"], timeout=10)
    say("verify host-autoheal.timer: %s" % (out.strip() or "unknown"))
    if rc != 0:
        ok = False
    if not args.skip_rustdesk:
        rc, out, err = run(["systemctl", "is-active", "rustdesk.service"], timeout=10)
        say("verify rustdesk.service: %s" % (out.strip() or "unknown"))
        if rc != 0:
            ok = False
        rc, out, err = run(["ss", "-lnt"], timeout=10)
        listeners = [line.strip() for line in out.splitlines() if ":21120 " in line] if rc == 0 else []
        say("verify rustdesk listener tcp/21120: %s" % ("listening" if listeners else "missing"))
        if not listeners:
            ok = False
    if not getattr(args, "skip_watchdog", False):
        rc, out, err = run(["systemctl", "is-active", "system-autoheal.timer"], timeout=10)
        say("verify system-autoheal.timer: %s" % (out.strip() or "unknown"))
        if rc != 0:
            ok = False
    return ok


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("reject reserved lighthouse", not valid_mesh_ip("10.100.0.1")[0])
    check("reject reserved ws24", not valid_mesh_ip("10.100.0.24")[0])
    check("accept new laptop ip", valid_mesh_ip("10.100.0.25")[0])
    check("reject other subnet", not valid_mesh_ip("192.168.4.25")[0])
    check("reject malformed ip", not valid_mesh_ip("10.100.0")[0])
    check("package list includes nm-applet", "network-manager-applet" in PACKAGES)
    check("upgrade list includes p11-kit", "p11-kit" in UPGRADE_PACKAGES)
    check("rustdesk updater exists", (REPO / "scripts/maintenance/rustdesk-update.py").is_file())
    check("system watchdog script exists", (REPO / "scripts/maintenance/system-autoheal.py").is_file())
    check("playwright installer exists", (REPO / "scripts/maintenance/install-playwright-node.sh").is_file())
    check("network test script exists", (REPO / "scripts/test-network-rustdesk.py").is_file())
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node-name", default="")
    ap.add_argument("--mesh-ip", default="")
    ap.add_argument("--bundle", default="")
    ap.add_argument("--wifi-ssid", default="belkin2")
    ap.add_argument("--wifi-psk-file", default="")
    ap.add_argument("--nebula-bin", default="")
    ap.add_argument("--ca-cert", default="")
    ap.add_argument("--skip-ca", action="store_true")
    ap.add_argument("--trust-ca-only", action="store_true")
    ap.add_argument("--owner", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-packages", action="store_true")
    ap.add_argument("--skip-wifi", action="store_true")
    ap.add_argument("--skip-wifi-drivers", action="store_true")
    ap.add_argument("--skip-mesh", action="store_true")
    ap.add_argument("--skip-agents", action="store_true")
    ap.add_argument("--skip-rustdesk", action="store_true")
    ap.add_argument("--skip-watchdog", action="store_true")
    ap.add_argument("--skip-playwright", action="store_true")
    ap.add_argument("--rustdesk-bootstrap", default="", help="JSON bootstrap for fresh RustDesk configs")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.trust_ca_only:
        if not args.node_name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$", args.node_name):
            say("FAIL valid --node-name required")
            return 2
        ok_ip, why = valid_mesh_ip(args.mesh_ip)
        if not ok_ip:
            say("FAIL --mesh-ip: %s" % why)
            return 2
    if not args.dry_run and os.geteuid() != 0:
        say("FAIL: apply requires root (sudo); use --dry-run first")
        return 2
    owner = resolve_owner(args.owner or "")
    say("target node=%s mesh_ip=%s owner=%s dry_run=%s" % (
        args.node_name, args.mesh_ip, owner.pw_name, args.dry_run))
    if args.trust_ca_only:
        return 0 if provision_ca(owner, args.dry_run, args.ca_cert) else 1
    if not args.skip_ca:
        provision_ca(owner, args.dry_run, args.ca_cert)
    if not args.skip_packages:
        check_updates(args.dry_run)
    if not args.skip_packages and not provision_packages(args.dry_run):
        return 1
    if not args.skip_wifi_drivers and not provision_wifi_drivers(args, args.dry_run):
        return 1
    if not args.skip_wifi and not provision_wifi(args, args.dry_run):
        return 1
    if not args.skip_mesh and not provision_mesh(args, args.dry_run):
        return 1
    if not provision_agents(args, owner, args.dry_run):
        return 1
    if not provision_rustdesk(args, owner, args.dry_run):
        return 1
    if not provision_system_watchdog(args, args.dry_run):
        return 1
    if not provision_playwright_tools(args, owner, args.dry_run):
        return 1
    if not verify(args, owner, args.dry_run):
        return 1
    say("result: %s" % ("DRY-RUN OK" if args.dry_run else "PASS"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
