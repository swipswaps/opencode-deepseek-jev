#!/usr/bin/env python3
"""audit-rules-dedupe.py — guarded, offline dedupe of Linux audit rule fragments.

Context checked against the primary sources (fetched 2026-12-27):

1. Kernel duplicate rejection:
   https://github.com/torvalds/linux/blob/master/kernel/auditfilter.c
   Verbatim quotes:
       /* Add rule to given filterlist if not a duplicate. */
       e = audit_find_rule(entry, &list);
       if (e) {
               mutex_unlock(&audit_filter_mutex);
               err = -EEXIST;
   Therefore an identical watch/rule already in the audit filter list is
   rejected with -EEXIST.

2. Userspace translation of that rejection:
   https://github.com/linux-audit/audit-userspace/blob/master/lib/libaudit.c
   Verbatim quotes:
       "Error sending add rule data request (%s)",
                       errno == EEXIST ?
                       "Rule exists" : strerror(-rc));
   https://github.com/linux-audit/audit-userspace/blob/master/src/auditctl.c
   Verbatim quotes:
       * It returns 0 if everything went OK, 1 if there are problems before reading
       * the file, 2 if the rules file doesn't exist and it should,  and -1 on
       * error conditions after executing some of the rules. It will abort reading
       * the file if it encounters any problems.
       else if (fileopt(argv[2])) {
               free(rule_new);
               return 1;

3. Generator/loader propagation and the --check blind spot:
   https://github.com/linux-audit/audit-userspace/blob/master/init.d/augenrules.in
   Verbatim quotes:
       try_load() {
               if [ $LoadRules -eq 1 ] ; then
                       $auditctl_bin -R ${DestinationFile}
                       RETVAL=$?
               fi
       }
       echo "$cmd: No change"
       rm -f "${TmpRules}"
       check_immutable
       try_load
       exit $RETVAL
   https://github.com/linux-audit/audit-userspace/blob/master/init.d/audit-rules.service.in
   Verbatim quotes:
       Type=oneshot
       ExecStart=@sbindir@/augenrules --load
   So `augenrules --check` printing "No change" compares the generated file to
   /etc/audit/audit.rules; it does not prove `auditctl -R` can load it. With
   `--load`, try_load still runs on the "No change" branch, auditctl returns
   nonzero on the duplicate rule, augenrules propagates RETVAL, and the
   oneshot service is recorded failed.

Prior chat-log answer check: the diagnosis in the Lighthouse log (duplicate
`-w /usr/share/icons/ -p wa -k gtk-icon-watch` in both
`/etc/audit/rules.d/audit.rules` and `/etc/audit/rules.d/gtk-icon.rules`,
duplicate rejected as `Rule exists`, exit status 1) is supported by the
quotes above. The answer's own qualification remains correct: the original
December 25 kernel/auditctl error text was not in the surviving journal, so it
is a strong reconstruction, not a recovered historical message.

This tool edits ONLY source fragments under --rules-dir (default
/etc/audit/rules.d), keeps the first occurrence in the same natural-version
order `augenrules` uses (`sort -zV` over `*.rules`), writes timestamped
non-`*.rules` backups beside each changed file, and NEVER changes the active
kernel ruleset. `augenrules --check` is run as a read-only verification; the
operator decides later whether/when to run `augenrules --load`.

Usage:
  python3 scripts/maintenance/audit-rules-dedupe.py --dry-run
  sudo python3 scripts/maintenance/audit-rules-dedupe.py --apply
  python3 scripts/maintenance/audit-rules-dedupe.py --self-test
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

DEFAULT_RULES_DIR = "/etc/audit/rules.d"
DIRECTIVE_PREFIXES = ("-b", "-f", "-e")


def now_utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def version_key(name):
    parts = re.split(r"(\d+)", os.path.basename(name))
    return [int(p) if p.isdigit() else p.lower() for p in parts]


def rule_key(line):
    """Return the comparison key for a rule line, or None if ignored.

    augenrules itself collapses duplicate -D (no option), -b, -f, and -e lines
    before writing /etc/audit/audit.rules (see augenrules.in awk rules), so
    those are not source duplicates. Comments and blank lines are ignored.
    Ordinary rule lines are compared after whitespace normalization; a watch
    path loses a trailing slash because auditctl.c's audit_setup_watch_name()
    trims trailing '/' before sending the watch to the kernel.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped == "-D":
        return None
    tokens = stripped.split()
    if not tokens:
        return None
    if tokens[0] in DIRECTIVE_PREFIXES:
        return None
    if tokens[0] == "-w" and len(tokens) >= 2 and len(tokens[1]) > 1:
        tokens[1] = tokens[1].rstrip("/")
    return " ".join(tokens)


def fragment_paths(rules_dir):
    try:
        names = [n for n in os.listdir(rules_dir) if n.endswith(".rules")]
    except OSError as exc:
        raise OSError("cannot list %s: %s" % (rules_dir, exc))
    return [os.path.join(rules_dir, n) for n in sorted(names, key=version_key)]


def plan_dedupe(rules_dir):
    """Read fragments and return (files, removals, errors).

    removals entries: {path, line_no, line, key, kept_path, kept_line}.
    Line numbers are 1-based in the source file as read.
    """
    files = []
    seen = {}
    removals = []
    errors = []
    for path in fragment_paths(rules_dir):
        try:
            with open(path, "r", encoding="utf-8", newline="") as fh:
                lines = fh.readlines()
        except OSError as exc:
            errors.append("%s: %s" % (path, exc))
            continue
        files.append({"path": path, "lines": lines})
        for idx, raw in enumerate(lines, 1):
            key = rule_key(raw)
            if key is None:
                continue
            if key in seen:
                kept_path, kept_line = seen[key]
                removals.append({
                    "path": path,
                    "line_no": idx,
                    "line": raw.rstrip("\r\n"),
                    "key": key,
                    "kept_path": kept_path,
                    "kept_line": kept_line,
                })
            else:
                seen[key] = (path, idx)
    return files, removals, errors


def backup_path(path, stamp):
    candidate = "%s.bak-%s" % (path, stamp)
    n = 2
    while os.path.exists(candidate):
        candidate = "%s.bak-%s-%d" % (path, stamp, n)
        n += 1
    return candidate


def write_atomic(path, text, mode):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".audit-rules-dedupe.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode & 0o7777)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_removals(files, removals, stamp):
    by_path = {}
    for item in removals:
        by_path.setdefault(item["path"], set()).add(item["line_no"])
    changed = []
    backups = []
    for entry in files:
        path = entry["path"]
        drop = by_path.get(path)
        if not drop:
            continue
        try:
            st = os.stat(path)
            backup = backup_path(path, stamp)
            shutil.copy2(path, backup)
            backups.append(backup)
            kept = [raw for idx, raw in enumerate(entry["lines"], 1) if idx not in drop]
            write_atomic(path, "".join(kept), st.st_mode)
            changed.append(path)
        except OSError as exc:
            raise OSError("%s: %s" % (path, exc))
    return changed, backups


def augenrules_check():
    binary = shutil.which("augenrules") or "/usr/sbin/augenrules"
    if not os.path.exists(binary):
        return {"ran": False, "rc": None, "output": "augenrules not found"}
    proc = subprocess.Popen([binary, "--check"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return {"ran": False, "rc": 124, "output": "augenrules --check timed out"}
    return {"ran": True, "rc": proc.returncode,
            "output": ((out or "") + (err or "")).strip()[:500]}


def report_payload(rules_dir, files, removals, errors):
    return {
        "ts": now_iso(),
        "rules_dir": rules_dir,
        "files": [f["path"] for f in files],
        "duplicates": len(removals),
        "removals": removals,
        "errors": errors,
    }


def cmd_dry_run(args):
    try:
        files, removals, errors = plan_dedupe(args.rules_dir)
    except OSError as exc:
        print("ts=%s mode=dry-run rules_dir=%s FAIL: %s"
              % (now_iso(), args.rules_dir, exc))
        return 1
    print("ts=%s mode=dry-run rules_dir=%s files=%d duplicates=%d errors=%d"
          % (now_iso(), args.rules_dir, len(files), len(removals), len(errors)))
    for item in removals:
        print("  duplicate %s:%d remove (kept %s:%d) %s"
              % (item["path"], item["line_no"], item["kept_path"],
                 item["kept_line"], item["line"]))
    for err in errors:
        print("  ERROR %s" % err)
    if args.json:
        print(json.dumps(report_payload(args.rules_dir, files, removals, errors),
                         indent=2, sort_keys=True))
    if errors:
        return 1
    if not removals:
        print("result: no duplicate source rule lines; nothing to change")
    else:
        print("result: plan only; rerun with --apply to write backups and dedupe")
    return 0


def cmd_apply(args):
    if os.geteuid() != 0:
        print("FAIL: --apply requires root (run with sudo); no files changed")
        return 2
    try:
        files, removals, errors = plan_dedupe(args.rules_dir)
    except OSError as exc:
        print("ts=%s mode=apply rules_dir=%s FAIL: %s"
              % (now_iso(), args.rules_dir, exc))
        return 1
    print("ts=%s mode=apply rules_dir=%s files=%d duplicates=%d errors=%d"
          % (now_iso(), args.rules_dir, len(files), len(removals), len(errors)))
    if errors:
        for err in errors:
            print("  ERROR %s" % err)
        print("FAIL: refusing to apply with read errors; no files changed")
        return 1
    if not removals:
        print("result: no duplicate source rule lines; no files changed")
    else:
        stamp = now_utc_stamp()
        for item in removals:
            print("  duplicate %s:%d remove (kept %s:%d) %s"
                  % (item["path"], item["line_no"], item["kept_path"],
                     item["kept_line"], item["line"]))
        changed, backups = apply_removals(files, removals, stamp)
        for backup in backups:
            print("  backup %s" % backup)
        for path in changed:
            print("  updated %s" % path)
        files2, removals2, errors2 = plan_dedupe(args.rules_dir)
        if errors2 or removals2:
            print("FAIL: post-apply duplicate recheck failed duplicates=%d errors=%d"
                  % (len(removals2), len(errors2)))
            return 1
        print("post-apply recheck: files=%d duplicates=0" % len(files2))
    check = augenrules_check()
    if check["ran"]:
        print("augenrules_check: rc=%s output=%s"
              % (check["rc"], check["output"].replace("\n", " | ")))
        print("note: --check is read-only; active kernel ruleset was not loaded/changed")
    else:
        print("augenrules_check: skipped (%s)" % check["output"])
    if args.json:
        payload = report_payload(args.rules_dir, files, removals, errors)
        payload["augenrules_check"] = check
        print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("rule key normalizes whitespace and watch slash",
          rule_key("-w  /usr/share/icons/  -p wa -k gtk-icon-watch\n") ==
          "-w /usr/share/icons -p wa -k gtk-icon-watch" and
          rule_key("-w /usr/share/icons -p wa -k gtk-icon-watch") ==
          "-w /usr/share/icons -p wa -k gtk-icon-watch")
    check("rule key ignores comments, blanks, directives",
          rule_key("# comment\n") is None and rule_key("\n") is None and
          rule_key("-D\n") is None and rule_key("-a task,never\n") ==
          "-a task,never")
    check("natural order matches augenrules sort -zV",
          sorted(["10-b.rules", "2-a.rules"], key=version_key) ==
          ["2-a.rules", "10-b.rules"])
    tmp = tempfile.mkdtemp(prefix="audit-dedupe.")
    try:
        audit_rules = os.path.join(tmp, "audit.rules")
        gtk_rules = os.path.join(tmp, "gtk-icon.rules")
        audit_text = (
            "## This set of rules is to suppress the performance effects of the\n"
            "## audit system. The result is that you only get hardwired events.\n"
            "-D\n\n"
            "## This suppresses syscall auditing for all tasks started\n"
            "## with this rule in effect.  Remove it if you need syscall\n"
            "## auditing.\n"
            "-a task,never\n\n"
            "-w /usr/share/icons/ -p wa -k gtk-icon-watch\n"
        )
        gtk_text = "-w /usr/share/icons/ -p wa -k gtk-icon-watch\n"
        with open(audit_rules, "w", encoding="utf-8") as fh:
            fh.write(audit_text)
        with open(gtk_rules, "w", encoding="utf-8") as fh:
            fh.write(gtk_text)
        os.chmod(audit_rules, 0o640)
        os.chmod(gtk_rules, 0o644)
        files, removals, errors = plan_dedupe(tmp)
        check("incident fixture finds one duplicate", len(files) == 2 and
              len(removals) == 1 and not errors and
              removals[0]["path"] == gtk_rules and
              removals[0]["line_no"] == 1 and
              removals[0]["kept_path"] == audit_rules and
              removals[0]["kept_line"] == 10)
        changed, backups = apply_removals(files, removals, "SELFTEST")
        with open(gtk_rules, "r", encoding="utf-8") as fh:
            gtk_after = fh.read()
        with open(audit_rules, "r", encoding="utf-8") as fh:
            audit_after = fh.read()
        with open(backups[0], "r", encoding="utf-8") as fh:
            backup_text = fh.read()
        check("apply removes only later duplicate and keeps first file",
              changed == [gtk_rules] and gtk_after == "" and
              audit_after == audit_text and backup_text == gtk_text)
        check("backup suffix is invisible to *.rules glob",
              not backups[0].endswith(".rules") and
              (os.stat(gtk_rules).st_mode & 0o777) == 0o644)
        files2, removals2, errors2 = plan_dedupe(tmp)
        check("post-apply recheck is clean and idempotent",
              not removals2 and not errors2 and len(files2) == 2)
        changed2, backups2 = apply_removals(files2, removals2, "SELFTEST")
        check("second apply changes nothing", not changed2 and not backups2)
        dup_a = os.path.join(tmp, "2-a.rules")
        dup_b = os.path.join(tmp, "10-b.rules")
        with open(dup_a, "w", encoding="utf-8") as fh:
            fh.write("-a always,exit -F arch=b64 -S open -k k1\n")
        with open(dup_b, "w", encoding="utf-8") as fh:
            fh.write("-a always,exit -F arch=b64 -S open -k k1\n")
        files3, removals3, errors3 = plan_dedupe(tmp)
        check("natural-version order keeps 2-a over 10-b", not errors3 and
              len(removals3) == 1 and removals3[0]["path"] == dup_b and
              removals3[0]["kept_path"] == dup_a)
        repeat = os.path.join(tmp, "30-singletons.rules")
        with open(repeat, "w", encoding="utf-8") as fh:
            fh.write("-D\n-D\n-e 1\n-e 1\n-b 64\n-b 64\n")
        files4, removals4, errors4 = plan_dedupe(tmp)
        check("augenrules singleton directives are not treated as duplicates",
              not errors4 and
              all("30-singletons.rules" not in item["path"] for item in removals4))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def build_parser():
    ap = argparse.ArgumentParser(
        description="Guarded offline dedupe of Linux audit rule fragments")
    ap.add_argument("--rules-dir", default=DEFAULT_RULES_DIR,
                    help="audit rules fragment directory (default %s)" % DEFAULT_RULES_DIR)
    ap.add_argument("--dry-run", action="store_true",
                    help="show duplicate plan only (default)")
    ap.add_argument("--apply", action="store_true",
                    help="back up and remove duplicate rule lines (requires root)")
    ap.add_argument("--json", action="store_true", help="also print JSON report")
    ap.add_argument("--self-test", action="store_true", help="offline fixture checks")
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.apply and args.dry_run:
        ap.error("choose either --dry-run or --apply")
    if args.apply:
        return cmd_apply(args)
    return cmd_dry_run(args)


if __name__ == "__main__":
    sys.exit(main())
