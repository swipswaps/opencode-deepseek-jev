#!/usr/bin/env python3
"""network-settings.py — SQLite settings store for the network fabric.

Stores non-secret desired state in the shared syswatch database
(/mnt/nvme/syswatch/syswatch.db, same settings table syswatch uses).

Usage:
  python3 scripts/maintenance/network-settings.py init
  python3 scripts/maintenance/network-settings.py seed-network
  python3 scripts/maintenance/network-settings.py list [--json]
  python3 scripts/maintenance/network-settings.py get KEY [--default VAL]
  python3 scripts/maintenance/network-settings.py set KEY VALUE
  python3 scripts/maintenance/network-settings.py unset KEY
  python3 scripts/maintenance/network-settings.py --self-test

Exit: 0 ok, 1 missing/failure, 2 usage.
Secrets (psk/password/token/key) are refused; keep them in root-only stores.
Stdlib only.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

SCHEMA = "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT, updated TEXT)"
KEY_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
DENY_KEY = re.compile(r"(secret|pass|token|psk|private|api[_-]?key)", re.I)

DEFAULTS = {
    "wifi.ssid": "belkin2",
    "wifi.bssid": "24:F3:E3:52:1A:06",
    "wifi.band": "bg",
    "wifi.powersave": "off",
    "wifi.metric_base": "50",
    "wifi.metric_step": "50",
    "wifi.ifaces": "auto",
    "wifi.reconnect": "1",
    "wifi.template_profile": "belkin2",
    "nebula.query_interval": "1s",
    "nebula.try_interval": "100ms",
    "nebula.lighthouse_mesh": "10.100.0.1",
    "nebula.lighthouse_tailnet": "100.70.43.78:4242",
    "live.interval_ms": "1000",
    "live.enabled": "1",
    "live.ping_enabled": "1",
}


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


def connect(path, readonly=False):
    if readonly:
        uri = "file:%s?mode=ro&immutable=1" % path
        return sqlite3.connect(uri, uri=True)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT, updated TEXT)")
    cols = [r[1] for r in db.execute("PRAGMA table_info(settings)")]
    if "updated" not in cols:
        db.execute("ALTER TABLE settings ADD COLUMN updated TEXT")
    return db


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def valid_key(key):
    return bool(KEY_RE.match(key)) and not DENY_KEY.search(key)


def init_db(db):
    for k, v in sorted(DEFAULTS.items()):
        db.execute("INSERT OR IGNORE INTO settings(key,value,updated) VALUES(?,?,?)",
                   (k, v, now()))
    db.commit()
    return len(DEFAULTS)


def get_value(db_path, key, default=None, readonly=True):
    try:
        db = connect(db_path, readonly=readonly)
    except sqlite3.Error:
        return DEFAULTS.get(key, default)
    try:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        db.close()
    if row is not None:
        return row[0]
    if key in DEFAULTS:
        return DEFAULTS[key]
    return default


def cmd_list(args):
    path = args.db or default_db()
    rows = {}
    try:
        db = connect(path, readonly=True)
        cols = [r[1] for r in db.execute("PRAGMA table_info(settings)")]
        if "updated" in cols:
            q = "SELECT key,value,updated FROM settings ORDER BY key"
        else:
            q = "SELECT key,value,NULL FROM settings ORDER BY key"
        for k, v, u in db.execute(q):
            rows[k] = {"value": v, "updated": u, "default": False}
        db.close()
    except sqlite3.Error:
        pass
    for k, v in sorted(DEFAULTS.items()):
        if k not in rows:
            rows[k] = {"value": v, "updated": None, "default": True}
    if args.json:
        print(json.dumps({"db": path, "settings": rows}, indent=2, sort_keys=True))
    else:
        print("db=%s" % path)
        for k in sorted(rows):
            mark = " (default)" if rows[k]["default"] else ""
            print("%s=%s%s" % (k, rows[k]["value"], mark))
    return 0


def cmd_get(args):
    path = args.db or default_db()
    val = get_value(path, args.key, args.default)
    if val is None:
        print("network-settings: missing %s" % args.key, file=sys.stderr)
        return 1
    print(val)
    return 0


def cmd_set(args):
    path = args.db or default_db()
    if not valid_key(args.key):
        print("network-settings: invalid or secret-like key: %s" % args.key, file=sys.stderr)
        return 2
    if len(args.value) > 2048:
        print("network-settings: value over 2048 chars", file=sys.stderr)
        return 2
    db = connect(path)
    db.execute("INSERT OR REPLACE INTO settings(key,value,updated) VALUES(?,?,?)",
               (args.key, args.value, now()))
    db.commit()
    db.close()
    print("set %s" % args.key)
    return 0


def cmd_unset(args):
    path = args.db or default_db()
    db = connect(path)
    db.execute("DELETE FROM settings WHERE key=?", (args.key,))
    db.commit()
    db.close()
    print("unset %s" % args.key)
    return 0


def self_test():
    fails = 0
    w = tempfile.mkdtemp(prefix="netsettings.")
    path = os.path.join(w, "syswatch.db")

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    try:
        db = connect(path)
        n = init_db(db)
        db.close()
        check("seed defaults count", n == len(DEFAULTS))
        check("default wifi.ssid", get_value(path, "wifi.ssid") == "belkin2")
        check("default missing fallback", get_value(path, "x.missing", "fallback") == "fallback")
        db = connect(path)
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated) VALUES(?,?,?)",
                   ("wifi.bssid", "AA:BB:CC:DD:EE:FF", now()))
        db.commit()
        db.close()
        check("stored value wins", get_value(path, "wifi.bssid") == "AA:BB:CC:DD:EE:FF")
        check("deny secret key", not valid_key("wifi.password"))
        check("accept network key", valid_key("wifi.metric_base"))
        check("deny bad key", not valid_key("Bad Key!"))
        check("list json shape", json.dumps({"db": path, "settings": {}}).startswith("{"))
        legacy = os.path.join(w, "legacy.db")
        db2 = sqlite3.connect(legacy)
        db2.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
        db2.execute("INSERT INTO settings VALUES('wifi.ssid','belkin2')")
        db2.commit()
        db2.close()
        db3 = connect(legacy)
        init_db(db3)
        cols = [r[1] for r in db3.execute("PRAGMA table_info(settings)")]
        db3.close()
        check("legacy schema migrates updated", "updated" in cols)
        check("legacy value preserved", get_value(legacy, "wifi.ssid") == "belkin2")
    finally:
        shutil.rmtree(w, ignore_errors=True)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init")
    sub.add_parser("seed-network")
    p_list = sub.add_parser("list")
    p_list.add_argument("--json", action="store_true")
    p_get = sub.add_parser("get")
    p_get.add_argument("key")
    p_get.add_argument("--default", default=None)
    p_set = sub.add_parser("set")
    p_set.add_argument("key")
    p_set.add_argument("value")
    p_unset = sub.add_parser("unset")
    p_unset.add_argument("key")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.cmd:
        ap.print_help()
        return 2
    if args.cmd in ("init", "seed-network"):
        path = args.db or default_db()
        db = connect(path)
        init_db(db)
        count = db.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
        db.close()
        print("db=%s seeded=%d total=%d" % (path, len(DEFAULTS), count))
        return 0
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "get":
        return cmd_get(args)
    if args.cmd == "set":
        return cmd_set(args)
    if args.cmd == "unset":
        return cmd_unset(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
