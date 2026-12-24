#!/usr/bin/env python3
"""audit-app-ux.py — Playwright UX/accessibility audit for the MUI /app.

The classic pages have a11y-audit.mjs (11 axes, no browser). The React app is
client-rendered, so it needs a browser to inspect the DOM. This audit checks
every /app view at desktop and mobile widths:

  - one h1 and the visible heading tree;
  - accessible names for every button/link/input;
  - first-Tab focus visibility and target;
  - tap-target size (<24 px fails WCAG AA; <44 px is the AAA warning; inline
    links inside prose use the WCAG 2.5.8 inline exception);
  - text contrast against the effective solid background (4.5:1 normal,
    3:1 large text; gradient/image backgrounds are skipped as unmeasurable);
  - bottom-navigation label truncation on mobile;
  - aria-current/selected state on the active nav item;
  - skip link + main landmark;
  - console/page errors, with the documented optional Fedora 45 helper
    status 503 and the expected unauthenticated n8n editor login (401 from
    /n8n/rest/) treated as handled states;
  - optional --shots <dir> saves a real-browser screenshot per view and width.

Usage (host browser venv):
    ./scripts/browser-python.sh scripts/audit-app-ux.py
    ./scripts/browser-python.sh scripts/audit-app-ux.py --json --shots logs/ux-audit
    ./scripts/browser-python.sh scripts/audit-app-ux.py --views network,system
    # Real Google Chrome (system install found via channel, or user-local
    # Chrome for Testing build via --executable-path / CHROME_PATH):
    ./scripts/browser-python.sh scripts/audit-app-ux.py --channel chrome
    CHROME_PATH=$HOME/.local/bin/google-chrome \
    ./scripts/browser-python.sh scripts/audit-app-ux.py --headed --views system,evidence

Exit 0 = no findings, 1 = findings, 2 = cannot run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

VIEWS = ["overview", "network", "system", "evidence", "n8n", "n8n-editor",
         "activity", "sessions", "lineage", "todos", "usability", "settings"]
IGNORE_CONSOLE = ("ERR_ABORTED", "/api/stream", "ERR_HTTP2_PROTOCOL_ERROR",
                  "ERR_CONNECTION_REFUSED", "ERR_CONNECTION_RESET", "ERR_NETWORK_CHANGED")

JS = r"""() => {
  const vis = el => {
    if (!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)) return false;
    if (el.getAttribute('aria-hidden') === 'true') return false;
    const s = getComputedStyle(el);
    return s.opacity !== '0' && s.pointerEvents !== 'none';
  };
  const nm = el => (el.getAttribute('aria-label') || el.getAttribute('title') ||
    (el.innerText || '').trim() ||
    (el.labels && el.labels[0] && el.labels[0].innerText) || '').trim();
  const heads = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(vis)
    .map(e => ({ tag: e.tagName, text: (e.innerText || '').trim().slice(0, 60) }));
  const ctrls = [...document.querySelectorAll('button,a,input,select,textarea')].filter(vis);
  const unnamed = ctrls.filter(el => !nm(el))
    .map(el => el.tagName + ' ' + String(el.className).slice(0, 70));
  const targets = ctrls.map(el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const text = nm(el);
    const parentText = (el.parentElement && el.parentElement.innerText) || '';
    const inlineProse = el.tagName === 'A' && cs.display === 'inline' && parentText.trim().length > text.length + 12;
    return { tag: el.tagName, name: text.slice(0, 40), w: Math.round(r.width), h: Math.round(r.height),
             inline_prose: inlineProse };
  });
  const touch = targets.filter(t => !t.inline_prose);
  const small = touch.filter(t => t.w < 44 || t.h < 44);
  const tiny = touch.filter(t => t.w < 24 || t.h < 24);
  const parseRGB = s => {
    const m = /^rgba?\(([^)]+)\)$/.exec(String(s || ''));
    if (!m) return null;
    const p = m[1].split(/[,\s/]+/).filter(Boolean).map(x => x.endsWith('%') ? parseFloat(x) * 2.55 : parseFloat(x));
    if (p.length < 3 || p.some(v => !Number.isFinite(v))) return null;
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const over = (top, bot) => ({
    r: top.r * top.a + bot.r * (1 - top.a),
    g: top.g * top.a + bot.g * (1 - top.a),
    b: top.b * top.a + bot.b * (1 - top.a),
    a: 1,
  });
  const lum = c => {
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const contrastRatio = (a, b) => {
    const l1 = lum(a), l2 = lum(b);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const bgOf = el => {
    const chain = [];
    for (let n = el; n; n = n.parentElement) chain.push(n);
    let bg = { r: 255, g: 255, b: 255, a: 1 };
    for (const n of chain.reverse()) {
      const cs = getComputedStyle(n);
      if (cs.backgroundImage && cs.backgroundImage !== 'none') return null;
      const c = parseRGB(cs.backgroundColor);
      if (c && c.a > 0) bg = over(c, bg);
    }
    return bg;
  };
  const contrast = [];
  const seenContrast = new Set();
  for (const el of document.querySelectorAll('body *')) {
    if (!vis(el)) continue;
    if (/^(SCRIPT|STYLE|NOSCRIPT|SVG|PATH|IMG|VIDEO|CANVAS|INPUT|TEXTAREA|SELECT|OPTION)$/.test(el.tagName)) continue;
    if (el.closest('svg') || el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const text = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent.trim()).filter(Boolean).join(' ');
    if (!text) continue;
    const cs = getComputedStyle(el);
    const bg = bgOf(el);
    if (!bg) continue;
    let fg = parseRGB(cs.color);
    if (!fg) continue;
    if (fg.a < 1) fg = over(fg, bg);
    const size = parseFloat(cs.fontSize) || 16;
    const weight = parseInt(cs.fontWeight, 10) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const need = large ? 3 : 4.5;
    const ratio = contrastRatio(fg, bg);
    if (ratio + 0.05 < need) {
      const key = el.tagName + '|' + text.slice(0, 24) + '|' + Math.round(ratio * 10);
      if (!seenContrast.has(key)) {
        seenContrast.add(key);
        contrast.push({ tag: el.tagName, text: text.slice(0, 48), ratio: Math.round(ratio * 100) / 100,
                        need: need, color: cs.color, background: 'rgb(' + Math.round(bg.r) + ',' +
                        Math.round(bg.g) + ',' + Math.round(bg.b) + ')', size: size, weight: weight });
      }
    }
  }
  const labels = [...document.querySelectorAll('.MuiBottomNavigationAction-label')]
    .map(el => ({ text: (el.innerText || '').trim(), truncated: el.scrollWidth > el.clientWidth + 1 }));
  const selected = [...document.querySelectorAll('[aria-current], [aria-selected="true"], .Mui-selected')]
    .map(el => ({ tag: el.tagName, current: el.getAttribute('aria-current'),
                  selected: el.getAttribute('aria-selected'),
                  text: (el.innerText || '').trim().slice(0, 30) }));
  return { title: document.title, h1: heads.filter(h => h.tag === 'H1').length, heads,
           unnamed, small, tiny, contrast: contrast.slice(0, 12), contrast_count: contrast.length,
           labels, selected,
           skip: !!document.querySelector('a[href="#main"]'),
           main: !!document.querySelector('main#main') };
}"""


def focus_probe(page):
    page.evaluate("""() => {
      const a = document.activeElement;
      if (a && a.tagName === 'IFRAME') { try { a.blur(); } catch (e) {} }
    }""")
    page.keyboard.press("Tab")
    return page.evaluate("""() => {
      const el = document.activeElement; const s = getComputedStyle(el);
      return { tag: el.tagName, text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 40),
               outline: s.outlineStyle + ' ' + s.outlineWidth, shadow: s.boxShadow,
               visible: !!(el.offsetWidth || el.offsetHeight) };
    }""")


def audit(context, base, view, width, shots="", retries=2):
    last = {"width": width, "errors": ["exception: no attempt"]}
    for attempt in range(retries + 1):
        page = context.new_page()
        errs = []
        pending = set()
        last_net = [time.monotonic()]

        def on_request(req):
            if "/stream" in req.url:
                return
            pending.add(req)
            last_net[0] = time.monotonic()

        def on_done(req):
            pending.discard(req)
            last_net[0] = time.monotonic()

        page.on("request", on_request)
        page.on("requestfinished", on_done)
        page.on("requestfailed", on_done)
        page.set_default_navigation_timeout(60000)
        page.set_default_timeout(30000)
        def on_pageerror(e):
            if view == "n8n-editor" and "Unauthorized" in str(e):
                return
            errs.append("pageerror: " + str(e))

        page.on("pageerror", on_pageerror)

        def on_console(m):
            if m.type != "error":
                return
            text = m.text or ""
            url = (m.location or {}).get("url") or ""
            if any(k in text for k in IGNORE_CONSOLE):
                return
            if "status of 503" in text and "/api/f45/status" in url:
                return
            if view == "n8n-editor" and "401" in text and "/n8n/rest/" in url:
                return
            errs.append("console: " + text + ((" @ " + url) if url else ""))

        page.on("console", on_console)
        try:
            page.goto(base.rstrip("/") + "/app/#" + view, wait_until="domcontentloaded", timeout=60000)
            page.locator("h1,h2,h3,h4,h5,h6").first.wait_for(timeout=30000)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                quiet = time.monotonic() - last_net[0]
                if not pending and quiet >= 0.35:
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(400)
            d = page.evaluate(JS)
            for _ in range(3):
                if not d.get("contrast_count"):
                    break
                page.wait_for_timeout(350)
                d = page.evaluate(JS)
            d["firstTab"] = focus_probe(page)
            page.evaluate("""() => {
              const a = document.activeElement;
              if (a && a.blur) a.blur();
              window.scrollTo(0, 0);
            }""")
            if shots:
                shot = os.path.join(shots, "%s-%s.png" % (view, "desktop" if width >= 1000 else "mobile"))
                page.screenshot(path=shot, full_page=False)
                d["shot"] = shot
            d["errors"] = errs
            d["width"] = width
            return d
        except Exception as e:  # noqa: BLE001
            last = {"width": width, "errors": errs + ["exception: " + str(e)]}
        finally:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
        if attempt < retries:
            time.sleep(1)
    return last


def findings(view, mode, d):
    out = []
    if d.get("errors"):
        out.append(("high", view, mode, "console/page errors", "; ".join(d["errors"])[:300]))
        if d.get("h1") is None:
            return out  # page never rendered: do not derive missing-landmark findings
    if d.get("h1") is not None and d.get("h1") != 1:
        top = (d.get("heads") or [{}])[0].get("tag")
        out.append(("high", view, mode, "heading", "h1 count=%s; top heading=%s" % (d.get("h1"), top)))
    if d.get("unnamed"):
        out.append(("high", view, mode, "unnamed controls", str(d["unnamed"][:4])))
    if d.get("contrast_count"):
        out.append(("high", view, mode, "text contrast below WCAG AA",
                    "%d element(s): %s" % (d["contrast_count"], str(d["contrast"][:4]))))
    ft = d.get("firstTab") or {}
    if ft and not ft.get("visible"):
        out.append(("high", view, mode, "skip link focus", "first Tab target not visible: %s" % ft))
    if ft and str(ft.get("outline", "")).startswith("none") and ft.get("shadow") in ("none", ""):
        out.append(("high", view, mode, "focus visible", "no outline/box-shadow on first Tab: %s" % ft))
    if mode == "mobile":
        if d.get("tiny"):
            out.append(("high", view, mode, "tap target <24px", str(d["tiny"][:5])))
        elif d.get("small"):
            out.append(("low", view, mode, "tap target <44px (AAA)", "%d controls, e.g. %s" % (len(d["small"]), d["small"][:3])))
        trunc = [x for x in d.get("labels", []) if x.get("truncated")]
        if trunc:
            out.append(("medium", view, mode, "bottom nav labels truncated", str(trunc)))
    sel = d.get("selected") or []
    if not any(s.get("current") for s in sel):
        out.append(("low", view, mode, "active nav not aria-current", "selected=%s" % str(sel[:3])))
    if d.get("skip") is False:
        out.append(("medium", view, mode, "skip link missing", ""))
    if d.get("main") is False:
        out.append(("high", view, mode, "main landmark missing", ""))
    return out


def main():
    ap = argparse.ArgumentParser(description="Playwright UX/a11y audit for /app")
    ap.add_argument("--base", default=os.environ.get("APP_BASE", "https://localhost:5099"))
    ap.add_argument("--user", default=os.environ.get("APP_USER", "opencode"))
    ap.add_argument("--password", default=os.environ.get("OPENCODE_SERVER_PASSWORD", ""))
    ap.add_argument("--views", default="", help="comma-separated view ids")
    ap.add_argument("--shots", default="", help="directory for per-view desktop/mobile screenshots")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--channel", default=os.environ.get("APP_UX_CHANNEL", ""),
                    help="Playwright channel (e.g. chrome for real Google Chrome); "
                         "ignored when --executable-path is set")
    ap.add_argument("--executable-path", default=os.environ.get("CHROME_PATH", ""),
                    help="path to a Chromium/Chrome binary (e.g. user-local "
                         "Chrome for Testing); wins over --channel")
    ap.add_argument("--headed", action="store_true",
                    help="launch headed (needs DISPLAY); use for a visible-browser pass")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa: BLE001
        print("FAIL: Playwright is not installed (%s)" % e, file=sys.stderr)
        print("  run: ./scripts/browser-python.sh scripts/audit-app-ux.py", file=sys.stderr)
        return 2
    views = [v.strip() for v in a.views.split(",") if v.strip()] or VIEWS
    creds = {"username": a.user, "password": a.password} if a.password else None
    if a.headed and not os.environ.get("DISPLAY"):
        print("FAIL: --headed needs DISPLAY set", file=sys.stderr)
        return 2
    launch = {"headless": not a.headed}
    if a.executable_path:
        launch["executable_path"] = a.executable_path
        which = "executable=" + a.executable_path
    elif a.channel:
        launch["channel"] = a.channel
        which = "channel=" + a.channel
    else:
        which = "bundled-chromium"
    results = {}
    allf = []
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        print("browser: %s versions=%s headed=%s" % (which, browser.version, a.headed),
              file=sys.stderr)
        try:
            for width, height, mode in ((1280, 900, "desktop"), (390, 844, "mobile")):
                context = browser.new_context(
                    ignore_https_errors=True, http_credentials=creds,
                    viewport={"width": width, "height": height}, reduced_motion="reduce",
                )
                try:
                    for view in views:
                        d = audit(context, a.base, view, width, a.shots)
                        results.setdefault(view, {})[mode] = d
                        allf += findings(view, mode, d)
                finally:
                    try:
                        context.close()
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
    if a.json:
        print(json.dumps({"base": a.base, "views": results,
                          "findings": [{"sev": s, "view": v, "mode": m, "check": c, "detail": dd}
                                       for s, v, m, c, dd in allf]}, indent=2))
    else:
        for s, v, m, c, dd in allf:
            print("[%s] %s/%s: %s %s" % (s.upper(), v, m, c, dd))
        print("findings: %d" % len(allf))
    return 0 if not allf else 1


if __name__ == "__main__":
    sys.exit(main())
