#!/usr/bin/env python3
"""nebula-roam-tune.py — pin Nebula's lighthouse path to the Tailnet and speed roaming.

Settings come from the shared SQLite settings table (network-settings.py):
  nebula.lighthouse_mesh, nebula.lighthouse_tailnet,
  nebula.query_interval, nebula.try_interval

Reads the existing /etc/nebula/config.yml, rewrites static_host_map to the
Tailnet lighthouse endpoint, sets handshakes timings and punchy.respond,
validates with `nebula -test`, backs up, replaces, and restarts nebula.

Usage:
  sudo python3 scripts/maintenance/nebula-roam-tune.py --plan
  sudo python3 scripts/maintenance/nebula-roam-tune.py --apply
  sudo python3 scripts/maintenance/nebula-roam-tune.py --rollback
  python3 scripts/maintenance/nebula-roam-tune.py --self-test

Exit: 0 ok, 1 failure, 2 usage/environment.
"""

import argparse
import glob
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

DEFAULTS = {
    "nebula.lighthouse_mesh": "10.100.0.1",
    "nebula.lighthouse_tailnet": "100.70.43.78:4242",
    "nebula.query_interval": "1s",
    "nebula.try_interval": "100ms",
}
CONFIG_DEFAULT = "/etc/nebula/config.yml"


def default_db():
    env = os.environ.get("SYSWATCH_DB") or os.environ.get("NETWORK_SETTINGS_DB")
    if env:
        return env
    for path in ("/mnt/nvme/syswatch/syswatch.db",
                 os.path.expanduser("~/.local/state/syswatch/syswatch.db")):
        parent = os.path.dirname(path)
        if os.path.isdir(parent) and os.access(parent, os.W_OK):
            return path
    return os.path.expanduser("~/.local/state/syswatch/syswatch.db")


def get_setting(db_path, key, default=None):
    if not os.path.exists(db_path):
        return DEFAULTS.get(key, default)
    try:
        db = sqlite3.connect("file:%s?mode=ro&immutable=1" % db_path, uri=True)
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        db.close()
    except sqlite3.Error:
        return DEFAULTS.get(key, default)
    if row is not None and row[0]:
        return row[0]
    return DEFAULTS.get(key, default)


def find_block(lines, key):
    start = None
    for i, line in enumerate(lines):
        if line.startswith(key + ":"):
            start = i
            break
    if start is None:
        return None
    j = start + 1
    while j < len(lines):
        line = lines[j]
        if line.strip() == "" or line.startswith((" ", "\t", "#")):
            j += 1
        else:
            break
    return (start, j)


def replace_block(lines, key, block_text):
    new_lines = [l + "\n" for l in block_text.splitlines()]
    rng = find_block(lines, key)
    if rng is not None:
        return lines[:rng[0]] + new_lines + lines[rng[1]:]
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if lines and lines[-1].strip() != "":
        lines.append("\n")
    return lines + new_lines


def render_config(text, mesh_ip, tailnet_addr, try_interval, query_interval):
    lines = text.splitlines(keepends=True)
    static_block = (
        "static_host_map:\n"
        '  "%s": ["%s"]\n'
    ) % (mesh_ip, tailnet_addr)
    handshakes_block = (
        "handshakes:\n"
        "  try_interval: %s\n"
        "  query_interval: %s\n"
    ) % (try_interval, query_interval)
    punchy_block = (
        "punchy:\n"
        "  punch: true\n"
        "  respond: true\n"
    )
    lines = replace_block(lines, "static_host_map", static_block)
    lines = replace_block(lines, "handshakes", handshakes_block)
    lines = replace_block(lines, "punchy", punchy_block)
    out = "".join(lines)
    return out if out.endswith("\n") else out + "\n"


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    sample = (
        "pki:\n"
        "  ca: /etc/nebula/ca.crt\n"
        "  cert: /etc/nebula/host.crt\n"
        "  key: /etc/nebula/host.key\n"
        "\n"
        "static_host_map:\n"
        '  "10.100.0.1": ["192.168.4.45:4242", "100.70.43.78:4242"]\n'
        "\n"
        "lighthouse:\n"
        "  am_lighthouse: false\n"
        "  interval: 10\n"
        "  hosts:\n"
        '    - "10.100.0.1"\n'
        "\n"
        "punchy:\n"
        "  punch: true\n"
        "\n"
        "handshakes:\n"
        "  try_interval: 100ms\n"
        "  query_interval: 5s\n"
        "\n"
        "tun:\n"
        "  dev: nebula0\n"
        "  mtu: 1300\n"
    )
    out = render_config(sample, "10.100.0.1", "100.70.43.78:4242", "100ms", "1s")
    check("tailnet pinned", '  "10.100.0.1": ["100.70.43.78:4242"]' in out)
    check("lan path removed", "192.168.4.45:4242" not in out)
    check("query interval 1s", "query_interval: 1s" in out and "query_interval: 5s" not in out)
    check("punchy respond", "respond: true" in out)
    check("pki preserved", "ca: /etc/nebula/ca.crt" in out)
    check("lighthouse preserved", "hosts:\n" in out and "- \"10.100.0.1\"" in out)
    check("tun preserved", "dev: nebula0" in out)
    again = render_config(out, "10.100.0.1", "100.70.43.78:4242", "100ms", "1s")
    check("idempotent", again == out)
    missing = "pki:\n  ca: /etc/nebula/ca.crt\n"
    out2 = render_config(missing, "10.100.0.1", "100.70.43.78:4242", "100ms", "1s")
    check("missing blocks appended", "handshakes:\n" in out2 and "static_host_map:\n" in out2)
    w = tempfile.mkdtemp(prefix="nebulatune.")
    try:
        dbp = os.path.join(w, "syswatch.db")
        db = sqlite3.connect(dbp)
        db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated TEXT)")
        db.execute("INSERT INTO settings(key,value,updated) VALUES('nebula.query_interval','1s','x')")
        db.commit()
        db.close()
        check("db setting read", get_setting(dbp, "nebula.query_interval") == "1s")
        check("default fallback", get_setting(dbp, "nebula.try_interval") == "100ms")
    finally:
        shutil.rmtree(w, ignore_errors=True)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def run(argv, timeout=30):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def apply_config(path, new_text, nebula_bin):
    st = os.stat(path)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new_text)
    os.chmod(tmp, st.st_mode & 0o777)
    rc, out, err = run([nebula_bin, "-test", "-config", tmp])
    if rc != 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print("nebula -test failed: %s" % ((err or out).strip().splitlines()[-1:] or ["error"]))
        return False
    backup = "%s.bak.%s" % (path, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    shutil.copy2(path, backup)
    os.replace(tmp, path)
    print("backup=%s" % backup)
    rc, out, err = run(["systemctl", "restart", "nebula"])
    if rc != 0:
        print("restart failed: %s" % (err or out).strip())
        shutil.copy2(backup, path)
        run(["systemctl", "restart", "nebula"])
        return False
    time.sleep(2)
    rc, out, err = run(["systemctl", "is-active", "nebula"])
    if rc != 0 or out.strip() != "active":
        print("nebula not active after restart: %s" % out.strip())
        shutil.copy2(backup, path)
        run(["systemctl", "restart", "nebula"])
        return False
    print("nebula: active")
    return True


def rollback(path):
    backups = sorted(glob.glob(path + ".bak.*"))
    if not backups:
        print("no backup found for %s" % path)
        return 1
    latest = backups[-1]
    shutil.copy2(latest, path)
    print("restored %s from %s" % (path, latest))
    rc, out, err = run(["systemctl", "restart", "nebula"])
    if rc == 0:
        print("nebula restarted")
        return 0
    print("restart failed: %s" % (err or out).strip())
    return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--db", default="")
    ap.add_argument("--config", default=CONFIG_DEFAULT)
    ap.add_argument("--nebula", default="nebula")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.rollback:
        if os.geteuid() != 0:
            print("run rollback with sudo", file=sys.stderr)
            return 2
        return rollback(args.config)
    db_path = args.db or default_db()
    mesh_ip = get_setting(db_path, "nebula.lighthouse_mesh")
    tailnet = get_setting(db_path, "nebula.lighthouse_tailnet")
    try_interval = get_setting(db_path, "nebula.try_interval")
    query_interval = get_setting(db_path, "nebula.query_interval")
    try:
        with open(args.config, encoding="utf-8") as f:
            old = f.read()
    except OSError as e:
        print("cannot read %s: %s (run with sudo)" % (args.config, e), file=sys.stderr)
        return 2
    new = render_config(old, mesh_ip, tailnet, try_interval, query_interval)
    print("db=%s config=%s" % (db_path, args.config))
    print("static_host_map[%s]=[%s]" % (mesh_ip, tailnet))
    print("handshakes try_interval=%s query_interval=%s punchy.respond=true"
          % (try_interval, query_interval))
    print("changes=%s" % ("yes" if new != old else "no"))
    if not args.apply:
        return 0
    if os.geteuid() != 0:
        print("run with sudo to apply", file=sys.stderr)
        return 2
    if new == old:
        print("no changes; not restarting")
        return 0
    nebula_bin = shutil.which(args.nebula) or args.nebula
    if not apply_config(args.config, new, nebula_bin):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
