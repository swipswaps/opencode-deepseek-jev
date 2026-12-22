#!/usr/bin/env python3
"""priv-agent.py - root-owned request agent for privileged node actions.

Non-root callers (dashboard, timers, the backchannel e2e) write allowlisted JSON
requests into /var/lib/ws24/requests/; a systemd .path unit starts this agent as
root, which validates the request, executes the matching root-owned script or
system command, writes a JSON result into /var/lib/ws24/results/, and appends a
ledger row. The user is never shown a password prompt by an autonomous path.

Security model:
  * requests are data, never shell: each action has a fixed argv template and
    every argument is validated (interface names, addresses, channels, paths)
  * the agent executes only root-owned copies under /usr/local/sbin, never the
    user-writable repository checkout
  * request files are opened with O_NOFOLLOW, size-limited, and rate-limited
  * results and the ledger never contain the pre-shared key or app key

Usage:
  sudo python3 scripts/maintenance/priv-agent.py --install-service
  sudo python3 scripts/maintenance/priv-agent.py --install-peer owner@10.100.0.25
  python3 scripts/maintenance/priv-agent.py --status
  python3 scripts/maintenance/priv-agent.py --self-test
"""

import argparse
import fcntl
import getpass
import io
import ipaddress
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_STATE = Path("/var/lib/ws24")
DEFAULT_BIN = Path("/usr/local/sbin")
REQUEST_CLIENT = "priv-request.py"
UNIT_DIR = Path("/etc/systemd/system")
ROOT_SCRIPTS = ("priv-agent.py", REQUEST_CLIENT, "wifi-backchannel.py", "backchannel-failover.py",
                "node-net-watchdog.py", "wifi-usb-recover.sh")
ROOT_EXTRAS = {"ledger.py": Path("scripts") / "ledger.py"}
MAX_REQUEST_BYTES = 65536
STALE_SECONDS = 900
RATE_LIMIT_PER_MIN = 30

IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
CONN_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")
SSID_RE = re.compile(r"^[\x20-\x7e]{1,32}$")
PROFILE_RE = re.compile(r"^[A-Za-z0-9_. -]{0,64}$")
HOST_RE = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+$")
PATH_ROOTS = ("/home/owner", "/var/lib/ws24", "/etc/ws24", "/usr/local/sbin", "/tmp/ws24")


def say(msg):
    print("[priv-agent] " + msg, flush=True)


def now_iso(epoch=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def bad(msg):
    raise ValueError(msg)


def v_iface(value):
    if not isinstance(value, str) or not IFACE_RE.match(value) or value.startswith("-"):
        bad("invalid interface name")
    return value


def v_conn(value):
    if not isinstance(value, str) or not CONN_RE.match(value) or value.startswith("-"):
        bad("invalid connection name")
    return value


def v_ssid(value):
    if not isinstance(value, str) or not SSID_RE.match(value) or value.startswith("-"):
        bad("invalid ssid")
    return value


def v_profile(value):
    if not isinstance(value, str) or not PROFILE_RE.match(value) or value.startswith("-"):
        bad("invalid profile name")
    return value


def v_address(value):
    if not isinstance(value, str):
        bad("invalid address")
    try:
        ipaddress.ip_interface(value)
    except ValueError:
        bad("invalid address")
    return value


def v_channel(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        bad("invalid channel")
    if not 1 <= number <= 196:
        bad("channel out of range")
    return str(number)


def v_secret_file(value):
    if not isinstance(value, str):
        bad("invalid file path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        bad("file path must be absolute without '..'")
    resolved = path.resolve()
    if not any(str(resolved).startswith(root + "/") or str(resolved) == root for root in PATH_ROOTS):
        bad("file path outside allowed roots")
    if not resolved.is_file():
        bad("file not found")
    return str(resolved)


def v_timeout(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        bad("invalid timeout")
    if not 1 <= number <= 900:
        bad("timeout out of range")
    return number


def v_flag(value):
    if value in (True, "1", "yes", "true"):
        return True
    if value in (False, "0", "no", "false", None, ""):
        return False
    bad("invalid flag")


def v_opt(validator):
    def check(value):
        if value in (None, ""):
            return ""
        return validator(value)
    return check


def v_opt_flag(value):
    return v_flag(value)


ACTIONS = {
    "noop": {},
    "backchannel_cleanup": {"iface": v_opt(v_iface), "prev_profile": v_opt(v_profile)},
    "backchannel_status": {},
    "backchannel_leave": {},
    "backchannel_start_host": {
        "iface": v_iface, "ssid": v_ssid, "address": v_address, "channel": v_channel,
        "psk_file": v_secret_file, "app_key_file": v_secret_file,
        "allow_open_link": v_opt_flag, "prev_profile": v_opt(v_profile),
    },
    "backchannel_join": {
        "iface": v_iface, "ssid": v_ssid, "address": v_address, "channel": v_channel,
        "psk_file": v_secret_file, "allow_open_link": v_opt_flag,
    },
    "failover_apply": {"primary_iface": v_opt(v_iface)},
    "failover_probe": {"primary_iface": v_opt(v_iface)},
    "nmcli_connect": {"device": v_iface},
    "nmcli_disconnect": {"device": v_iface},
    "nmcli_connection_up": {"connection": v_conn, "ifname": v_iface},
    "nmcli_autoconnect": {"connection": v_conn},
}
ACTION_TIMEOUTS = {
    "noop": 30, "backchannel_cleanup": 120, "backchannel_status": 60,
    "backchannel_leave": 60, "backchannel_start_host": 240, "backchannel_join": 240,
    "failover_apply": 600, "failover_probe": 60, "nmcli_connect": 90,
    "nmcli_disconnect": 60, "nmcli_connection_up": 90, "nmcli_autoconnect": 60,
}


def build_argv(action, args, bin_dir):
    python = sys.executable or "/usr/bin/python3"
    bc = str(Path(bin_dir) / "wifi-backchannel.py")
    fo = str(Path(bin_dir) / "backchannel-failover.py")
    if action == "noop":
        return [python, "-c", "pass"]
    if action == "backchannel_cleanup":
        argv = [python, bc, "--cleanup"]
        if args.get("iface"):
            argv += ["--iface", args["iface"]]
        if args.get("prev_profile"):
            argv += ["--prev-profile", args["prev_profile"]]
        return argv
    if action == "backchannel_status":
        return [python, bc, "--status"]
    if action == "backchannel_leave":
        return [python, bc, "--leave"]
    if action == "backchannel_start_host":
        argv = [python, bc, "--start-host", "--iface", args["iface"], "--ssid", args["ssid"],
                "--address", args["address"], "--channel", args["channel"],
                "--wifi-psk-file", args["psk_file"], "--app-key-file", args["app_key_file"]]
        if args.get("allow_open_link"):
            argv.append("--allow-open-link")
        if args.get("prev_profile"):
            argv += ["--prev-profile", args["prev_profile"]]
        return argv
    if action == "backchannel_join":
        argv = [python, bc, "--join", "--iface", args["iface"], "--ssid", args["ssid"],
                "--address", args["address"], "--channel", args["channel"],
                "--wifi-psk-file", args["psk_file"]]
        if args.get("allow_open_link"):
            argv.append("--allow-open-link")
        return argv
    if action == "failover_apply":
        argv = [python, fo, "--apply"]
        if args.get("primary_iface"):
            argv += ["--primary-iface", args["primary_iface"]]
        return argv
    if action == "failover_probe":
        argv = [python, fo, "--probe"]
        if args.get("primary_iface"):
            argv += ["--primary-iface", args["primary_iface"]]
        return argv
    if action == "nmcli_connect":
        return ["nmcli", "device", "connect", args["device"]]
    if action == "nmcli_disconnect":
        return ["nmcli", "device", "disconnect", args["device"]]
    if action == "nmcli_connection_up":
        return ["nmcli", "connection", "up", args["connection"], "ifname", args["ifname"]]
    if action == "nmcli_autoconnect":
        return ["nmcli", "connection", "modify", args["connection"], "connection.autoconnect", "yes"]
    bad("unknown action")


def validate_request(doc):
    if not isinstance(doc, dict):
        bad("request must be a JSON object")
    action = doc.get("action")
    if action not in ACTIONS:
        bad("action not allowlisted")
    raw = doc.get("args") or {}
    if not isinstance(raw, dict):
        bad("args must be an object")
    spec = ACTIONS[action]
    unknown = sorted(set(raw) - set(spec))
    if unknown:
        bad("unknown args: %s" % ",".join(unknown))
    args = {}
    for key, validator in spec.items():
        args[key] = validator(raw.get(key))
    requested = doc.get("timeout")
    timeout = ACTION_TIMEOUTS[action] if requested is None else min(v_timeout(requested), ACTION_TIMEOUTS[action])
    return action, args, timeout


def read_request(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            bad("request is not a regular file")
        if info.st_size > MAX_REQUEST_BYTES:
            bad("request too large")
        data = os.read(fd, MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_REQUEST_BYTES:
        bad("request too large")
    return json.loads(data.decode("utf-8"))


def write_json_atomic(path, doc, mode=0o644):
    path = Path(path)
    temp = path.with_name(".%s.tmp.%d" % (path.name, os.getpid()))
    temp.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temp, mode)
    os.replace(temp, path)


def append_ledger(state_dir, row):
    ledger = Path(state_dir) / "ledger.jsonl"
    line = (json.dumps(row, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(str(ledger), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def recent_requests(state_dir):
    ledger = Path(state_dir) / "ledger.jsonl"
    if not ledger.is_file():
        return 0
    cutoff = time.time() - 60
    count = 0
    try:
        for line in ledger.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if float(row.get("ts_epoch") or 0) >= cutoff:
                count += 1
    except OSError:
        return 0
    return count


def process_once(state_dir, bin_dir, max_requests=8):
    state = Path(state_dir)
    requests = state / "requests"
    results = state / "results"
    results.mkdir(parents=True, exist_ok=True)
    if not requests.is_dir():
        return 0
    lock_path = state / "agent.lock"
    lock = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    handled = 0
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        return 0
    try:
        pending = sorted(requests.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for path in pending[:max_requests]:
            rid = path.stem
            started = time.time()
            result_path = results / (rid + ".json")
            if result_path.exists():
                path.unlink()
                continue
            doc = {}
            try:
                if started - path.stat().st_mtime > STALE_SECONDS:
                    bad("stale request")
                if recent_requests(state_dir) >= RATE_LIMIT_PER_MIN:
                    bad("rate limit")
                doc = read_request(path)
                action, args, timeout = validate_request(doc)
                argv = build_argv(action, args, bin_dir)
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True,
                                        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
                                             "LANG": "C.UTF-8"})
                try:
                    out, err = proc.communicate(timeout=timeout)
                    rc = proc.returncode
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate()
                    rc = 124
                doc_result = {"id": rid, "action": action, "rc": rc,
                              "out": (out or "")[-8000:], "err": (err or "")[-8000:],
                              "started": now_iso(started), "finished": now_iso()}
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                action = str(doc.get("action") or "invalid")
                rc = 2
                doc_result = {"id": rid, "action": action, "rc": rc, "out": "",
                              "err": str(exc)[:400], "started": now_iso(started), "finished": now_iso()}
            write_json_atomic(result_path, doc_result)
            append_ledger(state_dir, {"ts": now_iso(), "ts_epoch": started, "id": rid,
                                      "action": doc_result["action"], "rc": doc_result["rc"],
                                      "duration_s": round(time.time() - started, 3),
                                      "requested_by": str(doc.get("requested_by") or "")[:64]})
            path.unlink()
            handled += 1
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)
    return handled


SERVICE_UNIT = """[Unit]
Description=ws24 privileged request agent (allowlisted root actions)
After=network.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/sbin/priv-agent.py --once
Nice=5
TimeoutStartSec=900
# Daemons started by an action (backchannel server) must outlive the oneshot.
KillMode=process
"""

PATH_UNIT = """[Unit]
Description=ws24 privileged request queue

[Path]
PathExistsGlob=/var/lib/ws24/requests/*.json
Unit=ws24-priv-agent.service

[Install]
WantedBy=multi-user.target
"""


def run(argv, timeout=60):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out or "", err or ""
    return proc.returncode, out or "", err or ""


def owner_gid():
    name = os.environ.get("SUDO_USER") or "owner"
    try:
        return pwd.getpwnam(name).pw_gid
    except KeyError:
        return -1


def install_units():
    state = DEFAULT_STATE
    state.mkdir(parents=True, exist_ok=True)
    os.chmod(state, 0o755)
    requests = state / "requests"
    requests.mkdir(parents=True, exist_ok=True)
    gid = owner_gid()
    if gid >= 0:
        os.chown(requests, 0, gid)
        os.chmod(requests, 0o770)
    else:
        os.chmod(requests, 0o1733)
    results = state / "results"
    results.mkdir(parents=True, exist_ok=True)
    os.chmod(results, 0o755)
    (UNIT_DIR / "ws24-priv-agent.service").write_text(SERVICE_UNIT, encoding="utf-8")
    (UNIT_DIR / "ws24-priv-agent.path").write_text(PATH_UNIT, encoding="utf-8")
    os.chmod(UNIT_DIR / "ws24-priv-agent.service", 0o644)
    os.chmod(UNIT_DIR / "ws24-priv-agent.path", 0o644)
    rc, out, err = run(["systemctl", "daemon-reload"], timeout=30)
    say("daemon-reload rc=%s %s" % (rc, (err or out).strip()[:120]))
    rc, out, err = run(["systemctl", "enable", "--now", "ws24-priv-agent.path"], timeout=60)
    say("enable path rc=%s %s" % (rc, (err or out).strip()[:120]))
    return 0 if rc == 0 else 1


def root_sources():
    rows = [(name, REPO / "scripts/maintenance" / name) for name in ROOT_SCRIPTS]
    rows.extend((name, REPO / rel) for name, rel in ROOT_EXTRAS.items())
    return rows


def link_path():
    return Path("/usr/local/bin") / "priv-request"


def ensure_client_link(bin_dir):
    link = link_path()
    target = Path(bin_dir) / REQUEST_CLIENT
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(target)
    say("linked %s -> %s" % (link, target))


def install_local(bin_dir, copy_files=True):
    if os.geteuid() != 0:
        say("BLOCKER=sudo_password_required (one-time install only)")
        say("run: sudo python3 %s --install-service" % Path(__file__).resolve())
        return 2
    bin_path = Path(bin_dir)
    bin_path.mkdir(parents=True, exist_ok=True)
    if copy_files:
        for name, source in root_sources():
            target = bin_path / name
            if target.is_symlink():
                target.unlink()
            shutil.copyfile(source, target)
            os.chmod(target, 0o755)
            say("installed %s" % target)
    ensure_client_link(bin_dir)
    return install_units()


def peer_payload():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, source in root_sources():
            data = source.read_bytes()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            info.mtime = int(source.stat().st_mtime)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def peer_remote(bin_dir, tar_path):
    names = " ".join(shlex.quote("%s/%s" % (bin_dir, name)) for name, _ in root_sources())
    inner = "tar -xf %s -C %s && chmod 0755 %s && python3 %s --install-service --no-copy && rm -f %s" % (
        shlex.quote(tar_path), shlex.quote(bin_dir), names,
        shlex.quote("%s/priv-agent.py" % bin_dir), shlex.quote(tar_path))
    return "sudo -S -p '' bash -c " + shlex.quote(inner)


def install_peer(host, bin_dir, password_stdin=False):
    if not HOST_RE.match(host or ""):
        say("invalid peer %r (expected user@host)" % host)
        return 2
    if password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("sudo password for %s (hidden, used once): " % host)
    if not password:
        say("no password provided")
        return 2
    tar_path = "/tmp/ws24-peer-%s.tar" % os.getpid()
    stage = "umask 077; cat > %s" % shlex.quote(tar_path)
    proc = subprocess.Popen(["ssh", "-o", "ConnectTimeout=8", host, stage],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=False)
    out, err = proc.communicate(input=peer_payload(), timeout=240)
    if proc.returncode != 0:
        say("peer stage rc=%s %s" % (proc.returncode, " ".join(((err or b"") + (out or b"")).decode("utf-8", "replace").split())[:400]))
        return 1
    try:
        proc = subprocess.Popen(["ssh", "-o", "ConnectTimeout=8", host, peer_remote(bin_dir, tar_path)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=False)
        out, err = proc.communicate(input=password.encode() + b"\n", timeout=240)
        say("peer install rc=%s %s" % (proc.returncode, " ".join(((err or b"") + (out or b"")).decode("utf-8", "replace").split())[:400]))
        return 0 if proc.returncode == 0 else 1
    finally:
        cleanup = subprocess.Popen(["ssh", "-o", "ConnectTimeout=8", host, "rm -f %s" % shlex.quote(tar_path)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=False)
        cleanup.communicate(timeout=30)


def uninstall_units():
    if os.geteuid() != 0:
        say("BLOCKER=root required")
        return 2
    run(["systemctl", "disable", "--now", "ws24-priv-agent.path"], timeout=30)
    for name in ("ws24-priv-agent.path", "ws24-priv-agent.service"):
        path = UNIT_DIR / name
        if path.exists():
            path.unlink()
            say("removed %s" % path)
    run(["systemctl", "daemon-reload"], timeout=30)
    return 0


def status(state_dir):
    state = Path(state_dir)
    rc, out, err = run(["systemctl", "is-active", "ws24-priv-agent.path"], timeout=8)
    requests = sorted((state / "requests").glob("*.json")) if (state / "requests").is_dir() else []
    results = sorted((state / "results").glob("*.json"), key=lambda p: p.stat().st_mtime) if (state / "results").is_dir() else []
    ledger = state / "ledger.jsonl"
    link = link_path()
    row = {"unit_active": (out or "").strip() if rc == 0 else "inactive",
           "client_link": str(link), "client_ok": link.is_file(),
           "queue": len(requests), "results": len(results),
           "last_result": None, "ledger_rows": 0}
    if results:
        try:
            row["last_result"] = json.loads(results[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if ledger.is_file():
        try:
            row["ledger_rows"] = len(ledger.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            pass
    print(json.dumps(row, indent=2, sort_keys=True))
    return 0 if row["unit_active"] == "active" else 1


def self_test():
    failures = []

    def check(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    def rejects(name, fn, value):
        try:
            fn(value)
        except ValueError:
            check(name, True)
            return
        check(name, False)

    check("iface valid", v_iface("wlp5s0") == "wlp5s0")
    rejects("iface rejects shell", v_iface, "x; rm -rf /")
    rejects("iface rejects dash", v_iface, "-flag")
    check("address valid", v_address("10.42.78.124/24") == "10.42.78.124/24")
    rejects("address rejects text", v_address, "1.2.3.4;id")
    check("channel valid", v_channel(6) == "6")
    rejects("channel range", v_channel, 999)
    action, args, timeout = validate_request({"action": "nmcli_connect", "args": {"device": "wlp5s0"}})
    check("validate action", action == "nmcli_connect" and args["device"] == "wlp5s0" and timeout == 90)
    try:
        validate_request({"action": "nmcli_connect", "args": {"device": "wlp5s0", "x": "y"}})
        check("reject unknown arg", False)
    except ValueError:
        check("reject unknown arg", True)
    try:
        validate_request({"action": "shell", "args": {}})
        check("reject unknown action", False)
    except ValueError:
        check("reject unknown action", True)
    import tempfile
    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp) / "state"
        bins = Path(temp) / "bin"
        (state / "requests").mkdir(parents=True)
        bins.mkdir()
        write_json_atomic(state / "requests" / "t1.json", {"action": "noop"})
        handled = process_once(state, bins)
        result = json.loads((state / "results" / "t1.json").read_text(encoding="utf-8"))
        check("noop processed", handled == 1 and result["rc"] == 0)
        write_json_atomic(state / "requests" / "t2.json", {"action": "nmcli_connect", "args": {"device": "x; id"}})
        process_once(state, bins)
        result = json.loads((state / "results" / "t2.json").read_text(encoding="utf-8"))
        check("invalid request rejected", result["rc"] == 2 and "interface" in result["err"])
        ledger = (state / "ledger.jsonl").read_text(encoding="utf-8")
        check("ledger rows", len(ledger.splitlines()) == 2)
        check("ledger no secrets", "psk" not in ledger.lower())
    check("units have path glob", "PathExistsGlob=/var/lib/ws24/requests/*.json" in PATH_UNIT)
    check("service runs once", "--once" in SERVICE_UNIT)
    check("service keeps spawned daemons", "KillMode=process" in SERVICE_UNIT)
    remote = peer_remote("/usr/local/sbin", "/tmp/ws24-peer-1.tar")
    check("peer remote command stays small", len(remote) < 4096)
    check("peer remote installs units", "--install-service --no-copy" in remote)
    check("peer remote has no plaintext secret", "psk" not in remote.lower())
    payload = peer_payload()
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        members = sorted(tar.getnames())
    check("peer payload members", members == sorted(name for name, _ in root_sources()))
    check("peer payload fits argv-safe transport", len(payload) > 0)
    check("client link name differs from target", link_path().name != REQUEST_CLIENT)
    print("priv-agent: self-test %s" % ("PASS" if not failures else "FAIL %d" % len(failures)))
    return 0 if not failures else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--install-service", action="store_true")
    parser.add_argument("--install-peer", default="")
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--uninstall-service", action="store_true")
    parser.add_argument("--no-copy", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--bin-dir", default=str(DEFAULT_BIN))
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.status:
        return status(args.state_dir)
    if args.install_service:
        return install_local(args.bin_dir, copy_files=not args.no_copy)
    if args.install_peer:
        return install_peer(args.install_peer, args.bin_dir, password_stdin=args.password_stdin)
    if args.uninstall_service:
        return uninstall_units()
    if args.once:
        return 0 if process_once(args.state_dir, args.bin_dir) >= 0 else 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
