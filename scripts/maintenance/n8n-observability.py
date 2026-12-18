#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""n8n-observability.py — loopback-only n8n metrics + Prometheus/Grafana stack.

Starts/verifies:
  * n8n-metrics user service: N8N_METRICS=true, n8n on 127.0.0.1:5678
  * docker compose stack docker/docker-compose.n8n-observability.yml
    (Prometheus 127.0.0.1:19090, Grafana 127.0.0.1:3001, official dashboards)

Usage:
  python3 scripts/maintenance/n8n-observability.py --up
  python3 scripts/maintenance/n8n-observability.py --status
  python3 scripts/maintenance/n8n-observability.py --down
  python3 scripts/maintenance/n8n-observability.py --self-test
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UNIT_DIR = Path.home() / ".config/systemd/user"
N8N_SERVICE = UNIT_DIR / "n8n-metrics.service"
N8N_BIN = Path.home() / ".local/bin/n8n"
COMPOSE = REPO / "docker/docker-compose.n8n-observability.yml"
COMPOSE_CMD = ["docker", "compose", "-f", str(COMPOSE)]
N8N_PORT = 5678
PROM_PORT = 19090
GF_PORT = 3001


def run(argv, timeout=90, input_text=None):
    import subprocess
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(input=input_text, timeout=timeout)
        return p.returncode, out, err
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:200]


def http_get(url, timeout=3.0, limit=2 * 1024 * 1024):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read(limit)
            return resp.status, body.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:
        return None, str(exc)[:160]


def render_service():
    return (
        "[Unit]\n"
        "Description=n8n with internal Prometheus metrics (loopback only)\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        "WorkingDirectory=%s\n"
        "Environment=HOME=%s\n"
        "Environment=N8N_METRICS=true\n"
        "Environment=N8N_LISTEN_ADDRESS=127.0.0.1\n"
        "Environment=N8N_HOST=127.0.0.1\n"
        "Environment=N8N_PATH=/n8n/\n"
        "Environment=N8N_PORT=%d\n"
        "MemoryHigh=640M\n"
        "MemoryMax=1G\n"
        "ExecStart=%s start\n"
        "Restart=on-failure\n"
        "RestartSec=10\n\n"
        "[Install]\n"
        "WantedBy=default.target\n" % (Path.home(), Path.home(), N8N_PORT, N8N_BIN)
    )


def write_service(unit_dir=UNIT_DIR):
    unit_dir.mkdir(parents=True, exist_ok=True)
    path = unit_dir / "n8n-metrics.service"
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(render_service(), encoding="utf-8")
    os.replace(tmp, path)
    return path


def loopback_only(port):
    rc, out, err = run(["ss", "-ltnH"], timeout=5)
    if rc != 0:
        return False, "ss failed: %s" % (err or out)[:120]
    listen = []
    for line in out.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        local = cols[3]
        if local.endswith(":%d" % int(port)):
            listen.append(local)
    if not listen:
        return False, "not listening"
    bad = [x for x in listen if x not in ("127.0.0.1:%d" % int(port), "[::1]:%d" % int(port))]
    if bad:
        return False, "non-loopback listener(s): " + ",".join(bad)
    return True, ",".join(listen)


def wait_n8n(timeout=150):
    target = "http://127.0.0.1:%d" % N8N_PORT
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < timeout:
        hs, hb = http_get(target + "/healthz")
        rs, rb = http_get(target + "/healthz/readiness")
        ms, mb = http_get(target + "/metrics", limit=4 * 1024 * 1024)
        last = "health=%s readiness=%s metrics=%s" % (hs, rs, ms)
        if hs == 200 and rs == 200 and ms == 200 and "n8n_" in mb:
            return {"ok": True, "health": hs, "readiness": rs, "metrics": ms,
                    "health_body": hb[:80], "metrics_has_n8n": True}
        time.sleep(2)
    return {"ok": False, "detail": last or "timeout"}


def target_health_from_payload(payload):
    try:
        for t in payload["data"]["activeTargets"]:
            labels = t.get("labels") or {}
            if labels.get("job") == "n8n":
                return {"health": t.get("health"), "target": t.get("scrapeUrl"),
                        "last_error": t.get("lastError", "")}
    except (KeyError, TypeError, IndexError):
        pass
    return None


def wait_prometheus(timeout=90):
    url = "http://127.0.0.1:%d/api/v1/targets" % PROM_PORT
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < timeout:
        status, body = http_get(url)
        if status == 200:
            try:
                target = target_health_from_payload(json.loads(body))
            except ValueError:
                target = None
            if target:
                last = "target=%s health=%s" % (target.get("target"), target.get("health"))
                if target.get("health") == "up":
                    return {"ok": True, "target": target}
        time.sleep(2)
    return {"ok": False, "detail": last or "prometheus target not ready"}


def wait_grafana(timeout=90):
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < timeout:
        status, body = http_get("http://127.0.0.1:%d/api/health" % GF_PORT)
        if status == 200 and '"database":"ok"' in body.replace(" ", ""):
            ds, db = http_get("http://127.0.0.1:%d/api/search?query=n8n" % GF_PORT)
            count = 0
            if ds == 200:
                try:
                    count = len(json.loads(db))
                except ValueError:
                    count = 0
            return {"ok": True, "database": "ok", "dashboards": count}
        last = "status=%s" % status
        time.sleep(2)
    return {"ok": False, "detail": last or "grafana not ready"}


def up():
    path = write_service()
    rc, out, err = run(["systemctl", "--user", "daemon-reload"], timeout=30)
    if rc != 0:
        print("FAIL systemctl daemon-reload: %s" % (err or out)[:200])
        return 1
    rc, out, err = run(["systemctl", "--user", "enable", "n8n-metrics.service"], timeout=30)
    rc2, out2, err2 = run(["systemctl", "--user", "restart", "n8n-metrics.service"], timeout=45)
    if rc != 0 or rc2 != 0:
        print("FAIL enable/start n8n-metrics.service rc=%s/%s: %s" % (rc, rc2, (err2 or err or out2 or out)[:200]))
        return 1
    n8n = wait_n8n()
    if not n8n.get("ok"):
        print("FAIL n8n metrics not ready: %s" % n8n.get("detail"))
        return 1
    rc, out, err = run(COMPOSE_CMD + ["up", "-d"], timeout=180)
    if rc != 0:
        print("FAIL docker compose up: %s" % (err or out)[:240])
        return 1
    prom = wait_prometheus()
    graf = wait_grafana()
    checks = {}
    for name, port in (("n8n", N8N_PORT), ("prometheus", PROM_PORT), ("grafana", GF_PORT)):
        ok, detail = loopback_only(port)
        checks[name] = {"ok": ok, "detail": detail}
    print("n8n service=%s %s" % (path, json.dumps({k: n8n.get(k) for k in ("ok", "health", "readiness", "metrics")})))
    print("prometheus=%s" % json.dumps(prom))
    print("grafana=%s" % json.dumps(graf))
    print("loopback=%s" % json.dumps(checks))
    ok = bool(n8n.get("ok") and prom.get("ok") and graf.get("ok")
              and all(c.get("ok") for c in checks.values()))
    print("result: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def status():
    rc, active, err = run(["systemctl", "--user", "is-active", "n8n-metrics.service"], timeout=10)
    n8n = {"health": http_get("http://127.0.0.1:%d/healthz" % N8N_PORT)[0],
           "readiness": http_get("http://127.0.0.1:%d/healthz/readiness" % N8N_PORT)[0],
           "metrics": http_get("http://127.0.0.1:%d/metrics" % N8N_PORT, limit=64 * 1024)[0]}
    prom = http_get("http://127.0.0.1:%d/api/v1/targets" % PROM_PORT)[0]
    graf = http_get("http://127.0.0.1:%d/api/health" % GF_PORT)[0]
    loop = {name: loopback_only(port) for name, port in (("n8n", N8N_PORT), ("prometheus", PROM_PORT), ("grafana", GF_PORT))}
    doc = {"n8n_service": active.strip() or "unknown", "n8n": n8n,
           "prometheus_http": prom, "grafana_http": graf, "loopback": loop}
    print(json.dumps(doc, indent=2, sort_keys=True))
    return 0


def down():
    rc, out, err = run(COMPOSE_CMD + ["down"], timeout=120)
    if rc != 0:
        print("FAIL compose down: %s" % (err or out)[:200])
        return 1
    rc2, out2, err2 = run(["systemctl", "--user", "disable", "--now", "n8n-metrics.service"], timeout=30)
    if rc2 != 0:
        print("WARN n8n service disable/stop rc=%s: %s" % (rc2, (err2 or out2)[:160]))
    print("stopped n8n-observability stack and n8n-metrics.service")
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

    unit = render_service()
    check("service enables metrics", "Environment=N8N_METRICS=true" in unit)
    check("service binds loopback", "Environment=N8N_LISTEN_ADDRESS=127.0.0.1" in unit
          and "Environment=N8N_HOST=127.0.0.1" in unit)
    check("service exec start", ("ExecStart=%s start" % N8N_BIN) in unit)
    check("service has memory limits", "MemoryHigh=640M" in unit and "MemoryMax=1G" in unit)
    sample = {"data": {"activeTargets": [
        {"labels": {"job": "n8n"}, "health": "up", "scrapeUrl": "http://127.0.0.1:5678/metrics"},
        {"labels": {"job": "prometheus"}, "health": "down", "scrapeUrl": "http://127.0.0.1:19090/metrics"}]}}
    check("target parser finds n8n up", (target_health_from_payload(sample) or {}).get("health") == "up")
    check("compose and dashboards present", COMPOSE.is_file()
          and (REPO / "docker/n8n-observability/grafana/dashboards").is_dir())
    check("alerts config present", (REPO / "docker/n8n-observability/alerts.yml").is_file()
          and "N8nMetricsTargetDown" in (REPO / "docker/n8n-observability/alerts.yml").read_text())
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--up", action="store_true")
    ap.add_argument("--down", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.down:
        return down()
    if args.up:
        return up()
    if args.status:
        return status()
    return status()


if __name__ == "__main__":
    sys.exit(main())
