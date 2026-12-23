#!/usr/bin/env python3
"""secret-file-mode.py - make a secret file owner-private without sudo when safe.

The file's contents are never read or printed. Symlinks and non-regular files
are refused. A foreign-owned *empty* regular file is reclaimed only when its
parent directory is owned by the current user: unlink, then create a fresh
owner-owned file with O_EXCL|O_NOFOLLOW. A foreign-owned non-empty file is left
untouched and reported as requiring the operator, because deleting or reading it
could destroy or expose a secret.

Usage:
  secret-file-mode.py --check PATH [--mode OCTAL]
  secret-file-mode.py --apply PATH [--mode OCTAL]
  secret-file-mode.py --self-test

Exit: 0 compliant/repaired, 1 repairable (check only), 3 operator required,
      2 usage or unsafe path.
"""

import argparse
import os
import shlex
import stat
import sys
import tempfile

DEFAULT_MODE = 0o600
EXIT_OK = 0
EXIT_REPAIRABLE = 1
EXIT_ERROR = 2
EXIT_OPERATOR = 3


def parse_mode(text):
    try:
        mode = int(text, 8)
    except ValueError:
        raise argparse.ArgumentTypeError("mode must be octal, for example 600")
    if mode < 0 or mode > 0o777:
        raise argparse.ArgumentTypeError("mode must be between 000 and 777")
    return mode


def plan(uid, size, kind, current_mode, euid, parent_uid, want_mode):
    if kind == "symlink":
        return "refuse-symlink"
    if kind != "regular":
        return "refuse-type"
    if uid == euid:
        return "ok" if current_mode == want_mode else "chmod"
    if size == 0 and parent_uid == euid:
        return "reclaim-empty"
    return "operator"


def classify(path, want_mode):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "create", None
    except OSError as exc:
        print("ERROR: cannot inspect %s: %s" % (shlex.quote(path), exc), file=sys.stderr)
        return "refuse-error", None
    if stat.S_ISLNK(st.st_mode):
        kind = "symlink"
    elif stat.S_ISREG(st.st_mode):
        kind = "regular"
    else:
        kind = "other"
    parent_uid = -1
    if kind == "regular" and st.st_uid != os.geteuid():
        try:
            parent_uid = os.stat(os.path.dirname(os.path.abspath(path))).st_uid
        except OSError:
            parent_uid = -1
    return plan(st.st_uid, st.st_size, kind, stat.S_IMODE(st.st_mode),
                os.geteuid(), parent_uid, want_mode), st


def operator_command(path, mode):
    uid = os.geteuid()
    gid = os.getegid()
    quoted = shlex.quote(path)
    return "sudo chown %s:%s %s && sudo chmod %o %s" % (uid, gid, quoted, mode, quoted)


def create_private(path, mode):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(path, flags, mode)
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def chmod_private(path, mode):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def reclaim_empty(path, mode):
    create_private(path, mode)


def run(path, want_mode, apply_changes):
    action, st = classify(path, want_mode)
    shown = shlex.quote(path)
    if action == "ok":
        print("PASS %s mode %o" % (shown, want_mode))
        return EXIT_OK
    if action == "refuse-symlink":
        print("ERROR: %s is a symlink; refusing to follow it" % shown, file=sys.stderr)
        return EXIT_ERROR
    if action == "refuse-type":
        print("ERROR: %s is not a regular file" % shown, file=sys.stderr)
        return EXIT_ERROR
    if action == "refuse-error":
        return EXIT_ERROR
    if action == "operator":
        print("OPERATOR: %s is owned by uid %s and is not empty; no safe unprivileged repair"
              % (shown, st.st_uid), file=sys.stderr)
        print("OPERATOR: run: %s" % operator_command(path, want_mode), file=sys.stderr)
        return EXIT_OPERATOR
    if not apply_changes:
        if action == "create":
            print("WOULD CREATE %s mode %o" % (shown, want_mode))
        elif action == "chmod":
            print("WOULD CHMOD %s from %o to %o" % (shown, stat.S_IMODE(st.st_mode), want_mode))
        elif action == "reclaim-empty":
            print("WOULD RECLAIM empty foreign-owned %s (unlink + recreate mode %o)"
                  % (shown, want_mode))
        return EXIT_REPAIRABLE
    try:
        if action == "create":
            create_private(path, want_mode)
            print("FIXED created %s mode %o" % (shown, want_mode))
        elif action == "chmod":
            chmod_private(path, want_mode)
            print("FIXED %s mode %o" % (shown, want_mode))
        elif action == "reclaim-empty":
            os.unlink(path)
            reclaim_empty(path, want_mode)
            print("FIXED reclaimed empty foreign-owned %s as mode %o" % (shown, want_mode))
    except OSError as exc:
        print("ERROR: could not repair %s: %s" % (shown, exc), file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def self_test():
    failures = []

    def check(name, condition):
        print(("PASS " if condition else "FAIL ") + name)
        if not condition:
            failures.append(name)

    euid = 1000
    check("owner wrong mode", plan(euid, 10, "regular", 0o644, euid, euid, 0o600) == "chmod")
    check("owner right mode", plan(euid, 10, "regular", 0o600, euid, euid, 0o600) == "ok")
    check("foreign empty reclaim", plan(0, 0, "regular", 0o644, euid, euid, 0o600) == "reclaim-empty")
    check("foreign non-empty operator", plan(0, 1, "regular", 0o644, euid, euid, 0o600) == "operator")
    check("foreign empty shared dir operator", plan(0, 0, "regular", 0o644, euid, 0, 0o600) == "operator")
    check("symlink refused", plan(euid, 0, "symlink", 0o777, euid, euid, 0o600) == "refuse-symlink")
    check("directory refused", plan(euid, 0, "other", 0o755, euid, euid, 0o600) == "refuse-type")

    with tempfile.TemporaryDirectory() as temp:
        path = os.path.join(temp, "secret.env")
        check("absent classified create", classify(path, 0o600)[0] == "create")
        check("create apply", run(path, 0o600, True) == EXIT_OK)
        check("created mode", stat.S_IMODE(os.stat(path).st_mode) == 0o600)
        os.chmod(path, 0o644)
        check("check repairable", run(path, 0o600, False) == EXIT_REPAIRABLE)
        check("check did not mutate", stat.S_IMODE(os.stat(path).st_mode) == 0o644)
        check("chmod apply", run(path, 0o600, True) == EXIT_OK)
        check("chmod result", stat.S_IMODE(os.stat(path).st_mode) == 0o600)
        link = os.path.join(temp, "link.env")
        os.symlink(path, link)
        check("symlink integration refused", run(link, 0o600, True) == EXIT_ERROR)
        check("symlink target untouched", stat.S_IMODE(os.stat(path).st_mode) == 0o600)

    if failures:
        print("secret-file-mode: self-test FAIL (%d)" % len(failures))
        return 1
    print("secret-file-mode: self-test PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--mode", type=parse_mode, default=DEFAULT_MODE)
    parser.add_argument("path", nargs="?")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.check == args.apply:
        parser.error("choose exactly one of --check or --apply")
    if not args.path:
        parser.error("path is required")
    return run(args.path, args.mode, args.apply)


if __name__ == "__main__":
    sys.exit(main())
