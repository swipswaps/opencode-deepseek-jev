#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""mesh-direct-link.py — bounded spare-radio peer Wi-Fi for troubleshooting.

A. Read-only plan: which local radio can host/join a direct fallback.
B. Bounded root actions:
   --init-psk --psk-file PATH        create a 0600 shared PSK file (never printed)
   --start-host --iface IF --ssid S --psk-file P [--duration 900]
   --join       --iface IF --ssid S --psk-file P [--duration 900] [--use-as-default]
   --stop-host | --stop-join
The host runs a WPA2 AP with NetworkManager shared IPv4 (10.42.77.1/24) on a
spare radio; the join client gets an address on that subnet without stealing
the primary default route (unless --use-as-default). Both profiles are
autoconnect=no and expire automatically after --duration via systemd-run.

No PSK is printed or written to logs/events. Events go to the node watchdog
event log when writable. Requires root for start/join/stop because NetworkManager
polkit denies non-interactive profile changes.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

CONN_DIR = Path("/etc/NetworkManager/system-connections")
STATE_DIR_DEFAULT = Path("/var/lib/mesh-direct-link")
EVENT_CANDIDATES = [Path("/mnt/nvme/syswatch"), Path("/var/lib/syswatch"),
                    Path.home() / ".local/state/syswatch"]
DEFAULT_CHANNEL = 6
DEFAULT_DURATION = 900
HOST_SUBNET = "10.42.77.1/24"


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg):
    print("[direct-link] " + msg, flush=True)


def run(argv, timeout=15, input_text=None):
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def state_dir():
    override = os.environ.get("MESH_DIRECT_STATE_DIR")
    if override:
        return Path(override)
    for d in EVENT_CANDIDATES:
        if d.is_dir() and os.access(str(d), os.W_OK):
            return d
    if os.geteuid() == 0:
        return Path("/var/lib/syswatch")
    return Path.home() / ".local/state/syswatch"


def state_file():
    return state_dir() / "mesh-direct-link.json"


def event_file():
    return state_dir() / "node-network-events.jsonl"


def load_state():
    try:
        return json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(doc):
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def remove_state():
    try:
        state_file().unlink()
    except OSError:
        pass


def append_event(event):
    path = event_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, sort_keys=True) + "\n")
    except OSError:
        pass


def parse_nm_wifi(text):
    rows = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) < 4:
            continue
        iface, typ, state, conn = [re.sub(r"\\(.)", r"\1", p).strip() for p in parts[:4]]
        if typ != "wifi":
            continue
        rows.append({"iface": iface, "state": state,
                     "connection": "" if conn in ("--", "") else conn})
    return rows


def parse_ap_modes(text):
    modes = set()
    in_modes = False
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("Supported interface modes:"):
            in_modes = True
            continue
        if in_modes:
            if s.startswith("*"):
                modes.add(s.lstrip("*").strip())
            elif s and not s.startswith("*"):
                in_modes = False
    return sorted(modes)


def iface_driver(iface):
    try:
        p = Path("/sys/class/net") / iface / "device" / "driver"
        return Path(os.path.realpath(str(p))).name if p.exists() else ""
    except OSError:
        return ""


def iface_phy(iface):
    try:
        p = Path("/sys/class/net") / iface / "phy80211"
        return Path(os.path.realpath(str(p))).name if p.exists() else ""
    except OSError:
        return ""


def iface_modes(iface):
    phy = iface_phy(iface)
    if not phy:
        return []
    rc, out, err = run(["iw", "phy", phy, "info"], timeout=5)
    return parse_ap_modes(out) if rc == 0 else []


def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=4)
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split()
        dev = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        via = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
        if dev:
            return dev, via
    return "", ""


def scan_wifi():
    rc, out, err = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=6)
    rows = parse_nm_wifi(out) if rc == 0 else []
    primary, gw = default_route()
    for d in rows:
        d["driver"] = iface_driver(d["iface"])
        d["mac"] = ""
        try:
            d["mac"] = (Path("/sys/class/net") / d["iface"] / "address").read_text(encoding="utf-8").strip()
        except OSError:
            pass
        d["modes"] = iface_modes(d["iface"])
        d["default"] = d["iface"] == primary
    return rows, primary, gw


def plan_direct(host=False):
    devs, primary, gw = scan_wifi()
    candidates = []
    for d in devs:
        ap = "AP" in d["modes"]
        score = 0
        if ap:
            score += 4
        if not d["default"]:
            score += 3
        if d["driver"] not in ("b43", "zd1211rw"):
            score += 2
        candidates.append({"iface": d["iface"], "driver": d["driver"], "mac": d["mac"],
                           "state": d["state"], "connection": d["connection"],
                           "default": d["default"], "ap_capable": ap,
                           "modes": d["modes"], "score": score})
    candidates.sort(key=lambda x: (-x["score"], x["iface"]))
    rec = candidates[0] if candidates else None
    if host:
        hosts = [c for c in candidates if c["ap_capable"] and not c["default"]]
        if not hosts:
            hosts = [c for c in candidates if c["ap_capable"]]
        rec = hosts[0] if hosts else rec
    return {
        "ts": now_iso(),
        "primary_if": primary,
        "gateway": gw,
        "candidates": candidates,
        "recommended_iface": rec["iface"] if rec else "",
        "recommended_role": "host" if host else "client",
        "suggested_channel": DEFAULT_CHANNEL,
        "host_subnet": HOST_SUBNET,
        "note": "Use a non-primary radio for direct-link; ws24 USB rtl8xxxu has no AP mode; Darkhouse rt73usb is the best AP candidate.",
    }


def require_root():
    if os.geteuid() != 0:
        say("root required; run with sudo python3 %s ..." % os.path.abspath(__file__))
        return False
    return True


def read_psk(path):
    p = Path(path)
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
        if mode & 0o077:
            say("PSK file must be mode 0600 (got %04o)" % mode)
            return ""
        psk = p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        say("cannot read PSK file: %s" % str(exc)[:120])
        return ""
    if len(psk) < 8 or len(psk) > 63:
        say("PSK must be 8..63 characters")
        return ""
    return psk


def psk_init(path):
    if os.path.exists(path):
        say("PSK file already exists: %s" % path)
        return 0
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (secrets.token_hex(16) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    say("created PSK file %s (0600; distribute it with scp, never paste it)" % p)
    return 0


def security_block(security, psk):
    if security == "open":
        return ""
    if security == "wpa":
        proto, pairwise, group = "wpa", "tkip", "tkip"
    else:
        proto, pairwise, group = "rsn", "ccmp", "ccmp"
    if security == "sae":
        return ("[wifi-security]\n"
                "proto=rsn\n"
                "pairwise=ccmp\n"
                "group=ccmp\n"
                "pmf=2\n"
                "key-mgmt=sae\n"
                "psk=%s\n\n" % psk)
    return ("[wifi-security]\n"
            "proto=%s\n"
            "pairwise=%s\n"
            "group=%s\n"
            "key-mgmt=wpa-psk\n"
            "psk=%s\n\n" % (proto, pairwise, group, psk))


def keyfile_host(conn_id, iface, ssid, psk, channel, security="rsn"):
    return (
        "[connection]\n"
        "id=%s\n"
        "uuid=%s\n"
        "type=wifi\n"
        "interface-name=%s\n"
        "autoconnect=false\n"
        "zone=home\n\n"
        "[wifi]\n"
        "mode=ap\n"
        "ssid=%s\n"
        "band=bg\n"
        "channel=%d\n\n"
        "%s"
        "[ipv4]\n"
        "method=shared\n"
        "address1=%s\n\n"
        "[ipv6]\n"
        "method=ignore\n" % (conn_id, str(uuid.uuid4()), iface, ssid, channel,
                             security_block(security, psk), HOST_SUBNET)
    )


def join_static_address():
    ip = ""
    rc, out, err = run(["ip", "-4", "-brief", "addr", "show", "nebula0"], timeout=4)
    if rc == 0:
        for tok in out.split():
            if tok.startswith("10.100.0.") and "/" in tok:
                ip = tok.split("/", 1)[0]
                break
    try:
        octet = int(ip.rsplit(".", 1)[1])
    except (ValueError, IndexError):
        octet = 50
    return "10.42.77.%d" % (100 + (octet % 100))


def keyfile_join(conn_id, iface, ssid, psk, use_default, security="rsn", channel=6, address=None):
    return (
        "[connection]\n"
        "id=%s\n"
        "uuid=%s\n"
        "type=wifi\n"
        "interface-name=%s\n"
        "autoconnect=false\n"
        "zone=home\n\n"
        "[wifi]\n"
        "mode=infrastructure\n"
        "ssid=%s\n"
        "band=bg\n"
        "channel=%d\n\n"
        "%s"
        "[ipv4]\n"
        "method=manual\n"
        "address1=%s/24\n"
        "%s"
        "ignore-auto-dns=true\n"
        "never-default=%s\n\n"
        "[ipv6]\n"
        "method=ignore\n" % (conn_id, str(uuid.uuid4()), iface, ssid, int(channel),
                             security_block(security, psk), address or join_static_address(),
                             ("gateway=10.42.77.1\n" if use_default else ""),
                             "false" if use_default else "true")
    )


def parse_scan_security(text, ssid):
    for raw in (text or "").splitlines():
        parts = re.split(r"(?<!\\):", raw.strip(), maxsplit=1)
        if len(parts) != 2:
            continue
        name = parts[0].replace("\\:", ":").strip()
        if name != ssid:
            continue
        sec = parts[1].replace("\\:", ":").strip().upper()
        if not sec or sec in ("--", ""):
            return "open"
        if "WPA3" in sec or "SAE" in sec:
            return "sae"
        if "WPA2" in sec or "RSN" in sec:
            return "rsn"
        if "WPA" in sec:
            return "wpa"
        return "open"
    return ""


def install_profile(conn_id, content):
    if not CONN_DIR.is_dir():
        raise RuntimeError("NetworkManager system-connections directory missing")
    path = CONN_DIR / (conn_id + ".nmconnection")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    rc, out, err = run(["nmcli", "connection", "reload"], timeout=15)
    if rc != 0:
        raise RuntimeError("nmcli connection reload failed: %s" % (err or out).strip()[:160])
    return path


def watchdog_pause():
    for unit in ("node-net-watchdog.timer", "node-net-watchdog.service"):
        rc, out, err = run(["systemctl", "stop", unit], timeout=20)
        say("paused %s rc=%s" % (unit, rc))
    time.sleep(0.5)


def watchdog_resume():
    rc, out, err = run(["systemctl", "start", "node-net-watchdog.timer"], timeout=20)
    rc2, out2, err2 = run(["systemctl", "start", "--no-block", "node-net-watchdog.service"], timeout=20)
    say("resumed node-net-watchdog timer_rc=%s service_rc=%s" % (rc, rc2))


def schedule_expire(role, duration):
    unit = "mesh-direct-expire-" + secrets.token_hex(4)
    mode = "--stop-host" if role == "host" else "--stop-join"
    rc, out, err = run(["systemd-run", "--collect", "--unit=" + unit,
                        "--on-active=%ds" % int(duration),
                        "/usr/bin/python3", str(Path(__file__).resolve()), mode], timeout=15)
    if rc != 0:
        say("warning: automatic teardown timer failed: %s" % ((err or out).strip()[:140]))
        return ""
    say("scheduled automatic teardown in %ds (%s.timer)" % (duration, unit))
    return unit


def cancel_expire(unit):
    if not unit:
        return
    run(["systemctl", "stop", unit + ".timer", unit + ".service"], timeout=15)


def profile_exists(conn_id):
    rc, out, err = run(["nmcli", "-g", "connection.id", "connection", "show", conn_id], timeout=8)
    return rc == 0 and out.strip() == conn_id


def cleanup_profile(conn_id, unit=""):
    run(["nmcli", "connection", "down", conn_id], timeout=15)
    if profile_exists(conn_id):
        run(["nmcli", "connection", "delete", conn_id], timeout=15)
    cancel_expire(unit)
    keyfile = CONN_DIR / (conn_id + ".nmconnection")
    try:
        if keyfile.exists():
            keyfile.unlink()
    except OSError:
        pass
    run(["nmcli", "connection", "reload"], timeout=10)


def start_host(iface, ssid, psk_file, channel, duration, allow_open=False, secure_only=False):
    if not require_root():
        return 2
    psk = read_psk(psk_file)
    if not psk:
        return 2
    devs, primary, gw = scan_wifi()
    match = next((d for d in devs if d["iface"] == iface), None)
    if not match:
        say("wireless interface not found: %s" % iface)
        return 2
    if iface == primary:
        say("refusing to host AP on primary default-route radio %s; pass a spare radio" % iface)
        return 2
    modes = match.get("modes") or []
    if "AP" not in modes:
        say("interface %s driver=%s does not advertise AP mode" % (iface, match.get("driver")))
        return 2
    conn_id = "mesh-direct-host-" + secrets.token_hex(3)
    watchdog_pause()
    if secure_only:
        modes = ["sae", "rsn"]
    else:
        modes = ["rsn", "wpa"] + (["open"] if allow_open else [])
    rc = 1
    detail = ""
    selected = ""
    for security in modes:
        install_profile(conn_id, keyfile_host(conn_id, iface, ssid, psk, channel, security))
        rc, out, err = run(["nmcli", "connection", "up", conn_id, "ifname", iface], timeout=45)
        detail = " ".join((err or out).split())[:220]
        if rc == 0:
            selected = security
            say("host AP security=%s active attempt rc=0" % security)
            break
        say("host AP security=%s failed rc=%s: %s" % (security, rc, detail[:160]))
        cleanup_profile(conn_id)
    if rc != 0:
        watchdog_resume()
        say("host AP activation failed rc=%s: %s" % (rc, detail))
        append_event({"ts": now_iso(), "type": "direct_link", "action": "start_host",
                      "ok": False, "iface": iface, "ssid": ssid, "rc": rc, "detail": detail})
        return 1
    state = {"role": "host", "iface": iface, "profile": conn_id, "ssid": ssid,
             "security": selected, "channel": channel, "subnet": HOST_SUBNET, "started": now_iso(),
             "expires_in_s": int(duration), "watchdog_paused": True, "expire_unit": ""}
    write_state(state)
    unit = schedule_expire("host", duration)
    state["expire_unit"] = unit
    write_state(state)
    append_event({"ts": now_iso(), "type": "direct_link", "action": "start_host",
                  "ok": True, "iface": iface, "ssid": ssid, "security": selected,
                  "channel": channel, "duration_s": int(duration), "subnet": HOST_SUBNET})
    say("host AP active iface=%s profile=%s ssid=%s security=%s channel=%s subnet=%s expires=%ds" % (
        iface, conn_id, ssid, selected, channel, HOST_SUBNET, duration))
    return 0


def join_link(iface, ssid, psk_file, duration, use_default, allow_open=False, secure_only=False):
    if not require_root():
        return 2
    psk = read_psk(psk_file)
    if not psk:
        return 2
    devs, primary, gw = scan_wifi()
    match = next((d for d in devs if d["iface"] == iface), None)
    if not match:
        say("wireless interface not found: %s" % iface)
        return 2
    if iface == primary:
        say("refusing to join direct link on primary default-route radio %s" % iface)
        return 2
    conn_id = "mesh-direct-join-" + secrets.token_hex(3)
    watchdog_pause()
    rc_scan, scan_out, scan_err = run(["nmcli", "-t", "-f", "SSID,SECURITY",
                                       "device", "wifi", "list", "ifname", iface,
                                       "--rescan", "yes"], timeout=20)
    scanned = parse_scan_security(scan_out if rc_scan == 0 else "", ssid)
    if secure_only:
        if scanned in ("sae", "rsn"):
            modes = [scanned]
        elif scanned in ("wpa", "open"):
            modes = []
        else:
            modes = ["sae", "rsn"]
    else:
        modes = [scanned] if scanned in ("sae", "rsn", "wpa") else (
            ["sae", "rsn", "wpa"] if not scanned else [])
        if scanned == "open":
            modes = ["open"] if allow_open else []
        if allow_open and "open" not in modes:
            modes.append("open")
    if not modes:
        watchdog_resume()
        if secure_only:
            say("join refused: AP security=%s is not WPA2/WPA3 (secure-only)" % scanned)
        else:
            say("join refused: AP security=%s requires --allow-open" % scanned)
        return 2
    rc = 1
    detail = ""
    selected = ""
    for security in modes:
        install_profile(conn_id, keyfile_join(conn_id, iface, ssid, psk, use_default,
                                              security, channel=6))
        rc, out, err = run(["nmcli", "--wait", "60", "connection", "up", conn_id, "ifname", iface], timeout=80)
        detail = " ".join((err or out).split())[:220]
        if rc == 0:
            selected = security
            break
        say("join security=%s failed rc=%s: %s" % (security, rc, detail[:160]))
        cleanup_profile(conn_id)
    if rc != 0:
        watchdog_resume()
        say("join activation failed rc=%s: %s" % (rc, detail))
        append_event({"ts": now_iso(), "type": "direct_link", "action": "join",
                      "ok": False, "iface": iface, "ssid": ssid, "rc": rc, "detail": detail})
        return 1
    state = {"role": "client", "iface": iface, "profile": conn_id, "ssid": ssid,
             "security": selected, "started": now_iso(), "expires_in_s": int(duration),
             "use_as_default": bool(use_default), "watchdog_paused": True, "expire_unit": ""}
    write_state(state)
    unit = schedule_expire("client", duration)
    state["expire_unit"] = unit
    write_state(state)
    append_event({"ts": now_iso(), "type": "direct_link", "action": "join",
                  "ok": True, "iface": iface, "ssid": ssid, "security": selected,
                  "use_as_default": bool(use_default), "duration_s": int(duration)})
    say("joined direct link iface=%s profile=%s ssid=%s security=%s default=%s expires=%ds" % (
        iface, conn_id, ssid, selected, use_default, duration))
    return 0


def stop_link(role):
    if not require_root():
        return 2
    state = load_state()
    if not state or state.get("role") != role:
        say("no active direct-link state for role=%s" % role)
        return 1
    conn_id = state.get("profile") or ""
    cleanup_profile(conn_id, state.get("expire_unit") or "")
    if state.get("watchdog_paused"):
        watchdog_resume()
    remove_state()
    append_event({"ts": now_iso(), "type": "direct_link", "action": "stop_" + role,
                  "ok": True, "iface": state.get("iface") or "", "ssid": state.get("ssid") or ""})
    say("stopped direct-link role=%s profile=%s" % (role, conn_id))
    return 0


def status():
    state = load_state()
    doc = {"ts": now_iso(), "state": state, "plan": plan_direct(host=state.get("role") == "host")}
    print(json.dumps(doc, indent=2, sort_keys=True))
    return 0


def selftest():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    modes = parse_ap_modes("Supported interface modes:\n\t\t * IBSS\n\t\t * managed\n\t\t * AP\n\t\t * monitor\n\tSoftware interface modes (can always be added):\n")
    check("AP mode parser", "AP" in modes and "managed" in modes and "IBSS" in modes)
    kf = keyfile_host("id", "wlpX", "ssid", "dummy-pass", 6)
    check("AP keyfile AP/shared RSN", "mode=ap" in kf and "method=shared" in kf and
          "proto=rsn" in kf and "pairwise=ccmp" in kf and "group=ccmp" in kf)
    check("AP keyfile WPA1", "proto=wpa" in keyfile_host("id", "wlpX", "ssid", "dummy-pass", 6, "wpa") and
          "pairwise=tkip" in keyfile_host("id", "wlpX", "ssid", "dummy-pass", 6, "wpa"))
    check("AP keyfile open", "wifi-security" not in keyfile_host("id", "wlpX", "ssid", "dummy-pass", 6, "open"))
    kf3 = keyfile_host("id", "wlpX", "ssid", "dummy-pass", 6, "sae")
    check("AP keyfile WPA3-SAE", "key-mgmt=sae" in kf3 and "pmf=2" in kf3 and "pairwise=ccmp" in kf3)
    check("scan WPA3 parser", parse_scan_security("opencode-direct:WPA3 WPA2\n", "opencode-direct") == "sae")
    check("scan security parser", parse_scan_security("opencode-direct:WPA2 WPA1\nother:--\n", "opencode-direct") == "rsn" and
          parse_scan_security("opencode-direct:--\n", "opencode-direct") == "open")
    jk = keyfile_join("id", "wlpX", "ssid", "dummy-pass", False)
    check("join keyfile static never-default+channel", "never-default=true" in jk and "mode=infrastructure" in jk and
          "band=bg" in jk and "channel=6" in jk and "method=manual" in jk and "address1=10.42.77." in jk)
    jk2 = keyfile_join("id", "wlpX", "ssid", "dummy-pass", True)
    check("join keyfile opt-in default", "never-default=false" in jk2)
    nm = parse_nm_wifi("wlp5s0:wifi:connected:belkin2 1\nwlp0s16f0u1:wifi:disconnected:\neth0:ethernet:connected:eth\n")
    check("nm parser filters wifi", len(nm) == 2 and nm[0]["connection"] == "belkin2 1")
    check("plan returns candidates", isinstance(plan_direct(host=True).get("candidates"), list))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--host", action="store_true")
    parser.add_argument("--init-psk", action="store_true")
    parser.add_argument("--psk-file", default="/etc/mesh-direct-link.psk")
    parser.add_argument("--start-host", action="store_true")
    parser.add_argument("--join", action="store_true")
    parser.add_argument("--stop-host", action="store_true")
    parser.add_argument("--stop-join", action="store_true")
    parser.add_argument("--iface", default="")
    parser.add_argument("--ssid", default="opencode-direct")
    parser.add_argument("--channel", type=int, default=DEFAULT_CHANNEL)
    parser.add_argument("--duration", type=int, default=DEFAULT_DURATION)
    parser.add_argument("--use-as-default", action="store_true")
    parser.add_argument("--allow-open", action="store_true")
    parser.add_argument("--secure-only", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return selftest()
    if args.init_psk:
        return psk_init(args.psk_file)
    if args.plan:
        print(json.dumps(plan_direct(host=args.host), indent=2, sort_keys=True))
        return 0
    if args.status:
        return status()
    if args.stop_host:
        return stop_link("host")
    if args.stop_join:
        return stop_link("client")
    if args.start_host:
        if not args.iface:
            say("--start-host requires --iface")
            return 2
        return start_host(args.iface, args.ssid, args.psk_file, args.channel, args.duration,
                          allow_open=args.allow_open, secure_only=args.secure_only)
    if args.join:
        if not args.iface:
            say("--join requires --iface")
            return 2
        return join_link(args.iface, args.ssid, args.psk_file, args.duration, args.use_as_default,
                         allow_open=args.allow_open, secure_only=args.secure_only)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
