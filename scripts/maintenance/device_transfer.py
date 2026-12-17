#!/usr/bin/env python3
"""device_transfer.py — discover LAN laptops, copy onboarding kit, provision remotely."""

import concurrent.futures
import ipaddress
import os
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fedora_mesh

REPO = Path(__file__).resolve().parents[2]
KIT_FILES = [
    "scripts/maintenance/provision-fedora-client.py",
    "scripts/maintenance/fedora_mesh.py",
    "scripts/maintenance/net-live.py",
    "scripts/maintenance/network-settings.py",
    "scripts/maintenance/host-autoheal.py",
    "scripts/maintenance/device-manager.py",
    "scripts/maintenance/device-manager-install.sh",
    "scripts/maintenance/rustdesk-mesh.py",
    "scripts/maintenance/rustdesk-update.py",
    "scripts/maintenance/rustdesk-bootstrap.json",
    "scripts/maintenance/system-autoheal.py",
    "scripts/maintenance/install-playwright-node.sh",
    "scripts/test-network-rustdesk.py",
    "scripts/maintenance/nebula-transport.py",
    "scripts/maintenance/mesh-firewall.py",
    "scripts/maintenance/docker-port-policy.sh",
    "scripts/maintenance/peer-health.py",
    "scripts/maintenance/apply-mesh-hardening.py",
]


def say(msg):
    print("[find] " + msg, flush=True)


def ask(prompt, default=""):
    suffix = " [%s]" % default if default else ""
    try:
        value = input("%s%s: " % (prompt, suffix)).strip()
    except EOFError:
        return default
    return value or default


def ask_yes(prompt, default=True):
    value = ask(prompt + (" [Y/n]" if default else " [y/N]"), "")
    if not value:
        return default
    return value.lower() in ("y", "yes")


def operator():
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        try:
            return pwd.getpwnam(user)
        except KeyError:
            pass
    return pwd.getpwuid(os.getuid())


def tool_prefix(tool):
    info = operator()
    if os.geteuid() == 0 and info.pw_uid != 0:
        runuser = shutil.which("runuser")
        if runuser:
            return [runuser, "-u", info.pw_name, "--", "env",
                    "HOME=%s" % info.pw_dir,
                    "XDG_RUNTIME_DIR=/run/user/%d" % info.pw_uid,
                    "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/%d/bus" % info.pw_uid,
                    tool]
    return [tool]


SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]


def valid_target(value):
    value = (value or "").strip()
    if not value or value.startswith("-") or len(value) > 253:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", value))


def valid_user(value):
    return bool(re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$", value or ""))


def validate_ssh_target(target, user=""):
    if not valid_target(target):
        raise ValueError("invalid SSH target: %r" % target)
    if user and not valid_user(user):
        raise ValueError("invalid SSH user: %r" % user)


def ssh_batch(target, cmd, timeout=20):
    if target.startswith("-"):
        raise ValueError("invalid SSH target")
    return fedora_mesh.run(tool_prefix("ssh") + SSH_OPTS + [target, cmd], timeout=timeout)


def parse_neighbors(text):
    items = []
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        try:
            ipaddress.ip_address(parts[0])
        except ValueError:
            continue
        iface = ""
        mac = ""
        state = ""
        for idx, token in enumerate(parts):
            if token == "dev" and idx + 1 < len(parts):
                iface = parts[idx + 1]
            elif token == "lladdr" and idx + 1 < len(parts):
                mac = parts[idx + 1]
            elif token in ("REACHABLE", "STALE", "DELAY", "PROBE", "PERMANENT", "FAILED", "INCOMPLETE"):
                state = token
        if iface in ("nebula0", "lo") or iface.startswith(("docker", "br-", "veth", "tailscale", "wg")):
            continue
        items.append({"ip": parts[0], "iface": iface, "mac": mac, "state": state})
    return items


def local_networks():
    rc, out, err = fedora_mesh.run(["ip", "-o", "-4", "addr", "show", "scope", "global"], timeout=5)
    nets = []
    if rc != 0:
        return nets
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        iface = parts[1]
        if iface in ("nebula0", "lo") or iface.startswith(("docker", "br-", "veth", "tailscale", "wg")):
            continue
        for token in parts[3:]:
            if "/" not in token:
                continue
            try:
                iface_net = ipaddress.ip_interface(token)
            except ValueError:
                continue
            net = iface_net.network
            if net.version == 4 and net.num_addresses <= 1024:
                nets.append((iface, net))
    return nets


def port_open(ip, port=22, timeout=0.25):
    try:
        sock = socket.create_connection((ip, port), timeout=timeout)
        sock.close()
        return True
    except OSError:
        return False


def discover_hosts(node_hint=""):
    rc, out, err = fedora_mesh.run(["ip", "-4", "neigh", "show"], timeout=5)
    neighbors = parse_neighbors(out)
    by_ip = {n["ip"]: n for n in neighbors}
    candidates = set(by_ip)
    rc_own, out_own, err_own = fedora_mesh.run(["ip", "-o", "-4", "addr", "show", "scope", "global"], timeout=5)
    own_ips = set()
    for line in out_own.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1] not in ("nebula0", "lo"):
            token = parts[3].split("/")[0]
            try:
                ipaddress.ip_address(token)
                own_ips.add(token)
            except ValueError:
                pass
    candidates -= own_ips
    for iface, net in local_networks():
        for addr in net.hosts():
            if str(addr) in own_ips:
                continue
            candidates.add(str(addr))
    local_ips = set()
    for iface, net in local_networks():
        pass
    if node_hint:
        try:
            resolved = socket.gethostbyname(node_hint)
            candidates.add(resolved)
        except OSError:
            pass
    open_ips = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futures = {pool.submit(port_open, ip): ip for ip in sorted(candidates, key=lambda x: tuple(int(p) for p in x.split(".")))}
        for fut in concurrent.futures.as_completed(futures):
            ip = futures[fut]
            try:
                if fut.result():
                    open_ips.append(ip)
            except Exception:
                pass
    open_ips.sort(key=lambda x: tuple(int(p) for p in x.split(".")))
    if node_hint:
        try:
            resolved = socket.gethostbyname(node_hint)
            if resolved in open_ips:
                open_ips.remove(resolved)
                open_ips.insert(0, resolved)
        except OSError:
            pass
    return [{"ip": ip, "mac": by_ip.get(ip, {}).get("mac", ""),
             "state": by_ip.get(ip, {}).get("state", ""),
             "iface": by_ip.get(ip, {}).get("iface", "")} for ip in open_ips], neighbors


def secure_remove(path):
    path = Path(path)
    if not path.exists():
        return False
    if shutil.which("shred"):
        rc, out, err = fedora_mesh.run(["shred", "-u", str(path)], timeout=30)
        if rc == 0 and not path.exists():
            return True
    try:
        size = path.stat().st_size
        if size:
            with open(path, "r+b") as fh:
                remaining = size
                while remaining > 0:
                    chunk = os.urandom(min(65536, remaining))
                    fh.write(chunk)
                    remaining -= len(chunk)
                fh.flush()
                os.fsync(fh.fileno())
        path.unlink()
        return True
    except OSError:
        return False


def cleanup_artifacts(node_name, bundle_path, lighthouse, target, ssh_user, mesh_ip):
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$", node_name or ""):
        raise ValueError("unsafe cleanup node name: %r" % node_name)
    if target or ssh_user:
        validate_ssh_target(target or "placeholder", ssh_user)
    results = {}
    if bundle_path:
        results["local_bundle"] = "ok" if secure_remove(bundle_path) else "failed: missing or unlink error"
        alt = Path(str(bundle_path).replace(".tar.gz", ".tar.b64"))
        if alt.exists():
            results["local_b64"] = "ok" if secure_remove(alt) else "failed"
    offer_cmd = (
        "sudo -n sh -c 'rc=0; for f in /var/lib/mesh-onboard/offers/%s.tar.gz "
        "/var/lib/mesh-onboard/offers/%s.tar.b64; do "
        "if [ -e \"$f\" ]; then shred -u \"$f\" || rc=1; fi; done; [ \"$rc\" = 0 ]'"
        % (node_name, node_name)
    )
    rc, out, err = ssh_batch(lighthouse, offer_cmd, timeout=20)
    results["lighthouse_offer"] = "ok" if rc == 0 else "failed: " + ((err or out).strip()[-180:] or "rc=%d" % rc)
    remote_target = target or mesh_ip
    if remote_target:
        remote_cmd = (
            "python3 -c \"import glob,shutil; "
            "[shutil.rmtree(p, ignore_errors=True) for p in glob.glob('/tmp/opencode-onboard-%s-*')]\""
            % node_name
        )
        rc2, out2, err2 = ssh_batch("%s@%s" % (ssh_user or "owner", remote_target), remote_cmd, timeout=15)
        results["remote_temp"] = "ok" if rc2 == 0 else "failed: " + ((err2 or out2).strip()[-180:] or "rc=%d" % rc2)
    return results

def select_target(node_name, preset_ip="", preset_user=""):
    targets, neighbors = discover_hosts(node_name)
    say("Discovered SSH-reachable devices on local LAN:")
    if targets:
        for idx, host in enumerate(targets, 1):
            extra = " · ".join(x for x in (
                host.get("mac"), host.get("state"), host.get("iface")) if x)
            say("  %d) %s%s" % (idx, host["ip"], (" · " + extra) if extra else ""))
    else:
        say("  (no port-22 hosts found by the quick LAN scan)")
        if neighbors:
            say("  Recent LAN neighbors: " + ", ".join(n["ip"] for n in neighbors[:12]))
        say("  On the laptop check: hostname -I ; and ensure sshd is enabled: sudo systemctl enable --now sshd")
    default = preset_ip or (targets[0]["ip"] if len(targets) == 1 else "")
    choice = preset_ip or ask("Target laptop IP / hostname (or number from list)", default)
    if choice.isdigit() and 1 <= int(choice) <= len(targets):
        target = targets[int(choice) - 1]["ip"]
    else:
        target = choice
    while not target or not valid_target(target):
        target = ask("Target laptop IP / hostname (required, no leading dash)", "" if target else target)
    ssh_user = preset_user or ask("SSH username on target", "owner")
    while not valid_user(ssh_user):
        ssh_user = ask("Valid SSH username on target", "owner")
    return target, ssh_user


def ensure_ssh_access(target, user):
    validate_ssh_target(target, user)
    rc, out, err = ssh_batch("%s@%s" % (user, target), "true", timeout=10)
    if rc == 0:
        say("SSH access ok: %s@%s" % (user, target))
        return True
    say("SSH key access to %s@%s is not ready: %s" % (user, target, (err or out).strip().splitlines()[-1:][0] if (err or out).strip() else "failed"))
    if not ask_yes("Copy ws24 SSH key to %s@%s now? (will prompt for the laptop password)" % (user, target), True):
        say("Fix manually: ssh-copy-id %s@%s, then rerun this command." % (user, target))
        return False
    info = operator()
    key_priv = None
    for name in ("id_ed25519", "id_rsa", "id_ecdsa"):
        candidate = Path(info.pw_dir) / ".ssh" / name
        if candidate.is_file() and candidate.with_suffix(".pub").is_file():
            key_priv = candidate
            break
    if key_priv is None:
        say("No SSH key found for %s; generating ~/.ssh/id_ed25519" % info.pw_name)
        key_priv = Path(info.pw_dir) / ".ssh" / "id_ed25519"
        Path(info.pw_dir).joinpath(".ssh").mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(tool_prefix("ssh-keygen") + ["-t", "ed25519", "-N", "", "-f", str(key_priv)])
        proc.wait()
    copy_cmd = tool_prefix("ssh-copy-id") + ["-o", "StrictHostKeyChecking=accept-new",
                                              "-i", str(key_priv) + ".pub", "%s@%s" % (user, target)]
    say("run: " + " ".join(copy_cmd))
    proc = subprocess.Popen(copy_cmd)
    rc = proc.wait()
    if rc != 0:
        say("ssh-copy-id failed rc=%d; check password/sshd on the laptop and rerun." % rc)
        return False
    rc, out, err = ssh_batch("%s@%s" % (user, target), "true", timeout=10)
    if rc == 0:
        say("SSH key access ready: %s@%s" % (user, target))
        return True
    say("SSH still not ready after ssh-copy-id: %s" % ((err or out).strip()[-200:]))
    return False


def build_kit(dest_dir):
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    kit = dest_dir / "opencode-provision-kit.tar.gz"
    with tarfile.open(kit, "w:gz") as tar:
        for rel in KIT_FILES:
            path = REPO / rel
            if not path.is_file():
                raise ValueError("missing kit file: %s" % rel)
            tar.add(path, arcname="opencode-deepseek-jev/" + rel)
        docs = REPO / "docs/client-provisioning.md"
        if docs.is_file():
            tar.add(docs, arcname="opencode-deepseek-jev/docs/client-provisioning.md")
        ca = REPO / "docker/certs/ca.crt"
        if ca.is_file():
            tar.add(ca, arcname="opencode-deepseek-jev/docker/certs/ca.crt")
    return kit


def copy_to_target(kit, bundle_path, nebula_bin, target, user, remote_dir):
    rc, out, err = ssh_batch("%s@%s" % (user, target), "mkdir -p %s" % shlex.quote(remote_dir), timeout=10)
    if rc != 0:
        raise RuntimeError("remote mkdir failed: %s" % (err or out).strip()[-200:])
    scp = tool_prefix("scp") + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                                str(kit), str(bundle_path), str(nebula_bin),
                                "%s@%s:%s/" % (user, target, remote_dir)]
    say("run: " + " ".join(scp))
    proc = subprocess.Popen(scp)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError("scp payload failed rc=%d" % rc)


def provision_remote(args, node_name, mesh_ip, bundle_path):
    target, ssh_user = select_target(node_name, args.target, args.ssh_user)
    if not ensure_ssh_access(target, ssh_user):
        return 1
    remote_dir = "/tmp/opencode-onboard-%s-%d" % (node_name, int(time.time()))
    tmp = tempfile.mkdtemp(prefix="onboard-kit.")
    try:
        info = operator()
        os.chmod(tmp, 0o755)
        if os.geteuid() == 0:
            os.chown(tmp, info.pw_uid, info.pw_gid)
        kit = build_kit(tmp)
        if os.geteuid() == 0:
            os.chown(kit, info.pw_uid, info.pw_gid)
        os.chmod(kit, 0o600)
        copy_to_target(kit, bundle_path, args.nebula_bin, target, ssh_user, remote_dir)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    persistent_root = "/opt/opencode-deepseek-jev"
    remote_script = "%s/scripts/maintenance/provision-fedora-client.py" % persistent_root
    remote_bundle = "%s/%s" % (remote_dir, Path(bundle_path).name)
    remote_nebula = "%s/nebula" % remote_dir
    cmd = (
        "sudo mkdir -p %s && sudo tar -xzf %s/opencode-provision-kit.tar.gz -C /opt && "
        "sudo python3 %s --node-name %s --mesh-ip %s --bundle %s "
        "--nebula-bin %s --skip-wifi"
        % (shlex.quote(persistent_root), shlex.quote(remote_dir), shlex.quote(remote_script),
           shlex.quote(node_name), shlex.quote(mesh_ip), shlex.quote(remote_bundle),
           shlex.quote(remote_nebula))
    )
    say("Provisioning %s@%s over SSH (sudo may prompt on the laptop)..." % (ssh_user, target))
    ssh_cmd = tool_prefix("ssh") + ["-t", "-o", "ConnectTimeout=8", "%s@%s" % (ssh_user, target), cmd]
    proc = subprocess.Popen(ssh_cmd)
    rc = proc.wait()
    if rc != 0:
        say("FAIL remote provisioning rc=%d; output above shows the failing step." % rc)
        return 1
    time.sleep(1)
    ping_rc, ping_out, ping_err = fedora_mesh.run(["ping", "-c", "1", "-W", "2", mesh_ip], timeout=5)
    if ping_rc != 0:
        say("WARN newly joined node %s did not answer ping from ws24 yet." % mesh_ip)
    else:
        say("Verified: %s answers ping." % mesh_ip)
    ssh_rc, ssh_out, ssh_err = ssh_batch("%s@%s" % (ssh_user, mesh_ip), "hostname", timeout=8)
    if ssh_rc == 0:
        say("Verified: ssh %s@%s -> %s" % (ssh_user, mesh_ip, ssh_out.strip()))
    else:
        say("WARN ssh over mesh to %s@%s not ready: %s" % (
            ssh_user, mesh_ip, (ssh_err or ssh_out).strip()[-160:]))
    if getattr(args, "keep_bundle", False):
        say("joined %s (%s). Bundle retained (--keep-bundle): %s" % (node_name, mesh_ip, bundle_path))
    else:
        cleaned = cleanup_artifacts(node_name, bundle_path, args.lighthouse, target, ssh_user, mesh_ip)
        say("joined %s (%s). cleanup: %s" % (
            node_name, mesh_ip,
            " ".join("%s=%s" % (k, v) for k, v in cleaned.items())))
    return 0


def trust_ca_remote(target, ssh_user, ca_path):
    validate_ssh_target(target, ssh_user)
    ca = Path(ca_path) if ca_path else REPO / "docker/certs/ca.crt"
    if not ca.is_file():
        say("FAIL CA certificate not found: %s" % ca)
        return 1
    remote_ca = "/tmp/opencode-local-ca.crt"
    scp = tool_prefix("scp") + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                                str(ca), "%s@%s:%s" % (ssh_user, target, remote_ca)]
    proc = subprocess.Popen(scp)
    if proc.wait() != 0:
        say("FAIL scp CA to %s@%s" % (ssh_user, target))
        return 1
    cmd = (
        "sudo install -m 644 %s /etc/pki/ca-trust/source/anchors/opencode-local-ca.crt && "
        "sudo update-ca-trust extract && mkdir -p ~/.pki/nssdb && "
        "( [ -f ~/.pki/nssdb/cert9.db ] || certutil -N -d sql:$HOME/.pki/nssdb --empty-password ) && "
        "certutil -A -d sql:$HOME/.pki/nssdb -t 'C,,' -n opencode-local-ca -i %s && "
        "for prof in \"$HOME\"/.mozilla/firefox/*.default*; do "
        "[ -d \"$prof\" ] && certutil -A -d \"sql:$prof\" -t 'C,,' -n opencode-local-ca -i %s; done; true"
        % (remote_ca, remote_ca, remote_ca)
    )
    say("Installing dashboard CA trust on %s@%s (sudo may prompt)..." % (ssh_user, target))
    ssh_cmd = tool_prefix("ssh") + ["-t", "-o", "ConnectTimeout=8", "%s@%s" % (ssh_user, target), cmd]
    proc = subprocess.Popen(ssh_cmd)
    if proc.wait() != 0:
        say("FAIL remote CA trust failed")
        return 1
    say("CA trusted on %s. Relaunch the browser/Chrome and open https://10.100.0.24:5099/app/" % target)
    return 0


def fix_wifi_drivers_remote(target, ssh_user):
    validate_ssh_target(target, ssh_user)
    cmd = (
        "if lspci -nnk | grep -q '14e4:4365'; then "
        "sudo dnf install -y akmod-wl && sudo akmods --force; "
        "sudo modprobe wl; fi; nmcli -t -f DEVICE,TYPE,STATE device status"
    )
    say("Installing Broadcom wl driver on %s@%s (sudo may prompt)..." % (ssh_user, target))
    ssh_cmd = tool_prefix("ssh") + ["-t", "-o", "ConnectTimeout=8", "%s@%s" % (ssh_user, target), cmd]
    proc = subprocess.Popen(ssh_cmd)
    rc = proc.wait()
    if rc != 0:
        say("WARN driver repair rc=%d (deadline or reboot may be required)" % rc)
    return rc


def remote_wifi_devices(target, ssh_user):
    validate_ssh_target(target, ssh_user)
    rc, out, err = ssh_batch("%s@%s" % (ssh_user, target),
                             "nmcli -t -f DEVICE,TYPE device status", timeout=15)
    if rc != 0:
        return []
    devices = []
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[1].strip() == "wifi":
            devices.append(parts[0].strip())
    return devices


def remote_wl_bound(target, ssh_user):
    validate_ssh_target(target, ssh_user)
    rc, out, err = ssh_batch("%s@%s" % (ssh_user, target), "lspci -nnk", timeout=15)
    if rc != 0:
        return False
    lines = out.splitlines()
    say("checking Broadcom driver binding status=inspecting")
    for idx, line in enumerate(lines):
        if "14e4:4365" in line:
            block = "\n".join(lines[idx:idx + 6])
            return "Kernel driver in use: wl" in block
    return False


def reboot_and_wait(target, ssh_user, timeout=240):
    validate_ssh_target(target, ssh_user)
    say("Rebooting %s@%s now; will reconnect automatically..." % (ssh_user, target))
    cmd = tool_prefix("ssh") + ["-t", "-o", "ConnectTimeout=8",
                                "%s@%s" % (ssh_user, target), "sudo systemctl reboot"]
    subprocess.Popen(cmd).wait()
    time.sleep(3)
    deadline = time.time() + timeout
    while time.time() < deadline:
        rc, out, err = ssh_batch("%s@%s" % (ssh_user, target), "true", timeout=5)
        if rc == 0:
            say("target SSH is back online status=ready")
            time.sleep(2)
            return True
        say("waiting for target SSH after reboot status=pending")
        time.sleep(5)
    say("FAIL: target SSH did not return within %ds after reboot" % timeout)
    return False


def update_remote_client(args, target, ssh_user):
    validate_ssh_target(target, ssh_user)
    if not ensure_ssh_access(target, ssh_user):
        return 1
    remote_dir = "/tmp/opencode-update-%d" % int(time.time())
    persistent_root = "/opt/opencode-deepseek-jev"
    tmp = tempfile.mkdtemp(prefix="onboard-kit.")
    try:
        info = operator()
        os.chmod(tmp, 0o755)
        if os.geteuid() == 0:
            os.chown(tmp, info.pw_uid, info.pw_gid)
        kit = build_kit(tmp)
        if os.geteuid() == 0:
            os.chown(kit, info.pw_uid, info.pw_gid)
        os.chmod(kit, 0o600)
        rc, out, err = ssh_batch("%s@%s" % (ssh_user, target), "mkdir -p %s" % shlex.quote(remote_dir), timeout=10)
        if rc != 0:
            raise RuntimeError("remote mkdir failed: %s" % ((err or out).strip()[-160:]))
        scp = tool_prefix("scp") + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                                    str(kit), "%s@%s:%s/" % (ssh_user, target, remote_dir)]
        if subprocess.Popen(scp).wait() != 0:
            raise RuntimeError("scp kit failed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    remote_script = "%s/scripts/maintenance/provision-fedora-client.py" % persistent_root
    cmd = (
        "sudo mkdir -p %s && sudo tar -xzf %s/opencode-provision-kit.tar.gz -C /opt && "
        "sudo python3 %s --skip-mesh --skip-wifi --skip-wifi-drivers --skip-packages "
        "--skip-ca --node-name client --mesh-ip 10.100.0.254"
        % (shlex.quote(persistent_root), shlex.quote(remote_dir), shlex.quote(remote_script))
    )
    say("Updating /opt kit and agents on %s@%s..." % (ssh_user, target))
    ssh_cmd = tool_prefix("ssh") + ["-t", "-o", "ConnectTimeout=8", "%s@%s" % (ssh_user, target), cmd]
    rc = subprocess.Popen(ssh_cmd).wait()
    if rc != 0:
        say("FAIL update-client rc=%d" % rc)
    elif ssh_batch("%s@%s" % (ssh_user, target), "rm -f %s" % shlex.quote(remote_dir + "/opencode-provision-kit.tar.gz"), timeout=10)[0] != 0:
        say("WARN could not remove remote update kit")
    return rc


def guide_and_provision(args, node_name, mesh_ip, bundle_path):
    if not args.nebula_bin or not Path(args.nebula_bin).is_file():
        say("FAIL nebula binary not found for transfer: %s" % args.nebula_bin)
        return 1
    return provision_remote(args, node_name, mesh_ip, bundle_path)
