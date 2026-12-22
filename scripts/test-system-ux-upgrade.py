#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""test-system-ux-upgrade.py — Playwright UX verification for System upgrade.

Checks desktop + mobile:
  * DuckDB error search panel is visible on /app/#system before Boot integrity;
  * search "duckdns" shows log cluster + proposed DuckDNS solution;
  * search "flush-btrfs" shows verified memory/IO runbook;
  * link to full Incident Evidence graph exists; no overflow/errors.
"""

import argparse
import json
import os
import sys
import time

VIEWPORTS = {"desktop": {"width": 1440, "height": 1000}, "mobile": {"width": 390, "height": 844}}


def summarize(results):
    ok = True
    for _mode, doc in results.items():
        if not all(doc.get("checks", {}).values()) or doc.get("errors") or doc.get("request_failures") or doc.get("page_overflow"):
            ok = False
    return ok


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    ok = {"desktop": {"checks": {"x": True}, "errors": [], "request_failures": [], "page_overflow": False}}
    bad = {"desktop": {"checks": {"x": False}, "errors": [], "request_failures": [], "page_overflow": False}}
    check("summary pass", summarize(ok) is True)
    check("summary fail", summarize(bad) is False)
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="https://127.0.0.1:5099")
    ap.add_argument("--username", default="opencode")
    ap.add_argument("--screenshots", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    if not password:
        print("FAIL: OPENCODE_SERVER_PASSWORD is not set", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        print("FAIL: playwright python package unavailable: %s" % exc, file=sys.stderr)
        return 2
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for mode, viewport in VIEWPORTS.items():
            ctx = browser.new_context(ignore_https_errors=True, viewport=viewport,
                                      http_credentials={"username": args.username, "password": password})
            page = ctx.new_page()
            errors, failures = [], []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("requestfailed", lambda req: failures.append({"url": req.url, "failure": req.failure})
                    if "ERR_ABORTED" not in str(req.failure or "") else None)
            t0 = time.time()
            page.goto(args.base.rstrip("/") + "/app/#system", wait_until="domcontentloaded")
            page.get_by_role("heading", name="System & applications").wait_for(timeout=20000)
            page.get_by_role("heading", name="Log error search & fixes (DuckDB)").wait_for(timeout=15000)
            search = page.get_by_label("Search logs database errors and fixes")
            search.wait_for(timeout=15000)
            page.wait_for_timeout(700)
            rects = page.evaluate("""() => {
                const s = document.querySelector('#duckdb-error-search');
                const b = [...document.querySelectorAll('h2')].find((h) => h.innerText.includes('Boot integrity'));
                const card = b ? b.closest('.MuiCard-root') : null;
                return {searchTop: s ? s.getBoundingClientRect().top : null,
                        bootTop: card ? card.getBoundingClientRect().top : null};
            }""")
            search.fill("duckdns")
            page.wait_for_timeout(600)
            body_dns = page.inner_text("body")
            search.fill("flush-btrfs")
            page.wait_for_timeout(600)
            body_btrfs = page.inner_text("body")
            checks = {
                "search_panel_visible": "Log error search & fixes (DuckDB)" in body_dns,
                "search_before_boot": rects["searchTop"] is not None and rects["bootTop"] is not None and rects["searchTop"] < rects["bootTop"],
                "duckdns_cluster": "duckdns@mesh-lh01.service" in body_dns,
                "duckdns_solution": "Recover DuckDNS updater" in body_dns,
                "flush_btrfs_solution": "Reduce memory/IO pressure" in body_btrfs,
                "verified_label": "verified runbook" in body_btrfs,
                "evidence_link": page.locator('a[href="/app/#evidence"]').count() > 0,
                "remediation_panel": page.get_by_role("heading", name="Automated recovery & recurring flags").count() == 1,
            }
            overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            checks["no_overflow"] = not overflow
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "system-upgrade-%s.png" % mode), full_page=True)
            results[mode] = {"checks": checks, "rects": rects, "errors": errors,
                             "request_failures": failures, "page_overflow": overflow,
                             "elapsed_s": round(time.time() - t0, 2)}
            ctx.close()
        browser.close()
    passed = summarize(results)
    if args.json:
        print(json.dumps({"pass": passed, "results": results}, indent=2, sort_keys=True))
    else:
        for mode, doc in results.items():
            bad = [k for k, v in doc["checks"].items() if not v]
            print("%s: %s" % (mode, "PASS" if not bad else "FAIL " + ",".join(bad)))
            if doc["errors"] or doc["request_failures"] or doc["page_overflow"]:
                print("  runtime: errors=%s reqfail=%s overflow=%s" % (
                    len(doc["errors"]), len(doc["request_failures"]), doc["page_overflow"]))
        print("result: %s" % ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
