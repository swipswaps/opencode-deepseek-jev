#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""n8n-plugins.py — allowlisted community-node install/status for loopback n8n.

Only explicitly reviewed packages are installable. Installs into ~/.n8n/nodes
with --ignore-scripts, backups of package metadata, a loopback service restart,
and health/readiness/metrics verification.

Usage:
  python3 scripts/maintenance/n8n-plugins.py --status
  python3 scripts/maintenance/n8n-plugins.py --install observability
  python3 scripts/maintenance/n8n-plugins.py --uninstall observability
  python3 scripts/maintenance/n8n-plugins.py --self-test
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

NODES_DIR = Path.home() / ".n8n/nodes"
SERVICE = "n8n-metrics.service"
HEALTH = "http://127.0.0.1:5678"
ADDONS = {
    "observability": {
        "package": "@nonagenticai/n8n-nodes-observability",
        "version": "0.2.3",
        "purpose": "Prometheus/Loki/Grafana query and metric/log push nodes",
        "reviewed": "Apache-2.0; 27 files; no install scripts; initial package inspection clean",
    },
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run(argv, timeout=120, cwd=None):
    p = None
    try:
        p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def service_active():
    rc, out, err = run(["systemctl", "--user", "is-active", SERVICE], timeout=10)
    return rc == 0 and out.strip() == "active"


def wait_health(timeout=150):
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < timeout:
        vals = {}
        for path in ("/healthz", "/healthz/readiness", "/metrics"):
            try:
                with urllib.request.urlopen("http://127.0.0.1:5678" + path, timeout=3) as r:
                    vals[path] = r.status
            except Exception:
                vals[path] = None
        last = json.dumps(vals)
        if vals.get("/healthz") == 200 and vals.get("/healthz/readiness") == 200 and vals.get("/metrics") == 200:
            return {"ok": True, "checks": vals}
        time.sleep(2)
    return {"ok": False, "detail": last}


def read_nodes_package():
    path = NODES_DIR / "package.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            return {}
        return doc
    except (OSError, ValueError):
        return {}


def status():
    pkg = read_nodes_package()
    deps = pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {}
    installed = []
    for name, spec in sorted(deps.items()):
        p = NODES_DIR / "node_modules" / name / "package.json"
        version = None
        if p.is_file():
            try:
                version = json.loads(p.read_text(encoding="utf-8")).get("version")
            except (OSError, ValueError):
                pass
        installed.append({"package": name, "spec": spec, "installed_version": version})
    return {"ts": now_iso(), "nodes_dir": str(NODES_DIR), "service": SERVICE,
            "service_active": service_active(), "installed": installed,
            "allowlisted": ADDONS}


def backup_metadata():
    NODES_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%SZ")
    backups = []
    for name in ("package.json", "package-lock.json"):
        src = NODES_DIR / name
        if src.exists():
            dst = NODES_DIR / (name + ".bak-" + stamp)
            shutil.copy2(src, dst)
            backups.append(str(dst))
    return backups


def install_addon(name):
    if name not in ADDONS:
        print("refusing: add-on not allowlisted")
        return 2
    meta = ADDONS[name]
    if not NODES_DIR.is_dir():
        NODES_DIR.mkdir(parents=True, exist_ok=True)
    backups = backup_metadata()
    pkg_spec = "%s@%s" % (meta["package"], meta["version"])
    rc, out, err = run(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", "--save", pkg_spec],
                       timeout=180, cwd=str(NODES_DIR))
    if rc != 0:
        print("FAIL npm install %s rc=%s: %s" % (pkg_spec, rc, (err or out)[-600:]))
        return 1
    pkg = read_nodes_package()
    deps = pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {}
    if meta["package"] not in deps:
        print("FAIL package not recorded in %s" % (NODES_DIR / "package.json"))
        return 1
    rc, out, err = run(["systemctl", "--user", "restart", SERVICE], timeout=45)
    if rc != 0:
        print("FAIL restart service: %s" % (err or out)[:200])
        return 1
    h = wait_health()
    if not h.get("ok"):
        print("FAIL n8n health after plugin install: %s" % h)
        return 1
    rcj, outj, errj = run(["journalctl", "--user", "-u", SERVICE, "-n", "80", "--no-pager", "-o", "cat"], timeout=15)
    log_lines = [l for l in outj.splitlines() if any(k in l.lower() for k in ("observability", "error", "fail", "custom node", "community"))]
    print(json.dumps({"installed": name, "package": pkg_spec, "metadata_backups": backups,
                      "health": h, "service_active": service_active(),
                      "journal_matches": log_lines[-8:]}, indent=2))
    return 0


def uninstall_addon(name):
    if name not in ADDONS:
        print("refusing: add-on not allowlisted")
        return 2
    pkg = ADDONS[name]["package"]
    rc, out, err = run(["npm", "uninstall", "--ignore-scripts", "--no-audit", "--no-fund", pkg],
                       timeout=120, cwd=str(NODES_DIR))
    if rc != 0:
        print("FAIL npm uninstall rc=%s: %s" % (rc, (err or out)[-400:]))
        return 1
    run(["systemctl", "--user", "restart", SERVICE], timeout=45)
    print(json.dumps({"uninstalled": name, "package": pkg, "health": wait_health()}, indent=2))
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("allowlist has reviewed npm package", "observability" in ADDONS
          and ADDONS["observability"]["package"].startswith("@")
          and ADDONS["observability"]["version"] == "0.2.3")
    check("unknown addon refused", install_addon("unknown") == 2)
    check("status shape", isinstance(status().get("installed"), list))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--install", default="")
    ap.add_argument("--uninstall", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.install:
        return install_addon(args.install)
    if args.uninstall:
        return uninstall_addon(args.uninstall)
    print(json.dumps(status(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
