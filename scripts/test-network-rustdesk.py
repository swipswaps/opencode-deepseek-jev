#!/usr/bin/env python3
"""test-network-rustdesk.py — Playwright verification for :5099/app/#network RustDesk UI.

Checks that the RustDesk remote desktops panel renders expected node addresses,
enough nodes are reachable, copy buttons work, and no page/console errors occur.

Usage:
  OPENCODE_SERVER_PASSWORD=... python3 scripts/test-network-rustdesk.py
  OPENCODE_SERVER_PASSWORD=... python3 scripts/test-network-rustdesk.py \
      --url https://10.100.0.24:5099/app/#network --min-reachable 3
  python3 scripts/test-network-rustdesk.py --self-test
"""

import argparse
import json
import os
import sys


DEFAULT_EXPECTED = [
    ("ws24", "10.100.0.24:21120"),
    ("Lighthouse", "10.100.0.1:21120"),
    ("Darkhouse", "10.100.0.25:21120"),
]


def parse_expected(values):
    if not values:
        return list(DEFAULT_EXPECTED)
    out = []
    for item in values:
        if "=" in item:
            name, addr = item.split("=", 1)
        else:
            name, addr = item, item
        out.append((name.strip(), addr.strip()))
    return out


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("default expected has 3 nodes", len(DEFAULT_EXPECTED) == 3)
    check("expected parse name=addr", parse_expected(["ws24=10.100.0.24:21120"]) == [("ws24", "10.100.0.24:21120")])
    check("expected parse address", parse_expected(["10.100.0.1:21120"]) == [("10.100.0.1:21120", "10.100.0.1:21120")])
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="https://127.0.0.1:5099/app/#network")
    ap.add_argument("--username", default="opencode")
    ap.add_argument("--expected", action="append", default=[], help="name=address (repeatable)")
    ap.add_argument("--min-reachable", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    if not password:
        print("FAIL: OPENCODE_SERVER_PASSWORD is not set", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        print("FAIL: playwright Python package unavailable: %s" % exc, file=sys.stderr)
        return 2
    expected = parse_expected(args.expected)
    errors = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            ignore_https_errors=True,
            http_credentials={"username": args.username, "password": password},
            viewport={"width": 1440, "height": 1400},
            reduced_motion="reduce",
        )
        page = ctx.new_page()
        page.on("pageerror", lambda exc: errors.append("pageerror: %s" % exc))
        page.on("console", lambda msg: errors.append("console: %s" % msg.text)
                if msg.type == "error" and not any(
                    k in msg.text for k in ("ERR_ABORTED", "/api/stream", "ERR_NETWORK_CHANGED", "ERR_HTTP2_PROTOCOL_ERROR")
                ) else None)
        page.goto(args.url, wait_until="domcontentloaded", timeout=25000)
        page.get_by_text("RustDesk remote desktops", exact=True).first.wait_for(timeout=20000)
        page.wait_for_timeout(1200)
        info = page.evaluate("""() => {
          const heading = [...document.querySelectorAll('h2')]
            .find((h) => (h.textContent || '').includes('RustDesk remote desktops'));
          const panel = heading ? heading.closest('.MuiCard-root') : null;
          const text = panel ? panel.innerText : '';
          const match = text.match(/(\\d+)\\s*\\/\\s*(\\d+)\\s+reachable/);
          const buttons = [...document.querySelectorAll('button')]
            .filter((b) => /Copy/i.test(b.textContent || ''));
          return {
            has_panel: Boolean(panel),
            panel_text: text,
            reachable_match: match ? [Number(match[1]), Number(match[2])] : null,
            copy_buttons: buttons.length,
            copy_label_ok: buttons.every((b) => Boolean(b.getAttribute('aria-label'))),
          };
        }""")
        copied = False
        first_btn = page.get_by_role("button", name="Copy RustDesk address for ws24")
        if first_btn.count():
            try:
                ctx.grant_permissions(["clipboard-read", "clipboard-write"])
                first_btn.click()
                page.wait_for_timeout(250)
                copied = page.get_by_role("button", name="Copy RustDesk address for ws24").inner_text().strip() == "Copied"
            except Exception:
                copied = False
        try:
            browser.close()
        except Exception:
            pass
    missing = []
    for name, addr in expected:
        if addr not in info["panel_text"]:
            missing.append("%s=%s" % (name, addr))
        elif name not in info["panel_text"]:
            missing.append("name:%s" % name)
    reachable = info["reachable_match"][0] if info["reachable_match"] else 0
    checks = {
        "panel_present": info["has_panel"],
        "expected_addresses_present": not missing,
        "reachable_at_least": reachable >= args.min_reachable,
        "copy_buttons": info["copy_buttons"] >= len(expected),
        "copy_click_worked": copied,
        "no_errors": not errors,
    }
    result = {
        "url": args.url,
        "expected": expected,
        "reachable": reachable,
        "reachable_total": info["reachable_match"][1] if info["reachable_match"] else None,
        "missing": missing,
        "checks": checks,
        "errors": errors[:5],
        "result": "PASS" if all(checks.values()) else "FAIL",
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("[test-network] url=%s reachable=%s/%s missing=%s copy_click=%s errors=%d result=%s" % (
            args.url, result["reachable"], result["reachable_total"], missing or "none",
            copied, len(errors), result["result"]))
        for key, ok in checks.items():
            print(("PASS " if ok else "FAIL ") + key)
        for err in result["errors"]:
            print("ERROR " + err)
    return 0 if result["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
