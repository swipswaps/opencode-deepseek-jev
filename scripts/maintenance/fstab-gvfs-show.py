#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""Make the internal sda3 storage volume visible in Thunar/GVFS.

sda3 is mounted at /mnt/nvme but udisks marks it HintSystem=true, HintAuto=false
and its fstab line lacks x-gvfs-show, so Thunar's GIO/UDisks2 Devices pane hides
it. This adds x-gvfs-show,x-gvfs-name=Internal-SSD to that fstab entry, backs up
fstab, reloads systemd/udisks2, restarts the owner gvfs volume monitor, and
verifies the volume appears. Does not touch sda1 (EFI, HintIgnore=true) or sda2
(internal unmounted ext4).

  python3 scripts/maintenance/fstab-gvfs-show.py --plan
  sudo python3 scripts/maintenance/fstab-gvfs-show.py --apply
  python3 scripts/maintenance/fstab-gvfs-show.py --self-test
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

FSTAB = Path("/etc/fstab")
UUID = "b481d3f6-a121-491b-a19e-fb6d31b78c9b"
MOUNT = "/mnt/nvme"
WANT = ("x-gvfs-show", "x-gvfs-name=Internal-SSD")


def _call(argv, timeout=30, env=None):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def render(text):
    lines = text.splitlines()
    out = []
    found = False
    changed = False
    before = after = None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue
        fields = line.split()
        if len(fields) >= 4 and (fields[0] == "UUID=" + UUID or fields[1] == MOUNT):
            found = True
            before = line
            opts = fields[3].split(",")
            for opt in WANT:
                if opt not in opts:
                    opts.append(opt)
                    changed = True
            fields[3] = ",".join(opts)
            line = " ".join(fields)
            after = line
        out.append(line)
    return "\n".join(out) + "\n", found, changed, before, after


def _owner():
    return os.environ.get("SUDO_USER") or "owner"


def _user_env(owner):
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/user/1000"
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/1000/bus"
    return env


def _gio_check(owner):
    runuser = shutil.which("runuser")
    if not runuser:
        return 1, "", "runuser not found"
    return _call([runuser, "-u", owner, "--", "gio", "mount", "-li"], timeout=10, env=_user_env(owner))


def plan():
    text = FSTAB.read_text(encoding="utf-8")
    new_text, found, changed, before, after = render(text)
    return {"fstab": str(FSTAB), "found_mnt_nvme": found, "changed": changed,
            "before": before, "after": after,
            "apply_command": "sudo python3 scripts/maintenance/fstab-gvfs-show.py --apply"}


def apply():
    if os.geteuid() != 0:
        print("FAIL: root required; run: sudo python3 scripts/maintenance/fstab-gvfs-show.py --apply")
        return 1
    if not FSTAB.exists():
        print("FAIL: /etc/fstab missing")
        return 1
    text = FSTAB.read_text(encoding="utf-8")
    new_text, found, changed, _before, after = render(text)
    if not found:
        print("FAIL: no sda3 /mnt/nvme entry found in /etc/fstab")
        return 1
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = FSTAB.with_name("fstab.bak-" + stamp)
    shutil.copy2(FSTAB, backup)
    if changed:
        FSTAB.write_text(new_text, encoding="utf-8")
        print("updated fstab:", after)
    else:
        print("fstab already has x-gvfs-show:", after)
    print("backup:", backup)
    for argv in (["systemctl", "daemon-reload"], ["systemctl", "restart", "udisks2.service"]):
        rc, out, err = _call(argv, timeout=30)
        print("%s rc=%s %s" % (" ".join(argv), rc, (err or out).strip()[:160]))
    owner = _owner()
    # Ask the running user volume monitor to re-enumerate; ignore if unit absent.
    _call(["runuser", "-u", owner, "--", "pkill", "-TERM", "-f", "gvfs-udisks2-volume-monitor"], timeout=10,
          env=_user_env(owner))
    time.sleep(2)
    rc, out, err = _gio_check(owner)
    ok = "Internal-SSD" in out
    print("Thunar/GIO visible Internal-SSD:", ok)
    if not ok:
        print("note: log out/in or run `gio mount -li` if Thunar has not refreshed yet")
    return 0 if ok else 1


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    sample = "UUID=%s\t/mnt/nvme\tbtrfs\tsubvol=@opencode,defaults,nofail\t0\t0\n" % UUID
    out, found, changed, before, after = render(sample)
    check("finds nvme fstab entry", found and changed)
    check("adds x-gvfs-show", "x-gvfs-show" in out)
    check("adds x-gvfs-name", "x-gvfs-name=Internal-SSD" in out)
    out2, found2, changed2, _, _ = render(out)
    check("idempotent", found2 and not changed2 and out2 == out)
    p = plan()
    check("plan shape", p.get("found_mnt_nvme") is True and "apply_command" in p)
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply:
        return apply()
    import json
    print(json.dumps(plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
