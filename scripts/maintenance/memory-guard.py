#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""memory-guard.py — stage/apply ws24 earlyoom tuning (root, operator-run).

The 2026-12-18 16:00 crash happened while zram swap was ~94% full and free RAM
~0.7–1.2GB, but earlyoom (-m 4 -M 409600) never fired. This helper backs up
/etc/default/earlyoom and applies a safer policy:
  * start earlier: free memory < 8% or free swap < 1 GiB
  * prefer browsers / Playwright headless / Web Content
  * protect opencode TUI, XFCE panel/session, nm-applet, system services
Requires root; agent stages the plan and prints the exact operator command.

Usage:
  python3 scripts/maintenance/memory-guard.py --plan
  sudo python3 scripts/maintenance/memory-guard.py --apply
  python3 scripts/maintenance/memory-guard.py --self-test
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ENV_PATH = Path("/etc/default/earlyoom")
PROTECT = "opencode|xfce4-panel|nm-applet"
PREFER = "^(Web Content|Isolated Web Co|firefox|chrome|chromium|headless_shell)$"
AVOID_BASE = ("dnf|packagekitd|gnome-shell|gnome-session-c|gnome-session-b|lightdm|sddm|sddm-helper|"
              "gdm|gdm-wayland-ses|gdm-session-wor|gdm-x-session|Xorg|Xwayland|systemd|systemd-logind|"
              "dbus-daemon|dbus-broker|cinnamon|cinnamon-sessio|kwin_x11|kwin_wayland|plasmashell|"
              "ksmserver|plasma_session|startplasma-way|sway|i3|xfce4-session|mate-session|marco|"
              "lxqt-session|openbox|cryptsetup|" + PROTECT)
NEW_ARGS = "-r 0 -m 8 -M 1048576 --prefer '%s' --avoid '^(%s)$'" % (PREFER, AVOID_BASE)


def render_env(existing=""):
    lines = existing.splitlines()
    out = []
    replaced = False
    for line in lines:
        if line.startswith("EARLYOOM_ARGS="):
            out.append('EARLYOOM_ARGS="%s"' % NEW_ARGS)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append('EARLYOOM_ARGS="%s"' % NEW_ARGS)
    return "\n".join(out) + "\n"


def plan():
    existing = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    proposed = render_env(existing)
    return {"path": str(ENV_PATH), "root": os.geteuid() == 0,
            "before_args": [l for l in existing.splitlines() if l.startswith("EARLYOOM_ARGS=")],
            "after_args": [l for l in proposed.splitlines() if l.startswith("EARLYOOM_ARGS=")],
            "apply_command": "sudo python3 scripts/maintenance/memory-guard.py --apply"}


def run(argv, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def apply():
    if os.geteuid() != 0:
        print("FAIL: root required for /etc/default/earlyoom; run: sudo python3 scripts/maintenance/memory-guard.py --apply")
        return 1
    if not ENV_PATH.exists():
        print("FAIL: %s missing" % ENV_PATH)
        return 1
    existing = ENV_PATH.read_text(encoding="utf-8")
    backup = ENV_PATH.with_name("earlyoom.bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    shutil.copy2(ENV_PATH, backup)
    ENV_PATH.write_text(render_env(existing), encoding="utf-8")
    rc, out, err = run(["systemctl", "restart", "earlyoom"], timeout=30)
    print("updated %s (backup %s); earlyoom restart rc=%s" % (ENV_PATH, backup, rc))
    if rc != 0:
        print((err or out)[:200])
    print("verify: systemctl show earlyoom -p ExecStart -p ActiveState; free -m")
    return 0 if rc == 0 else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    env = render_env("EARLYOOM_ARGS=\"-r 0 -m 4 -M 409600\"\n")
    check("replaces old args", "-m 8 -M 1048576" in env and "-m 4" not in env)
    check("prefers browsers/Playwright", all(x in env for x in ("Web Content", "firefox", "chrome", "headless_shell")))
    check("protects opencode/XFCE/nm-applet", "opencode" in env and "xfce4-session" in env and "nm-applet" in env)
    check("preserves comments", "#" in render_env("# keep\nEARLYOOM_ARGS=\"x\"\n"))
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
    print(json.dumps(plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
