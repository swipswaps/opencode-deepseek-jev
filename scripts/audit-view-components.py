#!/usr/bin/env python3
"""audit-view-components.py - per-component UX inventory for the /app views.

The view-level gate (audit-app-ux.py) answers "does the view pass?". This
answers "which components are on the view, and which one fails?" It lists
headings, landmarks, sections, interactive controls, images, and iframes, then
flags unnamed controls, undersized tap targets, heading-level jumps, unlabeled
images/iframes, and missing main landmarks. All 12 app views are audited by
default; --view selects a comma list. Tap-target size is checked for real
interactive controls only: inline prose links (WCAG 2.5.8), MUI chips, SVG
child nodes, and checkbox/radio/switch widgets are exempt.

Usage:
  bash scripts/app-ux-audit.sh --inventory
  bash scripts/app-ux-audit.sh --inventory --view network
  bash scripts/app-ux-audit.sh --inventory --view network,system --json
  bash scripts/app-ux-audit.sh --inventory --limit 120

Exit 0 no findings, 1 findings, 2 cannot run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

VIEWPORTS = {"desktop": (1280, 900), "mobile": (390, 844)}
KEY_TABS = 80
VIEWS = ["overview", "network", "system", "evidence", "n8n", "n8n-editor",
         "activity", "sessions", "lineage", "todos", "usability", "settings"]

JS = r"""
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
  };
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)};
  };
  const text = (el) => (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 100);
  const name = (el) => {
    const labelled = el.getAttribute('aria-labelledby');
    if (labelled) {
      const parts = labelled.split(/\s+/).map(id => document.getElementById(id)).filter(Boolean).map(n => text(n));
      if (parts.length) return parts.join(' ').slice(0, 100);
    }
    const direct = (el.getAttribute('aria-label') || '').trim();
    if (direct) return direct.slice(0, 100);
    if (el.id) {
      const esc = (window.CSS && CSS.escape) ? CSS.escape(el.id) : el.id.replace(/[^a-zA-Z0-9_-]/g, '\\$&');
      const label = document.querySelector('label[for="' + esc + '"]');
      if (label) return text(label).slice(0, 100);
    }
    const wrapped = el.closest('label');
    if (wrapped) return text(wrapped).slice(0, 100);
    return (el.getAttribute('title') || text(el) || el.getAttribute('placeholder') ||
            el.getAttribute('alt') || '').trim().slice(0, 100);
  };
  const role = (el) => el.getAttribute('role') || el.tagName.toLowerCase();
  const inlineProse = (el) => {
    if (el.tagName.toLowerCase() !== 'a') return false;
    const parentText = (el.parentElement && el.parentElement.innerText) || '';
    return getComputedStyle(el).display === 'inline' && parentText.trim().length > text(el).length + 12;
  };
  const main = document.querySelector('main') || document.body;
  const controls = [...main.querySelectorAll('a[href],button,input,select,textarea,[role="button"],[role="tab"],[role="switch"],[role="checkbox"],[role="radio"],[role="slider"],[tabindex]:not([tabindex="-1"])')]
    .map((el, i) => {
      const r = box(el);
      const widget = (el.getAttribute('role') && ['checkbox', 'radio', 'switch'].includes(el.getAttribute('role'))) ||
        (el.tagName === 'INPUT' && ['checkbox', 'radio'].includes(el.getAttribute('type') || ''));
      return {index: i, tag: el.tagName.toLowerCase(), role: role(el), name: name(el),
              cls: String(el.className || '').slice(0, 120),
              chip: /MuiChip/.test(String(el.className || '')),
              svg: !!(el.closest && el.closest('svg')),
              widget: widget,
              min_h: getComputedStyle(el).minHeight, css_h: getComputedStyle(el).height,
              visible: vis(el), disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
              inline_prose: inlineProse(el), ...r};
    });
  const headings = [...main.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')].map(el => {
      const m = el.tagName.match(/^H(\d)$/);
      return {tag: el.tagName.toLowerCase(),
              level: Number(el.getAttribute('aria-level') || (m ? m[1] : 0) || 0),
              name: text(el), visible: vis(el), ...box(el)};
    }).filter(h => h.visible);
  const landmarks = [...document.querySelectorAll('main,nav,header,footer,aside,[role="main"],[role="navigation"],[role="banner"],[role="contentinfo"],[role="region"],[role="complementary"],[role="search"]')]
    .map(el => ({tag: el.tagName.toLowerCase(), role: role(el), name: name(el), visible: vis(el), ...box(el)}));
  const sectionSet = new Set([...main.querySelectorAll('section,article,[role="region"],.card,.panel,[class*="MuiCard-root"]')]);
  const sections = [...sectionSet].map((el, i) => {
    const h = el.querySelector('h1,h2,h3,h4,h5,h6');
    return {index: i, tag: el.tagName.toLowerCase(), role: role(el),
            name: name(el) || (h ? text(h) : ''), heading: h ? text(h) : '',
            visible: vis(el), ...box(el)};
  }).filter(s => s.visible);
  const images = [...main.querySelectorAll('img,svg[role="img"]')].map(el => ({
      tag: el.tagName.toLowerCase(), has_alt: el.hasAttribute('alt'),
      alt: (el.getAttribute('alt') || el.getAttribute('aria-label') || '').trim(),
      visible: vis(el), ...box(el)}));
  const iframes = [...main.querySelectorAll('iframe')].map(el => ({
      title: (el.getAttribute('title') || '').trim(), src: (el.getAttribute('src') || '').slice(0, 120),
      visible: vis(el), ...box(el)}));
  return {url: location.href, title: document.title, viewport: {w: innerWidth, h: innerHeight},
          headings, landmarks, sections, controls, images, iframes};
}
"""


KEY_JS = r"""
() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) {
    return {tag: 'body', role: '', name: '', visible: false, x: 0, y: 0, w: 0, h: 0,
            tabindex: null, outline: '', box_shadow: '', focus_visible: false, id: '', cls: ''};
  }
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  const txt = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 80);
  let name = (el.getAttribute('aria-label') || '').trim();
  if (!name && el.labels && el.labels.length) name = (el.labels[0].innerText || '').trim();
  if (!name && el.id) {
    const esc = (window.CSS && CSS.escape) ? CSS.escape(el.id) : el.id.replace(/[^a-zA-Z0-9_-]/g, '\\$&');
    const label = document.querySelector('label[for="' + esc + '"]');
    if (label) name = (label.innerText || '').trim();
  }
  if (!name) name = (el.getAttribute('title') || txt || el.getAttribute('placeholder') || '').trim();
  return {tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || el.tagName.toLowerCase(),
          name: name.slice(0, 80), visible: r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none',
          x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
          tabindex: el.getAttribute('tabindex'), id: el.id || '', cls: String(el.className || '').slice(0, 80),
          outline: cs.outlineStyle + ' ' + cs.outlineWidth, box_shadow: cs.boxShadow,
          focus_visible: el.matches(':focus-visible')};
}
"""


def short(value, limit=90):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def analyze(data, limit=80):
    findings = []
    controls = [c for c in (data.get("controls") or []) if c.get("visible")]
    for c in controls[:limit]:
        label = "%s %s [%dx%d]" % (c.get("tag"), short(c.get("name") or "(unnamed)"), c.get("w", 0), c.get("h", 0))
        if not c.get("name"):
            findings.append(("high", "control has no accessible name", label))
        if c.get("inline_prose"):
            continue
        if c.get("chip") or c.get("svg") or c.get("widget"):
            continue
        if c.get("w", 0) < 24 or c.get("h", 0) < 24:
            findings.append(("high", "tap target <24px", label))
        elif c.get("w", 0) < 44 or c.get("h", 0) < 44:
            findings.append(("low", "tap target <44px (AAA)", label))
    headings = [h for h in (data.get("headings") or []) if h.get("visible")]
    if headings and headings[0].get("level") != 1:
        findings.append(("low", "first heading is not h1", short(headings[0].get("name"))))
    prev = 0
    for h in headings:
        level = int(h.get("level") or 0)
        if prev and level > prev + 1:
            findings.append(("medium", "heading level jump", "h%d -> h%d %s" % (prev, level, short(h.get("name")))))
        prev = level
    landmarks = [l for l in (data.get("landmarks") or []) if l.get("visible")]
    if not any(l.get("tag") == "main" or l.get("role") == "main" for l in landmarks):
        findings.append(("high", "no main landmark", "document"))
    for img in data.get("images") or []:
        if not img.get("visible"):
            continue
        if img.get("tag") == "svg" and not img.get("alt"):
            findings.append(("high", "image has no accessible name", "svg[role=img]"))
        elif img.get("tag") == "img" and not img.get("has_alt"):
            findings.append(("high", "image has no alt attribute", short(img.get("alt"))))
    for frame in data.get("iframes") or []:
        if frame.get("visible") and not frame.get("title"):
            findings.append(("high", "iframe has no title", short(frame.get("src"))))
    for sec in (data.get("sections") or [])[:limit]:
        if sec.get("tag") in ("section", "article") or sec.get("role") == "region":
            if not sec.get("name") and not sec.get("heading"):
                findings.append(("low", "section has no heading or name", "%s [%dx%d]" % (sec.get("tag"), sec.get("w", 0), sec.get("h", 0))))
    return findings


def probe_keyboard(page, limit=KEY_TABS):
    rows = []
    seen = set()
    for step in range(1, limit + 1):
        page.keyboard.press("Tab")
        page.wait_for_timeout(40)
        row = page.evaluate(KEY_JS)
        sig = (row.get("tag"), row.get("name"), row.get("x"), row.get("y"),
               row.get("w"), row.get("h"), row.get("id"), row.get("cls"))
        row["step"] = step
        if sig in seen:
            row["cycle"] = True
            rows.append(row)
            break
        seen.add(sig)
        rows.append(row)
        if row.get("tag") == "body" and step > 1:
            break
    return rows


def analyze_keyboard(rows):
    findings = []
    for row in rows:
        step = row.get("step")
        if row.get("tag") == "body":
            if step == 1:
                findings.append(("medium", "no focusable content", "Tab 1"))
            continue
        label = "%s %s [%dx%d]" % (row.get("tag"), short(row.get("name") or "(unnamed)"),
                                  row.get("w", 0), row.get("h", 0))
        if not row.get("name"):
            findings.append(("high", "focused control has no accessible name", "Tab %s %s" % (step, label)))
        try:
            tabindex = int(row.get("tabindex"))
        except Exception:
            tabindex = 0
        if tabindex > 0:
            findings.append(("medium", "positive tabindex", "Tab %s %s" % (step, label)))
        if not row.get("focus_visible"):
            findings.append(("medium", "keyboard focus is not :focus-visible", "Tab %s %s" % (step, label)))
        if row.get("cycle"):
            findings.append(("medium", "focus cycle repeats before covering the page", "Tab %s %s" % (step, label)))
    return findings


def render_human(data, findings, limit=80):
    lines = []
    counts = {k: len(data.get(k) or []) for k in ("headings", "landmarks", "sections", "controls", "images", "iframes")}
    lines.append("view: %s  url: %s" % (data.get("title"), data.get("url")))
    lines.append("viewport: %sx%s  components: %s" % (
        (data.get("viewport") or {}).get("w"), (data.get("viewport") or {}).get("h"),
        " ".join("%s=%s" % (k, v) for k, v in counts.items())))
    lines.append("")
    lines.append("-- headings --")
    for h in data.get("headings") or []:
        lines.append("  h%s  %s  [%dx%d]" % (h.get("level"), short(h.get("name")), h.get("w", 0), h.get("h", 0)))
    lines.append("-- landmarks --")
    for l in data.get("landmarks") or []:
        lines.append("  %-10s %-12s %s" % (l.get("tag"), l.get("role"), short(l.get("name") or "(unnamed)")))
    lines.append("-- sections --")
    for s in (data.get("sections") or [])[:limit]:
        lines.append("  %-8s %-12s %s  [%dx%d]" % (s.get("tag"), s.get("role"), short(s.get("name") or "(unnamed)"), s.get("w", 0), s.get("h", 0)))
    lines.append("-- controls --")
    for c in (data.get("controls") or []):
        if not c.get("visible"):
            continue
        if len([x for x in lines if x.startswith("  ctl ")]) >= limit:
            break
        state = "disabled" if c.get("disabled") else "enabled"
        lines.append("  ctl %-8s %-12s %-40s [%dx%d] %s" % (
            c.get("tag"), c.get("role"), short(c.get("name") or "(unnamed)"), c.get("w", 0), c.get("h", 0), state))
    if data.get("images"):
        lines.append("-- images --")
        for i in data.get("images") or []:
            lines.append("  %-5s alt=%-20s [%dx%d]" % (i.get("tag"), short(i.get("alt") or "(none)", 20), i.get("w", 0), i.get("h", 0)))
    if data.get("iframes"):
        lines.append("-- iframes --")
        for f in data.get("iframes") or []:
            lines.append("  title=%-20s src=%s" % (short(f.get("title") or "(none)", 20), short(f.get("src"), 80)))
    if data.get("keyboard"):
        lines.append("-- keyboard focus order --")
        for row in data.get("keyboard") or []:
            lines.append("  Tab %-2s %-8s %-12s %-40s [%dx%d] visible=%s focus-visible=%s" % (
                row.get("step"), row.get("tag"), row.get("role"), short(row.get("name") or "(unnamed)"),
                row.get("w", 0), row.get("h", 0), row.get("visible"), row.get("focus_visible")))
    lines.append("")
    lines.append("-- findings --")
    if not findings:
        lines.append("  none")
    for sev, check, detail in findings:
        lines.append("  [%s] %s: %s" % (sev.upper(), check, detail))
    lines.append("summary: components=%d findings=%d" % (sum(counts.values()), len(findings)))
    return "\n".join(lines)


def self_test():
    failures = 0

    def case(name, ok):
        nonlocal failures
        print(("PASS " if ok else "FAIL ") + name)
        failures += 0 if ok else 1

    data = {
        "headings": [{"level": 1, "name": "Title", "visible": True, "w": 100, "h": 20},
                     {"level": 3, "name": "Jump", "visible": True, "w": 100, "h": 20}],
        "landmarks": [{"tag": "main", "role": "main", "visible": True}],
        "sections": [{"tag": "section", "role": "section", "name": "", "heading": "", "visible": True, "w": 10, "h": 10}],
        "controls": [
            {"tag": "button", "role": "button", "name": "Save", "visible": True, "w": 44, "h": 44},
            {"tag": "button", "role": "button", "name": "", "visible": True, "w": 44, "h": 44},
            {"tag": "button", "role": "button", "name": "Tiny", "visible": True, "w": 20, "h": 20},
            {"tag": "a", "role": "link", "name": "Inline", "visible": True, "w": 10, "h": 10, "inline_prose": True},
            {"tag": "div", "role": "button", "name": "Status chip", "visible": True, "w": 10, "h": 10, "chip": True},
            {"tag": "g", "role": "button", "name": "svg node", "visible": True, "w": 5, "h": 5, "svg": True},
        ],
        "images": [{"tag": "img", "has_alt": False, "alt": "", "visible": True}],
        "iframes": [{"title": "", "src": "https://x", "visible": True}],
    }
    findings = analyze(data)
    checks = [f[1] for f in findings]
    case("unnamed control", "control has no accessible name" in checks)
    case("tiny target", "tap target <24px" in checks)
    case("inline prose exempt", sum(1 for f in findings if "Inline" in f[2]) == 0)
    case("heading jump", "heading level jump" in checks)
    case("missing alt", "image has no alt attribute" in checks)
    case("missing iframe title", "iframe has no title" in checks)
    case("unnamed section", "section has no heading or name" in checks)
    case("chip exempt from tap target",
         not any("Status chip" in f[2] for f in findings))
    case("svg exempt from tap target", not any("svg node" in f[2] for f in findings))
    good = dict(data)
    good["controls"] = [data["controls"][0]]
    good["headings"] = [data["headings"][0]]
    good["images"] = []
    good["iframes"] = []
    good["sections"] = []
    case("clean fixture has no findings", analyze(good) == [])
    kb = [
        {"step": 1, "tag": "button", "name": "Ok", "tabindex": None, "focus_visible": True,
         "outline": "solid 2px", "box_shadow": "none", "w": 44, "h": 44},
        {"step": 2, "tag": "input", "name": "", "tabindex": "3", "focus_visible": False,
         "outline": "none 0px", "box_shadow": "none", "w": 100, "h": 40},
        {"step": 3, "tag": "body", "name": "", "tabindex": None, "focus_visible": False,
         "outline": "", "box_shadow": "", "w": 0, "h": 0},
    ]
    kchecks = [f[1] for f in analyze_keyboard(kb)]
    case("keyboard unnamed focus", "focused control has no accessible name" in kchecks)
    case("keyboard positive tabindex", "positive tabindex" in kchecks)
    case("keyboard focus visibility", "keyboard focus is not :focus-visible" in kchecks)
    case("keyboard end is not a finding", "focus leaves the app" not in kchecks)
    empty = [{"step": 1, "tag": "body", "name": "", "focus_visible": False}]
    case("keyboard no focusable content",
         "no focusable content" in [f[1] for f in analyze_keyboard(empty)])
    print("audit-view-components: self-test %s" % ("PASS" if failures == 0 else "FAIL %d" % failures))
    return 0 if failures == 0 else 1


def collect_view(context, base, view, a, width, height):
    page = context.new_page()
    errors = []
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

    def on_pageerror(e):
        if view == "n8n-editor" and "Unauthorized" in str(e):
            return
        errors.append(str(e))

    page.on("request", on_request)
    page.on("requestfinished", on_done)
    page.on("requestfailed", on_done)
    page.on("pageerror", on_pageerror)
    page.set_default_navigation_timeout(60000)
    page.set_default_timeout(30000)
    url = base.rstrip("/") + "/app/#" + view
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.locator("h1,h2,h3,h4,h5,h6").first.wait_for(timeout=30000)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if not pending and time.monotonic() - last_net[0] >= 0.35:
                break
            page.wait_for_timeout(100)
        page.wait_for_timeout(1400)
        if a.shot:
            shot = shot_path(a, view)
            if shot:
                os.makedirs(os.path.dirname(shot) or ".", exist_ok=True)
                page.screenshot(path=shot, full_page=True)
        data = page.evaluate(JS)
        if a.keyboard:
            data["keyboard"] = probe_keyboard(page)
        data["page_errors"] = errors
        return data
    except Exception as exc:
        return {"url": url, "title": "load failed",
                "viewport": {"w": width, "h": height},
                "headings": [], "landmarks": [], "sections": [], "controls": [],
                "images": [], "iframes": [], "keyboard": [],
                "page_errors": ["exception: " + short(str(exc))]}
    finally:
        page.close()


def shot_path(a, view):
    if not a.shot:
        return None
    if a.shot.endswith(".png"):
        return a.shot
    return os.path.join(a.shot, view + ".png")


def main(argv=None):
    ap = argparse.ArgumentParser(description="per-component UX inventory for /app views")
    ap.add_argument("--base", default=os.environ.get("APP_BASE", "https://127.0.0.1:5099"))
    ap.add_argument("--user", default=os.environ.get("APP_USER", "opencode"))
    ap.add_argument("--password", default=os.environ.get("OPENCODE_SERVER_PASSWORD", ""))
    ap.add_argument("--view", default="",
                    help="comma-separated view ids (default: all app views)")
    ap.add_argument("--viewport", choices=tuple(VIEWPORTS), default="desktop")
    ap.add_argument("--limit", type=int, default=80)
    ap.add_argument("--keyboard", action="store_true", help="probe the Tab focus order")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--shot", default="", help="screenshot path (.png) or directory")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.limit < 1:
        print("FAIL: --limit must be >= 1", file=sys.stderr)
        return 2
    if not a.password:
        print("FAIL: OPENCODE_SERVER_PASSWORD is not set", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        print("FAIL: Playwright is not installed (%s)" % exc, file=sys.stderr)
        print("  run: bash scripts/app-ux-audit.sh --inventory", file=sys.stderr)
        return 2
    views = [v.strip() for v in a.view.split(",") if v.strip()] or VIEWS
    creds = {"username": a.user, "password": a.password}
    data_all = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            width, height = VIEWPORTS[a.viewport]
            context = browser.new_context(ignore_https_errors=True, http_credentials=creds,
                                          viewport={"width": width, "height": height},
                                          reduced_motion="reduce")
            try:
                for view in views:
                    data_all[view] = collect_view(context, a.base, view, a, width, height)
            finally:
                context.close()
        finally:
            browser.close()
    findings = []
    per_view = {}
    for view in views:
        data = data_all[view]
        vf = analyze(data, a.limit) + analyze_keyboard(data.get("keyboard") or [])
        for err in data.get("page_errors") or []:
            vf.append(("high", "page error", short(err)))
        per_view[view] = vf
        findings += vf
    if a.json:
        if len(views) == 1:
            data = data_all[views[0]]
            out = {"view": views[0], "limit": a.limit,
                   "findings": [{"sev": s, "check": c, "detail": d} for s, c, d in findings],
                   "components": {
                       "headings": data.get("headings", [])[:a.limit],
                       "landmarks": data.get("landmarks", [])[:a.limit],
                       "sections": data.get("sections", [])[:a.limit],
                       "controls": data.get("controls", [])[:a.limit],
                       "keyboard": data.get("keyboard", [])[:a.limit],
                       "images": data.get("images", [])[:a.limit],
                       "iframes": data.get("iframes", [])[:a.limit],
                       "page_errors": data.get("page_errors", []),
                       "viewport": data.get("viewport", {}),
                       "url": data.get("url", ""),
                       "title": data.get("title", ""),
                   }}
        else:
            out = {"views": [], "findings": [{"sev": s, "check": c, "detail": d} for s, c, d in findings]}
            for view in views:
                data = data_all[view]
                out["views"].append({
                    "view": view,
                    "limit": a.limit,
                    "findings": [{"sev": s, "check": c, "detail": d} for s, c, d in per_view[view]],
                    "components": {
                        "headings": data.get("headings", [])[:a.limit],
                        "landmarks": data.get("landmarks", [])[:a.limit],
                        "sections": data.get("sections", [])[:a.limit],
                        "controls": data.get("controls", [])[:a.limit],
                        "keyboard": data.get("keyboard", [])[:a.limit],
                        "images": data.get("images", [])[:a.limit],
                        "iframes": data.get("iframes", [])[:a.limit],
                        "page_errors": data.get("page_errors", []),
                        "viewport": data.get("viewport", {}),
                        "url": data.get("url", ""),
                        "title": data.get("title", ""),
                    },
                })
        print(json.dumps(out, indent=1, sort_keys=True))
    else:
        for view in views:
            print(render_human(data_all[view], per_view[view], a.limit))
        if len(views) > 1:
            print("views: %d" % len(views))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
