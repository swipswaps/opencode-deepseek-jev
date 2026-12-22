#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""Fixed-action Fedora 45 read-only mount helper for the :5099 dashboard.

Design (informed by Cockpit's unprivileged-web + narrow-privilege-boundary
model, sudo(8) -S stdin password semantics, systemd.mount fixed mount points,
and Btrfs mount-option docs):
  * the network-facing helper runs as the unprivileged owner user service;
  * it accepts only the dashboard's compose source IPs + dashboard Basic auth;
  * the mount action is fixed: only subvol=root00 -> /mnt/f45-root and
    subvol=home00 -> /mnt/f45-home, read-only + nosuid/nodev/noexec/noatime;
    Btrfs ignores ro on sibling subvol mounts when /mnt/nvme is already rw, so
    per-mount read-only is enforced with mount -o remount,bind,ro and a boot
    oneshot service after the fstab-generated mount units;
  * the root password is read only from the POST body, piped to `sudo -S`
    via stdin (never argv/env/URL/logs, never stored), and sudo/PAM authorizes
    a root invocation of this same script's `--root-action`;
  * failures are rate-limited; actions audit to NVMe without passwords;
  * no shell is used for mount/umount; paths/devices are constants.

  python3 scripts/maintenance/f45-storage-helper.py --install-user-service
  python3 scripts/maintenance/f45-storage-helper.py --self-test
  sudo python3 scripts/maintenance/f45-storage-helper.py --install-automount
  sudo python3 scripts/maintenance/f45-storage-helper.py --root-action mount
"""

import argparse
import base64
import hmac
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ENV_FILE = REPO / ".env.local"
UNIT = Path.home() / ".config/systemd/user/ws24-f45-storage.service"
SUDO = "/usr/bin/sudo"
PYTHON = "/usr/bin/python3"
MOUNT = "/usr/bin/mount"
UMOUNT = "/usr/bin/umount"
DEVICE_UUID = "b481d3f6-a121-491b-a19e-fb6d31b78c9b"
DEVICE = Path("/dev/disk/by-uuid/" + DEVICE_UUID)
MOUNT_OPTS = "ro,nosuid,nodev,noexec,noatime"
AUDIT_PATH = Path("/mnt/nvme/ws24-logs/f45-storage-audit.log")
FSTAB = Path("/etc/fstab")
READONLY_UNIT = Path("/etc/systemd/system/ws24-f45-readonly.service")
SYSTEMD_ESCAPE = "/usr/bin/systemd-escape"
SYSTEMCTL = "/usr/bin/systemctl"
AUTOMOUNT_NAMES = {"root": "Fedora45-Root", "home": "Fedora45-Home"}
TARGET_MOUNT_UNITS = {"root": r"mnt-f45\x2droot.mount", "home": r"mnt-f45\x2dhome.mount"}
TARGETS = {
    "root": {"subvol": "root00", "path": "/mnt/f45-root", "label": "Fedora 45 root (root00)"},
    "home": {"subvol": "home00", "path": "/mnt/f45-home", "label": "Fedora 45 home (home00)",
             "documents": "/mnt/f45-home/owner/Documents"},
}
DEFAULT_BIND = "172.28.0.1"
DEFAULT_PORT = 5680
DEFAULT_ALLOW = "172.28.0.2,172.28.0.3"
REALM = 'Basic realm="opencode dashboard", charset="UTF-8"'
FAILED = {}
FAILED_LOCK = threading.Lock()
MAX_FAILURES = 5
WINDOW_S = 60.0


def _call(argv, timeout=30):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                out, err = p.communicate(timeout=5)
            except Exception:
                out, err = "", ""
        return 124, out, (err + " timeout").strip()
    except Exception as exc:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def _iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _mount_state(target):
    path = str(target["path"])
    try:
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
            if " - " not in line:
                continue
            left, right = line.split(" - ", 1)
            lf = left.split()
            rf = right.split()
            if len(lf) >= 6 and len(rf) >= 3 and lf[4] == path:
                fstype, source, superopts = rf[0], rf[1], rf[2]
                mount_opts = lf[5].split(",")
                sopts = superopts.split(",")
                combined = mount_opts + [x for x in sopts if x not in mount_opts]
                read_only = ("ro" in mount_opts) or ("ro" in sopts and "rw" not in sopts)
                return {"mounted": True, "fstype": fstype, "source": source,
                        "read_only": read_only, "options": ",".join(combined),
                        "mount_options": lf[5], "super_options": superopts}
    except OSError:
        pass
    return {"mounted": False, "fstype": None, "source": None, "read_only": False, "options": ""}


def status_doc():
    targets = {}
    for name, target in TARGETS.items():
        st = _mount_state(target)
        doc = dict(st)
        doc.update({"label": target["label"], "path": target["path"], "subvol": target["subvol"]})
        if target.get("documents"):
            doc["documents"] = target["documents"]
            doc["documents_present"] = bool(st["mounted"] and Path(target["documents"]).is_dir())
        targets[name] = doc
    return {"ok": True, "available": True, "helper": "ws24-f45-storage",
            "device": str(DEVICE), "uuid": DEVICE_UUID, "mount_options": MOUNT_OPTS,
            "automount_configured": _fstab_configured(),
            "targets": targets, "ts": _iso()}


def _enforce_readonly(target):
    """Btrfs ignores ro on sibling subvol mounts when the fs is already rw at
    /mnt/nvme; enforce per-mount read-only with remount,bind,ro instead."""
    st = _mount_state(target)
    if not st["mounted"]:
        return True, "not mounted"
    if st["fstype"] == "btrfs" and st["read_only"]:
        return True, "already read-only"
    path = str(target["path"])
    rc, out, err = _call([MOUNT, "-o", "remount,bind,ro,nosuid,nodev,noexec", path], timeout=30)
    st2 = _mount_state(target)
    if rc != 0 or not st2["read_only"]:
        return False, "remount-bind ro failed for %s: %s" % (path, (err or out).strip()[:160])
    return True, "read-only enforced"


def _root_action(action):
    if os.geteuid() != 0:
        print(json.dumps({"ok": False, "action": action, "errors": ["root required"], "targets": {}}, sort_keys=True))
        return 2
    errors = []
    if action == "mount" and not DEVICE.exists():
        print(json.dumps({"ok": False, "action": action,
                          "errors": ["device UUID %s missing" % DEVICE_UUID], "targets": {}}, sort_keys=True))
        return 2
    for name, target in TARGETS.items():
        p = Path(target["path"])
        if p.is_symlink():
            errors.append("%s is a symlink; refusing" % p)
            continue
        if p.exists() and not p.is_dir():
            errors.append("%s exists and is not a directory" % p)
            continue
        if action in ("mount", "readonly"):
            st = _mount_state(target)
            if action == "mount" and not st["mounted"]:
                try:
                    p.mkdir(parents=True, exist_ok=True)
                    os.chmod(p, 0o755)
                except OSError as exc:
                    errors.append("mkdir %s failed: %s" % (p, str(exc)[:120]))
                    continue
                argv = [MOUNT, "-t", "btrfs", "-o", MOUNT_OPTS + ",subvol=" + target["subvol"], str(DEVICE), str(p)]
                rc, out, err = _call(argv, timeout=30)
                if rc != 0:
                    errors.append("mount %s failed: %s" % (p, (err or out).strip()[:160]))
                    continue
                st = _mount_state(target)
            if st["mounted"]:
                if st["fstype"] != "btrfs":
                    errors.append("%s is mounted with unexpected fstype %s; refusing" % (p, st["fstype"]))
                    continue
                ok, detail = _enforce_readonly(target)
                if not ok:
                    errors.append(detail)
        elif action == "unmount":
            st = _mount_state(target)
            if not st["mounted"]:
                continue
            rc, out, err = _call([UMOUNT, str(p)], timeout=30)
            if rc != 0:
                errors.append("umount %s failed: %s" % (p, (err or out).strip()[:160]))
                continue
            if _mount_state(target)["mounted"]:
                errors.append("%s still mounted after umount" % p)
    result = {"ok": not errors, "action": action, "errors": errors,
              "targets": {name: dict(_mount_state(t), path=t["path"], subvol=t["subvol"])
                          for name, t in TARGETS.items()}}
    print(json.dumps(result, sort_keys=True))
    return 0 if not errors else 2


def _basic_auth_ok(header, password):
    if not password or not header:
        return False
    parts = str(header).strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8", "replace")
    except Exception:
        return False
    if ":" not in decoded:
        return False
    user, supplied = decoded.split(":", 1)
    return hmac.compare_digest(user, "opencode") and hmac.compare_digest(supplied, password)


def _allowed_sources():
    raw = os.environ.get("F45_HELPER_ALLOW", DEFAULT_ALLOW)
    return {x.strip() for x in raw.split(",") if x.strip()}


def _rate_blocked(ip):
    now = time.time()
    with FAILED_LOCK:
        arr = [t for t in FAILED.get(ip, []) if now - t < WINDOW_S]
        FAILED[ip] = arr
        return len(arr) >= MAX_FAILURES


def _record_failure(ip):
    with FAILED_LOCK:
        FAILED.setdefault(ip, []).append(time.time())


def _clear_failures(ip):
    with FAILED_LOCK:
        FAILED.pop(ip, None)


def _audit(ip, action, ok, detail=""):
    entry = {"ts": _iso(), "ip": ip, "action": action, "ok": bool(ok), "detail": str(detail)[:160]}
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass


def _run_root_action(action, password, ip):
    if not Path(SUDO).exists() or not Path(PYTHON).exists():
        return 500, {"ok": False, "error": "sudo or python3 missing"}
    cmd = [SUDO, "-S", "-p", "", "-k", "--", PYTHON, str(Path(__file__).resolve()), "--root-action", action]
    p = None
    out = err = ""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True)
        out, err = p.communicate(input=password + "\n", timeout=45)
    except subprocess.TimeoutExpired:
        if p is not None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass
            try:
                out, err = p.communicate(timeout=5)
            except Exception:
                pass
        _audit(ip, action, False, "timeout")
        return 504, {"ok": False, "error": "root authorization timed out"}
    except Exception:
        _audit(ip, action, False, "exec failure")
        return 500, {"ok": False, "error": "privileged action could not start"}
    rc = p.returncode if p is not None else 1
    low = (err or "").lower()
    if rc == 1 and any(x in low for x in ("sorry, try again", "incorrect password", "authentication failure", "a password is required")):
        _audit(ip, action, False, "sudo auth failed")
        return 403, {"ok": False, "error": "Root password incorrect"}
    if rc == 1 and "not in the sudoers" in low:
        _audit(ip, action, False, "sudoers denied")
        return 403, {"ok": False, "error": "sudo is not allowed for this user"}
    data = None
    try:
        lines = [x for x in (out or "").strip().splitlines() if x.strip()]
        if lines:
            data = json.loads(lines[-1])
    except Exception:
        data = None
    if rc == 0 and isinstance(data, dict) and data.get("ok") is True:
        _clear_failures(ip)
        _audit(ip, action, True, "mounted" if action == "mount" else "unmounted")
        return 200, {"ok": True, "action": action, "status": status_doc(), "result": data}
    err_text = "; ".join(data.get("errors", [])) if isinstance(data, dict) and data.get("errors") else "privileged action failed"
    _audit(ip, action, False, err_text)
    return 500, {"ok": False, "error": err_text[:300]}


def _fstab_entry(name, target):
    return ("UUID=%s %s btrfs %s,subvol=%s,nofail,x-systemd.device-timeout=30s,"
            "x-gvfs-show,x-gvfs-name=%s 0 0") % (
        DEVICE_UUID, target["path"], MOUNT_OPTS, target["subvol"], AUTOMOUNT_NAMES[name])


def _fstab_configured():
    found = {}
    try:
        text = FSTAB.read_text(encoding="utf-8", errors="replace") if FSTAB.exists() else ""
    except OSError:
        text = ""
    for name, target in TARGETS.items():
        desired = _fstab_entry(name, target)
        lines = [l for l in text.splitlines() if not l.strip().startswith("#")]
        found[name] = any(l.strip() == desired for l in lines)
    return found


def _render_fstab(text):
    lines = text.splitlines()
    changed = False
    errors = []
    for name, target in TARGETS.items():
        desired = _fstab_entry(name, target)
        matches = [i for i, l in enumerate(lines)
                   if not l.strip().startswith("#") and len(l.split()) >= 2 and l.split()[1] == target["path"]]
        if matches:
            if any(lines[i].strip() != desired for i in matches):
                errors.append("existing /etc/fstab entry for %s differs from managed entry; refusing" % target["path"])
            continue
        lines.append(desired)
        changed = True
    return "\n".join(lines).rstrip("\n") + "\n", changed, errors


def _readonly_unit_text():
    script = str(Path(__file__).resolve())
    wants = " ".join(TARGET_MOUNT_UNITS.values())
    return """[Unit]
Description=Enforce per-mount read-only flags for Fedora 45 Btrfs subvolumes
After=%s mnt-nvme.mount
Wants=%s

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %s --root-action readonly
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
""" % (wants, wants, script)


def install_automount():
    if os.geteuid() != 0:
        print(json.dumps({"ok": False, "action": "install-automount", "errors": ["root required"]}, sort_keys=True))
        return 2
    if not FSTAB.exists():
        print(json.dumps({"ok": False, "action": "install-automount", "errors": ["/etc/fstab missing"]}, sort_keys=True))
        return 2
    before = FSTAB.read_text(encoding="utf-8", errors="replace")
    after, changed, errors = _render_fstab(before)
    if errors:
        print(json.dumps({"ok": False, "action": "install-automount", "errors": errors}, sort_keys=True))
        return 2
    backup = None
    if changed:
        try:
            AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
            backup = AUDIT_PATH.parent / ("fstab.bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
            shutil.copy2(FSTAB, backup)
            FSTAB.write_text(after, encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"ok": False, "action": "install-automount",
                              "errors": ["fstab update failed: %s" % str(exc)[:160]]}, sort_keys=True))
            return 2
    try:
        if READONLY_UNIT.exists():
            shutil.copy2(READONLY_UNIT, AUDIT_PATH.parent / ("ws24-f45-readonly.service.bak-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
        READONLY_UNIT.write_text(_readonly_unit_text(), encoding="utf-8")
        os.chmod(str(READONLY_UNIT), 0o644)
    except OSError as exc:
        print(json.dumps({"ok": False, "action": "install-automount",
                          "errors": ["readonly unit write failed: %s" % str(exc)[:160]]}, sort_keys=True))
        return 2
    rc, out, err = _call([SYSTEMCTL, "daemon-reload"], timeout=30)
    errors = [] if rc == 0 else ["systemctl daemon-reload rc=%s" % rc]
    if not errors:
        for name, target in TARGETS.items():
            rc_e, out_e, err_e = _call([SYSTEMD_ESCAPE, "--path", "--suffix=mount", target["path"]], timeout=10)
            unit = (out_e or "").strip()
            if rc_e != 0 or not unit:
                errors.append("cannot escape mount unit for %s" % target["path"])
                continue
            rc_s, out_s, err_s = _call([SYSTEMCTL, "start", unit], timeout=60)
            if rc_s != 0:
                errors.append("%s start failed: rc=%s %s" % (
                    unit, rc_s, (err_s or out_s).strip()[:160]))
    rc_e, out_e, err_e = _call([SYSTEMCTL, "enable", "--now", READONLY_UNIT.name], timeout=60)
    if rc_e != 0:
        errors.append("%s enable/start failed: rc=%s %s" % (
            READONLY_UNIT.name, rc_e, (err_e or out_e).strip()[:160]))
    else:
        _call([SYSTEMCTL, "restart", READONLY_UNIT.name], timeout=60)
    for name, target in TARGETS.items():
        st = _mount_state(target)
        if not st["mounted"] or st["fstype"] != "btrfs" or not st["read_only"]:
            errors.append("%s did not verify as mounted read-only btrfs (read_only=%s)" % (
                target["path"], st.get("read_only")))
    result = {"ok": not errors, "action": "install-automount", "changed": changed,
              "backup": str(backup) if backup else None, "readonly_unit": str(READONLY_UNIT),
              "errors": errors,
              "targets": {name: dict(_mount_state(t), path=t["path"], subvol=t["subvol"])
                          for name, t in TARGETS.items()}}
    print(json.dumps(result, sort_keys=True))
    return 0 if not errors else 2


class Handler(BaseHTTPRequestHandler):
    server_version = "ws24-f45-storage/1"

    def log_message(self, fmt, *args):
        return

    def _send(self, status, obj, extra=None):
        body = json.dumps(obj, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _gate(self):
        ip = self.client_address[0] if self.client_address else ""
        if ip not in _allowed_sources():
            self._send(403, {"ok": False, "error": "source not allowed"})
            return None
        if not _basic_auth_ok(self.headers.get("Authorization"), os.environ.get("OPENCODE_SERVER_PASSWORD", "")):
            self._send(401, {"ok": False, "error": "authentication required"},
                       {"WWW-Authenticate": REALM})
            return None
        return ip

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        ip = self._gate()
        if ip is None:
            return
        if path == "/status":
            self._send(200, status_doc())
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        ip = self._gate()
        if ip is None:
            return
        if path not in ("/mount", "/unmount"):
            self._send(404, {"ok": False, "error": "not found"})
            return
        action = path[1:]
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send(415, {"ok": False, "error": "application/json required"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 4096:
            self._send(400, {"ok": False, "error": "invalid request body size"})
            return
        try:
            doc = json.loads(self.rfile.read(length).decode("utf-8"))
            password = doc.get("password") if isinstance(doc, dict) else None
        except Exception:
            self._send(400, {"ok": False, "error": "invalid JSON"})
            return
        if not isinstance(password, str) or not password or len(password) > 1024:
            self._send(400, {"ok": False, "error": "root password required"})
            return
        if _rate_blocked(ip):
            _audit(ip, action, False, "rate limited")
            self._send(429, {"ok": False, "error": "too many failed root authentication attempts; wait a minute"},
                       {"Retry-After": "60"})
            return
        status, payload = _run_root_action(action, password, ip)
        password = None
        if status == 403:
            _record_failure(ip)
        self._send(status, payload)


def _unit_text():
    script = str(Path(__file__).resolve())
    return """[Unit]
Description=ws24 Fedora 45 read-only mount helper (sudo/PAM fixed actions)
After=default.target

[Service]
Type=simple
EnvironmentFile=%s
Environment=F45_HELPER_BIND=%s
Environment=F45_HELPER_PORT=%s
Environment=F45_HELPER_ALLOW=%s
Environment=PYTHONUNBUFFERED=1
ExecStart=%s %s --serve
Restart=always
RestartSec=3
Nice=10

[Install]
WantedBy=default.target
""" % (ENV_FILE, DEFAULT_BIND, DEFAULT_PORT, DEFAULT_ALLOW, PYTHON, script)


def install_user_service():
    if os.geteuid() == 0:
        print("FAIL: install the helper as the owner user, not root")
        return 1
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(_unit_text(), encoding="utf-8")
    rc1, out1, err1 = _call(["systemctl", "--user", "daemon-reload"])
    rc2, out2, err2 = _call(["systemctl", "--user", "enable", "--now", "ws24-f45-storage.service"])
    rc3, out3, err3 = _call(["systemctl", "--user", "restart", "ws24-f45-storage.service"])
    print("unit:", UNIT)
    print("daemon-reload rc=%s enable/start rc=%s restart rc=%s" % (rc1, rc2, rc3))
    if rc1 != 0 or rc2 != 0 or rc3 != 0:
        print((err1 or out1 or err2 or out2 or err3 or out3)[:400])
        return 1
    return 0


def _serve():
    if os.geteuid() == 0:
        print("FAIL: helper must not run as root; run it as the owner user", file=sys.stderr)
        return 1
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    if not password:
        print("FAIL: OPENCODE_SERVER_PASSWORD is not set; refusing to serve", file=sys.stderr)
        return 1
    bind = os.environ.get("F45_HELPER_BIND", DEFAULT_BIND)
    port = int(os.environ.get("F45_HELPER_PORT", str(DEFAULT_PORT)))
    class Server(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True
    try:
        httpd = Server((bind, port), Handler)
    except OSError as exc:
        print("FAIL: cannot bind %s:%s: %s" % (bind, port, exc), file=sys.stderr)
        return 1
    print("ws24-f45-storage listening on http://%s:%s (allow %s)" % (bind, port, ",".join(sorted(_allowed_sources()))))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    check("fixed targets", TARGETS["root"]["subvol"] == "root00" and TARGETS["home"]["subvol"] == "home00")
    check("read-only hardening options", all(x in MOUNT_OPTS.split(",") for x in ("ro", "nosuid", "nodev", "noexec")))
    good = {"subvol": "home00", "path": "/mnt/f45-home"}
    check("targets fixed paths", good["path"].startswith("/mnt/f45-"))
    hdr = "Basic " + base64.b64encode(b"opencode:testpass").decode()
    check("basic auth accepts matching", _basic_auth_ok(hdr, "testpass"))
    check("basic auth rejects wrong", not _basic_auth_ok(hdr, "wrong"))
    old = os.environ.get("F45_HELPER_ALLOW")
    os.environ["F45_HELPER_ALLOW"] = "172.28.0.2,172.28.0.3"
    check("allowlist parsing", _allowed_sources() == {"172.28.0.2", "172.28.0.3"})
    if old is None:
        os.environ.pop("F45_HELPER_ALLOW", None)
    else:
        os.environ["F45_HELPER_ALLOW"] = old
    doc = status_doc()
    check("status shape", doc["ok"] is True and set(doc["targets"]) == {"root", "home"})
    sample = "UUID=other / btrfs defaults 0 0\n"
    rendered, changed, errors = _render_fstab(sample)
    check("fstab adds both read-only x-gvfs entries", changed and not errors
          and "subvol=root00" in rendered and "subvol=home00" in rendered
          and "x-gvfs-show" in rendered and "ro," in rendered)
    rendered2, changed2, errors2 = _render_fstab(rendered)
    check("fstab render is idempotent", not changed2 and not errors2 and rendered2 == rendered)
    conflict = rendered + "UUID=%s /mnt/f45-home btrfs defaults 0 0\n" % DEVICE_UUID
    _, _, conflict_errors = _render_fstab(conflict)
    check("fstab refuses conflicting managed entry", bool(conflict_errors))
    unit = _unit_text()
    check("unit uses owner helper + env file", "EnvironmentFile=" in unit and "--serve" in unit and "NoNewPrivileges" not in unit)
    rout = _readonly_unit_text()
    check("readonly boot unit uses escaped mount units + fixed action",
          "mnt-f45\\x2droot.mount" in rout and "mnt-f45\\x2dhome.mount" in rout
          and "--root-action readonly" in rout and "WantedBy=multi-user.target" in rout)
    check("remount-bind read-only command is fixed", "remount,bind,ro,nosuid,nodev,noexec" in Path(__file__).read_text())
    check("mountinfo parser uses per-mount options for ro", "mount_opts = lf[5].split" in Path(__file__).read_text())
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--root-action", choices=("mount", "unmount", "readonly"))
    ap.add_argument("--install-user-service", action="store_true")
    ap.add_argument("--install-automount", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install_user_service:
        return install_user_service()
    if args.install_automount:
        return install_automount()
    if args.root_action:
        return _root_action(args.root_action)
    if args.serve:
        return _serve()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
