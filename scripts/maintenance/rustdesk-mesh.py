#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""rustdesk-mesh.py — configure and verify RustDesk direct access over Nebula.

RustDesk can connect directly to an IP address instead of going through the
ID/relay server. This script prepares a client's RustDesk2.toml for the
10.100.0.0/24 mesh and diagnoses the common blockers:

- direct-server must be Y and direct-access-port must not collide with hbbs
  (default 21118 belongs to hbbs on the RustDesk server host, so use 21120)
- the IP whitelist must include the mesh CIDR
- rustdesk.service must be enabled and running
- stop-service='Y' (left behind when RustDesk's Linux service uninstall is
  canceled) makes the service disable and stop itself on startup; --apply
  clears it in both owner and root configs
- the direct port must be allowed only on the mesh firewalld zone
- RustDesk may rewrite local-ip-addr and bind on all interfaces, so
  whitelist and host firewall remain the real source restrictions

The system unit runs as root, so the root config at
/root/.config/rustdesk/RustDesk2.toml must match the user's config. Use
--also-root as root (or scripts/setup-rustdesk-mesh.sh) to update both.

Usage:
  python3 scripts/maintenance/rustdesk-mesh.py --status
  sudo python3 scripts/maintenance/rustdesk-mesh.py --apply --also-root [--set-local-ip mesh|any|keep]
  python3 scripts/maintenance/rustdesk-mesh.py --apply --mesh-only-whitelist
  python3 scripts/maintenance/rustdesk-mesh.py --self-test
"""

import argparse
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT_CONFIG = Path("/root/.config/rustdesk/RustDesk2.toml")
DEFAULT_PORT = 21120
DEFAULT_MESH_CIDR = "10.100.0.0/24"


def default_config():
    if os.geteuid() == 0:
        sudo_user = os.environ.get("SUDO_USER")
        if sudo_user and sudo_user != "root":
            try:
                home = Path(pwd.getpwnam(sudo_user).pw_dir)
                return home / ".config/rustdesk/RustDesk2.toml"
            except KeyError:
                pass
    return Path.home() / ".config/rustdesk/RustDesk2.toml"


def say(msg):
    print("[rustdesk-mesh] " + msg, flush=True)


def run(argv, timeout=8):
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


def local_mesh_ip(iface="nebula0"):
    rc, out, _ = run(["ip", "-4", "-brief", "addr", "show", iface], timeout=5)
    if rc != 0:
        return ""
    for token in out.split():
        if "/" in token and token.split("/")[0].count(".") == 3:
            return token.split("/")[0]
    return ""


def load_config(path):
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def permanent_password_set(config_path):
    sibling = Path(config_path).with_name("RustDesk.toml")
    return bool(load_config(sibling).get("password"))


def option_value(doc, key, default=""):
    opts = doc.get("options")
    if not isinstance(opts, dict):
        return default
    return str(opts.get(key, default))


def parse_whitelist(value):
    parts = []
    for raw in str(value).split(","):
        part = raw.strip()
        if part and part != "," and part not in parts:
            parts.append(part)
    return parts


def update_option(text, key, value):
    """Update or insert a quoted option in the [options] table only."""
    lines = text.splitlines()
    section = None
    options_start = None
    options_end = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            if section == "options" and options_start is None:
                options_start = i
            elif options_start is not None and section != "options":
                options_end = i
                break
    if options_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[options]")
        lines.append("%s = '%s'" % (key, value))
        return "\n".join(lines) + "\n"
    pattern = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    for i in range(options_start + 1, options_end):
        if pattern.match(lines[i]):
            lines[i] = "%s = '%s'" % (key, value)
            return "\n".join(lines) + "\n"
    lines.insert(options_end, "%s = '%s'" % (key, value))
    return "\n".join(lines) + "\n"


def configure_text(text, mesh_cidr, port, set_local_ip="keep", mesh_ip="", mesh_only=False, verification_method=None):
    current = load_config_text(text)
    existing_wl = option_value(current, "whitelist")
    if mesh_only:
        whitelist = mesh_cidr
    else:
        parts = parse_whitelist(existing_wl)
        if mesh_cidr not in parts:
            parts.append(mesh_cidr)
        whitelist = ",".join(parts)
    text = update_option(text, "direct-server", "Y")
    text = update_option(text, "direct-access-port", str(port))
    text = update_option(text, "whitelist", whitelist)
    text = update_option(text, "stop-service", "")
    if verification_method:
        text = update_option(text, "verification-method", verification_method)
    if set_local_ip == "mesh" and mesh_ip:
        text = update_option(text, "local-ip-addr", mesh_ip)
    elif set_local_ip == "any":
        text = update_option(text, "local-ip-addr", "")
    return text


def load_config_text(text):
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def toml_str(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def load_bootstrap(path):
    p = Path(path)
    if not p.is_file():
        raise SystemExit("bootstrap file not found: %s" % p)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit("bootstrap parse failed: %s" % exc)
    if not isinstance(doc, dict):
        raise SystemExit("bootstrap must be a JSON object")
    if not str(doc.get("server") or "").strip() or not str(doc.get("key") or "").strip():
        raise SystemExit("bootstrap requires server and public key")
    return doc


def bootstrap_config_text(bootstrap, mesh_cidr, port, mesh_ip):
    server = str(bootstrap.get("server") or "").strip()
    key = str(bootstrap.get("key") or "").strip()
    rendezvous = str(bootstrap.get("rendezvous_server") or (server + ":21116")).strip()
    relay = str(bootstrap.get("relay_server") or server).strip()
    whitelist = str(bootstrap.get("whitelist") or ("100.64.0.0/10,192.168.4.0/22," + mesh_cidr)).strip()
    options = [
        ("custom-rendezvous-server", server),
        ("relay-server", relay),
        ("key", key),
        ("direct-server", "Y"),
        ("direct-access-port", str(port)),
        ("whitelist", whitelist),
        ("verification-method", bootstrap.get("verification_method") or "use-both-passwords"),
        ("stop-service", ""),
        ("allow-auto-update", "N"),
        ("enable-hwcodec", "Y"),
    ]
    if mesh_ip:
        options.append(("local-ip-addr", mesh_ip))
    lines = [
        "rendezvous_server = " + toml_str(rendezvous),
        "nat_type = 1",
        "serial = 0",
        "unlock_pin = \"\"",
        "",
        "[options]",
    ]
    lines.extend("%s = %s" % (k, toml_str(v)) for k, v in options)
    return "\n".join(lines) + "\n"


def atomic_write(path, text):
    path = Path(path)
    original_stat = path.stat() if path.exists() else None
    backup = path.with_name(path.name + ".bak-rustdesk-mesh-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    if path.exists():
        shutil.copy2(path, backup)
        os.chmod(backup, stat.S_IRUSR | stat.S_IWUSR)
        if original_stat is not None and os.geteuid() == 0:
            try:
                os.chown(backup, original_stat.st_uid, original_stat.st_gid)
            except OSError:
                pass
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        if original_stat is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, original_stat.st_uid, original_stat.st_gid)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup


def service_state(unit="rustdesk"):
    rc_active, out_active, _ = run(["systemctl", "is-active", unit])
    rc_enabled, out_enabled, _ = run(["systemctl", "is-enabled", unit])
    return out_active.strip() or "unknown", out_enabled.strip() or "unknown"


def port_listeners(port):
    rc, out, _ = run(["ss", "-lnt"], timeout=5)
    if rc != 0:
        return []
    needle = ":%d" % port
    return [line.strip() for line in out.splitlines() if needle in line]


def firewall_state(port, mesh_cidr):
    rc, out, err = run(["firewall-cmd", "--get-active-zones"], timeout=5)
    running = rc == 0 and "FirewallD is not running" not in (out + err) and bool(out.strip())
    zone_ports = []
    if running:
        rc2, out2, err2 = run(["firewall-cmd", "--zone=mesh", "--list-ports"], timeout=5)
        if rc2 == 0 and "FirewallD is not running" not in (out2 + err2):
            zone_ports = out2.split()
    return {
        "running": running,
        "mesh_port_open": ("%d/tcp" % port) in zone_ports,
        "mesh_cidr": mesh_cidr,
    }


def status(config_path, port, mesh_cidr):
    mesh_ip = local_mesh_ip()
    doc = load_config(config_path)
    opts = doc.get("options") if isinstance(doc.get("options"), dict) else {}
    whitelist = parse_whitelist(option_value(doc, "whitelist"))
    local_ip = option_value(doc, "local-ip-addr")
    verification_method = option_value(doc, "verification-method", "use-both-passwords")
    has_permanent_password = permanent_password_set(config_path)
    state, enabled = service_state()
    listeners = port_listeners(port)
    fw = firewall_state(port, mesh_cidr)
    result = {
        "mesh_ip": mesh_ip,
        "direct_address": "%s:%d" % (mesh_ip, port) if mesh_ip else "unknown",
        "installed": bool(shutil.which("rustdesk")),
        "config": str(config_path),
        "direct_server": option_value(doc, "direct-server", "N"),
        "direct_access_port": option_value(doc, "direct-access-port", "21118"),
        "whitelist": whitelist,
        "whitelist_allows_mesh": mesh_cidr in whitelist,
        "local_ip_addr": local_ip,
        "local_ip_is_mesh": bool(mesh_ip) and local_ip == mesh_ip,
        "verification_method": verification_method,
        "permanent_password_set": has_permanent_password,
        "service_active": state,
        "service_enabled": enabled,
        "port_listeners": len(listeners),
        "firewall": fw,
    }
    findings = []
    warnings = []
    if not result["installed"]:
        findings.append("RustDesk is not installed")
    if result["direct_server"] != "Y":
        findings.append("direct-server is not Y")
    if result["direct_access_port"] != str(port):
        findings.append("direct-access-port is %s (expected %d to avoid hbbs :21118)" % (
            result["direct_access_port"], port))
    if option_value(doc, "stop-service") == "Y":
        findings.append("stop-service=Y makes rustdesk.service disable/stop itself on startup; run --apply to clear it")
    if verification_method == "use-permanent-password" and not has_permanent_password:
        findings.append("verification-method=use-permanent-password hides the one-time password but no permanent password is set; run --apply to allow both passwords or set a permanent password")
    if not result["whitelist_allows_mesh"]:
        findings.append("whitelist does not include %s" % mesh_cidr)
    if local_ip and mesh_ip and local_ip != mesh_ip:
        warnings.append("local-ip-addr=%s differs from mesh IP %s; RustDesk may rewrite this value and bind the direct listener on all interfaces" % (
            local_ip, mesh_ip))
    if state != "active":
        findings.append("rustdesk.service is %s (enable/start required)" % state)
    if result["port_listeners"] == 0:
        findings.append("nothing is listening on tcp/%d" % port)
    if not fw["running"]:
        warnings.append("firewalld is not running; direct port has no host firewall restriction (whitelist is the only source filter)")
    elif not fw["mesh_port_open"]:
        findings.append("mesh firewalld zone does not allow tcp/%d" % port)
    result["findings"] = findings
    result["warnings"] = warnings
    result["ok"] = not findings
    return result


def apply_config(config_path, port, mesh_cidr, set_local_ip, mesh_only, also_root=False, bootstrap_path=""):
    config_path = Path(config_path)
    mesh_ip = local_mesh_ip()
    if set_local_ip == "mesh" and not mesh_ip:
        raise SystemExit("cannot use --set-local-ip mesh: no IPv4 address on nebula0")
    existed = config_path.exists()
    if existed:
        original = config_path.read_text(encoding="utf-8")
        updated = configure_text(original, mesh_cidr, port, set_local_ip, mesh_ip, mesh_only)
        current_method = option_value(load_config_text(updated), "verification-method", "use-both-passwords")
        if not permanent_password_set(config_path) and current_method == "use-permanent-password":
            updated = update_option(updated, "verification-method", "use-both-passwords")
            say("no permanent password set; enabled both passwords so the one-time password is available")
        updated_doc = load_config_text(updated)
        if option_value(updated_doc, "direct-server") != "Y":
            raise SystemExit("internal check failed: direct-server not written")
        backup = atomic_write(config_path, updated)
        say("backed up %s -> %s" % (config_path, backup))
        say("updated %s: direct-server=Y direct-access-port=%d whitelist=%s verification-method=%s" % (
            config_path, port, option_value(updated_doc, "whitelist"),
            option_value(updated_doc, "verification-method", "use-both-passwords")))
    elif bootstrap_path:
        bootstrap = load_bootstrap(bootstrap_path)
        updated = bootstrap_config_text(bootstrap, mesh_cidr, port, mesh_ip)
        updated_doc = load_config_text(updated)
        if option_value(updated_doc, "direct-server") != "Y":
            raise SystemExit("internal check failed: direct-server not written")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(config_path.parent, 0o700)
        atomic_write(config_path, updated)
        say("created %s from bootstrap %s: direct-server=Y direct-access-port=%d whitelist=%s verification-method=%s" % (
            config_path, bootstrap_path, port, option_value(updated_doc, "whitelist"),
            option_value(updated_doc, "verification-method", "use-both-passwords")))
    else:
        raise SystemExit("config not found: %s (launch RustDesk once / use its Settings or pass --bootstrap)" % config_path)
    if os.geteuid() == 0 and config_path.exists():
        parent_stat = config_path.parent.stat()
        if parent_stat.st_uid != 0:
            try:
                os.chown(config_path, parent_stat.st_uid, parent_stat.st_gid)
            except OSError:
                pass
    if existed:
        if set_local_ip == "mesh":
            say("local-ip-addr=%s" % mesh_ip)
        elif set_local_ip == "any":
            say("local-ip-addr cleared (bind all interfaces; rely on whitelist + mesh firewall)")
        else:
            say("local-ip-addr left unchanged; use --set-local-ip mesh or any if it is not the mesh IP")
    if also_root:
        if os.geteuid() != 0:
            say("WARNING: --also-root requires root; /root config was not updated")
        elif ROOT_CONFIG.exists():
            root_backup = atomic_write(ROOT_CONFIG, updated)
            say("backed up %s -> %s" % (ROOT_CONFIG, root_backup))
            say("synced root config %s from %s: direct-server=Y direct-access-port=%d whitelist=%s" % (
                ROOT_CONFIG, config_path, port, option_value(updated_doc, "whitelist")))
        else:
            ROOT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(ROOT_CONFIG.parent, 0o700)
            fd, tmp = tempfile.mkstemp(prefix=ROOT_CONFIG.name + ".", dir=str(ROOT_CONFIG.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(updated)
            os.chmod(tmp, 0o600)
            os.replace(tmp, ROOT_CONFIG)
            say("created root config %s from %s" % (ROOT_CONFIG, config_path))
    say("next privileged steps (or run scripts/setup-rustdesk-mesh.sh):")
    say("  sudo systemctl enable --now rustdesk")
    say("  sudo systemctl restart rustdesk")
    say("  sudo firewall-cmd --permanent --zone=mesh --add-port=%d/tcp" % port)
    say("  sudo firewall-cmd --reload")
    say("  ss -lnt | grep ':%d '" % port)
    say("connect from another mesh node to: %s:%d" % (mesh_ip or "<mesh-ip>", port))
    say("keep permanent-password/2FA enabled; whitelist is a filter, not authentication")


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1

    sample = """rendezvous_server = '10.100.0.24:21116'
[options]
direct-server = 'N'
whitelist = '100.64.0.0/10,192.168.4.0/22'
local-ip-addr = '100.119.125.16'
stop-service = 'Y'
key = 'do-not-print'
"""
    updated = configure_text(sample, "10.100.0.0/24", 21120, "mesh", "10.100.0.24")
    doc = load_config_text(updated)
    check("direct-server set", option_value(doc, "direct-server") == "Y")
    check("port set", option_value(doc, "direct-access-port") == "21120")
    check("stop-service cleared", option_value(doc, "stop-service") == "")
    both = configure_text(sample, "10.100.0.0/24", 21120, verification_method="use-both-passwords")
    check("verification-method set", option_value(load_config_text(both), "verification-method") == "use-both-passwords")
    check("whitelist preserves old entries", parse_whitelist(option_value(doc, "whitelist")) == [
        "100.64.0.0/10", "192.168.4.0/22", "10.100.0.0/24"])
    check("local-ip mesh", option_value(doc, "local-ip-addr") == "10.100.0.24")
    mesh_only = configure_text(sample, "10.100.0.0/24", 21120, "any", "", True)
    doc2 = load_config_text(mesh_only)
    check("mesh-only whitelist", option_value(doc2, "whitelist") == "10.100.0.0/24")
    check("local-ip cleared", option_value(doc2, "local-ip-addr") == "")
    boot = bootstrap_config_text({"server": "10.100.0.24", "key": "public-key-test"},
                                 "10.100.0.0/24", 21120, "10.100.0.25")
    boot_doc = load_config_text(boot)
    check("bootstrap config parses", option_value(boot_doc, "direct-server") == "Y" and
          option_value(boot_doc, "direct-access-port") == "21120" and
          option_value(boot_doc, "stop-service") == "" and
          option_value(boot_doc, "verification-method") == "use-both-passwords")
    check("bootstrap whitelist includes mesh", "10.100.0.0/24" in parse_whitelist(option_value(boot_doc, "whitelist")))
    check("secret preserved untouched", "key = 'do-not-print'" in updated)
    with tempfile.TemporaryDirectory(prefix="rustdesk-mesh-selftest.") as tmp:
        path = Path(tmp) / "RustDesk2.toml"
        path.write_text(sample, encoding="utf-8")
        backup = atomic_write(path, updated)
        check("atomic write", path.read_text(encoding="utf-8") == updated)
        check("backup exists", backup.exists() and backup.read_text(encoding="utf-8") == sample)
        check("backup mode 600", stat.S_IMODE(backup.stat().st_mode) == 0o600)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(default_config()))
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--mesh-cidr", default=DEFAULT_MESH_CIDR)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--mesh-only-whitelist", action="store_true")
    ap.add_argument("--also-root", action="store_true", help="also update /root/.config/rustdesk/RustDesk2.toml (requires root)")
    ap.add_argument("--set-local-ip", choices=["keep", "mesh", "any"], default="keep")
    ap.add_argument("--bootstrap", default="", help="JSON bootstrap for missing configs (server + public key)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.apply:
        apply_config(args.config, args.port, args.mesh_cidr, args.set_local_ip,
                     args.mesh_only_whitelist, args.also_root, args.bootstrap)
        result = status(args.config, args.port, args.mesh_cidr)
    else:
        result = status(args.config, args.port, args.mesh_cidr)
    if args.json:
        import json
        print(json.dumps(result, indent=2))
    else:
        say("mesh_ip=%s direct_address=%s installed=%s" % (
            result["mesh_ip"] or "none", result["direct_address"], result["installed"]))
        say("config=%s direct-server=%s direct-access-port=%s whitelist=%s" % (
            result["config"], result["direct_server"], result["direct_access_port"],
            ",".join(result["whitelist"]) or "(none)"))
        say("service active=%s enabled=%s listeners_on_%d=%d firewalld_running=%s mesh_port_open=%s" % (
            result["service_active"], result["service_enabled"], args.port,
            result["port_listeners"], result["firewall"]["running"],
            result["firewall"]["mesh_port_open"]))
        for finding in result["findings"]:
            say("FINDING: " + finding)
        for warning in result.get("warnings", []):
            say("WARNING: " + warning)
        say("result: %s" % ("PASS" if result["ok"] else "ATTENTION"))
    if args.apply:
        return 0
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
