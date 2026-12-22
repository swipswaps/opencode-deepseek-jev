#!/usr/bin/env python3
"""radio-link-model.py — model zd1211rw RF telemetry without inventing dBm.

Key correction: zd1211rw advertises IEEE80211_HW_SIGNAL_UNSPEC with
max_signal=100, so its signal field is an uncalibrated 0..100 quality value;
`iw` labels it "dBm", which is wrong. Values outside 0..100 are invalid.
This model reports valid quality statistics, counter deltas, 802.11bg rate
sensitivity thresholds, and refuses to claim absolute RSSI without calibration.

Usage:
  python3 scripts/maintenance/radio-link-model.py FILE [FILE...] [--json]
  python3 scripts/maintenance/radio-link-model.py --self-test

FILE may be an accton-diag log or the JSON written by accton-rf-lab.py.
Exit: 0 ok, 1 parse/usage failure.
"""

import argparse
import json
import re
import sys

RATE_THRESHOLDS_DBM = {
    1.0: -95, 2.0: -93, 5.5: -91, 11.0: -89,
    6.0: -90, 9.0: -88, 12.0: -86, 18.0: -83,
    24.0: -79, 36.0: -74, 48.0: -70, 54.0: -68,
}
SAMPLE_RE = re.compile(r"^(\d\d:\d\d:\d\d)\s+oper=(\S+)\s*(.*)$")


def num(text):
    m = re.search(r"-?\d+(?:\.\d+)?", str(text or ""))
    return float(m.group(0)) if m else None


def parse_fields(rest):
    fields = {}
    for chunk in (rest or "").split(";"):
        if ":" not in chunk:
            continue
        key, val = chunk.split(":", 1)
        key = " ".join(key.strip().lower().split())
        fields[key] = val.strip()
    return fields


def parse_diag_text(text):
    samples = []
    meta = {}
    valid_signal = []
    invalid_signal = []
    quality_keys = ("beacon signal avg", "signal", "signal avg")
    for line in text.splitlines():
        m = SAMPLE_RE.match(line.strip())
        if not m:
            sm = re.search(r"samples=(\d+).*first_signal_sample_seen=(\d+).*window_assoc=(\d+).*window_low_ack_disassoc=(\d+)", line)
            if sm:
                meta.update({
                    "samples": int(sm.group(1)),
                    "first_signal_sample_seen": int(sm.group(2)),
                    "window_assoc": int(sm.group(3)),
                    "window_low_ack_disassoc": int(sm.group(4)),
                })
            continue
        ts, oper, rest = m.group(1), m.group(2), m.group(3)
        fields = parse_fields(rest)
        sample = {"ts": ts, "oper": oper, "fields": fields}
        for key in quality_keys:
            if key in fields:
                v = num(fields[key])
                if v is None:
                    continue
                if 0 <= v <= 100:
                    valid_signal.append(v)
                    sample["quality"] = v
                else:
                    invalid_signal.append(v)
                    sample["invalid_signal"] = v
                break
        if "tx retries" in fields:
            sample["tx_retries"] = num(fields["tx retries"])
        if "tx failed" in fields:
            sample["tx_failed"] = num(fields["tx failed"])
        if "beacon loss" in fields:
            sample["beacon_loss"] = num(fields["beacon loss"])
        if "beacon rx" in fields:
            sample["beacon_rx"] = num(fields["beacon_rx"])
        if "tx bitrate" in fields:
            sample["tx_bitrate_mbps"] = num(fields["tx bitrate"])
        if "rx bitrate" in fields:
            sample["rx_bitrate_mbps"] = num(fields["rx bitrate"])
        samples.append(sample)
    return samples, meta, valid_signal, invalid_signal


def counter_delta(values):
    total = 0.0
    prev = None
    for v in values:
        if v is None:
            continue
        if prev is not None and v >= prev:
            total += v - prev
        prev = v
    return total


def median(vals):
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def summarize(samples, meta, valid_signal, invalid_signal):
    ops = {}
    for s in samples:
        ops[s["oper"]] = ops.get(s["oper"], 0) + 1
    bitrates = [s.get("tx_bitrate_mbps") for s in samples if s.get("tx_bitrate_mbps") is not None]
    rate_counts = {}
    for r in bitrates:
        rate_counts[r] = rate_counts.get(r, 0) + 1
    dominant_rate = max(rate_counts, key=rate_counts.get) if rate_counts else None
    loss = [s.get("beacon_loss") for s in samples if s.get("beacon_loss") is not None]
    beacon_rx = [s.get("beacon_rx") for s in samples if s.get("beacon_rx") is not None]
    loss_last = max(loss) if loss else None
    rx_last = max(beacon_rx) if beacon_rx else None
    loss_ratio = None
    if loss_last is not None and rx_last is not None and (loss_last + rx_last) > 0:
        loss_ratio = round(loss_last / (loss_last + rx_last), 5)
    quality_median = median(valid_signal)
    total_signal_obs = len(valid_signal) + len(invalid_signal)
    model = {
        "signal_units": "0..100 uncalibrated quality (IEEE80211_HW_SIGNAL_UNSPEC, max_signal=100); iw mislabels as dBm",
        "quality_valid_median_pct": quality_median,
        "quality_valid_min_pct": min(valid_signal) if valid_signal else None,
        "quality_valid_max_pct": max(valid_signal) if valid_signal else None,
        "quality_valid_samples": len(valid_signal),
        "quality_invalid_samples": len(invalid_signal),
        "quality_invalid_examples": invalid_signal[:10],
        "quality_valid_rate": round(len(valid_signal) / total_signal_obs, 3) if total_signal_obs else None,
        "operational_states": ops,
        "up_fraction": round(ops.get("up", 0) / len(samples), 3) if samples else None,
        "tx_bitrate_counts_mbps": rate_counts,
        "dominant_tx_bitrate_mbps": dominant_rate,
        "rate_required_rssi_dbm_10pct": RATE_THRESHOLDS_DBM.get(float(dominant_rate)) if dominant_rate is not None else None,
        "tx_retries_delta": counter_delta([s.get("tx_retries") for s in samples]),
        "tx_failed_delta": counter_delta([s.get("tx_failed") for s in samples]),
        "beacon_loss_last": loss_last,
        "beacon_rx_last": rx_last,
        "beacon_loss_ratio": loss_ratio,
        "association_events": meta.get("window_assoc"),
        "low_ack_disassociations": meta.get("window_low_ack_disassoc"),
        "absolute_rssi_dbm": None,
        "absolute_rssi_reason": "driver has no dBm calibration; use an external receiver or calibrated AP for dBm",
    }
    if meta.get("window_assoc") is not None:
        model["low_ack_fraction"] = round(meta.get("window_low_ack_disassoc", 0) / max(1, meta["window_assoc"]), 3)
    notes = []
    if invalid_signal:
        notes.append("%d out-of-range signal value(s) ignored (driver reports invalid 0..100 values)" % len(invalid_signal))
    if quality_median is not None:
        notes.append("valid signal quality median %.0f/100 (quality percent, not dBm)" % quality_median)
    if model.get("beacon_loss_ratio") is not None and loss_last is not None and rx_last is not None and loss_last > rx_last:
        notes.append("beacon loss %s exceeds beacon rx %s — counters are inconsistent; do not trust beacon-loss ratio" % (loss_last, rx_last))
    if model.get("low_ack_fraction"):
        notes.append("LOW_ACK disassociation fraction %.1f%% in window" % (100 * model["low_ack_fraction"]))
    if dominant_rate is not None and dominant_rate in RATE_THRESHOLDS_DBM:
        notes.append("observed rate %.0f Mbps has typical 10%% PER sensitivity %d dBm (threshold only, not a measured RSSI)" %
                     (dominant_rate, RATE_THRESHOLDS_DBM[dominant_rate]))
    model["notes"] = notes
    return model


def summarize_json(doc):
    out = []
    results = doc.get("results") or []
    for item in results:
        m = item.get("measure") or item.get("measurement") or {}
        connected_pct = m.get("connected_pct")
        if connected_pct is None and m.get("connected_fraction") is not None:
            connected_pct = round(100.0 * m["connected_fraction"], 1)
        elif connected_pct is None and m.get("up_fraction") is not None:
            connected_pct = round(100.0 * m["up_fraction"], 1)
        rec = {
            "config": item.get("config") or item.get("name"),
            "trials": item.get("trials") if isinstance(item.get("trials"), int) else m.get("trials"),
            "success_rate": item.get("success_rate", m.get("success_rate")),
            "successes": item.get("successes", m.get("successes")),
            "ping_loss_pct": m.get("ping_loss_pct"),
            "ping_loss_pct_avg": m.get("ping_loss_pct_avg"),
            "ping_avg_ms": m.get("ping_avg_ms"),
            "connected_pct": connected_pct,
            "low_ack_disassoc": m.get("window_low_ack_disassoc", m.get("low_ack_disassoc")),
            "tx_retries_delta": m.get("tx_retries_delta"),
            "tx_failed_delta": m.get("tx_failed_delta"),
            "txpower_now_dbm": m.get("txpower_now_dbm"),
            "quality_valid_median_pct": m.get("quality_valid_median_pct"),
            "quality_invalid_samples": m.get("quality_invalid_samples"),
            "dominant_tx_bitrate_mbps": m.get("dominant_tx_bitrate_mbps"),
            "errors": m.get("errors") or [],
        }
        if rec["success_rate"] is None and item.get("success_rate") is not None:
            rec["success_rate"] = item.get("success_rate")
        out.append(rec)
    ranked = sorted(out, key=lambda r: (
        -(r.get("success_rate") or 0),
        r.get("low_ack_disassoc") if r.get("low_ack_disassoc") is not None else 999,
        r.get("ping_loss_pct") if r.get("ping_loss_pct") is not None else 999,
        r.get("tx_failed_delta") if r.get("tx_failed_delta") is not None else 999,
        r.get("tx_retries_delta") if r.get("tx_retries_delta") is not None else 999,
    ))
    return {"source": "accton-rf-lab JSON", "configs": out, "ranking": [r["config"] for r in ranked]}


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    fixture = "\n".join([
        "19:16:36 oper=up inactive time: 114 ms; tx retries: 0; tx failed: 0; beacon loss: 55; beacon signal avg: 52 dBm; tx bitrate: 54.0 MBit/s;",
        "19:16:41 oper=up inactive time: 619 ms; tx retries: 5; tx failed: 0; beacon loss: 55; beacon signal avg: 114 dBm; tx bitrate: 54.0 MBit/s;",
        "19:16:42 oper=up inactive time: 10 ms; tx retries: 7; tx failed: 2; beacon loss: 55; beacon signal avg: 7 dBm; tx bitrate: 48.0 MBit/s;",
        "samples=181 first_signal_sample_seen=1 window_assoc=7 window_low_ack_disassoc=6",
    ])
    samples, meta, valid, invalid = parse_diag_text(fixture)
    check("parsed samples", len(samples) == 3 and meta.get("window_assoc") == 7)
    check("quality units 0..100", valid == [52, 7] and invalid == [114])
    check("retry delta", counter_delta([s.get("tx_retries") for s in samples]) == 7)
    check("failed delta", counter_delta([s.get("tx_failed") for s in samples]) == 2)
    summary = summarize(samples, meta, valid, invalid)
    check("no invented dBm", summary.get("absolute_rssi_dbm") is None)
    check("rate threshold", summary.get("rate_required_rssi_dbm_10pct") == -68)
    check("invalid flagged", summary.get("quality_invalid_samples") == 1)
    js = summarize_json({"results": [{"config": "a", "measure": {"ping_loss_pct": 10, "low_ack_disassoc": 2}}]})
    check("json ranking", js.get("ranking") == ["a"])
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.paths:
        ap.print_help()
        return 1
    out = {"files": []}
    for path in args.paths:
        try:
            text = open(path, encoding="utf-8").read()
        except OSError as e:
            print("cannot read %s: %s" % (path, e), file=sys.stderr)
            return 1
        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                doc = json.loads(text)
            except Exception as e:
                print("bad json %s: %s" % (path, e), file=sys.stderr)
                return 1
            rec = summarize_json(doc)
        else:
            samples, meta, valid, invalid = parse_diag_text(text)
            rec = {"samples": len(samples), "metadata": meta, "model": summarize(samples, meta, valid, invalid)}
        rec["file"] = path
        out["files"].append(rec)
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        for rec in out["files"]:
            print("=== %s ===" % rec["file"])
            if "model" in rec:
                m = rec["model"]
                print("samples=%s metadata=%s" % (rec["samples"], rec.get("metadata")))
                for k in ("signal_units", "quality_valid_median_pct", "quality_valid_min_pct",
                          "quality_valid_max_pct", "quality_valid_samples", "quality_invalid_samples",
                          "quality_invalid_examples", "dominant_tx_bitrate_mbps",
                          "rate_required_rssi_dbm_10pct", "tx_retries_delta", "tx_failed_delta",
                          "beacon_loss_last", "beacon_rx_last", "beacon_loss_ratio",
                          "association_events", "low_ack_disassociations", "low_ack_fraction",
                          "absolute_rssi_dbm"):
                    print("  %s: %s" % (k, m.get(k)))
                for n in m.get("notes") or []:
                    print("  note: %s" % n)
            else:
                print(json.dumps(rec, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
