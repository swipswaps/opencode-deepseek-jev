#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""backchannel-e2e.py — recorded one-command encrypted spare-radio backchannel.

Never asks for a password: privileged local and Darkhouse work is delegated to
the root request agent (priv-agent.py via priv-request.py); Lighthouse uses
sudo -n. Stages keys/script, cleans stale state, starts Darkhouse rt73usb
isolated no-NAT AP while wl stays uplink, joins ws24/Lighthouse static clients,
exchanges AES-256-CBC+HMAC-SHA256 encrypted status/guidance (WPA2 attempted
first), verifies simulated-down guidance, then always cleans up/restores
primaries and watchdog.
"""

import argparse
import fcntl
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/maintenance/wifi-backchannel.py"
FAILOVER = REPO / "scripts/maintenance/backchannel-failover.py"
PRIV = REPO / "scripts/maintenance/priv-request.py"
PRIV_REMOTE = ["python3", "/home/owner/.local/bin/priv-request.py"]
DH = "owner@10.100.0.25"
LH = "owner@10.100.0.1"
WIFI_LOCAL = Path.home() / ".config/wifi-backchannel.psk"
APP_LOCAL = Path.home() / ".config/wifi-backchannel.key"
LOG = REPO / "data/observability/backchannel-e2e.log"
LOCK = Path(os.environ.get("BACKCHANNEL_LOCK", "/tmp/wifi-backchannel-e2e.lock"))


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    line = "%s %s" % (now_iso(), msg)
    print("[backchannel-e2e] " + msg, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def acquire_lock():
    try:
        fh = open(LOCK, "w")
    except OSError as exc:
        log("lock file unreadable (%s); continuing unlocked" % exc)
        return True
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.write("%s %s\n" % (os.getpid(), now_iso()))
    fh.flush()
    return fh


def run_input(argv, input_text="", timeout=120, capture=False):
    p = None
    try:
        if capture:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            out, err = p.communicate(input=input_text, timeout=timeout)
        else:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, text=True)
            if input_text:
                p.stdin.write(input_text)
            p.stdin.close()
            rc = p.wait(timeout=timeout)
            return rc, "", ""
        return p.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        if p is not None:
            try:
                p.kill()
                p.communicate(timeout=5)
            except Exception:
                pass
        return 124, "", str(exc)


def run(argv, timeout=120, capture=False):
    return run_input(argv, timeout=timeout, capture=capture)


def priv_argv(action, timeout=180, **kwargs):
    argv = [action, "--wait-timeout", str(timeout + 60)]
    for key, value in kwargs.items():
        if value in (None, ""):
            continue
        if isinstance(value, bool):
            value = "1" if value else "0"
        argv += ["--arg", "%s=%s" % (key, value)]
    return argv


def priv(action, timeout=180, **kwargs):
    return run([sys.executable, str(PRIV)] + priv_argv(action, timeout, **kwargs),
               timeout=timeout + 90, capture=True)


def ssh_priv(host, action, timeout=180, **kwargs):
    remote = " ".join(shlex.quote(part) for part in PRIV_REMOTE + priv_argv(action, timeout, **kwargs))
    return ssh(host, remote, timeout=timeout + 90, capture=True)


def ssh(host, cmd, timeout=120, capture=False):
    return run(["ssh", "-o", "ConnectTimeout=6", host, cmd], timeout=timeout, capture=capture)


def copy_file(src, host, dest):
    rc, out, err = run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        str(src), "%s:%s" % (host, dest)], timeout=45)
    return rc, err or out


def tcp_ok(host, port=8787):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def tcp_wait(host, port=8787, attempts=6, delay=1.0):
    for attempt in range(1, attempts + 1):
        if tcp_ok(host, port):
            return True, attempt
        time.sleep(delay)
    return False, attempts


def brief(out, err=""):
    return " | ".join((out or err or "").strip().splitlines())[:300]


def resolve_ws_iface(explicit=""):
    name = explicit or os.environ.get("BACKCHANNEL_WS24_IFACE", "")
    if name:
        if not os.path.isdir("/sys/class/net/%s/wireless" % name):
            return "", "interface not found or not wireless: " + name
        return name, "explicit"
    rc, out, err = run([sys.executable, str(SCRIPT), "--spare-iface"], timeout=15, capture=True)
    if rc == 0 and (out or "").strip():
        candidate = (out or "").strip().splitlines()[-1].split()[-1]
        if os.path.isdir("/sys/class/net/%s/wireless" % candidate):
            return candidate, "auto"
        return "", "unexpected spare-iface output: " + brief(out, err)
    return "", brief(out, err) or ("spare-iface rc=%s" % rc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", action="store_true", help="explicitly arm a bounded live backchannel hold")
    parser.add_argument("--hold-seconds", type=int, default=0, help="hold backchannel open after tests (requires --arm, max 3600)")
    parser.add_argument("--rotate-keys", action="store_true", help="rotate local app/Wi-Fi key files before staging (0600)")
    parser.add_argument("--ws24-iface", default="", help="ws24 client Wi-Fi interface (default: resolve a spare non-uplink iface)")
    parser.add_argument("--lighthouse-iface", default="", help="Lighthouse client Wi-Fi interface (default: resolve a spare non-uplink iface)")
    parser.add_argument("--print-iface", action="store_true", help="print the resolved ws24 client iface and exit")
    parser.add_argument("--failover-proof", action="store_true", help="at the end, disconnect the primary and prove backchannel-failover recovers it")
    args = parser.parse_args()
    if args.hold_seconds and not args.arm:
        log("refusing hold: --hold-seconds requires explicit --arm")
        return 2
    if args.hold_seconds > 3600:
        log("refusing hold: max --hold-seconds is 3600")
        return 2
    ws_iface, detail = resolve_ws_iface(args.ws24_iface)
    if args.print_iface:
        if ws_iface:
            print("iface=%s source=%s" % (ws_iface, detail))
            return 0
        print("BLOCKED: " + detail)
        return 3
    lock = acquire_lock()
    if lock is None:
        log("RESULT=SKIP blocked=another backchannel e2e holds %s" % LOCK)
        return 3
    if not ws_iface:
        log("RESULT=SKIP blocked=%s (connect the USB adapter or pass --ws24-iface)" % detail)
        return 3
    for label, host in (("Darkhouse", DH), ("Lighthouse", LH)):
        rc, out, err = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", host, "true"],
                           timeout=15, capture=True)
        if rc != 0:
            log("RESULT=SKIP blocked=%s unreachable over SSH: %s" % (label, brief(out, err)))
            return 3
    log("starting encrypted spare-radio backchannel e2e ws24_iface=%s" % ws_iface + (" (armed hold=%ds)" % args.hold_seconds if args.hold_seconds else ""))
    ok = False
    lh_iface = ""
    try:
        key_mode = "--rotate-keys" if args.rotate_keys else "--init-keys"
        rc, out, err = run(["python3", str(SCRIPT), key_mode, "--wifi-psk-file", str(WIFI_LOCAL),
                            "--app-key-file", str(APP_LOCAL)], timeout=20, capture=True)
        log("keys %s rc=%s" % (key_mode, rc))
        if rc != 0:
            return 1
        for host in (DH, LH):
            c1, e1 = copy_file(SCRIPT, host, "/home/owner/.local/bin/wifi-backchannel.py")
            c1b, e1b = copy_file(PRIV, host, "/home/owner/.local/bin/priv-request.py")
            c2, e2 = copy_file(WIFI_LOCAL, host, "/home/owner/.config/wifi-backchannel.psk")
            c3, e3 = copy_file(APP_LOCAL, host, "/home/owner/.config/wifi-backchannel.key")
            c1 = c1 or c1b
            e1 = e1 or e1b
            rc_ch, o_ch, e_ch = ssh(host, "chmod 755 ~/.local/bin/wifi-backchannel.py; chmod 600 ~/.config/wifi-backchannel.*",
                                    timeout=20, capture=True)
            log("stage %s script=%s psk=%s key=%s chmod=%s" % (host, c1, c2, c3, rc_ch))
            if c1 or c2 or c3 or rc_ch:
                return 1
        lh_iface = args.lighthouse_iface or os.environ.get("BACKCHANNEL_LIGHTHOUSE_IFACE", "")
        lh_detail = ""
        if not lh_iface:
            rc, out, err = ssh(LH, "python3 ~/.local/bin/wifi-backchannel.py --spare-iface", timeout=20, capture=True)
            if rc == 0 and (out or "").strip():
                lh_iface = (out or "").strip().splitlines()[-1].split()[-1]
            else:
                lh_detail = brief(out, err) or ("spare-iface rc=%s" % rc)
        if not lh_iface:
            log("RESULT=SKIP blocked=Lighthouse: %s (connect a USB adapter or pass --lighthouse-iface)" % lh_detail)
            return 3
        if any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in lh_iface):
            log("RESULT=SKIP blocked=invalid Lighthouse iface name: %r" % lh_iface)
            return 3
        log("resolved Lighthouse iface=%s" % lh_iface)
        # Preflight cleanup/restore on all nodes (kills stale servers/profiles, resumes watchdog)
        rc, out, err = priv("backchannel_cleanup", timeout=60)
        log("preflight cleanup ws24 rc=%s %s" % (rc, brief(out, err)))
        rc, out, err = ssh_priv(DH, "backchannel_cleanup", timeout=120, iface="wlp0s18u1u1",
                                prev_profile="belkin2-10df-3")
        log("preflight cleanup Darkhouse rc=%s %s" % (rc, brief(out, err)))
        rc, out, err = ssh(LH, "sudo -n python3 ~/.local/bin/wifi-backchannel.py --cleanup --iface " + lh_iface,
                           timeout=90, capture=True)
        log("preflight cleanup Lighthouse rc=%s %s" % (rc, brief(out, err)))
        # Ensure wlp5s0 primary is up on Darkhouse (agent actions)
        rc, out, err = ssh_priv(DH, "nmcli_autoconnect", timeout=30, connection="belkin2-10df-18")
        log("preflight wlp5s0 autoconnect rc=%s %s" % (rc, brief(out, err)))
        rc, out, err = ssh_priv(DH, "nmcli_connection_up", timeout=45, connection="belkin2-10df-18",
                                ifname="wlp5s0")
        log("preflight wlp5s0 up rc=%s %s" % (rc, brief(out, err)))
        # Start host AP
        rc, out, err = ssh_priv(DH, "backchannel_start_host", timeout=180, iface="wlp0s18u1u1",
                                ssid="opencode-backchannel", address="10.42.78.1/24", channel=6,
                                psk_file="/home/owner/.config/wifi-backchannel.psk",
                                app_key_file="/home/owner/.config/wifi-backchannel.key",
                                allow_open_link=True, prev_profile="belkin2-10df-3")
        log("host start rc=%s %s" % (rc, brief(out, err)))
        if rc != 0:
            return 1
        rc, out, err = ssh(DH, "python3 ~/.local/bin/wifi-backchannel.py --status", timeout=25, capture=True)
        log("host status " + brief(out, err)[:420])
        rc, out, err = priv("backchannel_join", timeout=150, iface=ws_iface,
                            ssid="opencode-backchannel", address="10.42.78.124/24", channel=6,
                            psk_file=str(WIFI_LOCAL), allow_open_link=True)
        log("ws24 join rc=%s %s" % (rc, brief(out, err)))
        if rc != 0:
            return 1
        rc, out, err = ssh(LH, "sudo -n python3 ~/.local/bin/wifi-backchannel.py --join --iface " + lh_iface + " --ssid opencode-backchannel --address 10.42.78.101/24 --channel 6 --wifi-psk-file ~/.config/wifi-backchannel.psk --allow-open-link",
                           timeout=150, capture=True)
        log("Lighthouse join rc=%s %s" % (rc, brief(out, err)))
        if rc != 0:
            return 1
        time.sleep(2)
        rc, out, err = run(["ping", "-n", "-c", "2", "-W", "1", "-I", ws_iface, "10.42.78.1"], timeout=12, capture=True)
        log("ws24 ping host rc=%s loss0=%s" % (rc, "0% packet loss" in out.lower()))
        rc2, out2, err2 = 1, "", ""
        for attempt in (1, 2, 3):
            rc2, out2, err2 = ssh(LH, "ping -n -c 2 -W 1 -I " + lh_iface + " 10.42.78.1", timeout=15, capture=True)
            if rc2 == 0:
                break
            log("Lighthouse ping attempt %d rc=%s %s" % (attempt, rc2, brief(out2, err2)))
            time.sleep(2)
        log("Lighthouse ping host rc=%s loss0=%s" % (rc2, "0% packet loss" in out2.lower()))
        tcp, tcp_attempt = tcp_wait("10.42.78.1", 8787)
        log("TCP 8787 from ws24=%s attempt=%s" % (tcp, tcp_attempt))
        if not tcp:
            rc3, out3, err3 = ssh(DH, "ss -ltn", timeout=15, capture=True)
            log("host listeners rc=%s %s" % (rc3, brief(out3, err3)[:300]))
        if rc != 0 or rc2 != 0 or not tcp:
            return 1
        rc, out, err = run(["python3", str(SCRIPT), "--client", "--node", "ws24", "--server", "10.42.78.1",
                            "--port", "8787", "--key-file", str(APP_LOCAL)], timeout=30, capture=True)
        log("ws24 encrypted sync rc=%s %s" % (rc, brief(out, err)))
        if rc != 0:
            return 1
        rc, out, err = ssh(LH, "python3 ~/.local/bin/wifi-backchannel.py --client --node Lighthouse --server 10.42.78.1 --port 8787 --key-file ~/.config/wifi-backchannel.key",
                           timeout=30, capture=True)
        log("Lighthouse encrypted sync rc=%s %s" % (rc, brief(out, err)))
        if rc != 0:
            return 1
        rc, out, err = run(["python3", str(SCRIPT), "--client", "--node", "ws24",
                            "--server", "10.42.78.1", "--port", "8787",
                            "--key-file", str(APP_LOCAL), "--request-action", "mesh_soak_report"],
                           timeout=30, capture=True)
        log("ws24 allowlisted request queue rc=%s %s" % (rc, brief(out, err)))
        if rc != 0 or "queued_for_operator_review" not in (out or ""):
            log("allowlisted request queue test failed")
            return 1
        rc, out, err = run(["python3", str(SCRIPT), "--client", "--node", "ws24",
                            "--server", "10.42.78.1", "--port", "8787",
                            "--key-file", str(APP_LOCAL), "--simulate-primary-down"],
                           timeout=30, capture=True)
        log("ws24 simulated-down guidance rc=%s %s" % (rc, brief(out, err)))
        if rc != 0 or "action=recover_primary" not in (out or ""):
            return 1
        rc, out, err = ssh(DH, "python3 ~/.local/bin/wifi-backchannel.py --status", timeout=30, capture=True)
        log("host peers/status rc=%s %s" % (rc, brief(out, err)[:500]))
        if args.hold_seconds > 0:
            log("BACKCHANNEL_ARMED host=10.42.78.1 ws24=10.42.78.124 Lighthouse=10.42.78.101 tcp/8787 duration=%ds (Ctrl-C to stop early)" % args.hold_seconds)
            deadline = time.time() + args.hold_seconds
            last_sync = 0.0
            try:
                while time.time() < deadline:
                    time.sleep(min(5.0, max(0.0, deadline - time.time())))
                    if time.time() - last_sync >= 30.0:
                        last_sync = time.time()
                        ws_cmd = ["python3", str(SCRIPT), "--client", "--node", "ws24",
                                  "--server", "10.42.78.1", "--port", "8787",
                                  "--key-file", str(APP_LOCAL)]
                        lh_cmd = "python3 ~/.local/bin/wifi-backchannel.py --client --node Lighthouse --server 10.42.78.1 --port 8787 --key-file ~/.config/wifi-backchannel.key"
                        rc1 = rc2 = 1
                        o_tree = e_tree = o_lh = e_lh = ""
                        for attempt in (1, 2):
                            rc1, o_tree, e_tree = run(ws_cmd, timeout=25, capture=True)
                            if rc1 == 0:
                                break
                            if attempt == 1:
                                log("hold sync ws24 attempt 1 failed: %s; retrying once" % brief(o_tree, e_tree))
                                time.sleep(2)
                        for attempt in (1, 2):
                            rc2, o_lh, e_lh = ssh(LH, lh_cmd, timeout=25, capture=True)
                            if rc2 == 0:
                                break
                            if attempt == 1:
                                log("hold sync Lighthouse attempt 1 failed: %s; retrying once" % brief(o_lh, e_lh))
                                time.sleep(2)
                        log("hold sync ws24_rc=%s lh_rc=%s" % (rc1, rc2))
                        if rc1 != 0:
                            log("hold sync ws24 detail: %s" % brief(o_tree, e_tree)[:220])
                        if rc2 != 0:
                            log("hold sync Lighthouse detail: %s" % brief(o_lh, e_lh)[:220])
            except KeyboardInterrupt:
                log("armed hold interrupted; cleaning up")
            log("armed hold complete; cleaning up")
        if args.failover_proof:
            cpath = Path("/var/lib/wifi-backchannel-client.json")
            try:
                cstate = json.loads(cpath.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cstate = {}
            prim = cstate.get("primary_if") or ""
            pwg = cstate.get("primary_gw") or ""
            if not prim:
                log("failover proof: no primary_if in client state")
                return 1
            log("failover proof: primary=%s gw=%s; disconnecting" % (prim, pwg or "-"))
            rc, out, err = priv("nmcli_disconnect", timeout=60, device=prim)
            log("failover proof: disconnect rc=%s %s" % (rc, brief(out, err)))
            rc, out, err = priv("failover_apply", timeout=600, primary_iface=prim)
            log("failover proof: apply rc=%s %s" % (rc, brief(out, err)[:400]))
            if rc not in (0, 3):
                return 1
            prc, pout, perr = 1, "", ""
            for attempt in (1, 2, 3):
                prc, pout, perr = priv("failover_probe", timeout=60, primary_iface=prim)
                log("failover proof: probe attempt %d rc=%s %s" % (attempt, prc, brief(pout, perr)))
                if prc == 0:
                    break
                time.sleep(2)
            if rc == 0 and prc != 0:
                log("failover proof: script claimed recovery but the shared probe says down")
                return 1
            log("failover proof: %s" % ("RECOVERED" if rc == 0 else "FAILOVER_ACTIVE (kept backchannel)"))
        ok = True
        log("BACKCHANNEL_E2E_PASS: isolated no-NAT host AP, static clients, AES-256-CBC+HMAC-SHA256 encrypted sync/guidance, simulated recovery verified")
        return 0
    finally:
        # Always clean/restore all nodes regardless of phase failure/timeout.
        try:
            rc, out, err = priv("backchannel_cleanup", timeout=90)
            log("cleanup ws24 rc=%s %s" % (rc, brief(out, err)))
        except Exception as exc:
            log("cleanup ws24 error: %s" % str(exc)[:140])
        try:
            rc, out, err = ssh_priv(DH, "backchannel_cleanup", timeout=120, iface="wlp0s18u1u1",
                                    prev_profile="belkin2-10df-3")
            log("cleanup Darkhouse rc=%s %s" % (rc, brief(out, err)))
        except Exception as exc:
            log("cleanup Darkhouse error: %s" % str(exc)[:140])
        try:
            rc, out, err = ssh(LH, "sudo -n python3 ~/.local/bin/wifi-backchannel.py --cleanup" + (" --iface " + lh_iface if lh_iface else ""),
                               timeout=90, capture=True)
            log("cleanup Lighthouse rc=%s %s" % (rc, brief(out, err)))
        except Exception as exc:
            log("cleanup Lighthouse error: %s" % str(exc)[:140])
        log("RESULT=%s" % ("PASS" if ok else "FAIL"))


if __name__ == "__main__":
    sys.exit(main())
