#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""test-f45-mount-ui.py — Playwright UX verification for the Fedora 45 storage card.

Checks desktop + mobile /app/#system:
  * card, helper status, read-only description, Dolphin paths, auto-mount chip;
  * mounting dialog opens from the button; password input is type=password;
    empty submit is disabled; Cancel closes;
  * mocked 403 shows "Root password incorrect" and keeps the dialog open;
  * mocked 200 updates to mounted/read-only state, shows the success notice,
    closes the dialog, enables Unmount, and shows the Documents path.
Real helper status is fetched from /api/f45/status; only the password POSTs are
mocked so no real root password is needed. No secrets are printed.
"""

import argparse
import base64
import copy
import json
import os
import sys
import time

VIEWPORTS = {
    "desktop": {"width": 1440, "height": 1000},
    "mobile": {"width": 390, "height": 844},
}


def summarize(results):
    ok = True
    for mode, doc in results.items():
        for name, value in doc.get("checks", {}).items():
            if isinstance(value, bool) and not value:
                ok = False
        if doc.get("errors") or doc.get("request_failures") or doc.get("page_overflow"):
            ok = False
    return ok


def self_test():
    fails = 0
    def check(name, cond):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails += 1
    ok = {"desktop": {"checks": {"card": True}, "errors": [], "request_failures": [], "page_overflow": []}}
    bad = {"desktop": {"checks": {"card": False}, "errors": [], "request_failures": [], "page_overflow": []}}
    check("summary accepts pass", summarize(ok) is True)
    check("summary rejects failed check", summarize(bad) is False)
    print("result: " + ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="https://127.0.0.1:5099/app/")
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
    base = args.url.split("#", 1)[0].rstrip("/")
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for mode, viewport in VIEWPORTS.items():
            ctx = browser.new_context(ignore_https_errors=True, viewport=viewport,
                                      http_credentials={"username": args.username, "password": password})
            page = ctx.new_page()
            errors, failures = [], []
            def on_request_failed(req):
                if "ERR_ABORTED" not in str(req.failure or ""):
                    failures.append({"url": req.url, "failure": req.failure})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("requestfailed", on_request_failed)
            started = time.time()
            origin = args.url.split("/app", 1)[0]
            auth = "Basic " + base64.b64encode(("%s:%s" % (args.username, password)).encode()).decode()
            real_resp = ctx.request.get(origin + "/api/f45/status", headers={"Authorization": auth})
            real_status = real_resp.json()
            base_status = copy.deepcopy(real_status)
            for t in (base_status.get("targets") or {}).values():
                t.update({"mounted": False, "read_only": False, "fstype": None,
                          "source": None, "options": "", "documents_present": False})
            page.route("**/api/f45/status", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(base_status)))
            page.goto(base + "/#system", wait_until="domcontentloaded")
            page.get_by_role("heading", name="Fedora 45 internal SSD (sda3)").wait_for(timeout=20000)
            page.wait_for_timeout(800)
            body = page.inner_text("body")
            mount_calls = {"n": 0}
            def handle_mount(route):
                mount_calls["n"] += 1
                if mount_calls["n"] == 1:
                    route.fulfill(status=403, content_type="application/json",
                                  body=json.dumps({"ok": False, "error": "Root password incorrect"}))
                    return
                st = copy.deepcopy(base_status)
                for name in ("root", "home"):
                    t = st.setdefault("targets", {}).setdefault(name, {})
                    t.update({"mounted": True, "read_only": True, "fstype": "btrfs",
                              "source": "/dev/sda3", "options": "ro,nosuid,nodev,noexec,noatime",
                              "documents_present": True if name == "home" else None})
                    if name == "home":
                        t["documents_present"] = True
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"ok": True, "action": "mount", "status": st,
                                               "result": {"ok": True, "action": "mount"}}))
            page.route("**/api/f45/mount", handle_mount)
            card = {
                "heading": "Fedora 45 internal SSD (sda3)" in body,
                "description": "Complete Fedora Linux 45 (Xfce)" in body and "never stored or logged" in body,
                "paths": "/mnt/f45-home/owner/Documents" in body and "/mnt/f45-root" in body,
                "dolphin_names": "Fedora45-Root" in body and "Fedora45-Home" in body,
                "helper_status": bool(real_resp.ok and real_status.get("ok") and real_status.get("available")),
                "ui_status_from_route": bool(base_status.get("ok") and base_status.get("available")),
                "auto_mount_chip": "auto-mount " in body,
                "password_not_visible_initial": page.locator('input[type="password"]').count() == 0,
            }
            btn = page.get_by_role("button", name="Mount Fedora 45 (read-only)")
            btn.wait_for(timeout=10000)
            if btn.is_disabled():
                raise RuntimeError("Mount button is disabled (helper unavailable or already mounted)")
            btn.click()
            dialog = page.get_by_role("dialog")
            dialog.wait_for(timeout=5000)
            pwd = page.get_by_label("Root password")
            auth_btn = page.get_by_role("button", name="Authorize mount")
            modal = {
                "dialog_open": dialog.is_visible(),
                "password_type": pwd.get_attribute("type") == "password",
                "empty_submit_disabled": auth_btn.is_disabled(),
                "helper_text": "never stored or logged" in dialog.inner_text(),
            }
            page.get_by_role("button", name="Cancel").click()
            page.wait_for_timeout(500)
            modal["cancel_closes"] = page.get_by_role("dialog").count() == 0
            btn.click()
            pwd = page.get_by_label("Root password")
            pwd.fill("wrong-password-for-ux-test")
            page.get_by_role("button", name="Authorize mount").click()
            page.get_by_text("Root password incorrect").wait_for(timeout=10000)
            error_state = {
                "error_shown": page.get_by_text("Root password incorrect").is_visible(),
                "dialog_stays_open": page.get_by_role("dialog").is_visible(),
            }
            page.get_by_label("Root password").fill("correct-test-password")
            page.get_by_role("button", name="Authorize mount").click()
            page.get_by_text("Mounted Fedora 45 read-only.").wait_for(timeout=10000)
            page.wait_for_timeout(400)
            success_body = page.inner_text("body")
            success_state = {
                "success_notice": "Mounted Fedora 45 read-only." in success_body,
                "dialog_closes": page.get_by_role("dialog").count() == 0,
                "status_mounted": "mounted read-only" in success_body,
                "unmount_enabled": not page.get_by_role("button", name="Unmount").is_disabled(),
                "paths_present": "/mnt/f45-home/owner/Documents" in success_body,
                "password_input_gone": page.locator('input[type="password"]').count() == 0,
                "two_post_calls": mount_calls["n"] == 2,
            }
            overflow = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
            if args.screenshots:
                page.screenshot(path=os.path.join(args.screenshots, "f45-storage-%s.png" % mode), full_page=True)
            checks = {"card": all(card.values()), "modal": all(modal.values()),
                      "wrong_password": all(error_state.values()), "success": all(success_state.values()),
                      "no_overflow": not overflow}
            results[mode] = {"checks": checks, "card": card, "modal": modal,
                             "wrong_password": error_state, "success": success_state,
                             "errors": errors, "request_failures": failures,
                             "page_overflow": overflow,
                             "elapsed_s": round(time.time() - started, 2)}
            ctx.close()
        browser.close()
    passed = summarize(results)
    if args.json:
        print(json.dumps({"pass": passed, "results": results}, indent=2, sort_keys=True))
    else:
        for mode, doc in results.items():
            print("%s: %s" % (mode, "PASS" if not doc["errors"] and not doc["page_overflow"] and all(doc["checks"].values()) else "FAIL"))
            if doc["errors"] or doc["request_failures"] or doc["page_overflow"]:
                print("  runtime: errors=%s reqfail=%s overflow=%s" % (
                    len(doc["errors"]), len(doc["request_failures"]), doc["page_overflow"]))
        print("result: %s" % ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
