#!/usr/bin/env python3
"""test-network-crossengine.py — Playwright engine/touch matrix for the network hero.

Runs the same happy-path smoke on Chromium/Chrome, Firefox, and WebKit when the
engine binary is installed. Missing engines are reported as skipped (CI installs
them explicitly). Chrome/Chromium also runs a touch-emulation pass.

Usage:
  ./scripts/browser-python.sh scripts/test-network-crossengine.py \
    --base https://127.0.0.1:5099 --password "$OPENCODE_SERVER_PASSWORD" \
    --browsers chrome,chromium,firefox,webkit --json
"""

import argparse
import json
import os
import sys


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("APP_BASE", "https://127.0.0.1:5099"))
    ap.add_argument("--user", default=os.environ.get("APP_USER", "opencode"))
    ap.add_argument("--password", default=os.environ.get("OPENCODE_SERVER_PASSWORD", ""))
    ap.add_argument("--browsers", default="chromium,firefox,webkit")
    ap.add_argument("--touch", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--timeout", type=int, default=20000)
    return ap.parse_args()


def run_engine(p, name, args, creds):
    result = {"browser": name, "status": "failed"}
    try:
        if name == "chrome":
            browser = p.chromium.launch(channel="chrome", headless=True, timeout=15000)
        else:
            browser_type = getattr(p, name)
            if not os.path.exists(browser_type.executable_path):
                result.update({"status": "skipped", "reason": "engine executable not installed"})
                return result
            browser = browser_type.launch(headless=True, timeout=15000)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).splitlines()[0] if str(exc) else str(exc)
        result.update({"status": "skipped", "reason": msg[:200]})
        return result
    errors = []
    try:
        ctx = browser.new_context(
            ignore_https_errors=True, http_credentials=creds,
            viewport={"width": 1440, "height": 1000}, reduced_motion="reduce",
        )
        page = ctx.new_page()
        page.set_default_timeout(args.timeout)
        page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
        page.on("console", lambda m: errors.append("console: " + m.text)
                if m.type == "error" and not any(k in m.text for k in (
                    "ERR_ABORTED", "/api/stream", "ERR_HTTP2_PROTOCOL_ERROR")) else None)
        page.goto(args.base.rstrip("/") + "/app/#network", wait_until="domcontentloaded", timeout=args.timeout)
        page.get_by_text("Connection map", exact=True).first.wait_for(timeout=args.timeout)
        page.wait_for_timeout(900)
        nodes = page.locator("g.net-node").count()
        if nodes:
            page.evaluate("() => document.querySelector('g.net-node')?.dispatchEvent(new MouseEvent('click', {bubbles: true}))")
            page.wait_for_timeout(150)
        result.update({
            "status": "passed" if not errors else "failed",
            "version": browser.version,
            "nodes": nodes,
            "heading": page.get_by_role("heading", name="Network & devices", exact=True).count() > 0,
            "connection_map": True,
            "flow_or_prompt": page.locator(".network-flow").count() > 0
                or page.get_by_text("Live sampler is not provisioned", exact=False).count() > 0
                or page.get_by_text("Mesh probe not provisioned", exact=False).count() > 0,
            "overflow": page.evaluate("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)"),
            "errors": errors[:5],
        })
        ctx.close()
        if args.touch and name in ("chrome", "chromium"):
            tctx = browser.new_context(
                ignore_https_errors=True, http_credentials=creds,
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                reduced_motion="reduce",
            )
            tpage = tctx.new_page()
            tpage.set_default_timeout(args.timeout)
            terrors = []
            tpage.on("pageerror", lambda e: terrors.append(str(e)))
            tpage.goto(args.base.rstrip("/") + "/app/#network", wait_until="domcontentloaded", timeout=args.timeout)
            tpage.get_by_text("Connection map", exact=True).first.wait_for(timeout=args.timeout)
            tpage.wait_for_timeout(900)
            taps = None
            if tpage.locator("g.net-node").count():
                tpage.evaluate("() => document.querySelector('svg:has(g.net-node)').scrollIntoView({block:'center'})")
                tpage.wait_for_timeout(250)
                pt = tpage.evaluate("""() => {
                  const rects = [...document.querySelectorAll('g.net-node rect')];
                  const el = rects.find((r) => r.getBoundingClientRect().width > 0) || rects[0];
                  if (!el) return null;
                  const r = el.getBoundingClientRect();
                  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
                }""")
                if pt:
                    tpage.touchscreen.tap(pt["x"], pt["y"])
                    tpage.wait_for_timeout(250)
                    taps = tpage.locator('g.net-node[data-selected="true"]').count() > 0
            result["touch"] = {
                "status": "passed" if not terrors else "failed",
                "tap_selected": taps,
                "overflow": tpage.evaluate("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)"),
                "errors": terrors[:5],
            }
            if terrors:
                result["status"] = "failed"
            tctx.close()
    except Exception as exc:  # noqa: BLE001
        result.update({"status": "failed", "error": str(exc).splitlines()[0] if str(exc) else str(exc)})
    finally:
        try:
            browser.close()
        except Exception:
            pass
    return result


def main() -> int:
    args = parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print("FAIL: Playwright missing: %s" % exc, file=sys.stderr)
        return 2
    creds = {"username": args.user, "password": args.password} if args.password else None
    names = [x.strip() for x in args.browsers.split(",") if x.strip()]
    results = []
    with sync_playwright() as p:
        for name in names:
            results.append(run_engine(p, name, args, creds))
    passed = sum(1 for r in results if r["status"] == "passed")
    failed = sum(1 for r in results if r["status"] == "failed")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    report = {"base": args.base, "browsers_requested": names, "passed": passed,
              "failed": failed, "skipped": skipped, "results": results}
    print(json.dumps(report, indent=2))
    if failed:
        return 1
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(main())
