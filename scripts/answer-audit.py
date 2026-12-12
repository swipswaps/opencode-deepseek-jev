#!/usr/bin/env python3
"""answer-audit.py - check a drafted answer against the evidence contract.

Why: a confident answer can be a snapshot misread as steady state. The
2026-12-03 :4096/:5099 "stall" was a transient burst (the container was
healthy and /api/health answered in 6 ms minutes later), yet the first answer
recommended killing processes. The corpus asks for the same checks every time:
measured evidence, a cited source, what will fail, plain language, outstanding
items in both senses, and a verification line for every action.

This tool is heuristic and advisory by default. --strict makes findings fail
(exit 1). response-gate.py runs it on every final text so the check is automatic.

  python3 scripts/answer-audit.py --text draft.md
  python3 scripts/answer-audit.py --text draft.md --strict
  python3 scripts/answer-audit.py --text draft.md --require-telemetry --strict
  python3 scripts/answer-audit.py --text draft.md --require-deploy --strict
  python3 scripts/answer-audit.py --json < draft.md
  python3 scripts/answer-audit.py --self-test

--require-telemetry fails a report that lacks a verbatim evidence block: a
`$ <command>` line, an ISO timestamp, and an `exit=<code>` line together.

--require-deploy fails a reply that hands a reachable action to the operator
("you run …", "on your client", "run this on …") unless it also shows an
ssh/remote-run.sh attempt or a stated blocker (sudo/password/physical/unreachable).

Exit: 0 clean (or advisory findings), 1 findings under --strict, 2 usage.
"""

import json
import re
import sys

MEASURE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:%|ms|sec|secs|seconds?|s|MB|GB|KB|tokens?|"
    r"lines?|requests?|req|sessions?|rows?|runs?|files?|times?)\b",
    re.IGNORECASE,
)
COUNT_RE = re.compile(r"\b\d{3,}\b")
SOURCE_RE = re.compile(r"https?://[^\s)>]+")
AUDIT_RE = re.compile(
    r"\b(phd|triage|audit|deduce|deduction|outstanding|what will fail)\b",
    re.IGNORECASE,
)
FAIL_RE = re.compile(
    r"(will fail|what will fail|failure mode|fails? when|breaks? when|"
    r"predict(?:ed)? failure)",
    re.IGNORECASE,
)
LAYMAN_RE = re.compile(
    r"(layman|plain terms|plain english|in simple terms|non-expert|nontechnical)",
    re.IGNORECASE,
)
VERIFY_RE = re.compile(
    r"(verify|verification|expected|assert|rc=|exit \d|should (?:print|return|show)|"
    r"prove|proof)",
    re.IGNORECASE,
)
OUTSTANDING_RE = re.compile(
    r"(outstanding|unresolved|excellent|preserve|worth keeping)",
    re.IGNORECASE,
)
ABSOLUTE_RE = re.compile(r"\b(definitely|guaranteed|certainly|always|never)\b", re.IGNORECASE)
V_CMD = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?\$\s+\S")
V_TS = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
V_EXIT = re.compile(r"\b(?:exit|rc)\s*[=: ]\s*\d+\b", re.IGNORECASE)
OFFLOAD_RE = re.compile(
    r"\b(you (?:can |should |may )?(?:run|paste)|on your (?:client|host|machine)|"
    r"run (?:this|the following|it) on|have you run|please run)\b",
    re.IGNORECASE,
)
DEPLOY_EVIDENCE_RE = re.compile(
    r"(remote-run\.sh|\bssh\b|\bscp\b|needs? (?:sudo|a password)|requires? (?:sudo|password)|"
    r"physical|unreachable|session-local|no ssh key)",
    re.IGNORECASE,
)


def verbatim_block_missing(text):
    """Return '' if text has a `$ cmd` + timestamp + exit block, else the reason."""
    if not any(V_CMD.match(line) for line in text.splitlines()):
        return "no `$ command` line"
    if not V_TS.search(text):
        return "no timestamp (expected ISO like 2026-12-11T09:16:04-0500)"
    if not V_EXIT.search(text):
        return "no exit=<code> line"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if V_CMD.match(line):
            window = "\n".join(lines[max(0, i - 3):i + 61])
            if V_TS.search(window) and V_EXIT.search(window):
                return ""
    return "command, timestamp, and exit are not within one block"


def finding(line, kind, reason):
    return {"line": line, "kind": kind, "reason": reason}


def audit(text, require_telemetry=False, require_deploy=False):
    findings = []
    audit_mode = bool(AUDIT_RE.search(text))
    lines = text.splitlines()

    if not (MEASURE_RE.search(text) or COUNT_RE.search(text)):
        findings.append(finding(0, "no_measurement",
                                "no measured value (count, %, ms, tokens, rows)"))
    cites_outside = re.search(
        r"(according to|official|documentation|forum|github|upstream)",
        text, re.IGNORECASE,
    )
    if (audit_mode or cites_outside) and not SOURCE_RE.search(text):
        findings.append(finding(0, "no_source",
                                "no official doc / forum / repository URL cited"))
    if not VERIFY_RE.search(text):
        findings.append(finding(0, "no_verification",
                                "no verification line for the recommended action"))
    if require_telemetry:
        reason = verbatim_block_missing(text)
        if reason:
            findings.append(finding(0, "no_verbatim_telemetry",
                                    "report lacks a '$ command' + timestamp + exit=<code> block: " + reason))
    if require_deploy and OFFLOAD_RE.search(text) and not DEPLOY_EVIDENCE_RE.search(text):
        findings.append(finding(0, "user_offload_no_attempt",
                                "hands a reachable action to the operator without an ssh/remote-run attempt or a stated blocker"))
    if audit_mode:
        if not FAIL_RE.search(text):
            findings.append(finding(0, "no_failure",
                                    "audit answer does not state what will fail"))
        if not LAYMAN_RE.search(text):
            findings.append(finding(0, "no_layman",
                                    "audit answer lacks a plain-language explanation"))
        if not OUTSTANDING_RE.search(text):
            findings.append(finding(0, "no_outstanding",
                                    "audit answer does not list outstanding items in both senses"))

    for i, line in enumerate(lines, 1):
        # A literal inside inline code is a mention, not a claim (RULES #101).
        plain = re.sub(r"`[^`]*`", "", line)
        if ABSOLUTE_RE.search(plain) and not (MEASURE_RE.search(line) or SOURCE_RE.search(line)):
            findings.append(finding(i, "absolute_claim",
                                    "absolute claim without a measurement or source on the line"))

    return {
        "audit_mode": audit_mode,
        "findings": findings,
        "counts": {
            "lines": len(lines),
            "measurements": len(MEASURE_RE.findall(text)) + len(COUNT_RE.findall(text)),
            "sources": len(SOURCE_RE.findall(text)),
            "findings": len(findings),
        },
    }


def self_test():
    fails = 0
    bad = "It is definitely broken. Restart everything.\n"
    good = (
        "Measured: load 10.6 on 8 cores, 641 requests returned 499, 434 returned 502. "
        "Source: https://www.sqlite.org/wal.html (one writer). "
        "What will fail: the healthcheck will leak a curl on timeout. "
        "In layman terms this is a queue, not a crash. "
        "Outstanding: the dev-loop gate is red; the slow-fetch logger is excellent. "
        "Verify: run `bash scripts/incident-audit-4096-5099.sh`; expected rc=0.\n"
    )
    plain = "The container is healthy; /api/health answered in 6 ms. Verify with `curl -m 5`.\n"

    r = audit(bad)
    kinds = {f["kind"] for f in r["findings"]}
    for want in ("no_measurement", "no_verification", "absolute_claim"):
        if want not in kinds:
            print("  FAIL bad draft missed " + want)
            fails += 1

    r = audit(good)
    if r["findings"]:
        print("  FAIL good draft produced findings: " + repr(r["findings"]))
        fails += 1

    r = audit(plain)
    if r["findings"]:
        print("  FAIL plain draft produced findings: " + repr(r["findings"]))
        fails += 1

    report_bad = "Result: PASS, everything is fine.\n"
    report_good = (
        "=== run 2026-12-11T09:16:04-0500 ===\n"
        "[2026-12-11T09:16:04-0500] $ lsusb -t\n"
        "  Port 1: uas, 5000M\n"
        "[2026-12-11T09:16:07-0500]   exit=0\n"
    )
    r = audit(report_bad, require_telemetry=True)
    if "no_verbatim_telemetry" not in {f["kind"] for f in r["findings"]}:
        print("  FAIL report_bad missed no_verbatim_telemetry")
        fails += 1
    r = audit(report_good, require_telemetry=True)
    if "no_verbatim_telemetry" in {f["kind"] for f in r["findings"]}:
        print("  FAIL report_good flagged for missing telemetry")
        fails += 1

    offload_bad = "You can run `maint usb3` on the client.\n"
    offload_ok = "I ran it with `scripts/remote-run.sh --host 10.100.0.1 --script x.sh`.\n"
    offload_blocker = "You run this in the stuck terminal; it needs sudo.\n"
    r = audit(offload_bad, require_deploy=True)
    if "user_offload_no_attempt" not in {f["kind"] for f in r["findings"]}:
        print("  FAIL offload_bad missed user_offload_no_attempt")
        fails += 1
    r = audit(offload_ok, require_deploy=True)
    if "user_offload_no_attempt" in {f["kind"] for f in r["findings"]}:
        print("  FAIL offload_ok falsely flagged")
        fails += 1
    r = audit(offload_blocker, require_deploy=True)
    if "user_offload_no_attempt" in {f["kind"] for f in r["findings"]}:
        print("  FAIL offload_blocker falsely flagged")
        fails += 1

    print("answer-audit: self-test " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv):
    text_path = ""
    as_json = False
    strict = False
    require_telemetry = False
    require_deploy = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--self-test":
            return self_test()
        if a == "--json":
            as_json = True
            i += 1
        elif a == "--strict":
            strict = True
            i += 1
        elif a == "--require-telemetry":
            require_telemetry = True
            i += 1
        elif a == "--require-deploy":
            require_deploy = True
            i += 1
        elif a == "--text":
            text_path = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        elif a in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        else:
            i += 1

    if text_path:
        try:
            with open(text_path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as exc:
            print("error: " + str(exc), file=sys.stderr)
            return 2
    else:
        text = sys.stdin.read()

    result = audit(text, require_telemetry=require_telemetry, require_deploy=require_deploy)
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        for f in result["findings"]:
            line = ("line %s: " % f["line"]) if f["line"] else ""
            print("# answer-audit %s%s: %s" % (line, f["kind"], f["reason"]))
        print("# answer-audit: %d finding(s), audit_mode=%s" %
              (result["counts"]["findings"], str(result["audit_mode"]).lower()))
    if strict and result["findings"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
