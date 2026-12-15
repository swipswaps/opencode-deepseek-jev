#!/usr/bin/env python3
"""accton-rf-lab.py — bounded RF experiments for the Accton SMCWUSB-G (zd1211rw).

Run ON the lighthouse as root (one command from repo root):
  ssh 10.100.0.1 'sudo -n python3 - --mode all' < scripts/maintenance/accton-rf-lab.py

Modes:
  software  (default)  baseline vs rate caps vs fixed txpower under ping load
  firmware             test existing vendor firmware variants uph/uphm by
                       temporarily replacing zd1211b_uphr.xz, always restoring
  all                  software then firmware

Restores txpower/bitrates auto, disconnects if started, restores prior
autoconnect and original firmware. Output: /tmp/accton-rf-lab-<ts>.json.
Signal is modeled as 0..100 driver quality (IEEE80211_HW_SIGNAL_UNSPEC);
values outside 0..100 are invalid and never presented as dBm.

Usage:
  sudo python3 scripts/maintenance/accton-rf-lab.py --mode software
  sudo python3 scripts/maintenance/accton-rf-lab.py --mode firmware
  python3 scripts/maintenance/accton-rf-lab.py --self-test

Exit: 0 ok, 1 failure, 2 usage/environment.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime

DEFAULTS = {
    "iface": "wlp0s20u1",
    "profile": "belkin2 1",
    "seconds": 5.0,
    "mode": "software",
    "gateway": "",
    "out": "",
}
RATE_24_ALL = ["1", "2", "5.5", "11", "6", "9", "12", "18", "24", "36", "48", "54"]
SOFTWARE_CONFIGS = [
    {"name": "baseline_auto", "txpower_mbm": None, "rates": None},
    {"name": "rate_cap_24", "txpower_mbm": None, "rates": ["1", "2", "5.5", "11", "6", "9", "12", "18", "24"]},
    {"name": "rate_cap_12", "txpower_mbm": None, "rates": ["1", "2", "5.5", "11", "6", "9", "12"]},
    {"name": "rate_b_only", "txpower_mbm": None, "rates": ["1", "2", "5.5", "11"]},
    {"name": "txp_20dBm", "txpower_mbm": 2000, "rates": None},
    {"name": "txp_15dBm", "txpower_mbm": 1500, "rates": None},
    {"name": "txp_10dBm", "txpower_mbm": 1000, "rates": None},
    {"name": "rate_cap_24_txp15", "txpower_mbm": 1500, "rates": ["1", "2", "5.5", "11", "6", "9", "12", "18", "24"]},
]
FW_DIR = "/lib/firmware/zd1211"
FW_TARGET = "zd1211b_uphr.xz"


def run(argv, timeout=10):
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out, err
    return proc.returncode, out, err


def num(text):
    m = re.search(r"-?\d+(?:\.\d+)?", str(text or ""))
    return float(m.group(0)) if m else None


def parse_station(text):
    fields = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = " ".join(key.strip().lower().split())
        if key in ("signal", "signal avg", "beacon signal avg", "tx bitrate", "rx bitrate",
                   "tx retries", "tx failed", "beacon loss", "beacon rx", "inactive time",
                   "connected time"):
            fields[key] = num(val)
        elif key in ("associated", "authorized", "authenticated"):
            fields[key] = val.strip().lower() == "yes"
    return fields


def quality_from_station(st):
    for key in ("beacon signal avg", "signal", "signal avg"):
        if key in st and st[key] is not None:
            v = st[key]
            return (v, 0 <= v <= 100)
    return (None, None)


def counter_delta(vals):
    total = 0.0
    prev = None
    for v in vals:
        if v is None:
            continue
        if prev is not None and v >= prev:
            total += v - prev
        prev = v
    return total


def parse_ping(text):
    out = {"ping_loss_pct": None, "ping_avg_ms": None, "ping_max_ms": None, "ping_sent": None, "ping_recv": None}
    m = re.search(r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received.*?([0-9.]+)%\s+packet loss", text or "")
    if m:
        out["ping_sent"] = int(m.group(1))
        out["ping_recv"] = int(m.group(2))
        out["ping_loss_pct"] = float(m.group(3))
    m = re.search(r"rtt min/avg/max/mdev = ([0-9.]+)/([0-9.]+)/([0-9.]+)/", text or "")
    if m:
        out["ping_avg_ms"] = float(m.group(2))
        out["ping_max_ms"] = float(m.group(3))
    return out


def median(vals):
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    st = parse_station(
        "Station 24:f3:e3:52:1a:06 (on wlp0s20u1)\n"
        "\tauthorized:\tno\n\tassociated:\tyes\n"
        "\tsignal:  \t-46 dBm\n\ttx bitrate:\t54.0 MBit/s\n"
        "\ttx retries:\t3\n\ttx failed:\t0\n\tbeacon loss:\t55\n\tbeacon rx:\t6151\n")
    check("parse station fields", st.get("tx bitrate") == 54.0 and st.get("tx retries") == 3.0)
    check("associated parse", st.get("associated") is True)
    q, valid = quality_from_station(st)
    check("quality valid 0..100", q == -46 and valid is False)
    q2, valid2 = quality_from_station({"beacon signal avg": 52})
    check("quality 52 valid", q2 == 52 and valid2 is True)
    check("counter delta", counter_delta([0, 1, 5, 5, 2, 4]) == 7.0)
    p = parse_ping("3 packets transmitted, 2 received, 33.3333% packet loss, time 2002ms\nrtt min/avg/max/mdev = 1.0/2.5/4.0/0.5 ms")
    check("parse ping", p["ping_loss_pct"] == 33.3333 and p["ping_avg_ms"] == 2.5)
    check("median", median([1, 5, 3]) == 3)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def get_gateway(iface, configured=""):
    if configured:
        return configured
    rc, out, err = run(["ip", "route", "show", "default"], 3)
    if rc == 0:
        for line in out.splitlines():
            m = re.search(r"^default via (\S+) dev (\S+)", line.strip())
            if m and m.group(2) == iface:
                return m.group(1)
        for line in out.splitlines():
            m = re.search(r"^default via (\S+)", line.strip())
            if m:
                return m.group(1)
    return ""


def dev_state(iface):
    rc, out, err = run(["nmcli", "-g", "GENERAL.STATE", "device", "show", iface], 4)
    return out.strip() if rc == 0 else ""


def is_connected(iface):
    return "(connected)" in dev_state(iface)


def ensure_connected(iface, profile, timeout=45):
    if is_connected(iface):
        return True, 0.0
    start = time.time()
    proc = subprocess.Popen(["nmcli", "connection", "up", profile, "ifname", iface],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ok = False
    while time.time() - start < timeout:
        if is_connected(iface):
            ok = True
            break
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    if proc.poll() is None:
        if ok:
            try:
                proc.communicate(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
        else:
            proc.kill()
            proc.communicate()
    elapsed = round(time.time() - start, 2)
    return ok or is_connected(iface), elapsed


def set_txpower(iface, mbm):
    argv = ["iw", "dev", iface, "set", "txpower", "auto"] if mbm is None else \
        ["iw", "dev", iface, "set", "txpower", "fixed", str(mbm)]
    return run(argv, 5)


def set_rates(iface, rates):
    if rates is None:
        return run(["iw", "dev", iface, "set", "bitrates"], 5)
    return run(["iw", "dev", iface, "set", "bitrates", "legacy-2.4", *[str(r) for r in rates]], 5)


def txpower_now(iface):
    rc, out, err = run(["iw", "dev", iface, "info"], 4)
    m = re.search(r"txpower\s+([0-9.]+)\s+dBm", out if rc == 0 else "")
    return float(m.group(1)) if m else None


def journal_counts(iface, start_iso):
    rc, kout, kerr = run(["journalctl", "-k", "--since", start_iso, "--no-pager"], 5)
    klines = [l for l in kout.splitlines() if iface in l] if rc == 0 else []
    assoc = sum(1 for l in klines if "associated" in l and "disassociated" not in l and "deauthenticated" not in l)
    lowack = sum(1 for l in klines if "DISASSOC_LOW_ACK" in l)
    return assoc, lowack


def apply_config(iface, cfg):
    errors = []
    run(["ip", "link", "set", "dev", iface, "up"], 3)
    rc, out, err = set_txpower(iface, cfg.get("txpower_mbm"))
    if rc != 0:
        errors.append("set txpower: %s" % (err or out).strip()[:160])
    rc, out, err = set_rates(iface, cfg.get("rates"))
    if rc != 0:
        errors.append("set rates: %s" % (err or out).strip()[:160])
    return errors


def measure_config(iface, profile, gateway, seconds, cfg, apply_cfg=True, start_iso_override="", extra_errors=None):
    errors = list(extra_errors or [])
    pre_connected = is_connected(iface)
    reconnected = False
    connect_s = 0.0
    if apply_cfg:
        errors.extend(apply_config(iface, cfg))
        time.sleep(0.3)
        if not is_connected(iface):
            ok, connect_s = ensure_connected(iface, profile, timeout=30)
            reconnected = True
            if not ok:
                errors.append("connect failed after config")
    start_iso = start_iso_override or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = max(20, int(seconds * 20))
    ping = subprocess.Popen(["ping", "-I", iface, "-i", "0.05", "-W", "1", "-n", "-c", str(count), gateway],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) if gateway else None
    start = time.time()
    samples = []
    end = start + seconds
    while time.time() < end:
        oper = "unknown"
        try:
            with open("/sys/class/net/%s/operstate" % iface, encoding="utf-8") as fh:
                oper = fh.read().strip()
        except OSError:
            pass
        rc, st_out, st_err = run(["iw", "dev", iface, "station", "dump"], 2)
        st = parse_station(st_out if rc == 0 else "")
        q, qvalid = quality_from_station(st)
        samples.append({
            "ts": round(time.time() - start, 2),
            "oper": oper,
            "connected": is_connected(iface),
            "associated": st.get("associated"),
            "quality_raw": q,
            "quality_valid": qvalid,
            "tx_bitrate_mbps": st.get("tx bitrate"),
            "rx_bitrate_mbps": st.get("rx bitrate"),
            "tx_retries": st.get("tx retries"),
            "tx_failed": st.get("tx failed"),
            "beacon_loss": st.get("beacon loss"),
            "beacon_rx": st.get("beacon rx"),
            "inactive_ms": st.get("inactive time"),
        })
        time.sleep(0.4)
    ping_text = ""
    if ping is not None:
        if ping.poll() is None:
            ping.send_signal(signal.SIGINT)
        try:
            pout, perr = ping.communicate(timeout=2)
            ping_text = pout
        except subprocess.TimeoutExpired:
            ping.kill()
            pout, perr = ping.communicate()
            ping_text = pout
    rc, kout, kerr = run(["journalctl", "-k", "--since", start_iso, "--no-pager"], 5)
    klines = [l for l in kout.splitlines() if iface in l] if rc == 0 else []
    assoc = sum(1 for l in klines if "associated" in l and "disassociated" not in l and "deauthenticated" not in l)
    lowack = sum(1 for l in klines if "DISASSOC_LOW_ACK" in l)
    valid_q = [s["quality_raw"] for s in samples if s["quality_valid"] is True and s["quality_raw"] is not None]
    invalid_q = [s["quality_raw"] for s in samples if s["quality_valid"] is False and s["quality_raw"] is not None]
    bitrates = [s["tx_bitrate_mbps"] for s in samples if s["tx_bitrate_mbps"] is not None]
    rate_counts = {}
    for r in bitrates:
        rate_counts[r] = rate_counts.get(r, 0) + 1
    loss_vals = [s["beacon_loss"] for s in samples if s["beacon_loss"] is not None]
    rx_vals = [s["beacon_rx"] for s in samples if s["beacon_rx"] is not None]
    loss_last = max(loss_vals) if loss_vals else None
    rx_last = max(rx_vals) if rx_vals else None
    loss_ratio = round(loss_last / (loss_last + rx_last), 5) if loss_last is not None and rx_last is not None and (loss_last + rx_last) > 0 else None
    measure = {
        "duration_s": seconds,
        "samples": len(samples),
        "up_fraction": round(sum(1 for s in samples if s["oper"] == "up") / len(samples), 3) if samples else None,
        "connected_fraction": round(sum(1 for s in samples if s["connected"]) / len(samples), 3) if samples else None,
        "pre_connected": pre_connected,
        "reconnected": reconnected,
        "connect_s": connect_s,
        "txpower_now_dbm": txpower_now(iface),
        "quality_valid_median_pct": median(valid_q),
        "quality_valid_min_pct": min(valid_q) if valid_q else None,
        "quality_valid_max_pct": max(valid_q) if valid_q else None,
        "quality_valid_samples": len(valid_q),
        "quality_invalid_samples": len(invalid_q),
        "quality_invalid_examples": invalid_q[:10],
        "tx_bitrate_counts_mbps": rate_counts,
        "dominant_tx_bitrate_mbps": max(rate_counts, key=rate_counts.get) if rate_counts else None,
        "tx_retries_delta": counter_delta([s["tx_retries"] for s in samples]),
        "tx_failed_delta": counter_delta([s["tx_failed"] for s in samples]),
        "beacon_loss_last": loss_last,
        "beacon_rx_last": rx_last,
        "beacon_loss_ratio": loss_ratio,
        "window_assoc": assoc,
        "window_low_ack_disassoc": lowack,
        "errors": errors,
    }
    measure.update(parse_ping(ping_text))
    return measure


def reset_live(iface):
    set_rates(iface, None)
    set_txpower(iface, None)


def run_software(iface, profile, gateway, seconds, trials=2, connect_timeout=20):
    results = []
    for cfg in SOFTWARE_CONFIGS:
        print("software %s (trials=%d) ..." % (cfg["name"], trials))
        trial_records = []
        for t in range(1, trials + 1):
            run(["nmcli", "device", "disconnect", iface], 10)
            time.sleep(0.4)
            start_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            errors = apply_config(iface, cfg)
            if errors:
                print("  trial %d/%d apply errors: %s" % (t, trials, "; ".join(errors)))
            print("  trial %d/%d connecting (timeout=%ss) ..." % (t, trials, connect_timeout))
            ok, connect_s = ensure_connected(iface, profile, timeout=connect_timeout)
            if ok:
                m = measure_config(iface, profile, gateway, seconds, cfg, apply_cfg=False,
                                   start_iso_override=start_iso, extra_errors=errors)
                m["connect_ok"] = True
                m["connect_s"] = connect_s
            else:
                assoc, lowack = journal_counts(iface, start_iso)
                m = {"duration_s": 0, "samples": 0, "connect_ok": False, "connect_s": connect_s,
                     "errors": errors, "window_assoc": assoc, "window_low_ack_disassoc": lowack,
                     "up_fraction": 0, "connected_fraction": 0, "ping_loss_pct": None,
                     "ping_avg_ms": None, "ping_max_ms": None, "tx_retries_delta": 0,
                     "tx_failed_delta": 0, "quality_valid_median_pct": None,
                     "quality_valid_samples": 0, "quality_invalid_samples": 0,
                     "dominant_tx_bitrate_mbps": None, "txpower_now_dbm": txpower_now(iface)}
            run(["nmcli", "device", "disconnect", iface], 10)
            time.sleep(0.3)
            trial_records.append({"trial": t, "measure": m})
            print("  trial %d/%d connect=%s elapsed=%ss loss=%s%% retries=%s failed=%s low_ack=%s" % (
                t, trials, m.get("connect_ok"), m.get("connect_s"), m.get("ping_loss_pct"),
                m.get("tx_retries_delta"), m.get("tx_failed_delta"), m.get("window_low_ack_disassoc")))
        succ = [t for t in trial_records if t["measure"].get("connect_ok")]

        def collect(key):
            return [t["measure"].get(key) for t in trial_records if isinstance(t["measure"].get(key), (int, float))]

        def avg(vals):
            vals = [v for v in vals if isinstance(v, (int, float))]
            return round(sum(vals) / len(vals), 3) if vals else None

        quality_meds = collect("quality_valid_median_pct")
        rates = collect("dominant_tx_bitrate_mbps")
        agg = {
            "trials": trials,
            "successes": len(succ),
            "success_rate": round(len(succ) / trials, 3) if trials else None,
            "connect_s": avg([t["measure"].get("connect_s") for t in succ]),
            "ping_loss_pct": max(collect("ping_loss_pct")) if collect("ping_loss_pct") else None,
            "ping_loss_pct_avg": avg(collect("ping_loss_pct")),
            "ping_avg_ms": avg(collect("ping_avg_ms")),
            "ping_max_ms": max(collect("ping_max_ms")) if collect("ping_max_ms") else None,
            "tx_retries_delta": sum(collect("tx_retries_delta")),
            "tx_failed_delta": sum(collect("tx_failed_delta")),
            "window_assoc": sum(collect("window_assoc")),
            "window_low_ack_disassoc": sum(collect("window_low_ack_disassoc")),
            "up_fraction": avg(collect("up_fraction")),
            "connected_fraction": avg(collect("connected_fraction")),
            "quality_valid_median_pct": median([q for q in quality_meds if q is not None]),
            "quality_valid_samples": sum(collect("quality_valid_samples")),
            "quality_invalid_samples": sum(collect("quality_invalid_samples")),
            "dominant_tx_bitrate_mbps": max(set(rates), key=rates.count) if rates else None,
            "txpower_now_dbm": txpower_now(iface),
            "errors": [e for t in trial_records for e in (t["measure"].get("errors") or [])],
        }
        results.append({"config": cfg["name"], "settings": cfg, "trials": trial_records, "measure": agg})
        print("  summary success=%d/%d rate=%s" % (len(succ), trials, agg.get("success_rate")))
    reset_live(iface)
    return results


def usb_rebind_driver(iface="wlp0s20u1"):
    base = "/sys/bus/usb/drivers/zd1211rw"
    entries = [n for n in sorted(os.listdir(base)) if ":" in n] if os.path.isdir(base) else []
    for ent in entries:
        try:
            with open(os.path.join(base, "unbind"), "w", encoding="utf-8") as fh:
                fh.write(ent)
        except OSError:
            pass
    run(["modprobe", "-r", "zd1211rw"], 10)
    time.sleep(0.5)
    rc, out, err = run(["modprobe", "zd1211rw"], 10)
    time.sleep(1)
    for _ in range(5):
        if os.path.isdir("/sys/class/net/%s" % iface):
            return True
        time.sleep(0.5)
    if entries:
        for ent in entries:
            try:
                with open(os.path.join(base, "bind"), "w", encoding="utf-8") as fh:
                    fh.write(ent)
            except OSError:
                continue
        time.sleep(1.5)
    return os.path.isdir("/sys/class/net/%s" % iface)


def restore_fw(backup, fwdir):
    if not os.path.isdir(backup):
        return
    for name in os.listdir(backup):
        src = os.path.join(backup, name)
        dst = os.path.join(fwdir, name)
        if os.path.isfile(src):
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass


def run_firmware(iface, profile, gateway, seconds):
    if not os.path.isdir(FW_DIR):
        return {"error": "firmware dir missing: %s" % FW_DIR}
    backup = tempfile.mkdtemp(prefix="zd1211-fw-backup.")
    for name in os.listdir(FW_DIR):
        src = os.path.join(FW_DIR, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(backup, name))
    results = []
    try:
        run(["nmcli", "device", "disconnect", iface], 10)
        time.sleep(0.5)
        for variant in ("uph", "uphm"):
            src = os.path.join(FW_DIR, "zd1211b_%s.xz" % variant)
            dst = os.path.join(FW_DIR, FW_TARGET)
            if not os.path.isfile(src):
                results.append({"variant": variant, "error": "missing %s" % src})
                continue
            print("firmware variant %s ..." % variant)
            restore_fw(backup, FW_DIR)
            shutil.copy2(src, dst)
            os.chmod(dst, 0o644)
            start_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            present = usb_rebind_driver(iface)
            rc, kout, kerr = run(["journalctl", "-k", "--since", start_iso, "--no-pager"], 5)
            klines = [l for l in kout.splitlines() if "zd1211" in l or "firmware" in l.lower()][-20:] if rc == 0 else []
            rec = {"variant": variant, "interface_present": present, "kernel_lines": klines}
            if present:
                ok, sec = ensure_connected(iface, profile, timeout=30)
                rec["connected"] = ok
                rec["connect_s"] = sec
                if ok:
                    cfg = {"name": "baseline_auto", "txpower_mbm": None, "rates": None}
                    rec["measure"] = measure_config(iface, profile, gateway, seconds, cfg)
                run(["nmcli", "device", "disconnect", iface], 10)
            results.append(rec)
            print("  present=%s connected=%s" % (present, rec.get("connected")))
        restore_fw(backup, FW_DIR)
        present = usb_rebind_driver(iface)
        results.append({"variant": "restored_original", "interface_present": present})
        if not present:
            print("WARNING: original firmware restored but %s is absent; physical USB unplug/replug is required" % iface)
        return {"backup_dir": backup, "variants": results}
    finally:
        restore_fw(backup, FW_DIR)
        usb_rebind_driver(iface)


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["software", "firmware", "all"], default="software")
    ap.add_argument("--iface", default=DEFAULTS["iface"])
    ap.add_argument("--profile", default=DEFAULTS["profile"])
    ap.add_argument("--seconds", type=float, default=DEFAULTS["seconds"])
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--connect-timeout", type=float, default=20.0)
    ap.add_argument("--gateway", default=DEFAULTS["gateway"])
    ap.add_argument("--out", default=DEFAULTS["out"])
    ap.add_argument("--allow-firmware-swap", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.seconds < 2 or args.seconds > 60:
        print("FAIL: seconds must be 2..60", file=sys.stderr)
        return 2
    if args.trials < 1 or args.trials > 20:
        print("FAIL: trials must be 1..20", file=sys.stderr)
        return 2
    if args.mode in ("firmware", "all") and not args.allow_firmware_swap:
        print("REFUSED: firmware variants uph/uphm are not interchangeable; a prior swap left the USB device unenumerable until physical replug. "
              "Use --mode software; pass --allow-firmware-swap only with physical access to replug the adapter.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("FAIL: run as root on the lighthouse, e.g. ssh 10.100.0.1 'sudo -n python3 - --mode %s' < %s" % (args.mode, os.path.abspath(__file__)), file=sys.stderr)
        return 2
    if not os.path.isdir("/sys/class/net/%s" % args.iface):
        print("FAIL: %s not found on %s" % (args.iface, os.uname().nodename), file=sys.stderr)
        return 2
    if not shutil.which("iw"):
        print("FAIL: iw missing", file=sys.stderr)
        return 2
    gateway = get_gateway(args.iface, args.gateway)
    if not gateway:
        print("FAIL: no gateway found", file=sys.stderr)
        return 2
    out_path = args.out or ("/tmp/accton-rf-lab-%s.json" % datetime.now().strftime("%Y%m%dT%H%M%S"))
    rc, out, err = run(["nmcli", "-g", "connection.autoconnect", "connection", "show", args.profile], 5)
    prev_auto = out.strip() if rc == 0 and out.strip() else "no"
    report = {
        "source": "accton-rf-lab.py",
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": os.uname().nodename,
        "iface": args.iface,
        "profile": args.profile,
        "seconds": args.seconds,
        "gateway": gateway,
        "mode": args.mode,
        "prev_autoconnect": prev_auto,
        "signal_model_note": "zd1211rw reports 0..100 uncalibrated quality (IEEE80211_HW_SIGNAL_UNSPEC); iw mislabels as dBm; values outside 0..100 invalid",
        "results": [],
    }
    try:
        if args.mode in ("software", "all"):
            report["results"] = run_software(args.iface, args.profile, gateway, args.seconds,
                                             args.trials, args.connect_timeout)
        if args.mode in ("firmware", "all"):
            report["firmware"] = run_firmware(args.iface, args.profile, gateway, args.seconds)
        if report["results"]:
            scored = []
            for r in report["results"]:
                m = r.get("measure", {})
                scored.append((
                    -(m.get("success_rate") or 0),
                    m.get("window_low_ack_disassoc") if m.get("window_low_ack_disassoc") is not None else 999,
                    m.get("ping_loss_pct") if m.get("ping_loss_pct") is not None else 999,
                    m.get("tx_failed_delta") if m.get("tx_failed_delta") is not None else 999,
                    m.get("tx_retries_delta") if m.get("tx_retries_delta") is not None else 999,
                    r.get("config"),
                ))
            scored.sort()
            report["ranking"] = [x[5] for x in scored]
    finally:
        reset_live(args.iface)
        run(["nmcli", "device", "disconnect", args.iface], 10)
        if prev_auto == "yes":
            run(["nmcli", "connection", "modify", args.profile, "connection.autoconnect", "yes"], 5)
        else:
            run(["nmcli", "connection", "modify", args.profile, "connection.autoconnect", "no"], 5)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
    print("report=%s" % out_path)
    if report.get("results"):
        print("ranking=%s" % ",".join(report.get("ranking", [])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
