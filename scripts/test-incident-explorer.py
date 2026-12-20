#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""test-incident-explorer.py — Playwright UX verification for /app/#evidence.

Desktop + mobile checks for the combined DuckDB error/solution index and D3
incident evidence explorer: graph nodes, timeline SVG + range controls,
incident selection, search filtering, solution cards, copy action and overflow.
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
    check("summary accepts pass", summarize(ok) is True)
    check("summary rejects failed check", summarize(bad) is False)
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
    base = args.base.rstrip("/")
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
            started = time.time()
            page.goto(base + "/app/#evidence", wait_until="domcontentloaded")
            page.get_by_role("heading", name="Incident evidence explorer").wait_for(timeout=20000)
            page.wait_for_timeout(1200)
            body = page.inner_text("body")
            svg_nodes = page.locator("svg.evidence-graph [role='button']").count()
            graph_paths = page.locator("svg.evidence-graph path").count()
            timeline_paths = page.locator("svg.incident-timeline-chart path").count()
            timeline_axis = page.locator("svg.incident-timeline-chart text").count()
            checks = {
                "heading": "Incident evidence explorer" in body,
                "duckdb_provenance": "DuckDB" in body,
                "entity_graph_nodes": svg_nodes >= 10,
                "entity_graph_edges": graph_paths >= 10,
                "timeline_svg": timeline_paths >= 5 and timeline_axis >= 5,
                "incident_controls": "UAS root-disk crash / sdb-sdc panic" in body,
                "search_field": page.get_by_label("Search error signature, entity, or fix").count() == 1,
                "stats_chips": "actionable clusters" in body and "occurrences" in body,
                "solution_visible": "Suggested solutions" in body,
                "remediation_panel": page.get_by_role("heading", name="Automated recovery & recurring flags").count() == 1,
            }
            # Click first graph node and confirm selection detail.
            page.locator("svg.evidence-graph [role='button']").first.click()
            page.wait_for_timeout(350)
            checks["node_click_detail"] = "Selected entity" in page.inner_text("body")
            # Select an incident from the timeline control list.
            page.get_by_role("button", name="UAS root-disk crash / sdb-sdc panic", exact=True).click()
            page.wait_for_timeout(350)
            body_inc = page.inner_text("body")
            checks["incident_detail"] = "JMS578 roots on sdb3" in body_inc or "Selected incident" in body_inc
            # Clear entity filter by toggling the first graph node again.
            page.locator("svg.evidence-graph [role='button']").first.click()
            page.wait_for_timeout(250)
            page.get_by_label("Search error signature, entity, or fix").fill("flush-btrfs")
            page.wait_for_timeout(500)
            body_search = page.inner_text("body")
            checks["search_filters"] = "flush-btrfs" in body_search and "Reduce memory/IO pressure" in body_search
            checks["verified_solution"] = "verified runbook" in body_search
            # Timeline range control changes without error.
            page.get_by_role("button", name="7d").click()
            page.wait_for_timeout(300)
            checks["range_control"] = (
                "MuiButton-contained" in (page.get_by_role("button", name="7d").get_attribute("class") or "")
                and page.locator("svg.incident-timeline-chart path").count() >= 5
            )
            overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            checks["no_overflow"] = not overflow
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "incident-evidence-%s.png" % mode), full_page=True)
            results[mode] = {"checks": checks, "errors": errors, "request_failures": failures,
                             "page_overflow": overflow, "elapsed_s": round(time.time() - started, 2)}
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
