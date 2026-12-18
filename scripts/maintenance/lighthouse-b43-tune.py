#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""lighthouse-b43-tune.py — bounded reversible b43 tuning trial on Lighthouse.

Tests profile channel pin + b43 module options (btcoex=0, qos=1, nohwcrypt=1)
without changing drivers. Measures a baseline window and a trial window
(station retry/beacon deltas, gateway reachability, health ratio), keeps the
trial only when it clearly improves and stays healthy, otherwise restores the
original modprobe file/profile/channel and reloads b43. Stops the node watchdog
during the test and restarts it afterward.

Modes:
  python3 scripts/maintenance/lighthouse-b43-tune.py --apply
  python3 scripts/maintenance/lighthouse-b43-tune.py --status
  python3 scripts/maintenance/lighthouse-b43-tune.py --apply-root
  python3 scripts/maintenance/lighthouse-b43-tune.py --rollback-root
  python3 scripts/maintenance/lighthouse-b43-tune.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REMOTE = os.environ.get("B43_TUNE_HOST", "10.100.0.1")
REMOTE_USER = os.environ.get("B43_TUNE_USER", "owner")
REMOTE_PATH = "/usr/local/sbin/lighthouse-b43-tune.py"
APPLY_UNIT = Path("/etc/systemd/system/b43-tune-apply.service")
STATE_DIR = Path("/var/lib/b43-tune")
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = Path("/var/log/b43-tune.log")
MODPROBE_FILE = Path("/etc/modprobe.d/99-b43-tune.conf")
MODPROBE_BACKUP = STATE_DIR / "99-b43-tune.conf.orig"
PROFILE = "belkin2"
IFACE = "wlp2s0b1"
SECONDARY = "wlp0s20u1"
TRIAL_OPTIONS = "options b43 allhwsupport=1 btcoex=0 qos=1 nohwcrypt=1\n"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6"]
BASELINE_SECONDS = int(os.environ.get("B43_BASELINE_SECONDS") or "60")
TRIAL_SECONDS = int(os.environ.get("B43_TRIAL_SECONDS") or "150")
SAMPLE_INTERVAL = 5
MIN_HEALTH_RATIO = 0.95
MIN_IMPROVEMENT = 0.10


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[b43-tune] " + msg, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def run(argv, timeout=20, input_text=None):
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input_text is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        return 124, "", str(exc)


def write_state(phase, extra=None):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    doc = {"phase": phase, "ts": now_iso()}
    if extra:
        doc.update(extra)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATE_FILE)


def read_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def normalize_value(v):
    return re.sub(r"\\(.)", r"\1", (v or "").strip()).strip()


def default_route():
    rc, out, err = run(["ip", "-4", "route", "show", "default"], timeout=5)
    for line in (out if rc == 0 else "").splitlines():
        parts = line.split()
        if "dev" in parts and parts.index("dev") + 1 < len(parts):
            gw = parts[parts.index("via") + 1] if "via" in parts and parts.index("via") + 1 < len(parts) else ""
            return parts[parts.index("dev") + 1], gw
    return "", ""


def ping_gateway(iface, gw):
    if not iface or not gw:
        return False
    rc, out, err = run(["ping", "-n", "-c", "2", "-i", "0.2", "-W", "1", "-I", iface, gw], timeout=6)
    return rc == 0 and "0% packet loss" in out.lower()


def station_metrics(iface):
    rc, out, err = run(["iw", "dev", iface, "station", "dump"], timeout=5)
    vals = {}
    for line in (out if rc == 0 else "").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower().replace(" ", "_")
        if key in ("tx_packets", "tx_retries", "tx_failed", "beacon_loss", "beacon_rx", "signal"):
            m = re.search(r"-?\d+(?:\.\d+)?", v)
            if m:
                vals[key] = float(m.group(0))
    linked = "connected" in (out or "").lower()
    rc2, out2, err2 = run(["iw", "dev", iface, "link"], timeout=5)
    if rc2 == 0 and "Connected to" in out2:
        linked = True
    return {"linked": linked, "raw": vals}


def snapshot_health():
    iface, gw = default_route()
    devs = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"], timeout=6)[1]
    nm_wifi = {}
    for line in devs.splitlines():
        parts = re.split(r"(?<!\\):", line.strip(), maxsplit=3)
        if len(parts) >= 4 and parts[1] == "wifi":
            nm_wifi[parts[0]] = {"state": parts[2], "connection": parts[3].replace("\\:", ":") if parts[3] != "--" else ""}
    return {"ts": now_iso(), "iface": iface, "gateway": gw, "nm": nm_wifi,
            "ping_ok": ping_gateway(iface, gw), "metrics": station_metrics(iface)}


def soak_window(seconds, iface, gw, label):
    samples = []
    start = time.time()
    prev = station_metrics(iface)["raw"]
    retries = packets = failed = beacon_loss = 0.0
    health_ok = 0
    consecutive_bad = 0
    while time.time() - start < seconds:
        time.sleep(SAMPLE_INTERVAL)
        ok_ping = ping_gateway(iface, gw)
        linked = station_metrics(iface)["linked"]
        cur = station_metrics(iface)["raw"]
        d_retries = max(0.0, cur.get("tx_retries", prev.get("tx_retries", 0)) - prev.get("tx_retries", 0))
        d_packets = max(0.0, cur.get("tx_packets", prev.get("tx_packets", 0)) - prev.get("tx_packets", 0))
        d_failed = max(0.0, cur.get("tx_failed", prev.get("tx_failed", 0)) - prev.get("tx_failed", 0))
        d_beacon_loss = max(0.0, cur.get("beacon_loss", prev.get("beacon_loss", 0)) - prev.get("beacon_loss", 0))
        if d_packets == 0 and d_retries == 0 and cur.get("tx_packets", 0) < prev.get("tx_packets", 0):
            # counters reset after reload; resync
            prev = cur
            continue
        retries += d_retries
        packets += d_packets
        failed += d_failed
        beacon_loss += d_beacon_loss
        healthy = bool(ok_ping and linked)
        if healthy:
            health_ok += 1
            consecutive_bad = 0
        else:
            consecutive_bad += 1
        samples.append({"ts": now_iso(), "ping_ok": ok_ping, "linked": linked,
                        "d_packets": d_packets, "d_retries": d_retries,
                        "signal": cur.get("signal")})
        prev = cur
        if label == "trial" and consecutive_bad >= 2:
            break
    total = len(samples)
    ratio = (retries / packets) if packets else None
    return {"label": label, "duration_s": round(time.time() - start, 1),
            "samples": total, "health_ok": health_ok,
            "health_ratio": round(health_ok / total, 3) if total else 0.0,
            "retries": round(retries, 1), "packets": round(packets, 1),
            "failed": round(failed, 1), "beacon_loss": round(beacon_loss, 1),
            "retry_ratio": round(ratio, 4) if ratio is not None else None,
            "gateway_fail_samples": total - health_ok,
            "aborted_early": consecutive_bad >= 2 and label == "trial"}


def watchdog_stop():
    for unit in ("node-net-watchdog.timer", "node-net-watchdog.service"):
        rc, out, err = run(["systemctl", "stop", unit], timeout=25)
        log("stop %s rc=%s" % (unit, rc))
    time.sleep(1)


def watchdog_start():
    rc, out, err = run(["systemctl", "start", "node-net-watchdog.timer"], timeout=20)
    rc2, out2, err2 = run(["systemctl", "start", "--no-block", "node-net-watchdog.service"], timeout=20)
    log("start watchdog timer rc=%s service rc=%s" % (rc, rc2))


def park_secondary():
    rc, out, err = run(["nmcli", "device", "disconnect", SECONDARY], timeout=15)
    log("park secondary %s rc=%s" % (SECONDARY, rc))


def save_profile():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    vals = {}
    for key in ("802-11-wireless.band", "802-11-wireless.channel",
                "802-11-wireless.bssid"):
        rc, out, err = run(["nmcli", "-g", key, "connection", "show", PROFILE], timeout=10)
        vals[key] = normalize_value(out) if rc == 0 else ""
    (STATE_DIR / "profile-orig.json").write_text(json.dumps(vals, indent=2) + "\n", encoding="utf-8")
    return vals


def restore_profile():
    path = STATE_DIR / "profile-orig.json"
    try:
        orig = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if orig.get("802-11-wireless.band"):
        rc, out, err = run(["nmcli", "connection", "modify", PROFILE,
                            "802-11-wireless.band", orig["802-11-wireless.band"]], timeout=15)
        log("restore profile band rc=%s %s" % (rc, " ".join((err or out).split())[:120]))
    ch = orig.get("802-11-wireless.channel", "")
    if ch and ch != "0":
        rc, out, err = run(["nmcli", "connection", "modify", PROFILE,
                            "802-11-wireless.channel", ch], timeout=15)
        log("restore profile channel=%s rc=%s %s" % (ch, rc, " ".join((err or out).split())[:120]))
    else:
        rc, out, err = run(["nmcli", "connection", "modify", PROFILE,
                            "802-11-wireless.channel", ""], timeout=15)
        log("clear profile channel rc=%s %s" % (rc, " ".join((err or out).split())[:160]))
        if rc != 0:
            # Clear channel line/band pin in keyfile while preserving root-owned mode.
            keypath = Path("/etc/NetworkManager/system-connections/belkin2.nmconnection")
            try:
                text = keypath.read_text(encoding="utf-8")
                lines = [ln for ln in text.splitlines() if not ln.strip().startswith("channel=")]
                keypath.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.chmod(keypath, 0o600)
                run(["nmcli", "connection", "reload"], timeout=15)
                log("cleared channel from keyfile %s" % keypath)
            except OSError as exc:
                log("keyfile channel clear failed: %s" % str(exc)[:140])
    if orig.get("802-11-wireless.bssid"):
        rc, out, err = run(["nmcli", "connection", "modify", PROFILE,
                            "802-11-wireless.bssid", orig["802-11-wireless.bssid"]], timeout=15)
        log("restore profile bssid rc=%s %s" % (rc, " ".join((err or out).split())[:120]))


def apply_trial_profile():
    rc, out, err = run(["nmcli", "connection", "modify", PROFILE,
                        "802-11-wireless.band", "bg",
                        "802-11-wireless.channel", "11"], timeout=15)
    log("pin profile channel=11 rc=%s detail=%s" % (rc, " ".join((err or out).split())[:180]))
    return rc == 0


def reload_b43():
    for mod in ("b43", "bcma", "ssb"):
        rc, out, err = run(["modprobe", "-r", mod], timeout=20)
        log("modprobe -r %s rc=%s %s" % (mod, rc, " ".join((err or out).split())[:120]))
    rc, out, err = run(["modprobe", "b43"], timeout=30)
    log("modprobe b43 rc=%s %s" % (rc, " ".join((err or out).split())[:160]))
    return rc == 0


def wait_health(seconds=45, try_up=False):
    deadline = time.time() + seconds
    tried = False
    while time.time() < deadline:
        snap = snapshot_health()
        if snap.get("ping_ok") and snap.get("metrics", {}).get("linked"):
            return True, snap
        if try_up and not tried:
            tried = True
            rc, out, err = run(["nmcli", "connection", "up", PROFILE, "ifname", IFACE], timeout=30)
            log("wait_health nmcli up rc=%s %s" % (rc, " ".join((err or out).split())[:140]))
        time.sleep(3)
    return False, snapshot_health()


def restore_modprobe():
    try:
        if MODPROBE_BACKUP.exists():
            shutil.copy2(str(MODPROBE_BACKUP), str(MODPROBE_FILE))
        else:
            MODPROBE_FILE.unlink()
    except OSError:
        pass


def rollback_root(reason):
    log("rollback start: %s" % reason)
    write_state("rolling-back", {"reason": reason})
    watchdog_stop()
    park_secondary()
    restore_profile()
    restore_modprobe()
    reload_b43()
    ok, snap = wait_health(60)
    if not ok:
        rc, out, err = run(["nmcli", "connection", "up", PROFILE, "ifname", IFACE], timeout=30)
        log("rollback nmcli up rc=%s" % rc)
        ok, snap = wait_health(40)
    if ok:
        write_state("rolled-back", {"reason": reason})
        log("rollback complete: b43 healthy iface=%s" % snap.get("iface"))
        watchdog_start()
        return True
    write_state("rollback-failed", {"reason": reason})
    log("rollback failed to restore b43; rebooting to preserved config")
    run(["systemctl", "reboot"], timeout=10)
    return False


def apply_root():
    if os.geteuid() != 0:
        log("root required for --apply-root")
        return 2
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log("starting b43 tuning trial options=%s" % TRIAL_OPTIONS.strip())
    write_state("preparing")
    watchdog_stop()
    park_secondary()
    prof_orig = save_profile()
    log("saved profile values: %s" % json.dumps(prof_orig, sort_keys=True))
    if MODPROBE_FILE.exists():
        shutil.copy2(str(MODPROBE_FILE), str(MODPROBE_BACKUP))
    else:
        MODPROBE_BACKUP.write_text("# no original 99-b43-tune.conf\n", encoding="utf-8")
    baseline_iface, baseline_gw = default_route()
    if not baseline_iface:
        log("no default route; restoring")
        rollback_root("no baseline route")
        return 1
    log("baseline soak %ss on iface=%s gateway=%s" % (BASELINE_SECONDS, baseline_iface, baseline_gw))
    baseline = soak_window(BASELINE_SECONDS, baseline_iface, baseline_gw, "baseline")
    log("baseline=%s" % json.dumps(baseline, sort_keys=True))
    if not baseline.get("health_ratio", 0) > 0:
        rollback_root("baseline unhealthy")
        return 1
    write_state("testing", {"baseline": baseline})
    if not apply_trial_profile():
        rollback_root("profile channel pin failed")
        return 1
    MODPROBE_FILE.write_text(TRIAL_OPTIONS, encoding="utf-8")
    os.chmod(MODPROBE_FILE, 0o644)
    log("wrote trial modprobe options; reloading b43")
    if not reload_b43():
        rollback_root("b43 reload failed")
        return 1
    ok, snap = wait_health(45, try_up=True)
    if not ok:
        rollback_root("trial no healthy wifi after reload")
        return 1
    trial = soak_window(TRIAL_SECONDS, IFACE, default_route()[1], "trial")
    log("trial=%s" % json.dumps(trial, sort_keys=True))
    b_ratio = baseline.get("retry_ratio")
    t_ratio = trial.get("retry_ratio")
    improved = (t_ratio is not None and b_ratio is not None
                and b_ratio > 0 and t_ratio <= b_ratio * (1.0 - MIN_IMPROVEMENT))
    healthy = trial.get("health_ratio", 0) >= MIN_HEALTH_RATIO and not trial.get("aborted_early")
    log("decision: baseline_ratio=%s trial_ratio=%s improved=%s healthy=%s" % (
        b_ratio, t_ratio, improved, healthy))
    if improved and healthy:
        write_state("trial-kept", {"baseline": baseline, "trial": trial,
                                   "profile": prof_orig, "options": TRIAL_OPTIONS.strip()})
        log("KEEP trial: b43 options/profile retained; watchdog restarting")
        watchdog_start()
        return 0
    log("trial not an improvement; rolling back")
    rollback_root("trial not accepted (improved=%s healthy=%s)" % (improved, healthy))
    return 1


def status_local(json_out=False):
    doc = {"ts": now_iso(), "state": read_state(), "health": snapshot_health(),
           "modprobe_file": MODPROBE_FILE.read_text(encoding="utf-8", errors="replace") if MODPROBE_FILE.exists() else "",
           "profile": save_profile() if os.geteuid() == 0 else {}}
    if json_out:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        print(json.dumps(doc, indent=2, sort_keys=True))
    return 0


def remote_run(argv, timeout=25, input_text=None):
    return run(["ssh"] + SSH_OPTS + ["%s@%s" % (REMOTE_USER, REMOTE)] + argv,
               timeout=timeout, input_text=input_text)


def remote_sudo_write(path, content):
    return remote_run(["sudo -n /usr/bin/tee %s" % path], timeout=25, input_text=content)


def controller_apply():
    text = Path(__file__).read_text(encoding="utf-8")
    rc, out, err = remote_sudo_write(REMOTE_PATH, text)
    if rc != 0:
        log("upload failed rc=%s %s" % (rc, " ".join((err or out).split())[:160]))
        return 2
    unit = """[Unit]
Description=Bounded reversible Lighthouse b43 tuning trial
After=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %s --apply-root
TimeoutStartSec=700
""" % REMOTE_PATH
    rc2, out2, err2 = remote_sudo_write("/etc/systemd/system/b43-tune-apply.service", unit)
    if rc2 != 0:
        log("unit upload failed rc=%s %s" % (rc2, " ".join((err2 or out2).split())[:160]))
        return 2
    rc3, out3, err3 = remote_run(["sudo -n /usr/bin/systemctl daemon-reload"], timeout=25)
    if rc3 != 0:
        log("daemon-reload failed rc=%s %s" % (rc3, " ".join((err3 or out3).split())[:160]))
        return 2
    rc4, out4, err4 = remote_run(["sudo -n /usr/bin/systemctl start --no-block b43-tune-apply.service"], timeout=25)
    log("started b43-tune-apply.service rc=%s %s" % (rc4, " ".join((err4 or out4).split())[:160]))
    return 0 if rc4 == 0 else 2


def controller_status():
    rc, out, err = remote_run(["tail -n 80 /var/log/b43-tune.log"], timeout=15)
    print(out if rc == 0 else (err or out))
    return 0 if rc == 0 else 1


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("trial options valid", "btcoex=0" in TRIAL_OPTIONS and "qos=1" in TRIAL_OPTIONS and
          "nohwcrypt=1" in TRIAL_OPTIONS and "allhwsupport=1" in TRIAL_OPTIONS)
    check("normalize nmcli values", normalize_value("20\\:C9\\:D0\\:D9\\:D8\\:51") == "20:C9:D0:D9:D8:51")
    b = {"retry_ratio": 0.76, "health_ratio": 0.98, "aborted_early": False}
    t = {"retry_ratio": 0.60, "health_ratio": 0.99, "aborted_early": False}
    improved = t["retry_ratio"] <= b["retry_ratio"] * (1.0 - MIN_IMPROVEMENT) and t["health_ratio"] >= MIN_HEALTH_RATIO
    check("improvement criteria", improved)
    t2 = {"retry_ratio": 0.70, "health_ratio": 0.99, "aborted_early": False}
    check("insufficient improvement rejected", not (t2["retry_ratio"] <= b["retry_ratio"] * (1.0 - MIN_IMPROVEMENT)))
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--apply-root", action="store_true")
    parser.add_argument("--rollback-root", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--status-json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply_root:
        return apply_root()
    if args.rollback_root:
        return 0 if rollback_root("manual") else 1
    if args.rollback:
        text = Path(__file__).read_text(encoding="utf-8")
        remote_sudo_write(REMOTE_PATH, text)
        rc, out, err = remote_run(["sudo -n /usr/bin/python3 %s --rollback-root" % REMOTE_PATH], timeout=300)
        log("rollback controller rc=%s %s" % (rc, " ".join((out or err).split())[-200:]))
        return 0 if rc == 0 else 2
    if args.status_json:
        return status_local(json_out=True)
    if args.status:
        return controller_status()
    if args.apply:
        return controller_apply()
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
