#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""run-recorded-operator.py — run an operator script under asciinema and save .txt.

Saves both an asciicast recording (.cast) and plain-text transcript (.txt) under
data/observability/asciinema/ and appends an index row to index.jsonl so the
output can be referenced from chat/log databases without copy-pasting.

Usage:
  python3 scripts/maintenance/run-recorded-operator.py --name fallback-e2e -- \
      python3 scripts/maintenance/activate-fallback-e2e.py
  python3 scripts/maintenance/run-recorded-operator.py --name selftest -- \
      python3 -c 'print("hello")'
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / "data/observability/asciinema"


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_name(name):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "session"


def run(argv, timeout=None):
    p = subprocess.Popen(argv)
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except Exception:
            pass
        return 124
    return rc


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="operator-session")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        cmd = [sys.executable, str(REPO / "scripts/maintenance/activate-fallback-e2e.py")]
    try:
        ver_rc = run(["asciinema", "--version"])
    except OSError as exc:
        print("[record] asciinema unavailable: %s" % exc, flush=True)
        return 2
    if ver_rc != 0:
        print("[record] asciinema --version failed rc=%s" % ver_rc, flush=True)
        return 2
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = "%s-%s" % (stamp, safe_name(args.name))
    cast = out_dir / (base + ".cast")
    txt = out_dir / (base + ".txt")
    cmdline = shlex.join(cmd)
    title = args.name
    rcfile = out_dir / (base + ".rc")
    cmdsh = out_dir / (base + ".cmd.sh")
    cmdsh.write_text("#!/bin/sh\n" + cmdline + "\nrc=$?\nprintf '%s\\n' \"$rc\" > " +
                     shlex.quote(str(rcfile)) + "\nexit \"$rc\"\n", encoding="utf-8")
    os.chmod(cmdsh, 0o755)
    wrapped = "sh " + shlex.quote(str(cmdsh))
    print("[record] starting: %s" % cmdline, flush=True)
    rc = run(["asciinema", "rec", "--overwrite", "--output-format", "asciicast-v3",
              "--title", title, "--idle-time-limit", "2.0", "--command", wrapped, str(cast)])
    rc_int = int(rc)
    if rcfile.exists():
        try:
            rc_int = int(rcfile.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            pass
    if cast.exists():
        conv_rc = run(["asciinema", "convert", "--overwrite", "-f", "txt", str(cast), str(txt)])
        if conv_rc != 0:
            print("[record] txt conversion failed rc=%s (cast retained)" % conv_rc, flush=True)
    else:
        print("[record] no cast file written", flush=True)
    for temp in (cmdsh, rcfile):
        try:
            temp.unlink()
        except OSError:
            pass
    row = {
        "ts": now_iso(),
        "name": args.name,
        "command": cmdline,
        "rc": rc_int,
        "cast": str(cast.relative_to(REPO)) if cast.is_relative_to(REPO) else str(cast),
        "txt": str(txt.relative_to(REPO)) if txt.is_relative_to(REPO) else str(txt),
        "cast_exists": cast.exists(),
        "txt_exists": txt.exists(),
    }
    try:
        with (out_dir / "index.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass
    print("[record] rc=%s cast=%s txt=%s" % (rc_int, cast, txt), flush=True)
    return rc_int


if __name__ == "__main__":
    sys.exit(main())
