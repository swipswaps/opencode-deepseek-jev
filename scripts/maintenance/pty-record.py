#!/usr/bin/env python3
"""pty-record.py - record a command with the standard library only.

Writes an asciicast v2 recording (.cast) plus a plain-text transcript (.txt).
This is the dependency-free fallback for run-recorded-operator.py when
asciinema is not installed: no pip, no network, no package needed.

Usage:
  python3 scripts/maintenance/pty-record.py --out /tmp/demo -- printf 'hi\\n'
  python3 scripts/maintenance/pty-record.py --out /tmp/demo -- python3 -c 'print(1)'
"""

import argparse
import codecs
import fcntl
import json
import os
import pty
import select
import shutil
import struct
import sys
import termios
import time

CHUNK = 65536


def record(cmd, out_prefix, title=""):
    cols, rows = shutil.get_terminal_size((80, 24))
    cast_path = out_prefix + ".cast"
    txt_path = out_prefix + ".txt"
    started = time.time()
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.execvp(cmd[0], cmd)
        except OSError as exc:
            os.write(2, ("exec failed: %s\n" % exc).encode())
            os._exit(127)
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    watch_input = sys.stdin.isatty()
    stdin_fd = sys.stdin.fileno() if watch_input else None
    cast = open(cast_path, "w", encoding="utf-8")
    txt = open(txt_path, "w", encoding="utf-8")
    cast.write(json.dumps({"version": 2, "width": cols, "height": rows,
                           "timestamp": int(started), "title": title,
                           "env": {"TERM": os.environ.get("TERM", "xterm"),
                                   "SHELL": os.environ.get("SHELL", "/bin/sh")}}) + "\n")
    try:
        while True:
            fds = [master] + ([stdin_fd] if watch_input else [])
            try:
                ready, _, _ = select.select(fds, [], [], 5.0)
            except InterruptedError:
                continue
            if master in ready:
                try:
                    data = os.read(master, CHUNK)
                except OSError:
                    data = b""
                if not data:
                    break
                text = decoder.decode(data)
                if text:
                    cast.write(json.dumps([round(time.time() - started, 3), "o", text]) + "\n")
                    cast.flush()
                    txt.write(text)
                    txt.flush()
            if watch_input and stdin_fd in ready:
                typed = os.read(stdin_fd, CHUNK)
                if typed:
                    os.write(master, typed)
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                while True:
                    try:
                        data = os.read(master, CHUNK)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    text = decoder.decode(data)
                    if text:
                        cast.write(json.dumps([round(time.time() - started, 3), "o", text]) + "\n")
                        txt.write(text)
                cast.write("]\n")
                code = os.waitstatus_to_exitcode(status)
                return code if code >= 0 else 128 - code
        cast.write("]\n")
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
        return code if code >= 0 else 128 - code
    finally:
        cast.close()
        txt.close()
        try:
            os.close(master)
        except OSError:
            pass


def self_test():
    import tempfile
    failures = []

    def check(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as temp:
        prefix = os.path.join(temp, "ok")
        rc = record([sys.executable, "-c", "print('hello pty')"], prefix, "selftest")
        check("exit code", rc == 0)
        with open(prefix + ".cast", encoding="utf-8") as fh:
            header = json.loads(fh.readline())
        check("cast header v2", header.get("version") == 2 and header.get("width", 0) > 0)
        with open(prefix + ".txt", encoding="utf-8") as fh:
            check("txt transcript", "hello pty" in fh.read())
        prefix = os.path.join(temp, "bad")
        rc = record([sys.executable, "-c", "import sys; sys.exit(3)"], prefix)
        check("non-zero exit", rc == 3)
    print("pty-record: self-test %s" % ("PASS" if not failures else "FAIL %d" % len(failures)))
    return 0 if not failures else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=False, default="")
    parser.add_argument("--title", default="")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not args.out or not cmd:
        parser.error("--out PREFIX and a command are required")
    return record(cmd, args.out, args.title)


if __name__ == "__main__":
    sys.exit(main())
