#!/usr/bin/env python3
"""Bounded dashboard API probe for the System / Incident Evidence views.

Why this exists: verification kept pasting one-off docker-exec python to
read /api/rev, /api/incidents, /api/incident-timeline and /api/f45/status.
This script is the scripted form: one compact stats line per endpoint,
never a raw body dump, and the dashboard credential is read from the
environment and never printed.

Run inside the web container, where the dashboard listens on plain HTTP
loopback and OPENCODE_SERVER_PASSWORD is already in the environment:

    docker exec opencode-deepseek-web python3 /workspace/scripts/dashboard-api-probe.py

From the host :5099 is TLS (Caddy) with Basic auth; do not probe it
directly. Use scripts/app-ux-audit.sh for rendered-DOM checks.

Exit 0 = every endpoint answered 200 and the data-health assertions hold
(actionable clusters > 0, timeline samples > 0, Fedora 45 helper ok).
Exit 2 = any failure. A stale served revision is printed, not fatal:
SERVED_REV is fixed at process start, so HEAD moving only relabels it.
"""

import argparse
import base64
import json
import os
import sys
import urllib.request

PATHS = ("/api/rev", "/api/incidents", "/api/incident-timeline", "/api/f45/status")


def _count(value):
    if isinstance(value, list):
        return len(value)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def fmt_rev(d):
    return "/api/rev served=%s head=%s stale=%s" % (
        d.get("served", "?"), d.get("head", "?"), str(bool(d.get("stale"))).lower())


def fmt_incidents(d):
    s = d.get("stats", {}) if isinstance(d, dict) else {}
    return ("/api/incidents ok=%s clusters=%s actionable=%s noise=%s occ=%s solutions=%d"
            % (d.get("ok"), s.get("clusters"), s.get("actionable_clusters"),
               s.get("noise_clusters"), s.get("total_occurrences"),
               _count(d.get("solutions"))))


def fmt_timeline(d):
    return ("/api/incident-timeline samples=%d incidents=%d config=%d"
            % (_count(d.get("samples")), _count(d.get("incidents")),
               _count(d.get("config_changes"))))


def fmt_f45(d):
    targets = d.get("targets", {}) if isinstance(d, dict) else {}
    mounted = {k: bool(v.get("mounted")) for k, v in targets.items() if isinstance(v, dict)}
    return ("/api/f45/status ok=%s available=%s helper=%s auto=%s mounted=%s"
            % (d.get("ok"), d.get("available"), d.get("helper", "?"),
               d.get("automount_configured", {}), mounted))


FORMATTERS = {
    "/api/rev": fmt_rev,
    "/api/incidents": fmt_incidents,
    "/api/incident-timeline": fmt_timeline,
    "/api/f45/status": fmt_f45,
}


def healthy(payloads):
    """Data-health assertions over the four payloads (rev staleness excluded)."""
    inc = payloads.get("/api/incidents", {})
    stats = inc.get("stats", {}) if isinstance(inc, dict) else {}
    timeline = payloads.get("/api/incident-timeline", {})
    f45 = payloads.get("/api/f45/status", {})
    return bool(
        inc.get("ok") and _count(stats.get("actionable_clusters")) > 0
        and _count(timeline.get("samples")) > 0
        and f45.get("ok") and f45.get("available")
    )


def fetch(base, path, password, timeout):
    token = base64.b64encode(("opencode:" + password).encode()).decode()
    req = urllib.request.Request(base.rstrip("/") + path,
                                 headers={"Authorization": "Basic " + token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (loopback only)
        return resp.status, json.loads(resp.read().decode())


def self_test():
    failures = []

    def check(name, cond):
        print("%s %s" % ("PASS" if cond else "FAIL", name))
        if not cond:
            failures.append(name)

    rev = fmt_rev({"served": "bcf6d1c", "head": "09f6110", "stale": True})
    check("rev line shows stale label", "stale=true" in rev and "bcf6d1c" in rev)
    inc = fmt_incidents({"ok": True, "stats": {"clusters": 729, "actionable_clusters": 727,
                                               "noise_clusters": 2, "total_occurrences": 12966},
                         "solutions": [1, 2, 3]})
    check("incidents line counts solutions list", "actionable=727" in inc and "solutions=3" in inc)
    tl = fmt_timeline({"samples": [{"t": 1}, {"t": 2}], "incidents": [1], "config_changes": [1, 2, 3]})
    check("timeline line counts samples list", "samples=2" in tl and "config=3" in tl)
    f45 = fmt_f45({"ok": True, "available": True, "helper": "ws24-f45-storage",
                   "automount_configured": {"home": True, "root": True},
                   "targets": {"home": {"mounted": True}, "root": {"mounted": False}}})
    check("f45 line shows helper and mounts", "ws24-f45-storage" in f45 and "'home': True" in f45)
    good = {
        "/api/incidents": {"ok": True, "stats": {"actionable_clusters": 727}},
        "/api/incident-timeline": {"samples": [0]},
        "/api/f45/status": {"ok": True, "available": True},
    }
    check("healthy accepts populated payloads", healthy(good))
    bad = dict(good)
    bad["/api/incident-timeline"] = {"samples": []}
    check("healthy rejects empty timeline", not healthy(bad))
    print("result: %s" % ("PASS" if not failures else "FAIL (%d)" % len(failures)))
    return 0 if not failures else 2


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="http://127.0.0.1:5099",
                    help="dashboard base (container loopback; default http://127.0.0.1:5099)")
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--self-test", action="store_true", help="offline formatter/health checks")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    if not password:
        print("FAIL: OPENCODE_SERVER_PASSWORD unset; run inside opencode-deepseek-web", file=sys.stderr)
        return 2
    payloads = {}
    ok = True
    for path in PATHS:
        try:
            status, data = fetch(a.base, path, password, a.timeout)
            payloads[path] = data
            print("%s %d %s" % (path, status, FORMATTERS[path](data).split(" ", 1)[1]))
        except Exception as exc:  # noqa: BLE001 - report compactly, keep going
            ok = False
            print("%s ERR %s %s" % (path, type(exc).__name__, str(exc)[:160]))
    if ok and not healthy(payloads):
        print("FAIL: data-health assertions failed (see lines above)")
        ok = False
    print("result: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
