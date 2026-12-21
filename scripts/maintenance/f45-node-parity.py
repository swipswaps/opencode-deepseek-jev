#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""f45-node-parity.py — restore ws24 Fedora 45 node parity from the rollback disk.

The fresh Fedora 45 install only carries OpenCode and the two recovery services.
The Fedora 43 rollback disk (/dev/sdb3) still holds the working packages,
configuration, and service state for the mesh/remote-access layer:

  * sshd      (installed but disabled on F45)
  * earlyoom  (memory safeguard missing on F45)
  * nebula    (missing package/config; provides 10.100.0.24/nebula0)
  * tailscale (missing package/state; provides tailscale0)
  * rustdesk  (missing package/config; direct access on mesh tcp/21120)
  * root kernel capture unit (missing; user capture is active)
  * owner ~/.ssh keys/config (missing; fleet audit SSH to peers fails)

--apply is ws24-only: it requires the /dev/sdb3 rollback disk. For peer nodes
use scripts/remote-run.sh --host HOST --script PATH (and node-diag.sh/node-fix.sh
on Lighthouse). --plan is read-only and prints the current inventory plus
planned actions.
--apply requires root, mounts /dev/sdb3 read-only, installs/restores only what
is missing, enables/starts services, and verifies. It is idempotent: correct
components are skipped. The rollback disk is never modified.

Usage:
  python3 scripts/maintenance/f45-node-parity.py --plan
  sudo python3 scripts/maintenance/f45-node-parity.py --apply
  python3 scripts/maintenance/f45-node-parity.py --self-test
"""

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STATE_PATH = Path("/mnt/nvme/syswatch/f45-node-parity.json")
FALLBACK_STATE = Path("/var/lib/syswatch/f45-node-parity.json")
ROLLBACK_DEV = Path("/dev/sdb3")
ROLLBACK_ROOT = Path("/mnt/f43-ro")
ROLLBACK_HOME = Path("/mnt/f43-home")
MESH_IP = "10.100.0.24"
CAPTURE_UNIT = Path("/etc/systemd/system/ws24-kernel-capture.service")
NEBULA_DROPIN = Path("/etc/systemd/system/nebula.service.d/10-config-file.conf")
NEBULA_DROPIN_TEXT = "[Service]\nExecStart=\nExecStart=/usr/bin/nebula -config /etc/nebula/config.yml\n"
RUSTDESK_OWNER_CONFIG = Path("/home/owner/.config/rustdesk/RustDesk2.toml")
RUSTDESK_MESH = REPO / "scripts/maintenance/rustdesk-mesh.py"
RUSTDESK_PORT = 21120
OWNER_SSH = Path("/home/owner/.ssh")
SSH_IDENTITIES = ("id_ed25519", "id_rsa", "id_ecdsa")
N8N_UNIT = Path("/home/owner/.config/systemd/user/n8n-metrics.service")
AUTOSTART_DIR = Path("/home/owner/.config/autostart")

COMPONENTS = {
    "sshd": {
        "package": "openssh-server",
        "binaries": ["/usr/bin/sshd"],
        "unit": "sshd.service",
        "config": "/etc/ssh/sshd_config",
    },
    "earlyoom": {
        "package": "earlyoom",
        "binaries": ["/usr/bin/earlyoom"],
        "unit": "earlyoom.service",
        "config": "/etc/default/earlyoom",
    },
    "nebula": {
        "package": "nebula",
        "binaries": ["/usr/bin/nebula"],
        "unit": "nebula.service",
        "config": "/etc/nebula/config.yml",
    },
    "tailscale": {
        "package": "tailscale",
        "binaries": ["/usr/bin/tailscale", "/usr/sbin/tailscaled"],
        "unit": "tailscaled.service",
        "config": "/var/lib/tailscale/tailscaled.state",
    },
    "rustdesk": {
        "package": "rustdesk",
        "binaries": ["/usr/bin/rustdesk"],
        "unit": "rustdesk.service",
        "config": "/home/owner/.config/rustdesk/RustDesk2.toml",
    },
}

RESTORE_TREES = {
    "nebula": [("etc/nebula", "/etc/nebula")],
    "tailscale": [("var/lib/tailscale", "/var/lib/tailscale")],
    "rustdesk": [("root/.config/rustdesk", "/root/.config/rustdesk")],
}
RESTORE_HOME_TREES = {
    "rustdesk": [("owner/.config/rustdesk", "/home/owner/.config/rustdesk")],
}
RESTORE_FILES = {
    "earlyoom": [("etc/default/earlyoom", "/etc/default/earlyoom")],
}


def say(msg):
    print("[f45-node-parity] " + msg, flush=True)


def run(argv, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def rpm_installed(pkg):
    rc, _, _ = run(["rpm", "-q", pkg], timeout=8)
    return rc == 0


def unit_load_state(unit):
    rc, out, _ = run(["systemctl", "show", "-p", "LoadState", "--value", unit], timeout=8)
    return out.strip() if rc == 0 and out.strip() else "not-found"


def unit_state(unit):
    rc_a, out_a, _ = run(["systemctl", "is-active", unit], timeout=8)
    rc_e, out_e, _ = run(["systemctl", "is-enabled", unit], timeout=8)
    return {
        "active": out_a.strip() if out_a.strip() else ("active" if rc_a == 0 else "inactive"),
        "enabled": out_e.strip() if out_e.strip() else ("enabled" if rc_e == 0 else "disabled"),
        "load": unit_load_state(unit),
    }


def ip_has_mesh():
    rc, out, _ = run(["ip", "-4", "-brief", "addr"], timeout=6)
    return rc == 0 and MESH_IP in out


def iface_present(name):
    rc, out, _ = run(["ip", "-4", "-brief", "addr", "show", name], timeout=6)
    return rc == 0 and bool(out.strip())


def active_zones():
    rc, out, _ = run(["firewall-cmd", "--get-active-zones"], timeout=8)
    if rc != 0:
        return []
    zones = []
    for line in out.splitlines():
        line = line.strip()
        if line and not line.startswith("interfaces:"):
            zones.append(line.split()[0])
    return zones


def container_names():
    rc, out, _ = run(["docker", "ps", "--format", "{{.Names}}"], timeout=8)
    return sorted(x.strip() for x in out.splitlines() if x.strip()) if rc == 0 else []


def is_mounted(target):
    rc, out, _ = run(["findmnt", "-no", "TARGET", str(target)], timeout=6)
    return rc == 0 and out.strip() == str(target)


def ss_has_port(text, port):
    needle = ":%d " % int(port)
    return any(needle in line for line in text.splitlines())


def port_listening(port):
    rc, out, _ = run(["ss", "-ltn"], timeout=6)
    return rc == 0 and ss_has_port(out, port)


def rustdesk_config_ok_text(text):
    opts = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        opts[key.strip()] = value.strip().strip("'\"")
    return (opts.get("direct-server") == "Y" and
            opts.get("direct-access-port") == "21120" and
            "10.100.0.0/24" in opts.get("whitelist", ""))


def rustdesk_config_ok():
    path = RUSTDESK_OWNER_CONFIG
    if not path.is_file():
        return False
    try:
        return rustdesk_config_ok_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False


def add_component_issue(comps, name, issue):
    c = comps.get(name)
    if c and issue not in c["issues"]:
        c["issues"].append(issue)
        c["status"] = ",".join(c["issues"])


def add_rustdesk_port_issue(comps, listening):
    if not listening:
        add_component_issue(comps, "rustdesk", "port_21120_missing")


def first_existing(paths):
    for p in paths:
        if Path(p).exists():
            return p
    return ""


def classify(pkg_ok, binary, config_ok, active, enabled, load):
    issues = []
    if not pkg_ok and not binary:
        issues.append("missing_binary")
    elif not binary:
        issues.append("missing_binary")
    if not config_ok:
        issues.append("missing_config")
    if load == "not-found":
        issues.append("missing_unit")
    if enabled not in ("enabled", "static", "indirect"):
        issues.append("disabled")
    if active != "active":
        issues.append("inactive")
    return issues


def inventory():
    comps = {}
    for name, spec in COMPONENTS.items():
        binary = first_existing(spec["binaries"])
        pkg_ok = rpm_installed(spec["package"])
        config_ok = Path(spec["config"]).exists()
        st = unit_state(spec["unit"])
        if name == "tailscale" and not config_ok and (st["active"] == "active" or iface_present("tailscale0")):
            config_ok = True
        issues = classify(pkg_ok, binary, config_ok, st["active"], st["enabled"], st["load"])
        comps[name] = {
            "package": spec["package"],
            "package_installed": pkg_ok,
            "binary": binary,
            "config": spec["config"],
            "config_present": config_ok,
            "unit": spec["unit"],
            "active": st["active"],
            "enabled": st["enabled"],
            "load": st["load"],
            "issues": issues,
            "status": "ok" if not issues else ",".join(issues),
        }
    rport = port_listening(RUSTDESK_PORT)
    mesh_ip = ip_has_mesh()
    nebula0 = iface_present("nebula0")
    tailscale0 = iface_present("tailscale0")
    if not rustdesk_config_ok():
        add_component_issue(comps, "rustdesk", "config_not_mesh")
    if not (mesh_ip and nebula0):
        add_component_issue(comps, "nebula", "mesh_interface_missing")
    if not tailscale0:
        add_component_issue(comps, "tailscale", "tailscale0_missing")
    add_rustdesk_port_issue(comps, rport)
    other = {
        "mesh_ip": mesh_ip,
        "nebula0": nebula0,
        "tailscale0": tailscale0,
        "rustdesk_21120": rport,
        "root_capture_unit": CAPTURE_UNIT.exists(),
        "n8n_metrics_unit": N8N_UNIT.exists(),
        "autostart_dir": AUTOSTART_DIR.is_dir(),
        "owner_ssh_key": owner_ssh_key_present(),
        "firewall_zones": active_zones(),
        "containers": container_names(),
        "rollback_dev": ROLLBACK_DEV.exists(),
        "rollback_root_mounted": is_mounted(ROLLBACK_ROOT),
        "rollback_home_mounted": is_mounted(ROLLBACK_HOME),
    }
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "components": comps, "other": other}


def plan_actions(inv):
    actions = []
    for name, c in inv["components"].items():
        if c["issues"]:
            actions.append("%s: %s -> install/restore config, enable and start %s" % (
                name, ",".join(c["issues"]), c["unit"]))
        else:
            actions.append("%s: ok" % name)
    if not inv["other"]["root_capture_unit"]:
        actions.append("root kernel capture: install ws24-kernel-capture.service")
    if not inv["other"].get("owner_ssh_key"):
        actions.append("owner SSH key: restore /home/owner/.ssh from rollback home (fixes fleet audit peer SSH)")
    if "mesh" not in inv["other"]["firewall_zones"] or "tailnet" not in inv["other"]["firewall_zones"]:
        actions.append("firewalld: mesh/tailnet zones missing -> run mesh-firewall.py --plan then --apply after interfaces are up")
    return actions


def print_plan(inv):
    print(json.dumps(inv, indent=2, sort_keys=True))
    print("--- planned actions ---")
    for a in plan_actions(inv):
        print("[plan] " + a)
    print("[plan] apply command: sudo python3 scripts/maintenance/f45-node-parity.py --apply")


def mount_rollback():
    mounted_root = False
    mounted_home = False
    if not ROLLBACK_DEV.exists():
        say("rollback device missing: %s" % ROLLBACK_DEV)
        return False, False
    if not is_mounted(ROLLBACK_ROOT):
        ROLLBACK_ROOT.mkdir(parents=True, exist_ok=True)
        for opt in ("ro,subvol=root", "ro,subvol=/root", "ro"):
            rc, out, err = run(["mount", "-o", opt, str(ROLLBACK_DEV), str(ROLLBACK_ROOT)], timeout=30)
            if rc == 0:
                mounted_root = True
                say("mounted %s on %s (%s)" % (ROLLBACK_DEV, ROLLBACK_ROOT, opt))
                break
        if not mounted_root:
            say("could not mount rollback root: %s" % (err or out).strip()[:160])
    else:
        say("rollback root already mounted at %s" % ROLLBACK_ROOT)
    if not is_mounted(ROLLBACK_HOME):
        ROLLBACK_HOME.mkdir(parents=True, exist_ok=True)
        for opt in ("ro,subvol=home", "ro,subvol=/home"):
            rc, _, _ = run(["mount", "-o", opt, str(ROLLBACK_DEV), str(ROLLBACK_HOME)], timeout=30)
            if rc == 0:
                mounted_home = True
                say("mounted %s on %s (%s)" % (ROLLBACK_DEV, ROLLBACK_HOME, opt))
                break
    else:
        say("rollback home already mounted at %s" % ROLLBACK_HOME)
    return mounted_root, mounted_home


def unmount_rollback(mounted_root, mounted_home):
    if mounted_home:
        run(["umount", str(ROLLBACK_HOME)], timeout=20)
    if mounted_root:
        run(["umount", str(ROLLBACK_ROOT)], timeout=20)


def copy_file_if_missing(src, dst):
    src_p, dst_p = Path(src), Path(dst)
    if dst_p.exists():
        return False
    if not src_p.is_file():
        return False
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_p, dst_p)
    return True


def owner_ssh_key_present():
    for name in SSH_IDENTITIES:
        if (OWNER_SSH / name).is_file():
            return True
    return False


def restore_ssh_host_keys(rollback_root, ts):
    src_dir = Path(rollback_root) / "etc/ssh"
    if not src_dir.is_dir():
        say("rollback /etc/ssh missing: %s" % src_dir)
        return 0
    changed = 0
    restored = []
    for src in sorted(src_dir.glob("ssh_host_*_key*")):
        if not src.is_file():
            continue
        dst = Path("/etc/ssh") / src.name
        try:
            if dst.is_file() and dst.read_bytes() == src.read_bytes():
                continue
        except OSError:
            pass
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            backup = dst.with_name(dst.name + ".f45-orig-" + ts)
            if not backup.exists():
                try:
                    shutil.copy2(dst, backup)
                except OSError:
                    pass
        shutil.copy2(src, dst)
        os.chown(dst, 0, 0)
        os.chmod(dst, 0o644 if src.name.endswith(".pub") else 0o600)
        changed += 1
        restored.append(str(dst))
        if src.name.endswith(".pub"):
            rc, out, _ = run(["ssh-keygen", "-lf", str(dst)], timeout=8)
            if rc == 0 and out.strip():
                say("host key fingerprint: %s" % out.strip())
    if changed:
        restorecon = shutil.which("restorecon")
        if restorecon:
            run([restorecon, "-F"] + restored, timeout=15)
        rc, out, err = run(["systemctl", "reload", "sshd.service"], timeout=20)
        if rc != 0:
            rc, out, err = run(["systemctl", "restart", "sshd.service"], timeout=20)
        say("restored %d sshd host key file(s); sshd reload/restart rc=%s" % (changed, rc))
    else:
        say("sshd host keys already match rollback disk")
    return changed


def restore_owner_ssh(rollback_home, ts):
    src = Path(rollback_home) / "owner/.ssh"
    if not src.is_dir():
        say("rollback SSH directory missing: %s" % src)
        return 0
    n = copy_tree_sync(src, OWNER_SSH, ts)
    try:
        pw = pwd.getpwnam("owner")
        os.chown(OWNER_SSH, pw.pw_uid, pw.pw_gid)
        os.chmod(OWNER_SSH, 0o700)
        for root, dirs, files in os.walk(OWNER_SSH):
            os.chown(root, pw.pw_uid, pw.pw_gid)
            os.chmod(root, 0o700)
            for name in files:
                p = Path(root) / name
                os.chown(p, pw.pw_uid, pw.pw_gid)
                os.chmod(p, 0o600)
        say("restored %d SSH file(s) from rollback home; owner modes 700/600" % n)
    except (KeyError, OSError) as exc:
        say("SSH ownership fix warning: %s" % exc)
    return n


def copy_file_sync(src, dst, ts):
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_file():
        return False
    try:
        if dst_p.is_file() and dst_p.read_bytes() == src_p.read_bytes():
            return False
    except OSError:
        pass
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if dst_p.exists():
        backup = dst_p.with_name(dst_p.name + ".f45-orig-" + ts)
        if not backup.exists():
            try:
                shutil.copy2(dst_p, backup)
            except OSError:
                pass
    shutil.copy2(src_p, dst_p)
    return True


def copy_tree_sync(src, dst, ts):
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_dir():
        return 0
    count = 0
    for root, dirs, files in os.walk(src_p):
        rel = Path(root).relative_to(src_p)
        target_dir = dst_p / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            s = Path(root) / name
            d = target_dir / name
            try:
                if copy_file_sync(s, d, ts):
                    count += 1
            except OSError as exc:
                say("copy failed %s -> %s: %s" % (s, d, exc))
    return count


def ensure_package_or_binary(name, spec, rollback_root):
    binary = first_existing(spec["binaries"])
    if binary:
        return True
    pkg = spec["package"]
    if name == "rustdesk":
        updater = REPO / "scripts/maintenance/rustdesk-update.py"
        if updater.is_file():
            say("installing rustdesk via rustdesk-update.py --apply --yes")
            rc, out, err = run([sys.executable, str(updater), "--apply", "--yes"], timeout=300)
            if rc == 0 and first_existing(spec["binaries"]):
                return True
            say("rustdesk-update.py failed rc=%s: %s" % (rc, (err or out).strip()[-160:]))
    say("installing package %s via dnf" % pkg)
    rc, out, err = run(["dnf", "install", "-y", pkg], timeout=300)
    if rc == 0 and first_existing(spec["binaries"]):
        return True
    say("dnf install %s failed rc=%s: %s" % (pkg, rc, (err or out).strip()[-160:]))
    copied = False
    for b in spec["binaries"]:
        src = Path(rollback_root) / Path(b).relative_to("/")
        if copy_file_if_missing(src, b):
            Path(b).chmod(0o755)
            copied = True
    if copied:
        say("restored %s binary from rollback disk" % name)
        return True
    return False


def ensure_unit_file(name, spec, rollback_root):
    unit = spec["unit"]
    if unit_load_state(unit) != "not-found":
        return False
    for base in ("etc/systemd/system", "usr/lib/systemd/system", "lib/systemd/system"):
        src = Path(rollback_root) / base / unit
        if src.is_file():
            dst = Path("/etc/systemd/system") / unit
            if copy_file_if_missing(src, dst):
                say("restored %s unit from rollback disk" % unit)
                return True
    return False


def ensure_nebula_config_unit():
    if not Path("/etc/nebula/config.yml").is_file():
        return False
    if NEBULA_DROPIN.is_file():
        try:
            if NEBULA_DROPIN.read_text(encoding="utf-8") == NEBULA_DROPIN_TEXT:
                return False
        except OSError:
            pass
    NEBULA_DROPIN.parent.mkdir(parents=True, exist_ok=True)
    NEBULA_DROPIN.write_text(NEBULA_DROPIN_TEXT, encoding="utf-8")
    say("installed nebula unit drop-in: %s" % NEBULA_DROPIN)
    return True


def configure_rustdesk():
    if not RUSTDESK_MESH.is_file():
        say("rustdesk-mesh.py missing; cannot configure direct access")
        return False
    if not RUSTDESK_OWNER_CONFIG.is_file():
        say("owner RustDesk config missing; cannot configure direct access")
        return False
    rc, out, err = run([
        sys.executable, str(RUSTDESK_MESH),
        "--config", str(RUSTDESK_OWNER_CONFIG),
        "--apply", "--also-root", "--set-local-ip", "keep",
        "--port", str(RUSTDESK_PORT), "--mesh-cidr", "10.100.0.0/24",
    ], timeout=90)
    say("rustdesk-mesh apply rc=%s %s" % (rc, (err or out).strip()[-160:]))
    if rc == 0:
        try:
            pw = pwd.getpwnam("owner")
            os.chown(RUSTDESK_OWNER_CONFIG, pw.pw_uid, pw.pw_gid)
            os.chmod(RUSTDESK_OWNER_CONFIG, 0o600)
        except (KeyError, OSError):
            pass
    return rc == 0


def wait_port(port, seconds=20):
    for _ in range(seconds):
        if port_listening(port):
            return True
        time.sleep(1)
    return False


def restore_configs(name, rollback_root, rollback_home, ts):
    changed = 0
    for rel, dst in RESTORE_TREES.get(name, []):
        changed += copy_tree_sync(Path(rollback_root) / rel, dst, ts)
    for rel, dst in RESTORE_HOME_TREES.get(name, []):
        changed += copy_tree_sync(Path(rollback_home) / rel, dst, ts)
    for rel, dst in RESTORE_FILES.get(name, []):
        if copy_file_sync(Path(rollback_root) / rel, dst, ts):
            changed += 1
    if name == "rustdesk":
        owner_cfg = Path("/home/owner/.config/rustdesk")
        if owner_cfg.is_dir():
            try:
                pw = pwd.getpwnam("owner")
                for root, dirs, files in os.walk(owner_cfg):
                    os.chown(root, pw.pw_uid, pw.pw_gid)
                    for f in files:
                        os.chown(Path(root) / f, pw.pw_uid, pw.pw_gid)
            except (KeyError, OSError):
                pass
    return changed


def apply():
    if os.geteuid() != 0:
        print("BLOCKER=sudo_password_required")
        print("run this in your terminal on this node: sudo python3 scripts/maintenance/f45-node-parity.py --apply")
        return 2
    if not ROLLBACK_DEV.exists():
        print("BLOCKER=wrong_host")
        print("this script restores ws24 from /dev/sdb3; run it on ws24, not Lighthouse or Darkhouse")
        print("for peer work use: scripts/remote-run.sh --host HOST --script PATH -- --plan")
        return 2
    mounted_root, mounted_home = mount_rollback()
    try:
        restored_root = ROLLBACK_ROOT if is_mounted(ROLLBACK_ROOT) else Path("/nonexistent")
        restored_home = ROLLBACK_HOME if is_mounted(ROLLBACK_HOME) else Path("/nonexistent")
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        results = {}
        for name, spec in COMPONENTS.items():
            say("== %s ==" % name)
            pre_active = unit_state(spec["unit"])["active"]
            have_bin = ensure_package_or_binary(name, spec, restored_root)
            unit_changed = ensure_unit_file(name, spec, restored_root)
            if name == "nebula" and ensure_nebula_config_unit():
                unit_changed = True
            n = restore_configs(name, restored_root, restored_home, ts)
            changed = bool(n) or unit_changed
            if n:
                say("restored %d %s config/state file(s) from rollback disk" % (n, name))
            if name == "rustdesk" and not rustdesk_config_ok():
                if configure_rustdesk():
                    changed = True
            if unit_changed:
                run(["systemctl", "daemon-reload"], timeout=30)
            if name == "nebula" and have_bin and Path("/etc/nebula/config.yml").is_file():
                rc_t, out_t, err_t = run([
                    first_existing(spec["binaries"]) or "/usr/bin/nebula",
                    "-test", "-config", "/etc/nebula/config.yml",
                ], timeout=30)
                say("nebula config test rc=%s %s" % (rc_t, (err_t or out_t).strip()[-160:]))
            if have_bin and unit_load_state(spec["unit"]) != "not-found":
                run(["systemctl", "reset-failed", spec["unit"]], timeout=15)
                rc, out, err = run(["systemctl", "enable", "--now", spec["unit"]], timeout=60)
                results[name] = {"enable_now_rc": rc, "detail": (err or out).strip()[:160]}
                say("systemctl enable --now %s rc=%s %s" % (spec["unit"], rc, (err or out).strip()[:120]))
                if rc == 0 and changed and pre_active == "active":
                    rc2, out2, err2 = run(["systemctl", "restart", spec["unit"]], timeout=60)
                    results[name]["restart_rc"] = rc2
                    say("systemctl restart %s rc=%s %s" % (spec["unit"], rc2, (err2 or out2).strip()[:120]))
                if name == "rustdesk" and rc == 0:
                    up = wait_port(RUSTDESK_PORT, 20)
                    results[name]["port_21120"] = up
                    say("rustdesk tcp/%d listening=%s" % (RUSTDESK_PORT, up))
            else:
                results[name] = {"enable_now_rc": None, "detail": "binary or unit unavailable"}
                say("SKIP start %s: binary=%s unit=%s" % (name, have_bin, unit_load_state(spec["unit"])))
        results["owner_ssh_files"] = restore_owner_ssh(restored_home, ts)
        results["ssh_host_key_files"] = restore_ssh_host_keys(restored_root, ts)
        if not CAPTURE_UNIT.exists():
            capture = REPO / "scripts/maintenance/kernel-console-capture.py"
            if capture.is_file():
                rc, out, err = run([sys.executable, str(capture), "--install-system-service"], timeout=60)
                say("root capture install rc=%s %s" % (rc, (err or out).strip()[:120]))
        inv = inventory()
        state = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "results": results, "inventory": inv}
        path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as exc:
            say("could not write state %s: %s" % (path, exc))
        required = ("sshd", "earlyoom", "nebula", "tailscale", "rustdesk")
        ok = (all(inv["components"][n]["status"] == "ok" for n in required)
              and inv["other"]["mesh_ip"] and inv["other"]["nebula0"]
              and inv["other"]["tailscale0"] and inv["other"]["rustdesk_21120"])
        for name in ("sshd", "earlyoom", "nebula", "tailscale", "rustdesk"):
            c = inv["components"][name]
            print("[verify] %-9s active=%-8s enabled=%-10s config=%s status=%s" % (
                name, c["active"], c["enabled"], c["config_present"], c["status"]))
        print("[verify] mesh_ip=%s nebula0=%s tailscale0=%s rustdesk_21120=%s" % (
            inv["other"]["mesh_ip"], inv["other"]["nebula0"], inv["other"]["tailscale0"],
            inv["other"]["rustdesk_21120"]))
        print("[verify] firewall_zones=%s owner_ssh_key=%s" % (
            ",".join(inv["other"]["firewall_zones"]), inv["other"]["owner_ssh_key"]))
        print("[verify] ssh_host_key_files_restored=%s" % results.get("ssh_host_key_files"))
        print("result: %s" % ("PASS" if ok else "PARTIAL"))
        return 0 if ok else 1
    finally:
        unmount_rollback(mounted_root, mounted_home)


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    ok_issues = classify(True, "/usr/bin/nebula", True, "active", "enabled", "loaded")
    check("complete component is ok", ok_issues == [])
    missing = classify(False, "", False, "inactive", "not-found", "not-found")
    check("missing component reports all gaps",
          set(["missing_binary", "missing_config", "missing_unit", "disabled", "inactive"]) <= set(missing))
    disabled = classify(True, "/usr/bin/sshd", True, "inactive", "disabled", "loaded")
    check("installed disabled sshd reports disabled/inactive",
          disabled == ["disabled", "inactive"])
    check("all components have package/unit/config/binary specs",
          all(k in COMPONENTS[n] for n in COMPONENTS for k in ("package", "binaries", "unit", "config")))
    check("mesh ip constant is ws24", MESH_IP == "10.100.0.24")
    check("rollback device path is sdb3", str(ROLLBACK_DEV) == "/dev/sdb3")
    check("restore trees cover nebula/tailscale/rustdesk",
          set(RESTORE_TREES) == {"nebula", "tailscale", "rustdesk"})
    check("earlyoom restore file present", "earlyoom" in RESTORE_FILES)
    inv = {"components": {"sshd": {"issues": [], "unit": "sshd.service"}},
           "other": {"root_capture_unit": False, "firewall_zones": ["public"]}}
    acts = plan_actions(inv)
    check("plan includes capture and firewall actions",
          any("capture" in a for a in acts) and any("firewall" in a for a in acts))
    ss_sample = "LISTEN 0 128 0.0.0.0:21120 0.0.0.0:*\nLISTEN 0 4096 0.0.0.0:443 0.0.0.0:*\n"
    check("ss parser finds 21120", ss_has_port(ss_sample, 21120) and not ss_has_port(ss_sample, 21118))
    good_cfg = "direct-server = 'Y'\ndirect-access-port = '21120'\nwhitelist = '10.100.0.0/24'\n"
    bad_cfg = "direct-server = 'N'\ndirect-access-port = '21118'\nwhitelist = ''\n"
    check("rustdesk config parser accepts mesh config", rustdesk_config_ok_text(good_cfg))
    check("rustdesk config parser rejects default config", not rustdesk_config_ok_text(bad_cfg))
    sample_comps = {"rustdesk": {"issues": ["inactive"], "status": "inactive"}}
    add_rustdesk_port_issue(sample_comps, False)
    check("missing 21120 listener adds issue",
          "port_21120_missing" in sample_comps["rustdesk"]["issues"])
    add_rustdesk_port_issue(sample_comps, True)
    check("present 21120 listener does not duplicate issue",
          sample_comps["rustdesk"]["issues"].count("port_21120_missing") == 1)
    add_component_issue(sample_comps, "rustdesk", "mesh_interface_missing")
    check("generic issue helper appends once",
          sample_comps["rustdesk"]["issues"].count("mesh_interface_missing") == 1)
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "src.yml"
        dst = Path(td) / "dst" / "config.yml"
        src.write_text("tun:\n  dev: nebula0\n", encoding="utf-8")
        dst.parent.mkdir(parents=True)
        dst.write_text("sample: default\n", encoding="utf-8")
        check("sync replaces package default config", copy_file_sync(src, dst, "T1"))
        check("sync preserves package default backup",
              dst.with_name("config.yml.f45-orig-T1").is_file() and
              "sample: default" in dst.with_name("config.yml.f45-orig-T1").read_text())
        check("sync is idempotent after restore", not copy_file_sync(src, dst, "T2"))
        check("sync result has rollback tun dev", "dev: nebula0" in dst.read_text())
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply:
        return apply()
    print_plan(inventory())
    return 0


if __name__ == "__main__":
    sys.exit(main())
