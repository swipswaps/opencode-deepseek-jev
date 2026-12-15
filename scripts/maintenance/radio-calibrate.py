#!/usr/bin/env python3
"""radio-calibrate.py — attempt external RF calibration of uncalibrated radios.

Runs fresh scans on local Wi-Fi radios and pairs the same BSSIDs across radios:
one radio reporting dBm (reference) and another reporting 0..100 quality
(zd1211rw). Fits quality -> reference-dBm by least squares when at least two
distinct signal levels are observable. Reports raw reference landscape even
when calibration is underdetermined; never invents absolute RSSI.

Run on the lighthouse as root after the Accton is enumerated:
  ssh 10.100.0.1 'sudo -n python3 -' < scripts/maintenance/radio-calibrate.py
  ssh 10.100.0.1 'sudo -n python3 - --rounds 3' < scripts/maintenance/radio-calibrate.py

Options: --ifaces IFACE[,IFACE], --target IFACE, --ref IFACE, --rounds N,
         --scan-file IFACE=FILE (repeatable; offline parse),
         --json, --out FILE, --self-test.

Exit: 0 calibration completed, 1 underdetermined/no quality radio, 2 usage/permission.
"""

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime

SCAN_BSS_RE = re.compile(r"^BSS\s+([0-9a-fA-F:]{17})(?:\(on\s+([^)]+)\))?")
SIGNAL_DBM_RE = re.compile(r"signal:\s*(-?\d+(?:\.\d+)?)\s*dBm", re.I)
SIGNAL_QUAL_RE = re.compile(r"signal:\s*(\d+)\s*/\s*(\d+)")
SSID_RE = re.compile(r"^\s*SSID:\s*(.*)$")


def run(argv, timeout=12):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def parse_scan(text):
    out = []
    cur = None
    for line in (text or "").splitlines():
        m = SCAN_BSS_RE.match(line.strip())
        if m:
            if cur:
                out.append(cur)
            cur = {"bssid": m.group(1).lower(), "ssid": "", "kind": None, "value": None}
            continue
        if cur is None:
            continue
        sm = SSID_RE.match(line)
        if sm:
            cur["ssid"] = sm.group(1).strip()
            continue
        dm = SIGNAL_DBM_RE.search(line)
        if dm:
            cur["kind"] = "dbm"
            cur["value"] = float(dm.group(1))
            continue
        qm = SIGNAL_QUAL_RE.search(line)
        if qm:
            cur["kind"] = "quality"
            cur["value"] = float(qm.group(1))
            cur["scale"] = float(qm.group(2))
    if cur:
        out.append(cur)
    return [r for r in out if r.get("kind") and r.get("value") is not None]


def median(vals):
    return statistics.median(vals) if vals else None


def parse_nmcli_ssids(text):
    out = {}
    for line in (text or "").splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) < 2:
            continue
        ssid = parts[0].replace("\\:", ":").strip()
        bssid = parts[1].replace("\\:", ":").strip().lower()
        if ssid and re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", bssid):
            out[bssid] = ssid
    return out


def wifi_ifaces():
    base = "/sys/class/net"
    if not os.path.isdir(base):
        return []
    out = []
    for iface in sorted(os.listdir(base)):
        path = os.path.join(base, iface)
        if os.path.exists(os.path.join(path, "wireless")) and os.path.exists(os.path.join(path, "device")):
            out.append(iface)
    return out


def linear_fit(points):
    if len(points) < 2:
        return None
    n = len(points)
    sx = sum(p[0] for p in points)
    sy = sum(p[1] for p in points)
    sxx = sum(p[0] * p[0] for p in points)
    sxy = sum(p[0] * p[1] for p in points)
    den = n * sxx - sx * sx
    if abs(den) < 1e-9:
        return None
    slope = (n * sxy - sx * sy) / den
    intercept = (sy - slope * sx) / n
    pred = [slope * p[0] + intercept for p in points]
    mean_y = sy / n
    ss_tot = sum((p[1] - mean_y) ** 2 for p in points)
    ss_res = sum((p[1] - yh) ** 2 for p, yh in zip(points, pred))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
    rmse = (ss_res / n) ** 0.5
    return {"slope_dbm_per_quality": round(slope, 4), "intercept_dbm": round(intercept, 3),
            "r2": round(r2, 4) if r2 is not None else None, "rmse_db": round(rmse, 3),
            "n": n}


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    ref = (
        "BSS 24:f3:e3:52:1a:06(on wlp2s0b1) -- associated\n"
        "\tsignal: -34.00 dBm\n\tSSID: belkin2\n"
        "BSS 24:f3:e3:52:1a:03(on wlp2s0b1)\n"
        "\tsignal: -66.00 dBm\n\tSSID: 144caec\n")
    tgt = (
        "BSS 24:f3:e3:52:1a:06(on wlp0s20u1) -- associated\n"
        "\tsignal: 80/100\n\tSSID: belkin2\n"
        "BSS 24:f3:e3:52:1a:03(on wlp0s20u1)\n"
        "\tsignal: 40/100\n\tSSID: 144caec\n")
    r = {x["bssid"]: x for x in parse_scan(ref)}
    t = {x["bssid"]: x for x in parse_scan(tgt)}
    check("parse dBm", r["24:f3:e3:52:1a:06"]["value"] == -34.0 and r["24:f3:e3:52:1a:06"]["kind"] == "dbm")
    check("parse quality", t["24:f3:e3:52:1a:06"]["value"] == 80.0 and t["24:f3:e3:52:1a:06"]["kind"] == "quality")
    pairs = []
    for bssid in sorted(set(r) & set(t)):
        if r[bssid]["kind"] == "dbm" and t[bssid]["kind"] == "quality":
            pairs.append((t[bssid]["value"], r[bssid]["value"]))
    fit = linear_fit(pairs)
    check("pairs matched", len(pairs) == 2)
    check("fit slope", fit is not None and fit["slope_dbm_per_quality"] == 0.8)
    check("fit intercept", fit is not None and fit["intercept_dbm"] == -98.0)
    check("single point underdetermined", linear_fit([(50, -40)]) is None)
    smap = parse_nmcli_ssids("144caec:24\\:F3\\:E3\\:52\\:1A\\:03:11:100:1170 Mbit/s\n")
    check("nmcli hidden ssid map", smap.get("24:f3:e3:52:1a:03") == "144caec")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ifaces", default="")
    ap.add_argument("--target", default="")
    ap.add_argument("--ref", default="")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--scan-file", action="append", default=[], metavar="IFACE=FILE")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.rounds < 1 or args.rounds > 10:
        print("FAIL: rounds must be 1..10", file=sys.stderr)
        return 2
    if not args.scan_file and os.geteuid() != 0:
        print("FAIL: run as root (iw scan needs CAP_NET_ADMIN), or use --scan-file IFACE=FILE", file=sys.stderr)
        return 2
    ifaces = [s.strip() for s in args.ifaces.split(",") if s.strip()] if args.ifaces else wifi_ifaces()
    if not args.scan_file and not ifaces:
        print("FAIL: no Wi-Fi interfaces found", file=sys.stderr)
        return 2
    observations = {}
    errors = []

    def add_observation(iface, rec):
        key = (iface, rec["bssid"])
        slot = observations.setdefault(key, {"iface": iface, "bssid": rec["bssid"], "ssid": rec["ssid"],
                                             "kind": rec["kind"], "values": []})
        slot["values"].append(rec["value"])
        if rec["ssid"]:
            slot["ssid"] = rec["ssid"]

    if args.scan_file:
        for spec in args.scan_file:
            if "=" not in spec:
                print("FAIL: --scan-file must be IFACE=FILE: %s" % spec, file=sys.stderr)
                return 2
            iface, path = spec.split("=", 1)
            try:
                text = open(path, encoding="utf-8").read()
            except OSError as e:
                print("FAIL: cannot read %s: %s" % (path, e), file=sys.stderr)
                return 2
            for rec in parse_scan(text):
                add_observation(iface, rec)
    else:
        for rnd in range(args.rounds):
            for iface in ifaces:
                rc, out, err = run(["iw", "dev", iface, "scan"], 15)
                if rc != 0:
                    errors.append("%s scan rc=%s: %s" % (iface, rc, (err or out).strip()[:160]))
                    continue
                for rec in parse_scan(out):
                    add_observation(iface, rec)
            if rnd + 1 < args.rounds:
                time.sleep(0.5)
    obs = []
    for slot in observations.values():
        obs.append({"iface": slot["iface"], "bssid": slot["bssid"], "ssid": slot["ssid"],
                    "kind": slot["kind"], "value": round(statistics.mean(slot["values"]), 2),
                    "samples": len(slot["values"])})
    rc_nm, out_nm, err_nm = run(["nmcli", "-t", "-f", "SSID,BSSID", "device", "wifi", "list"], 5)
    ssid_map = parse_nmcli_ssids(out_nm) if rc_nm == 0 else {}
    for o in obs:
        if not o["ssid"] and o["bssid"] in ssid_map:
            o["ssid"] = ssid_map[o["bssid"]]
    by_iface = {}
    for o in obs:
        by_iface.setdefault(o["iface"], []).append(o)
    landscape = {}
    for iface, items in sorted(by_iface.items()):
        vals = [x["value"] for x in items]
        landscape[iface] = {"kind": items[0]["kind"], "bss_count": len(items),
                            "ssids": sorted({x["ssid"] for x in items if x["ssid"]}),
                            "min": min(vals), "max": max(vals), "median": median(vals)}
    quality_ifaces = sorted({o["iface"] for o in obs if o["kind"] == "quality"})
    dbm_ifaces = sorted({o["iface"] for o in obs if o["kind"] == "dbm"})
    target = args.target or (quality_ifaces[0] if quality_ifaces else "")
    ref_ifaces = [args.ref] if args.ref else [i for i in dbm_ifaces if i != target]
    result = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": os.uname().nodename,
        "ifaces_scanned": ifaces,
        "landscape": landscape,
        "quality_ifaces": quality_ifaces,
        "dbm_ifaces": dbm_ifaces,
        "target": target,
        "reference_ifaces": ref_ifaces,
        "errors": errors,
        "calibrated": False,
        "reason": "",
        "pairs": [],
    }
    if not quality_ifaces:
        result["reason"] = "no quality-reporting radio present (target e.g. wlp0s20u1 absent?)"
    elif not ref_ifaces:
        result["reason"] = "no dBm-reporting reference radio available"
    else:
        q_by_bss = {}
        for o in obs:
            if o["iface"] == target and o["kind"] == "quality":
                q_by_bss[o["bssid"]] = o
        r_by_bss = {}
        for o in obs:
            if o["iface"] in ref_ifaces and o["kind"] == "dbm":
                r_by_bss.setdefault(o["bssid"], []).append(o["value"])
        pairs = []
        for bssid in sorted(set(q_by_bss) & set(r_by_bss)):
            q = q_by_bss[bssid]["value"]
            ref = median(r_by_bss[bssid])
            pairs.append({"bssid": bssid, "ssid": q_by_bss[bssid]["ssid"],
                          "quality": q, "reference_dbm": round(ref, 2)})
        result["pairs"] = pairs
        distinct_q = sorted({round(p["quality"], 2) for p in pairs})
        if len(pairs) < 2 or len(distinct_q) < 2:
            result["reason"] = "need >=2 BSSIDs with distinct quality values; got %d pair(s), %d distinct quality" % (len(pairs), len(distinct_q))
        else:
            fit = linear_fit([(p["quality"], p["reference_dbm"]) for p in pairs])
            if fit is None:
                result["reason"] = "degenerate quality range; no slope identifiable"
            else:
                result["calibrated"] = True
                result["model"] = fit
                result["reason"] = "fitted on same-host paired BSS scans; reference includes target antenna/placement offset relative to %s" % ",".join(ref_ifaces)
                result["predictions_note"] = "dBm_est = slope * quality + intercept; only valid for this target radio/antenna and 2.4 GHz scan conditions"
    if errors:
        result["notes"] = errors[:5]
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, sort_keys=True)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("host=%s ifaces=%s" % (result["host"], ",".join(ifaces)))
        for iface, info in sorted(landscape.items()):
            print("  landscape %-14s kind=%-7s bss=%d range=%s..%s median=%s ssids=%s" % (
                iface, info["kind"], info["bss_count"], info["min"], info["max"], info["median"], ",".join(info["ssids"])))
        print("target=%s refs=%s quality_ifaces=%s" % (target or "-", ",".join(ref_ifaces) or "-", ",".join(quality_ifaces) or "-"))
        for p in result.get("pairs", []):
            print("  pair bssid=%s ssid=%s quality=%s ref_dbm=%s" % (p["bssid"], p["ssid"], p["quality"], p["reference_dbm"]))
        if result.get("calibrated"):
            m = result["model"]
            print("CALIBRATED slope=%s dBm/quality intercept=%s dBm r2=%s rmse=%s dB n=%s" % (
                m["slope_dbm_per_quality"], m["intercept_dbm"], m["r2"], m["rmse_db"], m["n"]))
        else:
            print("NOT CALIBRATED: %s" % result["reason"])
        if args.out:
            print("out=%s" % args.out)
    return 0 if result.get("calibrated") else 1


if __name__ == "__main__":
    sys.exit(main())
