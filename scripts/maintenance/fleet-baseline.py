#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""fleet-baseline.py — capture/audit desktop & taskbar baseline for every mesh node.

Captures stable per-node baseline (OS/kernel, desktop session, XFCE panel XML
hash/config/plugins, top-panel geometry/strut, packages, autostart, core
services, network/root filesystem) from ws24 locally and Lighthouse/Darkhouse
over SSH (plus planned placeholders). `--audit` re-collects live state and
reports drift, separating "panel process/config missing" from the common
"XFCE panel exists but an active fullscreen window covers it" case.

Usage:
  python3 scripts/maintenance/fleet-baseline.py --capture
  python3 scripts/maintenance/fleet-baseline.py --audit
  python3 scripts/maintenance/fleet-baseline.py --show
  python3 scripts/maintenance/fleet-baseline.py --self-test
"""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PEERS = Path("/mnt/nvme/syswatch/topology-peers.json")
STATE_DIR = Path("/mnt/nvme/syswatch")
OUT_NVME = STATE_DIR / "fleet-baseline.json"
AUDIT_NVME = STATE_DIR / "fleet-baseline-audit.json"
OUT_REPO = REPO / "data" / "observability" / "fleet-baseline.json"
AUDIT_REPO = REPO / "data" / "observability" / "fleet-baseline-audit.json"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=7", "-o", "StrictHostKeyChecking=accept-new"]

COLLECTOR = r'''
import hashlib, json, os, pwd, re, socket, subprocess, sys, time
import xml.etree.ElementTree as ET
from pathlib import Path

def run(argv, timeout=5, env=None):
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as e:
        return 124, "", str(e)[:160]

def panel_env():
    env = dict(os.environ)
    panel_pid = None
    for ent in Path("/proc").iterdir():
        if not ent.name.isdigit():
            continue
        try:
            if (ent / "comm").read_text(encoding="utf-8", errors="replace").strip() == "xfce4-panel":
                panel_pid = int(ent.name)
                raw = (ent / "environ").read_bytes().split(b"\0")
                for item in raw:
                    if b"=" not in item:
                        continue
                    k, v = item.split(b"=", 1)
                    env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
                break
        except OSError:
            continue
    user = pwd.getpwuid(os.getuid()).pw_name
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    if not env.get("XAUTHORITY"):
        for cand in ("/run/lightdm/%s/xauthority" % user, str(Path.home() / ".Xauthority")):
            if Path(cand).exists():
                env["XAUTHORITY"] = cand
                break
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and Path("/run/user/%d/bus" % os.getuid()).exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/%d/bus" % os.getuid()
    if not env.get("XDG_RUNTIME_DIR") and Path("/run/user/%d" % os.getuid()).exists():
        env["XDG_RUNTIME_DIR"] = "/run/user/%d" % os.getuid()
    return env, panel_pid

def parse_panel_xml():
    p = Path.home() / ".config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml"
    out = {"path": str(p), "exists": p.exists(), "sha256": None, "panels": [], "plugins": {}, "backups": 0}
    try:
        out["backups"] = len(list(p.parent.glob("xfce4-panel.xml*"))) - 1 if p.exists() else 0
    except OSError:
        pass
    if not p.exists():
        return out
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
        out["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        root = ET.fromstring(text)
        plugins = {}
        for prop in root.findall(".//property[@name='plugins']/property"):
            name = prop.attrib.get("name", "")
            if name.startswith("plugin-") and "value" in prop.attrib:
                plugins[name.split("-", 1)[1]] = prop.attrib.get("value", "")
        out["plugins"] = plugins
        panels_prop = root.find(".//property[@name='panels']")
        if panels_prop is not None:
            for pp in panels_prop.findall("property"):
                name = pp.attrib.get("name", "")
                if not name.startswith("panel-"):
                    continue
                info = {"id": name}
                for child in pp.findall("property"):
                    cn = child.attrib.get("name", "")
                    if cn == "plugin-ids":
                        info[cn] = [v.text.strip() for v in child.findall("value") if v.text and v.text.strip().isdigit()]
                    elif cn in ("position", "length", "size", "position-locked", "autohide-behavior", "icon-size"):
                        info[cn] = child.attrib.get("value", "")
                out["panels"].append(info)
    except Exception as e:
        out["parse_error"] = str(e)[:160]
    return out

def process_counts():
    names = ("xfce4-panel", "xfwm4", "xfdesktop", "xfce4-session", "xfce4-terminal", "nm-applet", "xfconfd")
    found = {n: 0 for n in names}
    for ent in Path("/proc").iterdir():
        if not ent.name.isdigit():
            continue
        try:
            comm = (ent / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if comm in found:
            found[comm] += 1
    return found

def screen_size(env):
    rc, out, err = run(["xprop", "-root", "_NET_DESKTOP_GEOMETRY"], timeout=4, env=env)
    m = re.search(r"=\s*(\d+)\s*,\s*(\d+)", out or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    rc, out, err = run(["wmctrl", "-d"], timeout=4, env=env)
    m = re.search(r"DG:\s*(\d+)x(\d+)", out or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    rc, out, err = run(["xrandr", "--current"], timeout=4, env=env)
    m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", out or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    return 1280, 720

def x11_geometries(env, ids):
    try:
        import ctypes, ctypes.util
        libname = ctypes.util.find_library("X11") or "libX11.so.6"
        x11 = ctypes.CDLL(libname)
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        dpy = x11.XOpenDisplay((env.get("DISPLAY") or ":0").encode())
        if not dpy:
            return {}
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        root = x11.XDefaultRootWindow(dpy)
        x11.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                     ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
                                     ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        x11.XGetGeometry.restype = ctypes.c_int
        x11.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                              ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                                              ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        x11.XTranslateCoordinates.restype = ctypes.c_int
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        out = {}
        for wid in ids:
            try:
                w = int(wid, 16)
            except Exception:
                continue
            rr = ctypes.c_ulong(); gx = ctypes.c_int(); gy = ctypes.c_int()
            gw = ctypes.c_uint(); gh = ctypes.c_uint(); gb = ctypes.c_uint(); gd = ctypes.c_uint()
            rc = x11.XGetGeometry(dpy, ctypes.c_ulong(w), ctypes.byref(rr), ctypes.byref(gx), ctypes.byref(gy),
                                  ctypes.byref(gw), ctypes.byref(gh), ctypes.byref(gb), ctypes.byref(gd))
            if not rc or gw.value == 0 or gh.value == 0:
                continue
            dx = ctypes.c_int(); dy = ctypes.c_int(); child = ctypes.c_ulong()
            x11.XTranslateCoordinates(dpy, ctypes.c_ulong(w), root, 0, 0, ctypes.byref(dx),
                                      ctypes.byref(dy), ctypes.byref(child))
            out[wid] = {"x": dx.value, "y": dy.value, "w": int(gw.value), "h": int(gh.value),
                        "map_state": "IsViewable"}
        x11.XCloseDisplay(dpy)
        return out
    except Exception:
        return {}

def list_windows(env):
    wins = []
    rc, out, err = run(["wmctrl", "-lG"], timeout=5, env=env)
    if rc == 0 and out.strip():
        for line in out.splitlines():
            f = line.split(None, 7)
            if len(f) < 7:
                continue
            try:
                wid = f[0]
                x, y, w, h = int(f[2]), int(f[3]), int(f[4]), int(f[5])
            except ValueError:
                continue
            title = f[7] if len(f) > 7 else ""
            rc2, state_out, _ = run(["xprop", "-id", wid, "_NET_WM_STATE", "WM_CLASS"], timeout=3, env=env)
            state = []
            wm_class = ""
            for sl in (state_out or "").splitlines():
                if sl.startswith("_NET_WM_STATE"):
                    state = re.findall(r"_NET_WM_STATE_[A-Z0-9_]+", sl)
                elif sl.startswith("WM_CLASS"):
                    wm_class = sl.split("=", 1)[1].strip()
            rc3, stat_out, _ = run(["xwininfo", "-id", wid, "-stats"], timeout=3, env=env)
            m = re.search(r"Map State:\s*(\S+)", stat_out or "")
            wins.append({"id": wid, "x": x, "y": y, "w": w, "h": h, "title": title,
                         "class": wm_class, "state": state, "map_state": m.group(1) if m else "unknown"})
        return wins
    rc, out, err = run(["xprop", "-root", "_NET_CLIENT_LIST"], timeout=4, env=env)
    ids = re.findall(r"0x[0-9a-fA-F]+", out or "")
    geos = x11_geometries(env, ids)
    for wid in ids:
        try:
            rc2, st, _ = run(["xprop", "-id", wid, "_NET_WM_STATE", "WM_CLASS", "WM_NAME", "WM_NAME(UTF8_STRING)"], timeout=3, env=env)
        except Exception:
            continue
        title = ""
        wm_class = ""
        for sl in (st or "").splitlines():
            if sl.startswith("WM_NAME") and not title:
                title = sl.split("=", 1)[-1].strip().strip('"')
            elif sl.startswith("WM_CLASS"):
                wm_class = sl.split("=", 1)[-1].strip()
        g = geos.get(wid) or {"x": 0, "y": 0, "w": 0, "h": 0, "map_state": "unknown"}
        wins.append({"id": wid, "x": g.get("x", 0), "y": g.get("y", 0), "w": g.get("w", 0), "h": g.get("h", 0),
                     "title": title, "class": wm_class,
                     "state": re.findall(r"_NET_WM_STATE_[A-Z0-9_]+", st or ""),
                     "map_state": g.get("map_state", "unknown")})
    return wins

def active_window_id(env):
    rc, out, err = run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=3, env=env)
    ids = re.findall(r"0x[0-9a-fA-F]+", out or "")
    return ids[0] if ids else ""

def main():
    env, panel_pid = panel_env()
    errors = []
    screen_w, screen_h = screen_size(env)
    wins = list_windows(env)
    active_id = active_window_id(env)
    for w in wins:
        w["active"] = (str(w.get("id", "")).lower() == active_id.lower())
    panel_wins = [w for w in wins if "xfce4-panel" in (w.get("title", "") + " " + w.get("class", "")).lower()]
    for w in panel_wins:
        rc, out, err = run(["xprop", "-id", w["id"], "_NET_WM_STRUT_PARTIAL"], timeout=3, env=env)
        m = re.search(r"=\s*(.*)", out or "")
        w["strut_partial"] = [int(x) for x in re.findall(r"\d+", m.group(1))] if m else []
    primaries = [w for w in panel_wins if w["y"] <= 4 and w["w"] >= int(screen_w * 0.6)]
    primary = sorted(primaries, key=lambda w: (-w["w"], w["y"]))[0] if primaries else None
    fullscreens = [w for w in wins if "_NET_WM_STATE_FULLSCREEN" in (w.get("state") or [])]
    covering = []
    if primary:
        px1, py1, px2, py2 = primary["x"], primary["y"], primary["x"] + primary["w"], primary["y"] + primary["h"]
        for w in fullscreens:
            ix = max(0, min(px2, w["x"] + w["w"]) - max(px1, w["x"]))
            iy = max(0, min(py2, w["y"] + w["h"]) - max(py1, w["y"]))
            if ix > 0 and iy > 0:
                covering.append(w)
    active = next((w for w in wins if w.get("active")), None)
    panel_processes = process_counts()
    taskbar = {
        "panel_process_count": panel_processes.get("xfce4-panel", 0),
        "panel_pid": panel_pid,
        "panel_windows": panel_wins,
        "primary_panel": primary,
        "primary_panel_viewable": bool(primary and primary.get("map_state") == "IsViewable"
                                       and primary["x"] >= 0 and primary["y"] >= 0
                                       and primary["x"] + primary["w"] <= screen_w + 2
                                       and primary["y"] + primary["h"] <= screen_h + 2),
        "fullscreen_windows": fullscreens,
        "covered_by_fullscreen": bool(covering),
        "covering_windows": covering,
        "visible": bool(primary and primary.get("map_state") == "IsViewable" and not covering),
    }
    desktop = {
        "display": env.get("DISPLAY", ""),
        "xauthority": env.get("XAUTHORITY", ""),
        "session_desktop": env.get("XDG_SESSION_DESKTOP") or env.get("XDG_CURRENT_DESKTOP") or env.get("DESKTOP_SESSION", ""),
        "current_desktop": env.get("XDG_CURRENT_DESKTOP", ""),
        "desktop_session": env.get("DESKTOP_SESSION", ""),
        "active_window": {k: active.get(k) for k in ("id", "title", "class", "x", "y", "w", "h", "state")} if active else None,
        "screen": {"w": screen_w, "h": screen_h},
    }
    packages = {}
    rc, out, err = run(["rpm", "-q", "--qf", "%{NAME}=%{EVR}.%{ARCH}\n",
                        "xfce4-panel", "xfwm4", "xfce4-session", "xfce4-terminal",
                        "network-manager-applet", "xfce4-power-manager"], timeout=6)
    for line in (out or "").splitlines():
        if "=" in line and "not installed" not in line:
            k, v = line.split("=", 1)
            packages[k] = v
    core_services = {}
    for unit in ("NetworkManager", "nebula", "tailscaled", "sshd", "docker", "earlyoom", "lightdm"):
        rc, out, err = run(["systemctl", "is-active", unit], timeout=4)
        core_services[unit] = (out or "").strip() or ("missing" if "could not be found" in (err or "") else "rc=%s" % rc)
    def failed(system=True):
        argv = ["systemctl"] + ([] if system else ["--user"]) + ["--failed", "--plain", "--no-legend"]
        rc, out, err = run(argv, timeout=6, env=env)
        return [l.strip().split()[0] for l in (out or "").splitlines() if l.strip()]
    autostart = []
    adir = Path.home() / ".config/autostart"
    if adir.is_dir():
        autostart = sorted(p.name for p in adir.glob("*.desktop"))
    rc, ip_out, err = run(["ip", "-4", "-o", "addr", "show", "scope", "global"], timeout=4)
    rc, route_out, err = run(["ip", "-4", "route", "show", "default"], timeout=4)
    rc, fs_out, err = run(["findmnt", "-no", "SOURCE,FSTYPE,OPTIONS", "/"], timeout=4)
    osrel = ""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                osrel = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    mem_kb = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
    except OSError:
        pass
    user = pwd.getpwuid(os.getuid()).pw_name
    doc = {
        "ok": True,
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hostname": socket.gethostname(),
        "user": user,
        "os": osrel,
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "cpus": os.cpu_count(),
        "mem_total_kb": mem_kb,
        "uptime_s": float(Path("/proc/uptime").read_text().split()[0]) if Path("/proc/uptime").exists() else None,
        "desktop": desktop,
        "panel_config": parse_panel_xml(),
        "taskbar": taskbar,
        "packages": packages,
        "autostart": autostart,
        "core_services": core_services,
        "failed_system_units": failed(True),
        "failed_user_units": failed(False),
        "network": {"addresses": (ip_out or "").splitlines(), "default_routes": (route_out or "").splitlines()},
        "root_fs": (fs_out or "").strip(),
        "errors": errors,
    }
    print(json.dumps(doc, sort_keys=True))

if __name__ == "__main__":
    main()
'''


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def call(argv, timeout=15, stdin_text=None):
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(input=stdin_text, timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def nodes():
    items = [{"name": "ws24", "mesh_ip": "10.100.0.24", "user": "owner", "local": True, "planned": False}]
    try:
        peers = json.loads(PEERS.read_text(encoding="utf-8"))
    except Exception:
        peers = []
    for p in peers if isinstance(peers, list) else []:
        if not isinstance(p, dict) or not p.get("mesh_ip"):
            continue
        items.append({"name": p.get("name") or p["mesh_ip"], "mesh_ip": p["mesh_ip"],
                      "user": p.get("user") or "owner", "local": False,
                      "planned": bool(p.get("planned"))})
    return items


def collect_local():
    rc, out, err = call([sys.executable, "-c", COLLECTOR], timeout=35)
    if rc != 0:
        return {"ok": False, "error": (err or out).strip()[:300] or "local collector rc=%s" % rc}
    try:
        return json.loads(out)
    except Exception as exc:
        return {"ok": False, "error": "local JSON parse failed: %s" % str(exc)[:160]}


def collect_remote(node):
    target = "%s@%s" % (node.get("user", "owner"), node["mesh_ip"])
    rc, out, err = call(["ssh", *SSH_OPTS, target, "/usr/bin/python3 -"], timeout=40, stdin_text=COLLECTOR)
    if rc != 0:
        return {"ok": False, "error": (err or out).strip()[:300] or "ssh rc=%s" % rc}
    try:
        return json.loads(out)
    except Exception as exc:
        return {"ok": False, "error": "remote JSON parse failed: %s" % str(exc)[:160]}


def make_baseline(live):
    if not live or not live.get("ok"):
        return None
    pc = live.get("panel_config") or {}
    tb = live.get("taskbar") or {}
    primary = tb.get("primary_panel") or {}
    return {
        "hostname": live.get("hostname"),
        "os": live.get("os"),
        "kernel": live.get("kernel"),
        "arch": live.get("arch"),
        "cpus": live.get("cpus"),
        "mem_total_kb": live.get("mem_total_kb"),
        "desktop": {"session_desktop": (live.get("desktop") or {}).get("session_desktop"),
                    "screen": (live.get("desktop") or {}).get("screen")},
        "taskbar": {
            "panel_config_sha256": pc.get("sha256"),
            "panels": pc.get("panels", []),
            "plugins": pc.get("plugins", {}),
            "primary_panel_height": primary.get("h"),
            "primary_panel_y": primary.get("y"),
            "primary_panel_strut": primary.get("strut_partial", []),
            "panel_window_count": len(tb.get("panel_windows", [])),
        },
        "packages": live.get("packages", {}),
        "autostart": live.get("autostart", []),
        "core_services": live.get("core_services", {}),
        "failed_system_units": live.get("failed_system_units", []),
        "failed_user_units": live.get("failed_user_units", []),
        "root_fs": live.get("root_fs"),
        "network_interfaces": [a.split()[1] for a in live.get("network", {}).get("addresses", []) if len(a.split()) > 1],
    }


def compact_live(live):
    if not live or not live.get("ok"):
        return {"ok": False, "error": live.get("error") if isinstance(live, dict) else "unavailable"}
    tb = live.get("taskbar") or {}
    desk = live.get("desktop") or {}
    return {
        "ok": True,
        "hostname": live.get("hostname"),
        "taskbar_visible": tb.get("visible"),
        "panel_process_count": tb.get("panel_process_count"),
        "covered_by_fullscreen": tb.get("covered_by_fullscreen"),
        "covering_windows": [{"id": w.get("id"), "title": w.get("title"), "class": w.get("class")}
                             for w in (tb.get("covering_windows") or [])],
        "active_window": desk.get("active_window"),
        "panel_config_sha256": (live.get("panel_config") or {}).get("sha256"),
        "panel_count": len((live.get("panel_config") or {}).get("panels", [])),
        "failed_system_units": live.get("failed_system_units", []),
    }


def capture():
    doc = {"schema": 1, "captured_at": now_iso(), "nodes": {}}
    for node in nodes():
        if node.get("planned"):
            doc["nodes"][node["name"]] = {"name": node["name"], "mesh_ip": node["mesh_ip"],
                                          "planned": True, "online": False, "baseline": None}
            print("%-12s planned %s" % (node["name"], node["mesh_ip"]))
            continue
        live = collect_local() if node.get("local") else collect_remote(node)
        entry = {"name": node["name"], "mesh_ip": node["mesh_ip"],
                 "online": bool(live.get("ok")), "baseline": make_baseline(live),
                 "captured_live": compact_live(live)}
        if not live.get("ok"):
            entry["error"] = live.get("error")
        doc["nodes"][node["name"]] = entry
        print("%-12s %s %s taskbar_visible=%s panel_sha=%s" % (
            node["name"], node["mesh_ip"], "online" if live.get("ok") else "ERROR",
            entry["captured_live"].get("taskbar_visible"),
            (entry["captured_live"].get("panel_config_sha256") or "-")[:12]))
    for target in (OUT_NVME, OUT_REPO):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    print("baseline: %s (repo copy %s)" % (OUT_NVME, OUT_REPO))
    return 0 if all(not n.get("online") or n.get("baseline") for n in doc["nodes"].values()) else 1


def compare_node(name, base_doc, live):
    findings = []
    if not live or not live.get("ok"):
        return [{"code": "node_unreachable", "severity": "error",
                 "message": "%s unreachable: %s" % (name, (live or {}).get("error", "no data")[:160])}]
    b = base_doc.get("baseline") or {}
    tb = live.get("taskbar") or {}
    pc = live.get("panel_config") or {}
    btb = b.get("taskbar") or {}
    if not tb.get("panel_process_count"):
        findings.append({"code": "panel_process_missing", "severity": "error",
                         "message": "xfce4-panel process is not running", "evidence": tb.get("panel_windows")})
    if not tb.get("primary_panel"):
        findings.append({"code": "panel_window_missing", "severity": "error",
                         "message": "no viewable full-width primary XFCE panel window exists",
                         "evidence": tb.get("panel_windows")})
    elif tb.get("covered_by_fullscreen"):
        cov = tb.get("covering_windows") or []
        findings.append({"code": "hidden_by_fullscreen", "severity": "warning",
                         "message": "taskbar/panel exists but is covered by a fullscreen window; exit fullscreen (F11) or run: wmctrl -i -r <ID> -b remove,fullscreen",
                         "evidence": [{"id": w.get("id"), "title": w.get("title"), "class": w.get("class")} for w in cov]})
    if btb.get("panel_config_sha256") and pc.get("sha256") != btb.get("panel_config_sha256"):
        findings.append({"code": "panel_config_drift", "severity": "warning",
                         "message": "xfce4-panel.xml hash differs from baseline",
                         "evidence": {"baseline": btb.get("panel_config_sha256"), "current": pc.get("sha256")}})
    if btb.get("panels") is not None and pc.get("panels") != btb.get("panels"):
        findings.append({"code": "panel_geometry_or_plugin_drift", "severity": "warning",
                         "message": "panel geometry/plugin list differs from baseline",
                         "evidence": {"baseline": btb.get("panels"), "current": pc.get("panels")}})
    if btb.get("plugins") is not None and pc.get("plugins") != btb.get("plugins"):
        findings.append({"code": "panel_plugin_types_drift", "severity": "warning",
                         "message": "panel plugin types differ from baseline",
                         "evidence": {"baseline": btb.get("plugins"), "current": pc.get("plugins")}})
    bp = b.get("packages") or {}
    lp = live.get("packages") or {}
    pdrift = {k: {"baseline": bp.get(k), "current": lp.get(k)} for k in sorted(set(bp) | set(lp))
              if bp.get(k) != lp.get(k)}
    if pdrift:
        findings.append({"code": "package_drift", "severity": "info",
                         "message": "desktop package versions differ from baseline", "evidence": pdrift})
    if b.get("os") != live.get("os"):
        findings.append({"code": "os_drift", "severity": "info", "message": "OS release differs from baseline",
                         "evidence": {"baseline": b.get("os"), "current": live.get("os")}})
    if b.get("kernel") != live.get("kernel"):
        findings.append({"code": "kernel_drift", "severity": "info", "message": "kernel differs from baseline",
                         "evidence": {"baseline": b.get("kernel"), "current": live.get("kernel")}})
    bsvc = b.get("core_services") or {}
    lsvc = live.get("core_services") or {}
    for unit, expected in bsvc.items():
        if expected == "active" and lsvc.get(unit) != "active":
            findings.append({"code": "service_down", "severity": "warning",
                             "message": "%s expected active, live=%s" % (unit, lsvc.get(unit)),
                             "evidence": {"unit": unit}})
    new_failed = [u for u in (live.get("failed_system_units") or []) if u not in (b.get("failed_system_units") or [])]
    if new_failed:
        findings.append({"code": "new_failed_units", "severity": "warning",
                         "message": "failed system units not in baseline: %s" % ", ".join(new_failed[:8]),
                         "evidence": new_failed})
    if b.get("autostart") != live.get("autostart"):
        findings.append({"code": "autostart_drift", "severity": "warning",
                         "message": "user autostart entries differ from baseline",
                         "evidence": {"baseline": b.get("autostart"), "current": live.get("autostart")}})
    return findings


def audit():
    try:
        base_doc = json.loads(OUT_NVME.read_text(encoding="utf-8"))
    except Exception as exc:
        print("FAIL: no baseline at %s (%s); run --capture first" % (OUT_NVME, exc))
        return 2
    result = {"schema": 1, "audited_at": now_iso(), "baseline_captured_at": base_doc.get("captured_at"), "nodes": {}}
    errors = 0
    for node in nodes():
        if node.get("planned"):
            result["nodes"][node["name"]] = {"mesh_ip": node["mesh_ip"], "planned": True,
                                              "online": False, "taskbar_visible": None, "findings": []}
            print("%-12s planned" % node["name"])
            continue
        base_entry = (base_doc.get("nodes") or {}).get(node["name"])
        live = collect_local() if node.get("local") else collect_remote(node)
        if not base_entry or not base_entry.get("baseline"):
            findings = [{"code": "baseline_missing", "severity": "error", "message": "node absent from baseline"}]
        else:
            findings = compare_node(node["name"], base_entry, live)
        has_error = any(f.get("severity") == "error" for f in findings)
        if has_error:
            errors += 1
        tb = live.get("taskbar") or {}
        result["nodes"][node["name"]] = {
            "mesh_ip": node["mesh_ip"], "online": bool(live.get("ok")),
            "taskbar_visible": tb.get("visible"), "covered_by_fullscreen": tb.get("covered_by_fullscreen"),
            "panel_config_sha256": (live.get("panel_config") or {}).get("sha256"),
            "live": compact_live(live), "findings": findings,
        }
        print("%-12s %s taskbar=%s findings=%s" % (
            node["name"], "online" if live.get("ok") else "ERROR",
            "visible" if tb.get("visible") else "HIDDEN/MISSING",
            ", ".join("%s:%s" % (f["code"], f["severity"]) for f in findings) or "none"))
    for target in (AUDIT_NVME, AUDIT_REPO):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp.%d" % os.getpid())
        tmp.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    print("audit: %s (errors=%d)" % (AUDIT_NVME, errors))
    return 0 if errors == 0 else 1


def show():
    try:
        doc = json.loads(OUT_NVME.read_text(encoding="utf-8"))
    except Exception as exc:
        print("No baseline at %s (%s)" % (OUT_NVME, exc))
        return 1
    for name, entry in sorted((doc.get("nodes") or {}).items()):
        b = entry.get("baseline")
        if not b:
            print("%-12s %-14s planned/offline" % (name, entry.get("mesh_ip")))
            continue
        pc = b.get("taskbar") or {}
        print("%-12s %-14s os=%s kernel=%s panel=%s plugins=%d panel_sha=%s" % (
            name, entry.get("mesh_ip"), b.get("os"), b.get("kernel"),
            [(p.get("id"), p.get("size"), p.get("length")) for p in pc.get("panels", [])],
            len(pc.get("plugins", {})), (pc.get("panel_config_sha256") or "-")[:12]))
    return 0


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    base_doc = {"baseline": {"os": "Fedora", "kernel": "k", "packages": {},
                             "core_services": {"NetworkManager": "active"},
                             "autostart": ["a.desktop"],
                             "taskbar": {"panel_config_sha256": "abc",
                                         "panels": [{"id": "panel-1", "size": "26"}],
                                         "plugins": {"1": "applicationsmenu"}}}}
    live_ok = {"ok": True, "os": "Fedora", "kernel": "k", "packages": {}, "autostart": ["a.desktop"],
               "core_services": {"NetworkManager": "active"}, "failed_system_units": [],
               "panel_config": {"sha256": "abc", "panels": [{"id": "panel-1", "size": "26"}],
                                "plugins": {"1": "applicationsmenu"}},
               "taskbar": {"panel_process_count": 1, "primary_panel": {"h": 26},
                           "covered_by_fullscreen": False, "visible": True}}
    check("healthy node has no findings", compare_node("n", base_doc, live_ok) == [])
    live_missing = json.loads(json.dumps(live_ok)); live_missing["taskbar"]["panel_process_count"] = 0
    live_missing["taskbar"]["primary_panel"] = None
    codes = [f["code"] for f in compare_node("n", base_doc, live_missing)]
    check("missing panel detected", "panel_process_missing" in codes and "panel_window_missing" in codes)
    live_full = json.loads(json.dumps(live_ok)); live_full["taskbar"]["covered_by_fullscreen"] = True
    live_full["taskbar"]["covering_windows"] = [{"id": "0x1", "title": "Terminal", "class": "xfce4-terminal"}]
    cf = compare_node("n", base_doc, live_full)
    check("fullscreen cover distinguished", [f["code"] for f in cf] == ["hidden_by_fullscreen"])
    live_drift = json.loads(json.dumps(live_ok)); live_drift["panel_config"]["sha256"] = "different"
    check("panel config drift detected", any(f["code"] == "panel_config_drift" for f in compare_node("n", base_doc, live_drift)))
    check("planned/offline node has no baseline", make_baseline({"ok": False}) is None)
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capture", action="store_true")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.capture:
        return capture()
    if args.audit:
        return audit()
    if args.show:
        return show()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
