#!/usr/bin/env python3
"""onboard-client.py — interactive one-command Fedora mesh onboarding wizard.

Run from this repo clone on either side:

  sudo ./scripts/onboard-client.py

It detects whether you are on the Lighthouse or can SSH to it, guides you
through node name and mesh-IP choice (showing reserved/used addresses), mints
the bundle in this clone without needing a separate mesh repo, and prints the
one command to run on the new laptop. On a new laptop, choose "Join this
laptop" and the wizard discovers the bundle offer, prompts for the Wi-Fi PSK
file, then runs provision-fedora-client.py with no manual flags.

Flags for automation: --role auto|lighthouse|client, --node-name, --mesh-ip,
--groups, --bundle, --wifi-psk-file, --skip-wifi, --lighthouse USER@HOST,
--dry-run, --self-test.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts/maintenance"))
import fedora_mesh
import device_transfer

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]


def say(msg):
    print("[onboard] " + msg, flush=True)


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


def operator_home():
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        try:
            import pwd
            return Path(pwd.getpwnam(user).pw_dir), pwd.getpwnam(user)
        except KeyError:
            pass
    return Path.home(), None


def ssh_prefix():
    sudo_user = os.environ.get("SUDO_USER")
    if os.geteuid() == 0 and sudo_user and sudo_user != "root":
        runuser = shutil.which("runuser")
        if runuser:
            return [runuser, "-u", sudo_user, "--", "env", "HOME=/home/%s" % sudo_user, "ssh"]
    return ["ssh"]


def ssh_run(target, remote_cmd, timeout=10, stdin_data=None):
    argv = ssh_prefix() + SSH_OPTS + [target, remote_cmd]
    return fedora_mesh.run(argv, timeout=timeout, stdin_data=stdin_data)


def ssh_probe(target):
    rc, out, err = ssh_run(target, "sudo -n true", timeout=10)
    if rc == 0:
        return True, "ok (as %s)" % (os.environ.get("SUDO_USER") or os.environ.get("USER") or "current user")
    detail = (err or out).strip().splitlines()
    reason = detail[-1] if detail else "rc=%d" % rc
    return False, reason[:180]


def ssh_ok(target):
    return ssh_probe(target)[0]


def local_context():
    return {
        "host": os.uname().nodename,
        "mesh_ip": fedora_mesh.detect_iface_ip("nebula0") or "none",
        "lighthouse_ca": local_lighthouse(),
    }

def local_lighthouse():
    return (Path("/etc/nebula/ca.key").is_file()
            and Path("/etc/nebula/ca.crt").is_file()
            and shutil.which("nebula-cert") is not None)


def existing_offer_ips_local():
    used = set()
    root = Path("/var/lib/mesh-onboard/offers")
    if root.is_dir():
        for tar_path in sorted(root.glob("*.tar.gz")):
            try:
                used.add(fedora_mesh.read_bundle(tar_path).get("NODE_IP", "").split("/")[0])
            except (OSError, ValueError, tarfile.TarError):
                pass
    return {ip for ip in used if ip}


def existing_offer_ips_remote(target):
    cmd = "sudo -n sh -c 'for f in /var/lib/mesh-onboard/offers/*.tar.gz; do tar -xOzf \"$f\" offer.env || true; done'"
    rc, out, err = ssh_run(target, cmd, timeout=20)
    used = set()
    for line in out.splitlines():
        if line.startswith("NODE_IP="):
            used.add(line.split("=", 1)[1].split("/")[0].strip())
    return {ip for ip in used if ip}

def suggest_ip(used):
    if "10.100.0.25" not in used:
        return "10.100.0.25"
    for last in range(25, 255):
        candidate = "10.100.0.%d" % last
        if candidate not in used and candidate not in fedora_mesh.RESERVED_IPS:
            return candidate
    return fedora_mesh.next_free_ip(used)


def ping_responds(ip):
    rc, out, err = fedora_mesh.run(["ping", "-c", "1", "-W", "1", ip], timeout=3)
    return rc == 0


def ssh_mint(target, node_name, mesh_ip, groups):
    source = Path(fedora_mesh.__file__).read_bytes()
    remote_argv = ssh_prefix() + SSH_OPTS + [
        target,
        "sudo -n python3 - --mint-local --node-name %s --mesh-ip %s --groups %s --out-dir /var/lib/mesh-onboard/offers" % (node_name, mesh_ip, groups),
    ]
    proc = subprocess.Popen(remote_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = proc.communicate(source, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("remote mint failed: %s" % ((err or out).decode("utf-8", "replace").strip()[-300:]))
    lines = [line for line in out.decode("utf-8", "replace").splitlines() if line.strip()]
    info = json.loads(lines[-1])
    remote_bundle = info["bundle"]
    proc2 = subprocess.Popen(ssh_prefix() + SSH_OPTS + [target, "sudo -n cat %s" % remote_bundle],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    data, err2 = proc2.communicate(timeout=60)
    if proc2.returncode != 0:
        raise RuntimeError("remote bundle copy failed: %s" % err2.decode("utf-8", "replace").strip()[-200:])
    info["bundle_bytes"] = data
    return info


def deliver_bundle(info, node_name):
    home, passwd = operator_home()
    if info.get("bundle_bytes") is not None:
        dest = home / (node_name + ".tar.gz")
        dest.write_bytes(info["bundle_bytes"])
    else:
        src = Path(info["bundle"])
        dest = home / (node_name + ".tar.gz")
        shutil.copyfile(src, dest)
    os.chmod(dest, 0o600)
    if passwd is not None and os.geteuid() == 0:
        try:
            os.chown(dest, passwd.pw_uid, passwd.pw_gid)
        except OSError:
            pass
    return dest


def mint_flow(args, remote):
    target = args.lighthouse or "10.100.0.1"
    used = set(fedora_mesh.RESERVED_IPS)
    if remote:
        used |= existing_offer_ips_remote(target)
    else:
        used |= existing_offer_ips_local()
    say("Known/used mesh IPs: " + ", ".join(sorted(used)) if used else "No known mesh IPs")
    node_name = args.node_name or ""
    while not node_name or not __import__("re").match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$", node_name):
        node_name = ask("New node name", node_name or "laptop-new")
    default_ip = args.mesh_ip or suggest_ip(used)
    mesh_ip = args.mesh_ip or ""
    while True:
        if not mesh_ip:
            mesh_ip = ask("New node mesh IP", default_ip).strip()
        ok, why = fedora_mesh.valid_mesh_ip(mesh_ip)
        if not ok:
            say("invalid: %s" % why)
            mesh_ip = ""
            continue
        if mesh_ip in used:
            say("%s is already reserved/used; pick another." % mesh_ip)
            if args.mesh_ip:
                return 1
            mesh_ip = ""
            continue
        if not remote and ping_responds(mesh_ip):
            say("%s already responds to ping; choose another address." % mesh_ip)
            mesh_ip = ""
            continue
        break
    groups = args.groups or ask("Node groups", "agents,telemetry")
    say("Plan: node=%s mesh_ip=%s groups=%s via=%s" % (
        node_name, mesh_ip, groups, "local Lighthouse" if not remote else "ssh " + target))
    if not args.non_interactive and not ask_yes("Create onboarding bundle now?", True):
        return 0
    if args.dry_run:
        say("dry-run: would mint %s for %s via %s" % (mesh_ip, node_name, "local" if not remote else target))
        return 0
    try:
        if remote:
            info = ssh_mint(target, node_name, mesh_ip, groups)
        else:
            info = fedora_mesh.mint_bundle_local(node_name, mesh_ip, groups)
    except Exception as exc:  # noqa: BLE001
        say("FAIL mint: %s" % exc)
        return 1
    dest = deliver_bundle(info, node_name)
    say("bundle ready: %s (mode 0600, contains private key)" % dest)
    if not args.no_auto_provision and (args.target or not args.non_interactive):
        proceed = bool(args.target) or ask_yes("Find %s on the network and provision it now?" % node_name, True)
        if proceed:
            try:
                rc = device_transfer.guide_and_provision(args, node_name, mesh_ip, dest)
            except Exception as exc:  # noqa: BLE001
                say("FAIL device transfer: %s" % exc)
                rc = 1
            return rc
    say("next: copy it to %s, then on that laptop run:" % node_name)
    say("  scp %s %s:/tmp/%s.tar.gz" % (dest, "owner@<laptop-ip>", node_name))
    say("  sudo ./scripts/onboard-client.py --role client --bundle /tmp/%s.tar.gz" % node_name)
    say("after join: shred -u %s locally and remove the lighthouse offer" % dest)
    return 0


def find_bundle(default=""):
    if default and Path(default).is_file():
        return default
    home, _ = operator_home()
    for pattern in ("laptop-*.tar.gz", "*.tar.gz"):
        matches = sorted(home.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        matches += sorted(Path.cwd().glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            return str(matches[0])
    return ""


def client_flow(args):
    bundle = args.bundle or find_bundle(args.bundle)
    while not bundle or not Path(bundle).is_file():
        bundle = ask("Onboarding bundle path", bundle or "")
        if not bundle:
            say("FAIL: bundle path required")
            return 2
    try:
        offer = fedora_mesh.read_bundle(bundle)
    except Exception as exc:  # noqa: BLE001
        say("FAIL bundle: %s" % exc)
        return 1
    node_name = offer.get("NODE_NAME", args.node_name or "client")
    node_ip = offer.get("NODE_IP", args.mesh_ip or "")
    say("Bundle offer: node=%s mesh_ip=%s lighthouse=%s" % (
        node_name, node_ip, offer.get("LIGHTHOUSE_MESH")))
    psk = args.wifi_psk_file or ""
    skip_wifi = args.skip_wifi
    if not skip_wifi and not psk:
        if not args.non_interactive:
            psk = ask("Wi-Fi PSK file path (leave blank if already connected / skip Wi-Fi)", "")
        if not psk:
            skip_wifi = True
    if not args.non_interactive and not ask_yes("Join and provision this laptop now?", True):
        return 0
    cmd = [
        sys.executable, str(REPO / "scripts/maintenance/provision-fedora-client.py"),
        "--node-name", node_name, "--mesh-ip", node_ip,
        "--bundle", bundle,
    ]
    if args.nebula_bin and Path(args.nebula_bin).is_file():
        cmd.extend(["--nebula-bin", args.nebula_bin])
    if skip_wifi:
        cmd.append("--skip-wifi")
    else:
        cmd.extend(["--wifi-psk-file", psk])
    if args.dry_run:
        cmd.append("--dry-run")
    say("run: " + " ".join(cmd))
    proc = subprocess.Popen(cmd)
    return proc.wait()


def existing_bundle_flow(args):
    bundle = args.provision_bundle or args.bundle
    if not bundle:
        home, _ = operator_home()
        candidates = sorted(list(home.glob("*.tar.gz")) + list(Path.cwd().glob("*.tar.gz")),
                            key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            say("Existing bundles found: " + ", ".join(str(p) for p in candidates[:8]))
        bundle = ask("Bundle path to provision", str(candidates[0]) if candidates else "")
    while not bundle or not Path(bundle).is_file():
        bundle = ask("Bundle path to provision", bundle or "")
        if not bundle:
            say("FAIL: bundle path required")
            return 2
    try:
        offer = fedora_mesh.read_bundle(bundle)
    except Exception as exc:  # noqa: BLE001
        say("FAIL bundle: %s" % exc)
        return 1
    node_name = offer.get("NODE_NAME", "client")
    mesh_ip = offer.get("NODE_IP", "").split("/")[0]
    say("Bundle: %s · node=%s · mesh_ip=%s · lighthouse=%s" % (
        bundle, node_name, mesh_ip, offer.get("LIGHTHOUSE_MESH")))
    if not args.nebula_bin or not Path(args.nebula_bin).is_file():
        say("FAIL: nebula binary not found for transfer: %s (pass --nebula-bin)" % args.nebula_bin)
        return 1
    try:
        return device_transfer.guide_and_provision(args, node_name, mesh_ip, bundle)
    except Exception as exc:  # noqa: BLE001
        say("FAIL device transfer: %s" % exc)
        return 1


def cleanup_flow(args):
    bundle = args.cleanup_bundle
    node_name = args.cleanup_node
    mesh_ip = args.mesh_ip.split("/")[0] if args.mesh_ip else ""
    if bundle:
        if not Path(bundle).is_file():
            say("FAIL cleanup bundle not found: %s" % bundle)
            return 1
        try:
            offer = fedora_mesh.read_bundle(bundle)
        except Exception as exc:  # noqa: BLE001
            say("FAIL read bundle before cleanup: %s" % exc)
            return 1
        node_name = offer.get("NODE_NAME", node_name)
        mesh_ip = offer.get("NODE_IP", mesh_ip).split("/")[0]
    if not node_name:
        say("FAIL provide --cleanup-bundle or --cleanup-node")
        return 2
    target = args.target or mesh_ip
    ssh_user = args.ssh_user or "owner"
    try:
        result = device_transfer.cleanup_artifacts(
            node_name, bundle or "", args.lighthouse, target, ssh_user, mesh_ip)
    except Exception as exc:  # noqa: BLE001
        say("FAIL cleanup: %s" % exc)
        return 1
    for key, value in result.items():
        say("cleanup %s %s=%s" % (node_name, key, value))
    return 0 if all(v == "ok" for v in result.values()) else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("suggest .25", suggest_ip(set()) == "10.100.0.25")
    check("suggest .26", suggest_ip({"10.100.0.25"}) == "10.100.0.26")
    check("suggest skips reserved", suggest_ip({"10.100.0.25", "10.100.0.26"}) == "10.100.0.27")
    check("valid ip", fedora_mesh.valid_mesh_ip("10.100.0.25")[0])
    check("reserved rejected", not fedora_mesh.valid_mesh_ip("10.100.0.24")[0])
    with tempfile.TemporaryDirectory(prefix="onboard-selftest.") as tmp:
        tgz = Path(tmp) / "test.tar.gz"
        offer = "NODE_NAME=test\nNODE_IP=10.100.0.25/24\nLIGHTHOUSE_MESH=10.100.0.1\n"
        offer_path = Path(tmp) / "offer.env"
        offer_path.write_text(offer, encoding="utf-8")
        for name in ("ca.crt", "host.crt", "host.key"):
            (Path(tmp) / name).write_text("x", encoding="utf-8")
        with tarfile.open(tgz, "w:gz") as tar:
            for name in ("ca.crt", "host.crt", "host.key", "offer.env"):
                tar.add(Path(tmp) / name, arcname=name)
        data = fedora_mesh.read_bundle(tgz)
        check("bundle parse", data.get("NODE_IP") == "10.100.0.25/24")
        scratch = Path(tmp) / "wipe-test"
        scratch.write_text("secret", encoding="utf-8")
        check("secure remove", device_transfer.secure_remove(scratch) and not scratch.exists())
    parsed = device_transfer.parse_neighbors("192.168.4.50 dev wlp5s0 lladdr aa:bb:cc:dd:ee:ff REACHABLE\n10.100.0.1 dev nebula0 lladdr 00:00:00:00:00:00 REACHABLE\n")
    check("neighbor parse filters nebula", len(parsed) == 1 and parsed[0]["ip"] == "192.168.4.50")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description="Interactive Fedora mesh onboarding wizard")
    ap.add_argument("--role", choices=("auto", "lighthouse", "client"), default="auto")
    ap.add_argument("--node-name", default="")
    ap.add_argument("--mesh-ip", default="")
    ap.add_argument("--groups", default="")
    ap.add_argument("--bundle", default="")
    ap.add_argument("--provision-bundle", default="", help="find/provision a laptop using an existing minted bundle")
    ap.add_argument("--cleanup-bundle", default="", help="securely wipe a minted bundle + lighthouse offer + remote temp files")
    ap.add_argument("--cleanup-node", default="", help="cleanup Lighthouse offer/remote temp for a node by name when local bundle is gone")
    ap.add_argument("--trust-ca", action="store_true", help="install dashboard CA trust on --target and exit")
    ap.add_argument("--fix-wifi-drivers", action="store_true", help="install missing Broadcom wl driver on --target")
    ap.add_argument("--update-client", action="store_true", help="sync /opt kit and reinstall agents on --target")
    ap.add_argument("--repair-client", action="store_true", help="fix missing wifi drivers then sync kit/agents on --target")
    ap.add_argument("--keep-bundle", action="store_true", help="do not auto-clean after successful provisioning")
    ap.add_argument("--wifi-psk-file", default="")
    ap.add_argument("--skip-wifi", action="store_true")
    ap.add_argument("--lighthouse", default=os.environ.get("ONBOARD_LIGHTHOUSE", "10.100.0.1"))
    ap.add_argument("--target", default="", help="target laptop IP/hostname; triggers automatic device transfer/provision")
    ap.add_argument("--ssh-user", default="", help="SSH user on the target laptop (default prompt owner)")
    ap.add_argument("--nebula-bin", default="/usr/local/bin/nebula", help="nebula binary to copy to the new laptop")
    ap.add_argument("--no-auto-provision", action="store_true", help="mint bundle only; do not find/provision device")
    ap.add_argument("--non-interactive", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.trust_ca:
        if not args.target:
            say("FAIL --trust-ca requires --target <ip-or-host>")
            return 2
        return device_transfer.trust_ca_remote(args.target, args.ssh_user or "owner", "")
    if args.fix_wifi_drivers or args.update_client or args.repair_client:
        if not args.target:
            say("FAIL --fix-wifi-drivers/--update-client/--repair-client requires --target <ip-or-host>")
            return 2
        target = args.target
        ssh_user = args.ssh_user or "owner"
        device_transfer.validate_ssh_target(target, ssh_user)
        if args.fix_wifi_drivers or args.repair_client:
            if device_transfer.fix_wifi_drivers_remote(target, ssh_user) != 0:
                say("WARN wifi driver command returned non-zero; checking actual radio state")
            if args.repair_client:
                devices = device_transfer.remote_wifi_devices(target, ssh_user)
                wl_bound = device_transfer.remote_wl_bound(target, ssh_user)
                say("wifi after driver install: wl_bound=%s devices=%s" % (wl_bound, ",".join(devices) or "none"))
                if not wl_bound or len(devices) < 2:
                    if not device_transfer.ask_yes(
                            "Broadcom wl is not active yet; reboot %s now and continue provisioning automatically?" % target, True):
                        say("FAIL repair paused before reboot; rerun --repair-client when ready (no manual steps required after reboot).")
                        return 1
                    if not device_transfer.reboot_and_wait(target, ssh_user):
                        return 1
                    devices = device_transfer.remote_wifi_devices(target, ssh_user)
                    wl_bound = device_transfer.remote_wl_bound(target, ssh_user)
                    say("wifi after reboot: wl_bound=%s devices=%s" % (wl_bound, ",".join(devices) or "none"))
        if args.update_client or args.repair_client:
            rc = device_transfer.update_remote_client(args, target, ssh_user)
            if args.repair_client:
                devices = device_transfer.remote_wifi_devices(target, ssh_user)
                wl_bound = device_transfer.remote_wl_bound(target, ssh_user)
                say("repair verify: wl_bound=%s wifi_devices=%s" % (wl_bound, ",".join(devices) or "none"))
                if rc == 0 and (not wl_bound or len(devices) < 2):
                    say("WARN repair finished but second radio is still not present; inspect dnf/akmods output above")
            return rc
        return 0
    if args.cleanup_bundle or args.cleanup_node:
        return cleanup_flow(args)
    if args.provision_bundle:
        return existing_bundle_flow(args)
    role = args.role
    ctx = local_context()
    ctx["ssh_target"] = args.lighthouse
    ctx["ssh_ok"] = False
    ctx["ssh_detail"] = "not checked"
    if role == "auto":
        if ctx["lighthouse_ca"]:
            role = "lighthouse"
        elif args.bundle:
            role = "client"
        else:
            remote, ssh_detail = ssh_probe(args.lighthouse)
            ctx["ssh_ok"], ctx["ssh_detail"] = remote, ssh_detail
            if sys.stdin.isatty() and not args.non_interactive:
                say("Onboarding wizard from %s" % REPO)
                say("Detected host: %s" % ctx["host"])
                say("Detected local nebula0 IP: %s" % ctx["mesh_ip"])
                say("Local Lighthouse CA key (/etc/nebula/ca.key): %s" % ("present" if ctx["lighthouse_ca"] else "absent"))
                say("SSH Lighthouse %s (as %s): %s" % (
                    args.lighthouse, os.environ.get("SUDO_USER") or os.environ.get("USER") or "current user",
                    ssh_detail))
                say("  1) Mint a new client bundle%s" % (" via ssh " + args.lighthouse if remote else " (needs local Lighthouse or working SSH)"))
                say("  2) Join and provision this laptop from an existing bundle")
                say("  3) Find and provision another laptop from an existing bundle")
                choice = ask("Choose mode", "1" if remote else "2")
                if choice == "3":
                    return existing_bundle_flow(args)
                role = "lighthouse" if choice == "1" else "client"
            elif remote:
                role = "lighthouse"
            else:
                role = "client"
    say("Role: %s · host=%s · nebula0=%s · lighthouse=%s" % (
        role, ctx["host"], ctx["mesh_ip"],
        ("local CA" if ctx["lighthouse_ca"] else "%s (%s)" % (args.lighthouse, "ok" if ctx["ssh_ok"] else ctx["ssh_detail"]))))
    if role == "lighthouse":
        if local_lighthouse():
            return mint_flow(args, remote=False)
        target = args.lighthouse or "10.100.0.1"
        if not ssh_ok(target):
            say("FAIL: not a Lighthouse locally and cannot run sudo over ssh to %s" % target)
            return 2
        return mint_flow(args, remote=True)
    return client_flow(args)


if __name__ == "__main__":
    sys.exit(main())
