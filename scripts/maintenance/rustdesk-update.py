#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""rustdesk-update.py — check and apply verified RustDesk RPM updates.

Checks the latest stable GitHub release, selects the x86_64 Fedora RPM, verifies
the SHA-256 digest from the release metadata, installs via dnf, restores the
mesh config on owner + root, re-enables/restarts rustdesk.service, waits for the
direct listener on tcp/21120, reports whether SELinux has any RustDesk AVC
denials (the in-app SELinux notice is advisory when none exist), and stores
state at /mnt/nvme/syswatch/rustdesk-update.json.

Usage:
  python3 scripts/maintenance/rustdesk-update.py --check
  sudo python3 scripts/maintenance/rustdesk-update.py --apply
  sudo python3 scripts/maintenance/rustdesk-update.py --apply --yes
  python3 scripts/maintenance/rustdesk-update.py --self-test
"""

import argparse
import hashlib
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

RELEASES_API = "https://api.github.com/repos/rustdesk/rustdesk/releases/latest"
ASSET_TEMPLATE = "rustdesk-%s-0.x86_64.rpm"
PORT = 21120
MESH_CIDR = "10.100.0.0/24"
RUST_MESH = Path(__file__).with_name("rustdesk-mesh.py")
STATE_PATH = Path("/mnt/nvme/syswatch/rustdesk-update.json")
FALLBACK_STATE = Path("/var/lib/syswatch/rustdesk-update.json")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[rustdesk-update] " + msg, flush=True)


def run(argv, timeout=20, env=None):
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


def owner_context(override=""):
    if os.geteuid() == 0:
        user = override or os.environ.get("SUDO_USER") or "owner"
        if user == "root":
            user = "owner"
        try:
            home = Path(pwd.getpwnam(user).pw_dir)
        except KeyError:
            user = "owner"
            home = Path("/home/owner")
        return user, home
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        user = "owner"
    return user, Path.home()


def version_tuple(version):
    return tuple(int(x) for x in re.findall(r"\d+", str(version or "")))


def version_lt(a, b):
    return version_tuple(a) < version_tuple(b)


def current_version():
    rc, out, err = run(["rpm", "-q", "--qf", "%{VERSION}", "rustdesk"], timeout=8)
    if rc == 0 and out.strip():
        return out.strip().splitlines()[0].strip()
    rc, out, err = run(["rustdesk", "--version"], timeout=8)
    if rc == 0 and out.strip():
        match = re.search(r"(\d+\.\d+\.\d+)", out)
        if match:
            return match.group(1)
    return ""


def fetch_latest():
    req = urllib.request.Request(
        RELEASES_API,
        headers={"User-Agent": "opencode-rustdesk-update", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
    except Exception as exc:
        raise RuntimeError("could not read GitHub latest release: %s" % exc)
    version = str(data.get("tag_name") or "").lstrip("v")
    if not version:
        raise RuntimeError("latest release has no tag_name")
    asset_name = ASSET_TEMPLATE % version
    asset = None
    for item in data.get("assets") or []:
        if item.get("name") == asset_name:
            asset = item
            break
    if asset is None:
        raise RuntimeError("latest release %s has no asset %s" % (version, asset_name))
    digest = str(asset.get("digest") or "")
    sha256 = digest.split("sha256:", 1)[1].strip() if digest.startswith("sha256:") else ""
    if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
        raise RuntimeError("latest asset has no valid sha256 digest in GitHub metadata")
    return {
        "version": version,
        "asset": asset_name,
        "url": asset.get("browser_download_url") or "",
        "sha256": sha256.lower(),
        "size": asset.get("size"),
        "published_at": data.get("published_at"),
        "prerelease": bool(data.get("prerelease")),
    }


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download_verified(asset, dest_dir=None):
    dest_dir = Path(dest_dir or "/var/tmp/rustdesk-updates")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / asset["asset"]
    if dest.exists() and sha256_file(dest) == asset["sha256"]:
        return dest
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(asset["url"], headers={"User-Agent": "opencode-rustdesk-update"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, open(part, "wb") as fh:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
        actual = sha256_file(part)
        if actual != asset["sha256"]:
            raise RuntimeError("sha256 mismatch: got %s expected %s" % (actual, asset["sha256"]))
        os.chmod(part, 0o644)
        os.replace(part, dest)
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
    return dest


def rpm_digest_ok(text):
    if "Header SHA256 digest: BAD" in text or "Payload SHA256 digest: BAD" in text:
        return False
    if "digests NOT OK" in text:
        return False
    if "Header SHA256 digest: OK" in text and "Payload SHA256 digest: OK" in text:
        return True
    if "digests OK" in text:
        return True
    return False


def verify_rpm(path, version):
    rc, out, err = run(["rpm", "-Kv", str(path)], timeout=30)
    text = (out or "") + "\n" + (err or "")
    if not rpm_digest_ok(text):
        return False, "rpm digest verification failed: %s" % (text.strip()[:240] or ("rc=%d" % rc))
    rc, out, err = run(["rpm", "-qp", "--qf", "%{NAME} %{VERSION}", str(path)], timeout=15)
    if rc != 0:
        return False, "rpm -qp failed: %s" % ((err or out).strip()[:200] or rc)
    parts = out.strip().split()
    if parts[:2] != ["rustdesk", version]:
        return False, "unexpected rpm identity: %s" % out.strip()[:120]
    signed = "NOTFOUND" not in text
    return True, "rpm digest OK (%s); name=rustdesk version=%s" % (
        "signed" if signed else "unsigned; external sha256 verified", version)


def service_state():
    rc, out, err = run(["systemctl", "is-active", "rustdesk.service"], timeout=5)
    active = out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown")
    rc, out, err = run(["systemctl", "is-enabled", "rustdesk.service"], timeout=5)
    enabled = out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown")
    rc, out, err = run(["ss", "-lnt"], timeout=5)
    listeners = [line.strip() for line in out.splitlines() if ":%d " % PORT in line]
    rc, out, err = run(["ss", "-lnup"], timeout=5)
    udp = [line.strip() for line in out.splitlines() if ":%d " % PORT in line]
    return {
        "active": active,
        "enabled": enabled,
        "listeners": listeners,
        "listener_count": len(listeners),
        "udp_count": len(udp),
    }


def seen_versions():
    rc, out, err = run(["rpm", "-qa"], timeout=10)
    versions = []
    if rc == 0:
        for line in out.splitlines():
            if line.startswith("rustdesk-") and line.endswith(".x86_64"):
                versions.append(line)
    return versions


def tray_pids():
    rc, out, err = run(["ps", "-eo", "pid=,args="], timeout=5)
    pids = []
    if rc != 0:
        return pids
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        pid_s, args = parts
        if "rustdesk" not in args.lower() or "--tray" not in args:
            continue
        if args.lstrip().startswith(("bash ", "sh ", "/bin/bash", "/bin/sh")):
            continue
        try:
            pids.append(int(pid_s))
        except ValueError:
            continue
    return pids


def ensure_single_tray():
    pids = tray_pids()
    if len(pids) <= 1:
        return {"count": len(pids), "kept": pids[0] if pids else None, "killed": []}
    keep = min(pids)
    killed = []
    for pid in pids:
        if pid == keep:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except OSError:
            pass
    time.sleep(0.8)
    after = tray_pids()
    return {"count": len(after), "kept": keep, "killed": killed, "after": after}


def selinux_info():
    rc, out, err = run(["getenforce"], timeout=5)
    enforcing = out.strip() or "unknown"
    rc, out, err = run(["ausearch", "-m", "avc", "-ts", "today"], timeout=15)
    matches = []
    if out:
        for line in out.splitlines():
            if "rustdesk" in line.lower():
                matches.append(line.strip()[:300])
    return {
        "enforcing": enforcing,
        "rustdesk_avc_count": len(matches),
        "sample": matches[:3],
    }


def backup_configs(owner_home):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup_dir = Path("/var/backups") / ("rustdesk-update-" + stamp)
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    copied = []
    sources = [
        ("owner", owner_home / ".config/rustdesk/RustDesk.toml"),
        ("owner", owner_home / ".config/rustdesk/RustDesk2.toml"),
        ("root", Path("/root/.config/rustdesk/RustDesk.toml")),
        ("root", Path("/root/.config/rustdesk/RustDesk2.toml")),
    ]
    for scope, path in sources:
        if path.exists():
            dest = backup_dir / ("%s-%s" % (scope, path.name))
            shutil.copy2(path, dest)
            os.chmod(dest, 0o600)
            copied.append(str(dest))
    return str(backup_dir), copied


def write_state(doc):
    path = STATE_PATH if STATE_PATH.parent.is_dir() else FALLBACK_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.tmp.%d" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return str(path)


def ensure_firewall(port):
    rc, out, err = run(["systemctl", "is-active", "firewalld.service"], timeout=5)
    active = out.strip().splitlines()[0] if out.strip() else (err.strip()[:80] or "unknown")
    if active != "active":
        return {"active": active, "skipped": True, "reason": "firewalld not active"}
    zone = "mesh"
    rc, zout, zerr = run(["firewall-cmd", "--zone=mesh", "--list-all"], timeout=10)
    if rc != 0:
        rc, dout, derr = run(["firewall-cmd", "--get-default-zone"], timeout=8)
        zone = dout.strip().splitlines()[0] if dout.strip() else "public"
        rc, zout, zerr = run(["firewall-cmd", "--zone=" + zone, "--list-all"], timeout=10)
        if rc != 0:
            return {"active": active, "zone": zone, "ok": False,
                    "error": (zerr or zout).strip()[:160] or "zone query failed"}
    rc, out, err = run(["firewall-cmd", "--permanent", "--zone=" + zone,
                        "--add-port=%d/tcp" % port], timeout=15)
    if rc != 0:
        return {"active": active, "zone": zone, "ok": False,
                "error": (err or out).strip()[:160] or ("add-port rc=%d" % rc)}
    rc, out, err = run(["firewall-cmd", "--reload"], timeout=20)
    if rc != 0:
        return {"active": active, "zone": zone, "ok": False,
                "error": (err or out).strip()[:160] or ("reload rc=%d" % rc)}
    rc, out, err = run(["firewall-cmd", "--zone=" + zone, "--list-ports"], timeout=8)
    ports = out.split()
    return {"active": active, "zone": zone, "ok": ("%d/tcp" % port) in ports,
            "port": "%d/tcp" % port, "ports": ports}


def selinux_line(info):
    if info["rustdesk_avc_count"]:
        return "SELinux=%s rustdesk_avc=%d (denials found; inspect sample)" % (
            info["enforcing"], info["rustdesk_avc_count"])
    return "SELinux=%s rustdesk_avc=0 (in-app SELinux notice is advisory only)" % info["enforcing"]


def check_update(write=False):
    installed = current_version()
    latest = fetch_latest()
    available = version_lt(installed, latest["version"]) if installed else True
    svc = service_state()
    sel = selinux_info()
    info = {
        "ts": now_iso(),
        "host": os.uname().nodename,
        "installed": installed or "unknown",
        "latest": latest["version"],
        "update_available": available,
        "asset": latest["asset"],
        "asset_sha256": latest["sha256"],
        "asset_url": latest["url"],
        "published_at": latest["published_at"],
        "service": svc,
        "selinux": sel,
    }
    if write:
        info["state_path"] = write_state(info)
    return info


def confirm_apply(yes=False):
    if yes:
        return True
    if not sys.stdin.isatty():
        say("non-interactive shell: pass --yes to confirm")
        return False
    answer = input("Download/verify latest RustDesk RPM and update now? type YES: ").strip()
    return answer == "YES"


def apply_update(yes=False, owner_override="", bootstrap_path=""):
    if os.geteuid() != 0:
        say("root privileges required for --apply")
        say("run this exact command in your terminal:")
        say("  sudo python3 %s --apply%s" % (os.path.abspath(__file__), "" if sys.stdin.isatty() else " --yes"))
        return 2
    owner, owner_home = owner_context(owner_override)
    if not bootstrap_path:
        sibling = Path(__file__).with_name("rustdesk-bootstrap.json")
        if sibling.is_file():
            bootstrap_path = str(sibling)
    installed_before = current_version()
    try:
        latest = fetch_latest()
    except RuntimeError as exc:
        say("FAIL: " + str(exc))
        return 1
    say("host=%s owner=%s installed=%s latest=%s update_available=%s" % (
        os.uname().nodename, owner, installed_before or "unknown", latest["version"],
        "yes" if (not installed_before or version_lt(installed_before, latest["version"])) else "no"))
    if not installed_before or version_lt(installed_before, latest["version"]):
        if not confirm_apply(yes):
            say("cancelled; no package changes")
            return 2
        backup_dir, copied = backup_configs(owner_home)
        say("backed up configs (%d files) to %s" % (len(copied), backup_dir))
        try:
            rpm_path = download_verified(latest)
            say("downloaded verified RPM: %s sha256=%s" % (rpm_path, latest["sha256"]))
        except Exception as exc:
            say("FAIL: download/verify failed: %s" % exc)
            return 1
        ok, detail = verify_rpm(rpm_path, latest["version"])
        if not ok:
            say("FAIL: " + detail)
            return 1
        say(detail)
        rc, out, err = run(["dnf", "install", "-y", "--nogpgcheck", str(rpm_path)], timeout=300)
        if rc != 0:
            say("FAIL: dnf install failed rc=%d: %s" % (rc, (err or out).strip()[-300:]))
            return 1
        installed_after = current_version()
        if installed_after != latest["version"]:
            say("FAIL: package version after install is %s (expected %s)" % (
                installed_after or "unknown", latest["version"]))
            return 1
        say("package upgraded %s -> %s" % (installed_before or "none", installed_after))
    else:
        say("rustdesk already at latest stable version; ensuring config + service")
    owner_cfg = owner_home / ".config/rustdesk/RustDesk2.toml"
    if owner_cfg.exists() or bootstrap_path:
        mesh_cmd = [sys.executable, str(RUST_MESH), "--config", str(owner_cfg),
                    "--apply", "--also-root", "--set-local-ip", "keep",
                    "--port", str(PORT), "--mesh-cidr", MESH_CIDR]
        if bootstrap_path:
            mesh_cmd.extend(["--bootstrap", bootstrap_path])
        rc, out, err = run(mesh_cmd, timeout=60)
        if rc != 0:
            say("WARN: rustdesk-mesh config ensure failed rc=%d: %s" % (
                rc, (err or out).strip()[-200:]))
        else:
            try:
                os.chown(owner_cfg, pwd.getpwnam(owner).pw_uid, pwd.getpwnam(owner).pw_gid)
                os.chmod(owner_cfg, 0o600)
            except (KeyError, OSError):
                pass
    else:
        say("WARN: owner config missing and no rustdesk-bootstrap.json available: %s" % owner_cfg)
    run(["systemctl", "enable", "rustdesk.service"], timeout=15)
    run(["systemctl", "restart", "rustdesk.service"], timeout=30)
    deadline = time.time() + 35.0
    svc = service_state()
    while time.time() < deadline:
        svc = service_state()
        if svc["active"] == "active" and svc["listener_count"] > 0:
            break
        time.sleep(1.0)
    if svc["active"] != "active" or svc["listener_count"] == 0:
        say("FAIL: rustdesk.service active=%s listener_count=%d" % (
            svc["active"], svc["listener_count"]))
        rc, out, err = run(["journalctl", "-u", "rustdesk", "-n", "25", "--no-pager"], timeout=10)
        if out:
            print(out)
        ok = False
    else:
        ok = True
        say("rustdesk.service active=%s enabled=%s listener=tcp/%d" % (
            svc["active"], svc["enabled"], PORT))
    fw = ensure_firewall(PORT)
    if fw.get("skipped"):
        say("firewall: skipped (%s)" % fw.get("reason", "inactive"))
    else:
        say("firewall: zone=%s port=%s %s" % (
            fw.get("zone", "?"), fw.get("port", "tcp/%d" % PORT),
            "open" if fw.get("ok") else "FAILED"))
        if fw.get("error"):
            say("firewall error: " + fw["error"])
    fw_ok = bool(fw.get("skipped") or fw.get("ok"))
    tray = ensure_single_tray()
    if tray.get("killed"):
        say("removed duplicate tray processes: %s (kept pid=%s)" % (
            tray.get("killed"), tray.get("kept")))
    sel = selinux_info()
    say(selinux_line(sel))
    if sel["sample"]:
        for line in sel["sample"]:
            say("AVC: " + line)
    state = {
        "ts": now_iso(),
        "host": os.uname().nodename,
        "owner": owner,
        "installed_before": installed_before or "unknown",
        "installed_after": current_version() or "unknown",
        "latest": latest["version"],
        "updated": installed_before != latest["version"],
        "asset": latest["asset"],
        "asset_sha256": latest["sha256"],
        "service": svc,
        "firewall": fw,
        "tray": tray,
        "selinux": sel,
        "bootstrap_available": bool(bootstrap_path),
        "ok": ok and fw_ok and current_version() == latest["version"],
    }
    state["state_path"] = write_state(state)
    say("state=%s" % state["state_path"])
    if state["ok"]:
        say("result: PASS (installed=%s listener=tcp/%d selinux_avc=%d)" % (
            state["installed_after"], PORT, sel["rustdesk_avc_count"]))
        return 0
    say("result: FAIL")
    return 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1

    check("version compare old/new", version_lt("1.5.3", "1.5.5"))
    check("version compare equal", not version_lt("1.5.5", "1.5.5"))
    check("version compare newer", not version_lt("1.6.0", "1.5.5"))
    f45 = ("Header OpenPGP DSA signature: NOTFOUND\nHeader SHA256 digest: OK\n"
           "Payload SHA256 digest: OK\nLegacy OpenPGP RSA signature: NOTFOUND\n")
    check("rpm 6.1 unsigned digest accepted", rpm_digest_ok(f45))
    check("rpm digest bad rejected", not rpm_digest_ok("Header SHA256 digest: BAD\nPayload SHA256 digest: OK\n"))
    with tempfile.TemporaryDirectory(prefix="rustdesk-update-selftest.") as tmp:
        path = Path(tmp) / "blob"
        path.write_bytes(b"rustdesk-selftest")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        check("sha256 file", sha256_file(path) == digest)
        asset = {"asset": "rustdesk-1.5.5-0.x86_64.rpm", "sha256": digest,
                 "url": "file://" + str(path)}
        got = download_verified(asset, Path(tmp) / "cache")
        check("download_verified local cache", got.exists() and sha256_file(got) == digest)
        bad = dict(asset, sha256="0" * 64, asset="bad.rpm")
        failed = False
        try:
            download_verified(bad, Path(tmp) / "cache")
        except Exception:
            failed = True
        check("sha256 mismatch rejected", failed)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--owner", default="", help="owner of the user RustDesk config when run as root")
    ap.add_argument("--bootstrap", default="", help="JSON bootstrap for a fresh node (server + public key)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.apply:
        return apply_update(yes=args.yes, owner_override=args.owner, bootstrap_path=args.bootstrap)
    try:
        info = check_update(write=False)
    except RuntimeError as exc:
        say("FAIL: " + str(exc))
        return 1
    if args.json:
        print(json.dumps(info, indent=2, sort_keys=True))
    else:
        say("installed=%s latest=%s update_available=%s asset=%s sha256=%s" % (
            info["installed"], info["latest"], "yes" if info["update_available"] else "no",
            info["asset"], info["asset_sha256"]))
        svc = info["service"]
        say("service active=%s enabled=%s listener_count=%d" % (
            svc["active"], svc["enabled"], svc["listener_count"]))
        say(selinux_line(info["selinux"]))
        if info["update_available"]:
            say("run in your terminal: sudo python3 %s --apply" % os.path.abspath(__file__))
        else:
            say("result: PASS (up to date)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
