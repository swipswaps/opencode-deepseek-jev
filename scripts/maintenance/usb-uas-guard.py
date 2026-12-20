#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""usb-uas-guard.py — fix JMS578 UAS instability on ws24 (root operator-run).

Finding: ws24's root/home filesystem is on an external ST1000LM035 HDD behind
a JMicron JMS578 bridge (152d:0578). The kernel currently uses the uas driver
while the boot quirk only covers 152d:0583 (`/etc/modprobe.d/99-jms583.conf` and
GRUB_CMDLINE_LINUX). Under I/O load UAS resets can produce sdb/sdc errors and
root-filesystem loss/panic. This script stages and applies:
  * usb-storage.quirks=152d:0578:u,152d:0583:u in /etc/default/grub, modprobe.d
    and every grubby kernel entry
  * modprobe.blacklist=wl (no Broadcom hardware on ws24; unused proprietary wl
    taints the kernel and logs an unpatched-return-thunk warning)
Requires root and a reboot to take effect; never unbind the live root disk.

Usage:
  python3 scripts/maintenance/usb-uas-guard.py --plan
  sudo python3 scripts/maintenance/usb-uas-guard.py --apply
  python3 scripts/maintenance/usb-uas-guard.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

GRUB = Path("/etc/default/grub")
MODPROBE = Path("/etc/modprobe.d/99-jms578-uas.conf")
OLD_MODPROBE = Path("/etc/modprobe.d/99-jms583.conf")
DESIRED_QUIRK = "152d:0578:u,152d:0583:u"
OLD_QUIRK = "152d:0583:u"
REMOVE_ARGS = ["usb-storage.quirks=" + OLD_QUIRK, "usb-storage.quirks=152d:0578:u",
               "usb-storage.quirks=" + DESIRED_QUIRK, "modprobe.blacklist=radeon",
               "modprobe.blacklist=radeon,wl", "modprobe.blacklist=wl"]
ADD_ARGS = "usb-storage.quirks=%s modprobe.blacklist=radeon,wl" % DESIRED_QUIRK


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


def render_grub(text):
    lines = text.splitlines()
    changed = False
    out = []
    for line in lines:
        if line.startswith("GRUB_CMDLINE_LINUX="):
            prefix, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                quote = value[0]
                body = value[1:-1]
            else:
                quote = '"'
                body = value
            tokens = [t for t in body.split() if not t.startswith("usb-storage.quirks=")]
            tokens.append("usb-storage.quirks=" + DESIRED_QUIRK)
            if "modprobe.blacklist=" in " ".join(tokens):
                tokens = [t for t in tokens if not t.startswith("modprobe.blacklist=")]
            tokens.append("modprobe.blacklist=radeon,wl")
            out.append(prefix + "=" + quote + " ".join(tokens) + quote)
            changed = True
        else:
            out.append(line)
    return "\n".join(out) + "\n", changed


def audit():
    cmdline = Path("/proc/cmdline").read_text(encoding="utf-8") if Path("/proc/cmdline").exists() else ""
    vendor = product = driver = None
    try:
        dev = Path("/sys/block/sdb/device").resolve()
        for q in [dev] + list(dev.parents):
            if vendor is None and (q / "idVendor").is_file():
                vendor = (q / "idVendor").read_text().strip()
                product = (q / "idProduct").read_text().strip()
            if driver is None:
                drv = q / "driver"
                if drv.exists() or drv.is_symlink():
                    target = str(drv.resolve())
                    if "/usb/drivers/" in target:
                        driver = target.rsplit("/", 1)[-1]
    except OSError:
        pass
    quirk_ok = ("usb-storage.quirks=" + DESIRED_QUIRK) in cmdline
    wl_loaded = Path("/sys/module/wl").exists()
    radeon_loaded = Path("/sys/module/radeon").exists()
    m = re.search(r"modprobe\.blacklist=([^\s]+)", cmdline)
    blacklist = m.group(1).split(",") if m else []
    wl_blacklisted = "wl" in blacklist
    radeon_blacklisted = "radeon" in blacklist
    return {"vendor": vendor, "product": product, "device": (vendor + ":" + product) if vendor and product else None,
            "driver": driver, "cmdline": cmdline.strip(), "quirk_present": quirk_ok,
            "wl_loaded": wl_loaded, "wl_blacklisted": wl_blacklisted,
            "radeon_loaded": radeon_loaded, "radeon_blacklisted": radeon_blacklisted,
            "risk": (driver == "uas" and not quirk_ok)}


def plan():
    grub_text = GRUB.read_text(encoding="utf-8") if GRUB.exists() else ""
    new_grub, grub_changed = render_grub(grub_text)
    return {"audit": audit(), "target_quirk": DESIRED_QUIRK,
            "grub_changed": grub_changed,
            "grub_before": [l for l in grub_text.splitlines() if l.startswith("GRUB_CMDLINE_LINUX=")],
            "grub_after": [l for l in new_grub.splitlines() if l.startswith("GRUB_CMDLINE_LINUX=")],
            "modprobe_file": str(MODPROBE),
            "modprobe_content": "options usb-storage quirks=%s\n" % DESIRED_QUIRK,
            "apply_command": "sudo python3 scripts/maintenance/usb-uas-guard.py --apply"}


def apply():
    if os.geteuid() != 0:
        print("FAIL: root required; run: sudo python3 scripts/maintenance/usb-uas-guard.py --apply")
        return 1
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    if not GRUB.exists():
        print("FAIL: %s missing" % GRUB)
        return 1
    existing = GRUB.read_text(encoding="utf-8")
    new_grub, changed = render_grub(existing)
    if changed:
        shutil.copy2(GRUB, GRUB.with_name("grub.bak-" + stamp))
        GRUB.write_text(new_grub, encoding="utf-8")
    content = "options usb-storage quirks=%s\n" % DESIRED_QUIRK
    for target, backup_name in ((OLD_MODPROBE, "99-jms583.conf.bak-" + stamp),
                                (MODPROBE, "99-jms578-uas.conf.bak-" + stamp)):
        if target.exists():
            shutil.copy2(target, target.with_name(backup_name))
        target.write_text(content, encoding="utf-8")
    # Update every BLS/kernel entry with grubby, removing stale quirk tokens first.
    cmd = ["grubby", "--update-kernel=ALL"]
    for old_arg in REMOVE_ARGS:
        cmd += ["--remove-args=" + old_arg]
    cmd += ["--args=" + ADD_ARGS]
    rc, out, err = run(cmd, timeout=60)
    print("grubby rc=%s" % rc)
    if rc != 0:
        print((err or out)[:500])
    print("grub updated=%s backup suffix=%s" % (changed, stamp))
    print("modprobe file=%s" % MODPROBE)
    print("REBOOT REQUIRED. After reboot verify:")
    print("  grep -o 'usb-storage.quirks=[^ ]*' /proc/cmdline   # expect %s" % DESIRED_QUIRK)
    print("  lsusb -t                                           # expect Mass Storage Driver=usb-storage, not uas")
    print("  lsusb | grep -i '152d:0578'                       # JMicron JMS578 present")
    print("  lsmod | grep -E '^wl |^radeon '                   # expect neither wl nor radeon loaded")
    print("  grep -o 'modprobe.blacklist=[^ ]*' /proc/cmdline  # expect modprobe.blacklist=radeon,wl")
    print("  systemctl --user is-active n8n-metrics.service      # verify loopback services after boot")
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

    sample = 'GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX="amd_pstate=active modprobe.blacklist=radeon usb-storage.quirks=152d:0583:u"\n'
    out, changed = render_grub(sample)
    check("grub gets JMS578 quirk", "usb-storage.quirks=" + DESIRED_QUIRK in out and changed)
    check("grub blacklists wl with radeon kept", "modprobe.blacklist=radeon,wl" in out)
    check("grubby add args keep radeon blacklisted", "modprobe.blacklist=radeon,wl" in ADD_ARGS)
    check("grubby removes stale wl-only blacklist", "modprobe.blacklist=wl" in REMOVE_ARGS)
    out2, changed2 = render_grub(out)
    check("grub render is idempotent", changed2 is True and out2.count("usb-storage.quirks=") == 1)
    a = audit()
    check("audit exposes device/driver/quirk/risk", a.get("device") == "152d:0578"
          and a.get("driver") in ("usb-storage", "uas")
          and a.get("risk") == (a.get("driver") == "uas" and not a.get("quirk_present"))
          and "radeon_loaded" in a and "radeon_blacklisted" in a)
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
