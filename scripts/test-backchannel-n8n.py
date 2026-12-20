#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""test-backchannel-n8n.py — Playwright verification for backchannel + n8n views.

Desktop and mobile checks for:
  * /app/#network -> Encrypted spare-radio backchannel panel, snapshot
    freshness, on-demand semantics, host RF row, queued requests, n8n link;
  * /app/#n8n -> read-only n8n snapshot, execution health, workflow stats,
    recent executions, stopped/historical state, mobile scroll hint;
  * /app/#system -> applications/services/timers/containers/resources/storage/events;
  * /app/#n8n-editor -> same-origin authenticated n8n iframe + open-new-tab button.

No secrets are printed. Set OPENCODE_SERVER_PASSWORD in the environment.
"""

import argparse
import json
import os
import sys
import time


VIEWPORTS = {
    "desktop": {"width": 1440, "height": 1000},
    "mobile": {"width": 390, "height": 844},
}


def check_network(body, result):
    checks = {
        "heading": "Encrypted spare-radio backchannel" in body,
        "run_badge": ("latest PASS" in body or "latest FAIL" in body),
        "recorded_semantics": "last recorded armed run" in body,
        "on_demand": "on-demand" in body,
        "snapshot_age": "snapshot " in body,
        "ap_state": ("AP idle" in body or "AP active" in body),
        "host_role": "host role" in body,
        "host_rf": "Host RF (read-only from iw)" in body,
        "resource_section": "Backchannel node resource contention (read-only)" in body,
        "storage_section": "Observability storage placement (read-only)" in body,
        "peer_bus": "peer bus:" in body,
        "request_queue": "queued allowlisted requests (" in body,
        "n8n_provenance": "data/observability/backchannel.json" in body,
    }
    checks.update(result)
    return checks


def check_n8n(body, result):
    checks = {
        "heading": "n8n automation" in body,
        "read_only": "No credentials, workflow parameters, or secrets are exposed." in body,
        "exec_health": "Execution health" in body and "success rate " in body,
        "snapshot_age": "snapshot " in body,
        "db_size": "db " in body,
        "host_resources": ("Host resource contention" in body or "host resources " in body),
        "statuses": "other " in body,
        "workflows": "Workflows" in body,
        "recent": "Recent executions" in body,
        "provenance": "data/observability/n8n.json" in body,
        "state": ("Historical snapshot" in body or "editor listening" in body),
    }
    checks.update(result)
    return checks


def check_system(body, result):
    checks = {
        "heading": "System & applications" in body,
        "apps": "Applications & processes" in body,
        "services": "Services & timers" in body,
        "containers": "Containers" in body,
        "resources_storage": "Resources & storage" in body,
        "boot_panel": "Boot integrity & previous boot" in body,
        "usb_root": "USB root disk " in body,
        "kernel_capture": "Kernel capture:" in body,
        "f45_card": "Fedora 45 internal SSD (sda3)" in body,
        "error_search": "Log error search & fixes (DuckDB)" in body,
        "remediation_panel": "Automated recovery & recurring flags" in body,
        "events": "Recent errors & events" in body,
        "provenance": "data/observability/system.json" in body,
    }
    checks.update(result)
    return checks


def check_editor(body, iframe, result):
    checks = {
        "heading": "n8n editor" in body,
        "open_new_tab": "Open in new tab" in body,
        "iframe": bool(iframe and iframe.get("src") == "/n8n/"),
        "same_origin_proxy_note": "Same-origin authenticated proxy" in body,
    }
    checks.update(result)
    return checks


def is_navigation_abort(failure):
    return "ERR_ABORTED" in str(failure or "")


def summarize(results):
    ok = True
    for mode, doc in results.items():
        for page, checks in doc["pages"].items():
            for name, value in checks.items():
                if isinstance(value, bool) and not value:
                    ok = False
        if doc.get("errors") or doc.get("request_failures") or doc.get("page_overflow"):
            ok = False
    return ok


def self_test():
    failures = 0

    def check(name, cond):
        nonlocal failures
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            failures += 1

    check("default viewports", set(VIEWPORTS) == {"desktop", "mobile"})
    sample = {"desktop": {"pages": {"network": {"heading": True}, "n8n": {"heading": True}},
                          "errors": [], "request_failures": [], "page_overflow": []}}
    check("summary accepts clean result", summarize(sample) is True)
    sample["desktop"]["errors"] = ["boom"]
    check("summary rejects page error", summarize(sample) is False)
    check("navigation aborts are not failures", is_navigation_abort("net::ERR_ABORTED") is True
          and is_navigation_abort("net::ERR_CONNECTION_REFUSED") is False)
    print("result: %s" % ("PASS" if failures == 0 else "FAIL"))
    return 0 if failures == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="https://127.0.0.1:5099/app/")
    ap.add_argument("--username", default="opencode")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--screenshots", default="")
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
    base = args.url.split("#", 1)[0]
    base = base.rstrip("/")
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for mode, viewport in VIEWPORTS.items():
            ctx = browser.new_context(ignore_https_errors=True, viewport=viewport,
                                      http_credentials={"username": args.username, "password": password})
            page = ctx.new_page()
            errors, failures, bad_responses = [], [], []

            def on_request_failed(req):
                if is_navigation_abort(req.failure):
                    return
                failures.append({"url": req.url, "failure": req.failure})

            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("requestfailed", on_request_failed)
            page.on("response", lambda resp: bad_responses.append({"status": resp.status, "url": resp.url})
                    if resp.status >= 400 else None)
            started = time.time()
            network_url = base + "/#network"
            page.goto(network_url, wait_until="domcontentloaded")
            page.get_by_text("Encrypted spare-radio backchannel").first.wait_for(timeout=20000)
            page.wait_for_timeout(900)
            body = page.inner_text("body")
            scroll = page.evaluate("""() => {
                const btn = [...document.querySelectorAll('button')].find((b) => (b.innerText || '').includes('Backchannel'));
                if (!btn) return {found: false};
                btn.click();
                return {found: true, label: btn.innerText.trim()};
            }""")
            page.wait_for_timeout(1200)
            scroll["moved"] = page.evaluate("() => window.scrollY > 100")
            overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            network = check_network(body, {
                "jump_button": bool(scroll.get("found")),
                "jump_moves_page": bool(scroll.get("moved")),
                "n8n_link": page.locator("a[href='/app/#n8n']").count() > 0,
                "no_overflow": not overflow,
            })
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "backchannel-network-%s.png" % mode), full_page=True)
            n8n_url = base + "/#n8n"
            page.goto(n8n_url, wait_until="domcontentloaded")
            page.get_by_role("heading", name="n8n automation").wait_for(timeout=20000)
            page.wait_for_timeout(800)
            body2 = page.inner_text("body")
            overflow2 = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            table = page.evaluate("""() => {
                const t = document.querySelector('table');
                if (!t) return null;
                const w = t.parentElement;
                return {table_width: t.scrollWidth, wrap_width: w.clientWidth, overflow_x: getComputedStyle(w).overflowX};
            }""")
            mobile_hint = "Swipe horizontally" in body2
            n8n = check_n8n(body2, {
                "mobile_hint": (mobile_hint if mode == "mobile" else True),
                "table_present": bool(table),
                "no_overflow": not overflow2,
            })
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "backchannel-n8n-%s.png" % mode), full_page=True)
            system_url = base + "/#system"
            page.goto(system_url, wait_until="domcontentloaded")
            page.get_by_role("heading", name="System & applications").wait_for(timeout=20000)
            page.wait_for_timeout(600)
            body3 = page.inner_text("body")
            overflow3 = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            system = check_system(body3, {"no_overflow": not overflow3})
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "system-%s.png" % mode), full_page=True)
            editor_url = base + "/#n8n-editor"
            page.goto(editor_url, wait_until="domcontentloaded")
            page.get_by_role("heading", name="n8n editor").wait_for(timeout=20000)
            page.wait_for_timeout(1200)
            body4 = page.inner_text("body")
            iframe = page.evaluate("""() => {
                const f = document.querySelector('iframe[title="n8n editor"]');
                return f ? {src: f.getAttribute('src'), height: f.getBoundingClientRect().height} : null;
            }""")
            overflow4 = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            editor = check_editor(body4, iframe, {"no_overflow": not overflow4})
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "n8n-editor-%s.png" % mode), full_page=True)
            results[mode] = {
                "pages": {"network": network, "n8n": n8n, "system": system, "n8n_editor": editor},
                "table": table,
                "iframe": iframe,
                "jump_button": scroll,
                "errors": errors,
                "request_failures": failures,
                "bad_responses": bad_responses,
                "page_overflow": [x for x in (overflow, overflow2, overflow3, overflow4) if x],
                "elapsed_s": round(time.time() - started, 2),
            }
            ctx.close()
        browser.close()
    passed = summarize(results)
    if args.json:
        print(json.dumps({"pass": passed, "results": results}, indent=2, sort_keys=True))
    else:
        for mode, doc in results.items():
            for pagename, checks in doc["pages"].items():
                bad = [k for k, v in checks.items() if isinstance(v, bool) and not v]
                print("%s %s: %s" % (mode, pagename, "PASS" if not bad else "FAIL " + ",".join(bad)))
            if doc["errors"] or doc["request_failures"] or doc["bad_responses"] or doc["page_overflow"]:
                print("%s runtime issues: errors=%s reqfail=%s bad_resp=%s overflow=%s" % (
                    mode, len(doc["errors"]), len(doc["request_failures"]),
                    len(doc["bad_responses"]), doc["page_overflow"]))
        print("result: %s" % ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
