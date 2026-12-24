#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""Capture kernel console errors to the internal NVMe disk on ws24.

The root/home filesystem is on a USB disk; when Btrfs or /dev/sdb fails,
systemd-journald cannot persist messages to /var/log/journal. This service
tails the current boot's kernel journal and appends every line to
/mnt/nvme/ws24-logs/kernel-console.log (rotated) and filtered critical lines
(Btrfs, sdb/sdc, USB reset, panic, OOM, watchdog) to
/mnt/nvme/ws24-logs/kernel-capture-errors.log with fsync, so a failing root
disk cannot erase the evidence. The unprivileged user service uses separate
*-user.log files so it cannot conflict with a root-owned canonical log.

Usage:
  python3 scripts/maintenance/kernel-console-capture.py --status
  python3 scripts/maintenance/kernel-console-capture.py --install-user-service
  sudo python3 scripts/maintenance/kernel-console-capture.py --install-system-service
  python3 scripts/maintenance/kernel-console-capture.py --self-test
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

LOG_DIR = Path("/mnt/nvme/ws24-logs")
RAW_NAME = "kernel-console.log"
ERR_NAME = "kernel-capture-errors.log"
USER_RAW_NAME = "kernel-console-user.log"
USER_ERR_NAME = "kernel-capture-errors-user.log"
MAX_BYTES = 8 * 1024 * 1024
KEEP = 5
SERVICE_NAME = "ws24-kernel-capture.service"

NOISE_RE = re.compile(
    r"(?i)(filter_IN_|martian source|ll header|net_ratelimit|kauditd_printk_skb|^.* audit: )"
)
CRITICAL_RE = re.compile(
    r"(?i)(BTRFS (?:error|warning|critical)|BTRFS:.*(?:error|failed|corrupt|bad)|"
    r"I/O error|Buffer I/O|critical medium|Read-only file system|Remounting filesystem read-only|"
    r"checksum mismatch|parent transid|"
    r"sdb.*(?:error|failed|timeout|reset|offline|read-only)|"
    r"sdc.*(?:error|failed|timeout|reset|offline|read-only)|"
    r"usb-storage.*(?:error|reset|timeout|disconnect)|uas.*(?:error|reset|timeout)|"
    r"usb .*?(?:reset|disconnect|error|over-current)|"
    r"kernel panic|Oops:|BUG:|general protection fault|soft lockup|hard LOCKUP|"
    r"watchdog.*(?:timeout|reset)|Out of memory|Killed process)"
)
STOP = False


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _call(argv, timeout=20):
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


def _dir():
    if not Path("/mnt/nvme").is_dir():
        print("warning: /mnt/nvme is not mounted; falling back to runtime log dir")
    base = Path("/mnt/nvme/ws24-logs") if Path("/mnt/nvme").is_dir() else Path("/run/user/%d/ws24-logs" % os.getuid())
    base.mkdir(parents=True, mode=0o750, exist_ok=True)
    return base


def is_critical(line):
    if NOISE_RE.search(line):
        return False
    return bool(CRITICAL_RE.search(line))


def _rotate(path):
    try:
        if not path.exists() or path.stat().st_size < MAX_BYTES:
            return
    except OSError:
        return
    for i in range(KEEP - 1, 0, -1):
        older = path.with_name(path.name + "." + str(i))
        newer = path.with_name(path.name + "." + str(i - 1))
        if newer.exists():
            newer.replace(older)
    path.replace(path.with_name(path.name + ".1"))


def _append(logdir, name, line, sync=False):
    path = logdir / name
    _rotate(path)
    with open(path, "a", encoding="utf-8", errors="replace") as f:
        f.write(line.rstrip("\n") + "\n")
        f.flush()
        if sync:
            os.fsync(f.fileno())


def _names():
    if os.geteuid() == 0:
        return RAW_NAME, ERR_NAME
    return USER_RAW_NAME, USER_ERR_NAME


def _capture_loop(logdir):
    raw_name, err_name = _names()
    _append(logdir, raw_name, "=== ws24 kernel capture start %s ===" % time.strftime("%Y-%m-%dT%H:%M:%S%z"), True)
    while not STOP:
        argv = ["journalctl", "-k", "-b", "-f", "-n", "10000", "--no-pager", "-o", "short-precise"]
        p = None
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
            if p.stdout is not None:
                for line in p.stdout:
                    line = line.rstrip("\n")
                    if not line:
                        continue
                    _append(logdir, raw_name, line)
                    if is_critical(line):
                        _append(logdir, err_name, line, sync=True)
                    if STOP:
                        break
        except Exception as exc:
            _append(logdir, raw_name, "=== capture reader error: %s ===" % str(exc)[:160], True)
        finally:
            if p is not None:
                if p.poll() is None:
                    p.terminate()
                try:
                    p.wait(timeout=5)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        if not STOP:
            rc = p.returncode if p is not None else "?"
            _append(logdir, raw_name, "=== kernel reader exited rc=%s; restarting ===" % rc, True)
            time.sleep(2)


def _tail(path, limit=16):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 32768))
            text = f.read().decode("utf-8", errors="replace")
        return [x for x in text.splitlines() if x.strip()][-limit:]
    except OSError:
        return []


def status():
    logdir = _dir()
    raw_name, err_name = _names()
    raw = logdir / raw_name
    err = logdir / err_name
    pstore = Path("/sys/module/efi_pstore/parameters/pstore_disable")
    try:
        pstore_disable = pstore.read_text(encoding="utf-8").strip()
    except OSError:
        pstore_disable = None
    def info(p):
        try:
            st = p.stat()
            return {"path": str(p), "exists": True, "bytes": st.st_size,
                    "mtime": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(st.st_mtime))}
        except OSError:
            return {"path": str(p), "exists": False, "bytes": 0, "mtime": None}
    return {"log_dir": str(logdir), "mode": "root" if os.geteuid() == 0 else "user",
            "raw": info(raw), "errors": info(err),
            "tail": _tail(err, 10), "pstore_disable": pstore_disable,
            "capture_active": bool(raw.exists() and raw.stat().st_size > 0)}


def _unit_text(script_path):
    return """[Unit]
Description=ws24 kernel console capture to NVMe (off-root boot evidence)
After=mnt-nvme.mount systemd-journald.service
RequiresMountsFor=/mnt/nvme

[Service]
Type=simple
ExecStart=/usr/bin/python3 %s --run
Restart=always
RestartSec=2
Nice=10

[Install]
WantedBy=default.target
""" % script_path


def install_user_service():
    script_path = str(Path(__file__).resolve())
    unit_dir = Path.home() / ".config/systemd/user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit = unit_dir / SERVICE_NAME
    unit.write_text(_unit_text(script_path), encoding="utf-8")
    rc1, out1, err1 = _call(["systemctl", "--user", "daemon-reload"])
    rc2, out2, err2 = _call(["systemctl", "--user", "enable", "--now", SERVICE_NAME])
    print("unit:", unit)
    print("daemon-reload rc=%s enable/start rc=%s" % (rc1, rc2))
    if rc1 != 0 or rc2 != 0:
        print((err1 or out1 or err2 or out2)[:400])
        return 1
    print("capture: enabled and started; log dir:", _dir())
    return 0


def install_system_service():
    if os.geteuid() != 0:
        print("root required: sudo python3 scripts/maintenance/kernel-console-capture.py --install-system-service")
        return 1
    script_path = str(Path(__file__).resolve())
    unit = Path("/etc/systemd/system") / SERVICE_NAME
    unit.write_text(_unit_text(script_path).replace("WantedBy=default.target", "WantedBy=multi-user.target"), encoding="utf-8")
    _dir()
    rc1, out1, err1 = _call(["systemctl", "daemon-reload"])
    rc2, out2, err2 = _call(["systemctl", "enable", "--now", SERVICE_NAME])
    print("unit:", unit)
    print("daemon-reload rc=%s enable/start rc=%s" % (rc1, rc2))
    if rc1 != 0 or rc2 != 0:
        print((err1 or out1 or err2 or out2)[:400])
        return 1
    print("system capture: enabled and started; log dir:", _dir())
    print("note: user service may also be active; duplicates are harmless, root service covers earlier boot")
    return 0


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    good = [
        "BTRFS error (device sdb3): parent transid verify failed on 1234 wanted 5 found 4",
        "Buffer I/O error on dev sdb3, logical block 1234, async page read",
        "usb 6-1: reset SuperSpeed USB device number 2 using xhci_hcd",
        "kernel: BUG: unable to handle page fault for address: ffff...",
        "sd 2:0:0:0: [sdb] I/O error, dev sdb, sector 12345",
    ]
    bad = [
        "BTRFS info (device sdb3): using crc32c checksum algorithm",
        "BTRFS info (device sdb3): start tree-log replay",
        "filter_IN_home_REJECT: IN=wlp5s0 OUT=",
        "IPv4: martian source (src=192.168.4.28, dst=192.168.7.255)",
        "ll header: 00000000: ff ff ff ff",
        "sd 2:0:0:0: [sdb] Attached SCSI disk",
        "Dec 20 13:28:32.071010 fedora kernel: sd 2:0:0:0: [sdb] Preferred minimum I/O size 4096 bytes",
    ]
    for line in good:
        check("critical: " + line[:34], is_critical(line))
    for line in bad:
        check("ignored: " + line[:34], not is_critical(line))
    s = status()
    check("status shape", "raw" in s and "errors" in s and "pstore_disable" in s)
    check("user/root filenames are separate", USER_RAW_NAME != RAW_NAME and USER_ERR_NAME != ERR_NAME)
    check("service renders unit", "ExecStart=" in _unit_text("/tmp/capture.py") and "Restart=always" in _unit_text("/tmp/capture.py"))
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--install-user-service", action="store_true")
    ap.add_argument("--install-system-service", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_service:
        return install_user_service()
    if args.install_system_service:
        return install_system_service()
    if args.run:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        _capture_loop(_dir())
        return 0
    print(json.dumps(status(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
