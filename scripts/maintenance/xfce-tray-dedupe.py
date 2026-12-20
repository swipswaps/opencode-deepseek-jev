#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""xfce-tray-dedupe.py — remove duplicate XFCE tray/statusnotifier plugins.

The panel XML contained nine identical `statusnotifier` plugins attached to
panel-1, so every StatusNotifier application (including RustDesk) placed one
icon in each zone. Keeping both a statusnotifier and a systray plugin still
rendered two RustDesk icons after the panel refresh; the systray plugin
provides both StatusNotifier and legacy tray items, so this script keeps only
one tray plugin (preferring systray), removes duplicates and orphan plugin
definitions through xfconf-query, backs up the XML, and restarts xfce4-panel
with an explicit start fallback so the taskbar cannot be left gone.

Usage:
  python3 scripts/maintenance/xfce-tray-dedupe.py --status
  python3 scripts/maintenance/xfce-tray-dedupe.py --apply
  python3 scripts/maintenance/xfce-tray-dedupe.py --self-test
"""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

CHANNEL = "xfce4-panel"
IDS_PROP = "/panels/panel-1/plugin-ids"
XML_PATH = Path.home() / ".config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml"
TRAY_TYPES = ("statusnotifier", "systray")
PANEL_UNIT = "ws24-xfce4-panel.service"
PANEL_LOG = "/tmp/xfce4-panel-restart.log"
PANEL_ENV_KEYS = ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                  "SESSION_MANAGER", "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP",
                  "DESKTOP_SESSION", "HOME", "PATH")


def say(msg):
    print("[xfce-tray] " + msg, flush=True)


def run(argv, timeout=10, env=None):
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


def plugin_ids():
    rc, out, err = run(["xfconf-query", "-c", CHANNEL, "-p", IDS_PROP, "-v"])
    if rc != 0:
        return []
    ids = []
    for line in out.splitlines():
        line = line.strip()
        if line.isdigit():
            ids.append(int(line))
    return ids


def plugin_types():
    rc, out, err = run(["xfconf-query", "-c", CHANNEL, "-p", "/plugins", "-l", "-v"])
    types = {}
    if rc != 0:
        return types
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("/plugins/plugin-"):
            try:
                pid = int(parts[0].rsplit("plugin-", 1)[1])
            except ValueError:
                continue
            types[pid] = " ".join(parts[1:])
    return types


def dedupe(ids, types):
    tray_ids = [pid for pid in ids if types.get(pid) in TRAY_TYPES]
    keep_tray = None
    for kind in ("systray", "statusnotifier"):
        for pid in tray_ids:
            if types.get(pid) == kind:
                keep_tray = pid
                break
        if keep_tray is not None:
            break
    kept = []
    removed = []
    for pid in ids:
        kind = types.get(pid, "")
        if kind in TRAY_TYPES and pid != keep_tray:
            removed.append((pid, kind))
            continue
        kept.append(pid)
    return kept, removed


def set_ids(ids):
    argv = ["xfconf-query", "-c", CHANNEL, "-p", IDS_PROP, "-a"]
    for pid in ids:
        argv.extend(["-t", "int", "-s", str(pid)])
    return run(argv)


def panel_env(pid=None):
    env = dict(os.environ)
    sources = ["1"]
    if pid:
        sources.append(str(pid))
    rc, out, err = run(["pgrep", "-x", "xfce4-session"], timeout=4)
    sources.extend(line.strip() for line in (out or "").splitlines() if line.strip().isdigit())
    keys = ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
            "SESSION_MANAGER")
    for source in sources:
        try:
            raw = Path("/proc/%s/environ" % source).read_bytes()
        except OSError:
            continue
        for pair in raw.split(b"\0"):
            if b"=" not in pair:
                continue
            key, val = pair.split(b"=", 1)
            key_s = key.decode("utf-8", "replace")
            if key_s in keys:
                env[key_s] = val.decode("utf-8", "replace")
    return env


def panel_pids():
    rc, out, err = run(["pgrep", "-x", "xfce4-panel"])
    return [line.strip() for line in out.splitlines() if line.strip().isdigit()]


def panel_launch_argv(env, unit=PANEL_UNIT):
    systemd_run = shutil.which("systemd-run") or "/usr/bin/systemd-run"
    if Path(systemd_run).exists():
        argv = [systemd_run, "--user", "--quiet", "--collect", "--unit=" + unit,
                "--description=ws24 recovered xfce4-panel",
                "--property=StandardOutput=append:" + PANEL_LOG,
                "--property=StandardError=append:" + PANEL_LOG]
        for key in PANEL_ENV_KEYS:
            if env.get(key):
                argv.append("--setenv=%s=%s" % (key, env[key]))
        argv.append("/usr/bin/xfce4-panel")
        return argv
    return ["/usr/bin/xfce4-panel"]


def start_panel(env=None):
    env = env or panel_env()
    systemd_run = shutil.which("systemd-run") or "/usr/bin/systemd-run"
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    if Path(systemd_run).exists():
        run(["systemctl", "--user", "reset-failed", PANEL_UNIT], timeout=5, env=env)
        rc_state, state_out, state_err = run(
            ["systemctl", "--user", "show", "-p", "ActiveState", "--value", PANEL_UNIT],
            timeout=5, env=env)
        if rc_state == 0 and (state_out or "").strip() in (
                "active", "activating", "reloading", "deactivating"):
            run(["systemctl", "--user", "stop", PANEL_UNIT], timeout=8, env=env)
        argv = panel_launch_argv(env)
        rc, out, err = run(argv, timeout=12, env=env)
        with open(PANEL_LOG, "a", encoding="utf-8") as log:
            detail = ((err or out) or "").strip()[:200]
            log.write("[%s] launch unit=%s rc=%s %s\n" % (timestamp, PANEL_UNIT, rc, detail))
        if rc != 0:
            fallback_unit = "ws24-xfce4-panel-%d.service" % os.getpid()
            argv2 = panel_launch_argv(env, fallback_unit)
            rc2, out2, err2 = run(argv2, timeout=12, env=env)
            with open(PANEL_LOG, "a", encoding="utf-8") as log:
                detail2 = ((err2 or out2) or "").strip()[:200]
                log.write("[%s] launch unit=%s rc=%s %s\n" % (timestamp, fallback_unit, rc2, detail2))
            if rc2 != 0:
                return False, "systemd-run failed rc=%s %s; fallback rc=%s %s" % (rc, detail, rc2, detail2)
        time.sleep(2.0)
        alive = bool(panel_pids())
        with open(PANEL_LOG, "a", encoding="utf-8") as log:
            log.write("[%s] started via transient user unit alive=%s\n" % (timestamp, alive))
        return alive, "started via %s alive=%s" % (PANEL_UNIT, alive)
    log = open(PANEL_LOG, "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(["/usr/bin/xfce4-panel"], env=env, stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        log.close()
        return False, "start failed: %s" % exc
    time.sleep(2.0)
    alive = bool(panel_pids())
    log.write("[%s] started pid=%s alive=%s\n" % (timestamp, proc.pid, alive))
    log.close()
    return alive, "started pid=%s alive=%s" % (proc.pid, alive)


def restart_panel():
    pids = panel_pids()
    env = panel_env(pids[0] if pids else None)
    if pids:
        run(["xfce4-panel", "--quit"], timeout=10, env=env)
        say("progress: waiting for old xfce4-panel process to exit")
        for attempt in range(20):
            if not panel_pids():
                break
            if attempt == 10:
                say("still waiting for old xfce4-panel process")
            time.sleep(0.25)
        remaining = panel_pids()
        for pid in remaining:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass
        if remaining:
            say("progress: sent SIGTERM to remaining xfce4-panel; waiting")
            for attempt in range(4):
                if not panel_pids():
                    break
                if attempt == 1:
                    say("old xfce4-panel still present after SIGTERM")
                time.sleep(0.25)
        if panel_pids():
            return False, "old panel did not exit"
    return start_panel(env)


def all_panel_ids():
    rc, out, err = run(["xfconf-query", "-c", CHANNEL, "-p", "/panels", "-v"])
    panels = [int(line.strip()) for line in out.splitlines() if line.strip().isdigit()]
    ids = set()
    for panel in panels or [1, 2]:
        rc, out2, err2 = run(["xfconf-query", "-c", CHANNEL, "-p",
                              "/panels/panel-%d/plugin-ids" % panel, "-v"])
        for line in out2.splitlines():
            line = line.strip()
            if line.isdigit():
                ids.add(int(line))
    return ids


def cleanup_orphans():
    keep = all_panel_ids()
    rc, out, err = run(["xfconf-query", "-c", CHANNEL, "-p", "/plugins", "-l", "-v"])
    removed = []
    seen = set()
    for line in out.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("/plugins/plugin-"):
            continue
        root = parts[0].split("/")[2]
        try:
            pid = int(root.rsplit("plugin-", 1)[1])
        except ValueError:
            continue
        if pid in keep or pid in seen:
            continue
        seen.add(pid)
        rrc, rout, rerr = run(["xfconf-query", "-c", CHANNEL, "-p", "/plugins/plugin-%d" % pid,
                               "-r", "-R"])
        if rrc == 0:
            removed.append(pid)
        else:
            say("warn: could not remove orphan /plugins/plugin-%d: %s" % (
                pid, (rerr or rout).strip()[:120]))
    return removed


def status():
    ids = plugin_ids()
    types = plugin_types()
    kept, removed = dedupe(ids, types)
    return {
        "ids": ids,
        "kept": kept,
        "removed": removed,
        "tray_plugins": [(pid, types.get(pid)) for pid in ids if types.get(pid) in TRAY_TYPES],
        "xml_path": str(XML_PATH),
    }


def apply_changes(restart=True):
    before = status()
    if not before["ids"]:
        say("could not read %s; is xfconfd running?" % IDS_PROP)
        return 1
    changed = False
    if before["removed"]:
        if XML_PATH.exists():
            backup = XML_PATH.with_name(XML_PATH.name + ".bak-xfce-tray-dedupe-" +
                                       time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
            shutil.copy2(XML_PATH, backup)
            say("backed up %s -> %s" % (XML_PATH, backup))
        rc, out, err = set_ids(before["kept"])
        if rc != 0:
            say("xfconf-query failed: %s" % ((err or out).strip()[:200] or rc))
            return 1
        for pid, kind in before["removed"]:
            rrc, rout, rerr = run(["xfconf-query", "-c", CHANNEL, "-p",
                                   "/plugins/plugin-%d" % pid, "-r", "-R"])
            if rrc != 0:
                say("warn: could not remove /plugins/plugin-%d: %s" % (
                    pid, (rerr or rout).strip()[:120]))
        changed = True
        say("removed duplicate tray plugins: %s" % ", ".join(
            "plugin-%d(%s)" % (pid, kind) for pid, kind in before["removed"]))
    else:
        say("no duplicate tray plugins found (ids=%s)" % before["kept"])
    orphans = cleanup_orphans()
    if orphans:
        changed = True
        say("removed orphan plugin definitions: %s" % ",".join(str(pid) for pid in orphans))
    after = status()
    say("panel-1 plugin ids now: %s" % ",".join(str(pid) for pid in after["ids"]))
    say("tray plugins now: %s" % ", ".join(
        "plugin-%d(%s)" % (pid, kind) for pid, kind in after["tray_plugins"]))
    if restart and changed:
        ok, detail = restart_panel()
        say("xfce4-panel restart: %s (%s)" % ("ok" if ok else "failed", detail))
        if not ok:
            return 1
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1

    ids = [1, 2, 6, 20, 21, 26, 29]
    types = {1: "applicationsmenu", 2: "tasklist", 6: "statusnotifier",
             20: "statusnotifier", 21: "statusnotifier", 26: "systray", 29: "statusnotifier"}
    kept, removed = dedupe(ids, types)
    check("keeps one tray plugin, prefers systray", kept == [1, 2, 26])
    check("removes duplicate tray plugins", [pid for pid, _ in removed] == [6, 20, 21, 29])
    check("only one tray plugin remains",
          sum(1 for pid in kept if types.get(pid) in TRAY_TYPES) == 1)
    env = panel_env()
    check("panel env is a dict with DISPLAY when available",
          isinstance(env, dict) and ("DISPLAY" in env or not Path("/proc/1/environ").exists()))
    systemd_run = shutil.which("systemd-run") or "/usr/bin/systemd-run"
    if Path(systemd_run).exists():
        argv = panel_launch_argv({"DISPLAY": ":99", "XAUTHORITY": "/tmp/xa", "PATH": "/usr/bin"})
        check("panel launcher escapes service cgroup via systemd-run",
              argv[0] == systemd_run and "--user" in argv and "--collect" in argv
              and ("--unit=" + PANEL_UNIT) in argv and "--setenv=DISPLAY=:99" in argv)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restart-panel", action="store_true")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.restart_panel:
        ok, detail = restart_panel()
        say("xfce4-panel restart: %s (%s)" % ("ok" if ok else "failed", detail))
        return 0 if ok else 1
    if args.apply:
        return apply_changes(restart=not args.no_restart)
    info = status()
    say("plugin-ids: %s" % ",".join(str(pid) for pid in info["ids"]))
    say("tray plugins: %s" % ", ".join("plugin-%d(%s)" % (pid, kind) for pid, kind in info["tray_plugins"]))
    say("duplicates to remove: %s" % (", ".join("plugin-%d(%s)" % (pid, kind) for pid, kind in info["removed"]) or "none"))
    return 0 if not info["removed"] else 1


if __name__ == "__main__":
    sys.exit(main())
