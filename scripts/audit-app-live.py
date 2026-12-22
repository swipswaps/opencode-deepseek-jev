#!/usr/bin/env python3
"""audit-app-live.py — Playwright live audit of every /app component.

Checks every MUI /app view at desktop and mobile widths, measures navigation
latency, DOM size, JS heap, script/layout cost, API traffic, overflow, control
accessibility, console/page errors, and SSE snapshot/delta activity while the
session log is moving. Also measures a cold shell load and a live SSE soak.
The expected unauthenticated n8n editor login (401 from /n8n/rest/), the
documented optional Fedora 45 helper status 503 (/api/f45/status), and inline
links inside prose (WCAG 2.5.8 target-size exception) are handled; the Chrome
channel falls back to Playwright bundled Chromium.

Usage:
  ./scripts/browser-python.sh scripts/audit-app-live.py \
    --base https://127.0.0.1:5099 --password "$OPENCODE_SERVER_PASSWORD" \
    --json-out logs/ux-live-audit.json --shots logs/ux-live-audit

Exit 0 when no hard findings, 1 when findings exist, 2 when Playwright fails.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

VIEWS = [
    {"id": "overview", "heading": "Overview", "markers": ["Project pulse", "Cost", "Real User Monitoring (RUM)"]},
    {"id": "network", "heading": "Network & devices",
     "markers": ["Connection map", "Live network", "Live signal", "Live gateway RTT",
                 "Live throughput", "What the code does with this"]},
    {"id": "system", "heading": "System & applications",
     "markers": ["System & applications", "Log error search & fixes (DuckDB)",
                 "Automated recovery & recurring flags"]},
    {"id": "evidence", "heading": "Incident evidence explorer",
     "markers": ["Incident evidence explorer", "Hardware, settings & service evidence graph"]},
    {"id": "n8n", "heading": "n8n automation",
     "markers": ["n8n automation", "Execution health", "Workflows"]},
    {"id": "n8n-editor", "heading": "n8n editor",
     "markers": ["n8n editor", "Same-origin authenticated proxy", "Open in new tab"]},
    {"id": "activity", "heading": "Activity timeline", "markers": ["Activity timeline"]},
    {"id": "sessions", "heading": "Sessions", "markers": ["Sessions"]},
    {"id": "lineage", "heading": "Failure / win lineage", "markers": ["Failure / win lineage"]},
    {"id": "todos", "heading": "Todos", "markers": ["Todos"]},
    {"id": "usability", "heading": "Usability", "markers": ["Usability", "Automated evidence"]},
    {"id": "settings", "heading": "Settings", "markers": ["Settings", "Keys"]},
]

IGNORE_CONSOLE = (
    "ERR_ABORTED", "/api/stream", "net::ERR_ABORTED",
    "ERR_HTTP2_PROTOCOL_ERROR", "ERR_CONNECTION_REFUSED",
    "ERR_CONNECTION_RESET", "ERR_NETWORK_CHANGED",
    "fetching the script",
)


def ignored_console(msg, n8n_editor=False):
    if msg.type != "error":
        return True
    text = msg.text or ""
    if any(k in text for k in IGNORE_CONSOLE):
        return True
    url = (msg.location or {}).get("url", "")
    if "status of 503" in text and "/api/f45/status" in url:
        return True
    if n8n_editor and "401" in text and "/n8n/rest/" in url:
        return True
    return False


def ignored_pageerror(err, n8n_editor=False):
    return bool(n8n_editor and "Unauthorized" in str(err))

INIT_SSE = """
(() => {
  const Orig = window.EventSource;
  if (!Orig) return;
  const state = { opened: 0, snapshots: 0, deltas: 0, messages: 0, errors: 0, lastEventAt: 0 };
  window.__liveAudit = state;
  class WrappedEventSource extends Orig {
    constructor(url, config) {
      super(url, config);
      state.opened += 1;
      const bump = (kind) => {
        state[kind] += 1;
        state.messages += 1;
        state.lastEventAt = Date.now();
      };
      this.addEventListener("snapshot", () => bump("snapshots"));
      this.addEventListener("delta", () => bump("deltas"));
      this.addEventListener("error", () => { state.errors += 1; });
    }
  }
  window.EventSource = WrappedEventSource;
})();
"""


INIT_RAF = """
(() => {
  const state = { frames: 0, totalMs: 0, maxMs: 0, last: 0 };
  window.__rafStats = state;
  const step = (t) => {
    if (state.last) {
      const dt = t - state.last;
      state.frames += 1;
      state.totalMs += dt;
      if (dt > state.maxMs) state.maxMs = dt;
    }
    state.last = t;
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
})();
"""


def now_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_args():
    ap = argparse.ArgumentParser(description="Playwright live audit for /app components")
    ap.add_argument("--base", default=os.environ.get("APP_BASE", "https://127.0.0.1:5099"))
    ap.add_argument("--user", default=os.environ.get("APP_USER", "opencode"))
    ap.add_argument("--password", default=os.environ.get("OPENCODE_SERVER_PASSWORD", ""))
    ap.add_argument("--views", default="", help="comma-separated view ids (default: all)")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--settle-ms", type=int, default=700)
    ap.add_argument("--observe-ms", type=int, default=2200)
    ap.add_argument("--live-seconds", type=int, default=35)
    ap.add_argument("--perf-gate", action="store_true")
    ap.add_argument("--min-fps", type=float, default=45.0)
    ap.add_argument("--max-heap-growth-mb", type=float, default=64.0)
    ap.add_argument("--max-loaf-ms", type=float, default=500.0)
    ap.add_argument("--timeout", type=int, default=25000)
    ap.add_argument("--shots", default="")
    ap.add_argument("--json-out", default="")
    return ap.parse_args()


def log(msg: str):
    print("[live-audit] " + msg, flush=True)


def cdp_metrics(client):
    try:
        raw = client.send("Performance.getMetrics").get("metrics", [])
    except Exception:
        return {}
    return {m.get("name"): m.get("value") for m in raw if m.get("name")}


def metric_delta(a: dict, b: dict) -> dict:
    keys = (
        "TaskDuration", "ScriptDuration", "LayoutDuration", "RecalcStyleDuration",
        "JSHeapUsedSize", "JSHeapTotalSize", "Nodes", "LayoutCount",
    )
    out = {}
    for key in keys:
        if key in a and key in b:
            val = b[key] - a[key]
            out[key] = round(val, 4) if isinstance(val, float) else val
    return out


def analyze_dom(page, markers: list):
    return page.evaluate("""(markers) => {
      const vis = (el) => {
        if (!el) return false;
        if (el.getAttribute('aria-hidden') === 'true') return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' &&
          s.display !== 'none' && s.opacity !== '0' && s.pointerEvents !== 'none';
      };
      const nm = (el) => (el.getAttribute('aria-label') || el.getAttribute('title') ||
        (el.innerText || '').trim() ||
        (el.labels && el.labels[0] && el.labels[0].innerText) || '').trim();
      const controls = [...document.querySelectorAll('button,a,input,select,textarea')].filter(vis);
      const unnamed = controls.filter((el) => !nm(el))
        .map((el) => el.tagName + ' ' + String(el.className).slice(0, 70));
      const targets = controls.map((el) => {
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        const text = nm(el);
        const parentText = (el.parentElement && el.parentElement.innerText) || '';
        const inlineProse = el.tagName === 'A' && cs.display === 'inline' &&
          parentText.trim().length > text.length + 12;
        return { tag: el.tagName, name: text.slice(0, 48), w: Math.round(r.width),
                 h: Math.round(r.height), inline_prose: inlineProse };
      });
      const actionable = targets.filter((t) => !t.inline_prose);
      const small24 = actionable.filter((t) => t.w < 24 || t.h < 24);
      const small44 = actionable.filter((t) => t.w < 44 || t.h < 44);
      const text = document.body.innerText || '';
      const heads = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(vis)
        .map((el) => ({ tag: el.tagName, text: (el.innerText || '').trim().slice(0, 80) }));
      const updateMatch = text.match(/updated \\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?/);
      return {
        title: document.title,
        h1_count: heads.filter((h) => h.tag === 'H1').length,
        h1_text: heads.filter((h) => h.tag === 'H1').map((h) => h.text),
        heading_count: heads.length,
        missing_markers: markers.filter((m) => !text.includes(m)),
        overflow_px: Math.max(0, Math.round(document.documentElement.scrollWidth - window.innerWidth)),
        dom_nodes: document.querySelectorAll('*').length,
        svg_nodes: document.querySelectorAll('svg *').length,
        canvas_count: document.querySelectorAll('canvas').length,
        controls: controls.length,
        unnamed_controls: unnamed.slice(0, 8),
        unnamed_count: unnamed.length,
        tap_small24_count: small24.length,
        tap_small24_examples: small24.slice(0, 5),
        tap_small44_count: small44.length,
        tap_small44_examples: small44.slice(0, 5),
        skeleton_count: [...document.querySelectorAll('.MuiSkeleton-root')].filter(vis).length,
        body_text_chars: text.length,
        updated_label: updateMatch ? updateMatch[0] : '',
        rum: window.__rum || null,
        sse: window.__liveAudit || null,
        errors_text: (() => {
          const alerts = [...document.querySelectorAll('.MuiAlert-root')].filter(vis)
            .map((el) => el.innerText || '');
          return {
            api: alerts.some((t) => t.includes('Network API error')),
            db: alerts.some((t) => t.includes('syswatch database not available')),
          };
        })(),
      };
    }""", markers)


def resource_summary(page, api_only=False):
    entries = page.evaluate("""() => performance.getEntriesByType('resource').map((e) => ({
      name: e.name, initiator: e.initiatorType, duration_ms: e.duration,
      transfer: e.transferSize, encoded: e.encodedBodySize, decoded: e.decodedBodySize
    }))""")
    grouped = defaultdict(lambda: {"count": 0, "duration_ms": [], "encoded": 0, "decoded": 0, "transfer": 0})
    all_resources = []
    for e in entries:
        path = urlparse(e.get("name", "")).path
        if api_only and not path.startswith("/api/"):
            continue
        all_resources.append({
            "path": path,
            "initiator": e.get("initiator"),
            "duration_ms": round(float(e.get("duration_ms") or 0), 1),
            "transfer": int(e.get("transfer") or 0),
            "encoded": int(e.get("encoded") or 0),
            "decoded": int(e.get("decoded") or 0),
        })
        g = grouped[path]
        g["count"] += 1
        g["duration_ms"].append(round(float(e.get("duration_ms") or 0), 1))
        g["encoded"] += int(e.get("encoded") or 0)
        g["decoded"] += int(e.get("decoded") or 0)
        g["transfer"] += int(e.get("transfer") or 0)
    summary = {}
    for path, g in grouped.items():
        times = g["duration_ms"]
        summary[path] = {
            "count": g["count"],
            "max_ms": max(times) if times else 0,
            "avg_ms": round(sum(times) / len(times), 1) if times else 0,
            "encoded_bytes": g["encoded"],
            "decoded_bytes": g["decoded"],
            "transfer_bytes": g["transfer"],
        }
    return {"resources": all_resources, "by_path": summary}


def cold_load(browser, args, creds):
    ctx = browser.new_context(
        ignore_https_errors=True, http_credentials=creds,
        viewport={"width": 1440, "height": 1000}, reduced_motion="reduce",
    )
    ctx.add_init_script(INIT_SSE)
    page = ctx.new_page()
    errors = []
    responses = []
    page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)) if not ignored_pageerror(e) else None)
    page.on("console", lambda m: errors.append("console: " + m.text) if not ignored_console(m) else None)
    def on_cold_response(r):
        if r.status >= 400:
            responses.append({"path": urlparse(r.url).path, "status": r.status,
                              "encoding": r.headers.get("content-encoding", ""),
                              "cache": r.headers.get("cache-control", "")})

    page.on("response", on_cold_response)
    client = ctx.new_cdp_session(page)
    client.send("Performance.enable")
    t0 = time.monotonic()
    page.goto(args.base.rstrip("/") + "/app/#overview", wait_until="domcontentloaded", timeout=args.timeout)
    page.get_by_role("heading", name="Overview", exact=True).first.wait_for(timeout=args.timeout)
    nav_ms = round((time.monotonic() - t0) * 1000, 1)
    page.wait_for_timeout(args.settle_ms)
    dom = analyze_dom(page, ["Project pulse", "Cost"])
    res = resource_summary(page)
    perf = page.evaluate("""() => {
      const nav = performance.getEntriesByType('navigation')[0];
      const paints = performance.getEntriesByType('paint').map((p) => ({ name: p.name, start: p.startTime }));
      return nav ? {
        ttfb_ms: nav.responseStart, dcl_ms: nav.domContentLoadedEventEnd,
        load_ms: nav.loadEventEnd, transfer: nav.transferSize,
        encoded: nav.encodedBodySize, decoded: nav.decodedBodySize,
        paints,
      } : { paints };
    }""")
    metrics = cdp_metrics(client)
    shot = Path(args.shots) / "cold-overview.png"
    page.screenshot(path=str(shot), full_page=True)
    ctx.close()
    return {
        "nav_to_heading_ms": nav_ms, "timing": perf, "dom": dom,
        "resources": res, "console_errors": errors, "bad_responses": responses,
        "cdp_metrics": {k: round(v, 4) if isinstance(v, float) else v for k, v in metrics.items()
                        if k in ("JSHeapUsedSize", "Nodes", "LayoutCount", "TaskDuration", "ScriptDuration")},
        "shot": str(shot),
    }


def audit_view(browser, args, creds, view, mode, width, height):
    ctx = browser.new_context(
        ignore_https_errors=True, http_credentials=creds,
        viewport={"width": width, "height": height}, reduced_motion="reduce",
    )
    ctx.add_init_script(INIT_SSE)
    page = ctx.new_page()
    page.set_default_timeout(args.timeout)
    page.set_default_navigation_timeout(args.timeout)
    errors = []
    failed_requests = []
    bad_responses = []
    api_status = Counter()
    api_encoding = {}
    n8n_editor = view["id"] == "n8n-editor"
    page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)) if not ignored_pageerror(e, n8n_editor) else None)
    page.on("console", lambda m: errors.append("console: " + m.text) if not ignored_console(m, n8n_editor) else None)

    def on_response(r):
        path = urlparse(r.url).path
        if path.startswith("/api/"):
            api_status[path] += 1
            api_encoding[path] = r.headers.get("content-encoding", "")
        optional_f45_503 = path == "/api/f45/status" and r.status == 503
        if r.status >= 400 and not optional_f45_503 and (path.startswith("/api/") or "/app/assets/" in path):
            bad_responses.append({"path": path, "status": r.status})

    page.on("response", on_response)
    page.on("requestfailed", lambda r: failed_requests.append({
        "path": urlparse(r.url).path, "failure": r.failure or "",
    }) if r.failure and not any(k in (r.failure or "") for k in (
        "ERR_ABORTED", "ERR_HTTP2_PROTOCOL_ERROR", "ERR_NETWORK_CHANGED")) else None)
    client = ctx.new_cdp_session(page)
    client.send("Performance.enable")
    t0 = time.monotonic()
    page.goto(args.base.rstrip("/") + "/app/#" + view["id"], wait_until="domcontentloaded", timeout=args.timeout)
    page.get_by_role("heading", name=view["heading"], exact=True).first.wait_for(timeout=args.timeout)
    nav_ms = round((time.monotonic() - t0) * 1000, 1)
    page.wait_for_timeout(args.settle_ms)
    m0 = cdp_metrics(client)
    dom0 = analyze_dom(page, view["markers"])
    observe = 3200 if view["id"] == "network" else args.observe_ms
    page.wait_for_timeout(observe)
    m1 = cdp_metrics(client)
    dom1 = analyze_dom(page, view["markers"])
    res = resource_summary(page, api_only=True)
    sse_before = dom0.get("sse") or {}
    sse_after = dom1.get("sse") or {}
    sse_delta = {
        k: int(sse_after.get(k, 0) or 0) - int(sse_before.get(k, 0) or 0)
        for k in ("opened", "snapshots", "deltas", "messages", "errors")
    }
    shot = Path(args.shots) / ("%s-%d.png" % (view["id"], width))
    page.screenshot(path=str(shot), full_page=True)
    ctx.close()
    return {
        "view": view["id"], "mode": mode, "width": width, "height": height,
        "nav_ms": nav_ms, "observe_ms": observe,
        "dom": {
            "title": dom1.get("title"), "h1_count": dom1.get("h1_count"),
            "h1_text": dom1.get("h1_text"), "heading_count": dom1.get("heading_count"),
            "missing_markers": dom1.get("missing_markers"),
            "overflow_px": dom1.get("overflow_px"),
            "dom_nodes": dom1.get("dom_nodes"), "svg_nodes": dom1.get("svg_nodes"),
            "canvas_count": dom1.get("canvas_count"),
            "controls": dom1.get("controls"), "unnamed_count": dom1.get("unnamed_count"),
            "unnamed_controls": dom1.get("unnamed_controls"),
            "tap_small24_count": dom1.get("tap_small24_count"),
            "tap_small24_examples": dom1.get("tap_small24_examples"),
            "tap_small44_count": dom1.get("tap_small44_count"),
            "tap_small44_examples": dom1.get("tap_small44_examples"),
            "skeleton_count": dom1.get("skeleton_count"),
            "body_text_chars": dom1.get("body_text_chars"),
            "updated_label_before": dom0.get("updated_label"),
            "updated_label_after": dom1.get("updated_label"),
            "rum": dom1.get("rum"),
            "errors_text": dom1.get("errors_text"),
        },
        "runtime": {
            "heap_delta_bytes": metric_delta(m0, m1).get("JSHeapUsedSize"),
            "nodes_delta": metric_delta(m0, m1).get("Nodes"),
            "task_ms_delta": round(metric_delta(m0, m1).get("TaskDuration", 0) * 1000, 1),
            "script_ms_delta": round(metric_delta(m0, m1).get("ScriptDuration", 0) * 1000, 1),
            "layout_ms_delta": round(metric_delta(m0, m1).get("LayoutDuration", 0) * 1000, 1),
            "recalc_style_ms_delta": round(metric_delta(m0, m1).get("RecalcStyleDuration", 0) * 1000, 1),
            "layout_count_delta": metric_delta(m0, m1).get("LayoutCount"),
        },
        "sse": {"before": sse_before, "after": sse_after, "delta": sse_delta},
        "api": {
            "by_path": res["by_path"],
            "status_counts": dict(api_status),
            "encodings": api_encoding,
        },
        "console_errors": errors,
        "failed_requests": failed_requests,
        "bad_responses": bad_responses,
        "shot": str(shot),
    }


def live_soak(browser, args, creds):
    ctx = browser.new_context(
        ignore_https_errors=True, http_credentials=creds,
        viewport={"width": 1440, "height": 1000}, reduced_motion="reduce",
    )
    ctx.add_init_script(INIT_SSE)
    ctx.add_init_script(INIT_RAF)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)) if not ignored_pageerror(e) else None)
    page.on("console", lambda m: errors.append("console: " + m.text) if not ignored_console(m) else None)
    client = ctx.new_cdp_session(page)
    client.send("Performance.enable")
    page.goto(args.base.rstrip("/") + "/app/#overview", wait_until="domcontentloaded", timeout=args.timeout)
    page.get_by_role("heading", name="Overview", exact=True).first.wait_for(timeout=args.timeout)
    page.wait_for_timeout(1200)
    page.evaluate("() => { if (window.__rum) { window.__rum.loa_f_max_ms = 0; window.__rum.loa_f_count = 0; } }")
    base_dom = analyze_dom(page, ["Project pulse"])
    base_metrics = cdp_metrics(client)
    base_raf = page.evaluate("() => window.__rafStats || null")
    samples = []
    elapsed = 0
    while elapsed < args.live_seconds:
        step = min(5, args.live_seconds - elapsed)
        page.wait_for_timeout(int(step * 1000))
        elapsed += step
        dom = analyze_dom(page, ["Project pulse"])
        metrics = cdp_metrics(client)
        sse = dom.get("sse") or {}
        samples.append({
            "elapsed_s": elapsed,
            "snapshots": sse.get("snapshots"), "deltas": sse.get("deltas"),
            "messages": sse.get("messages"), "sse_errors": sse.get("errors"),
            "updated_label": dom.get("updated_label"),
            "dom_nodes": dom.get("dom_nodes"),
            "heap_bytes": None if not metrics.get("JSHeapUsedSize") else round(metrics["JSHeapUsedSize"]),
        })
        log("soak t=%ss status=messages=%s deltas=%s updated=%s" % (
            elapsed, sse.get("messages"), sse.get("deltas"), dom.get("updated_label")))
    final_dom = analyze_dom(page, ["Project pulse"])
    final_metrics = cdp_metrics(client)
    final_raf = page.evaluate("() => window.__rafStats || null")
    raf_delta = {}
    if base_raf and final_raf:
        frames = max(0, int(final_raf.get("frames", 0)) - int(base_raf.get("frames", 0)))
        total_ms = max(0.0, float(final_raf.get("totalMs", 0)) - float(base_raf.get("totalMs", 0)))
        raf_delta = {
            "frames": frames,
            "total_ms": round(total_ms, 1),
            "fps": round(frames / (total_ms / 1000.0), 1) if total_ms > 0 else None,
            "max_frame_ms": round(float(final_raf.get("maxMs", 0)), 1),
        }
    heap_base = base_metrics.get("JSHeapUsedSize")
    heap_final = final_metrics.get("JSHeapUsedSize")
    heap_growth_mb = round((heap_final - heap_base) / 1048576.0, 2) if heap_base is not None and heap_final is not None else None
    final_rum = final_dom.get("rum") or {}
    ctx.close()
    return {
        "seconds": args.live_seconds,
        "samples": samples,
        "final_sse": final_dom.get("sse"),
        "updated_changed": len({s.get("updated_label") for s in samples}) > 1 or
                           base_dom.get("updated_label") != final_dom.get("updated_label"),
        "console_errors": errors,
        "runtime_delta": metric_delta(base_metrics, final_metrics),
        "raf": raf_delta,
        "heap_growth_mb": heap_growth_mb,
        "loaf_max_ms": final_rum.get("loa_f_max_ms"),
    }


def findings_for(view_result):
    findings = []
    dom = view_result["dom"]
    mode = view_result["mode"]

    def add(sev, check, detail):
        findings.append({"severity": sev, "view": view_result["view"], "mode": mode,
                         "check": check, "detail": detail})

    if dom.get("h1_count") != 1:
        add("medium", "single-h1", "h1_count=%s h1=%s" % (dom.get("h1_count"), dom.get("h1_text")))
    if dom.get("missing_markers"):
        add("medium", "missing-content", "missing markers: %s" % dom.get("missing_markers"))
    if (dom.get("overflow_px") or 0) > 2:
        add("high", "horizontal-overflow", "overflow=%spx" % dom.get("overflow_px"))
    if dom.get("unnamed_count"):
        add("high", "unnamed-controls", "count=%s %s" % (dom.get("unnamed_count"), dom.get("unnamed_controls")))
    if mode == "mobile" and dom.get("tap_small24_count"):
        add("high", "tap-target<24px", "%s control(s): %s" % (
            dom.get("tap_small24_count"), dom.get("tap_small24_examples")))
    if view_result.get("console_errors"):
        add("high", "console-errors", "; ".join(view_result["console_errors"][:3]))
    if view_result.get("failed_requests"):
        add("high", "failed-requests", str(view_result["failed_requests"][:3]))
    if view_result.get("bad_responses"):
        add("high", "http>=400", str(view_result["bad_responses"][:3]))
    if (dom.get("errors_text") or {}).get("api") or (dom.get("errors_text") or {}).get("db"):
        add("high", "visible-error-banner", str(dom.get("errors_text")))
    return findings


def main() -> int:
    args = parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print("FAIL: Playwright missing: %s" % exc, file=sys.stderr)
        return 2
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.shots = args.shots or ("logs/ux-live-audit-" + stamp)
    Path(args.shots).mkdir(parents=True, exist_ok=True)
    creds = {"username": args.user, "password": args.password} if args.password else None
    selected = [v for v in VIEWS if not args.views or v["id"] in set(args.views.split(","))]
    if not selected:
        print("FAIL: unknown --views; choose: %s" % ",".join(v["id"] for v in VIEWS), file=sys.stderr)
        return 2
    report = {
        "generated_at": now_utc(),
        "base": args.base,
        "shots_dir": args.shots,
        "views_requested": [v["id"] for v in selected],
        "cold_load": None,
        "views": [],
        "live_soak": None,
        "findings": [],
    }
    log("start base=%s views=%d shots=%s" % (args.base, len(selected), args.shots))
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=not args.headed)
        except Exception as exc:  # noqa: BLE001
            log("chrome channel unavailable (%s); using bundled Chromium" % str(exc).splitlines()[0])
            try:
                browser = p.chromium.launch(headless=not args.headed)
            except Exception as fallback_exc:  # noqa: BLE001
                print("FAIL: cannot launch Playwright Chromium (%s)" % fallback_exc, file=sys.stderr)
                return 2
        try:
            log("cold-load status=measuring")
            report["cold_load"] = cold_load(browser, args, creds)
            log("cold-load status=done nav_to_heading_ms=%s" % report["cold_load"]["nav_to_heading_ms"])
            for view in selected:
                for width, height, label in ((1440, 1000, "desktop"), (390, 844, "mobile")):
                    log("view=%s mode=%s status=measuring" % (view["id"], label))
                    result = audit_view(browser, args, creds, view, label, width, height)
                    report["views"].append(result)
                    report["findings"].extend(findings_for(result))
                    log("view=%s mode=%s status=done nav_ms=%s overflow=%s dom_nodes=%s findings=%s" % (
                        view["id"], label, result["nav_ms"], result["dom"]["overflow_px"],
                        result["dom"]["dom_nodes"], len(findings_for(result))))
            log("soak status=measuring seconds=%s" % args.live_seconds)
            report["live_soak"] = live_soak(browser, args, creds)
            if args.perf_gate:
                soak = report["live_soak"]
                fps_val = (soak.get("raf") or {}).get("fps")
                heap_val = soak.get("heap_growth_mb")
                loaf_val = soak.get("loaf_max_ms")
                checks = [
                    {"check": "fps", "value": fps_val, "threshold_min": args.min_fps,
                     "ok": fps_val is not None and fps_val >= args.min_fps},
                    {"check": "heap_growth_mb", "value": heap_val, "threshold_max": args.max_heap_growth_mb,
                     "ok": heap_val is not None and heap_val <= args.max_heap_growth_mb},
                    {"check": "loaf_max_ms", "value": loaf_val, "threshold_max": args.max_loaf_ms,
                     "ok": loaf_val is not None and loaf_val <= args.max_loaf_ms},
                ]
                report["perf_gate"] = {"pass": all(c["ok"] for c in checks), "checks": checks}
            log("soak status=done messages=%s deltas=%s updated_changed=%s errors=%s fps=%s heap_growth_mb=%s" % (
                (report["live_soak"].get("final_sse") or {}).get("messages"),
                (report["live_soak"].get("final_sse") or {}).get("deltas"),
                report["live_soak"].get("updated_changed"),
                len(report["live_soak"].get("console_errors") or []),
                (report["live_soak"].get("raf") or {}).get("fps"),
                report["live_soak"].get("heap_growth_mb")))
        finally:
            browser.close()
    perf_gate = report.get("perf_gate")
    report["summary"] = {
        "views_checked": len(report["views"]),
        "findings": len(report["findings"]),
        "hard_findings": len([f for f in report["findings"] if f["severity"] in ("high", "medium")]),
        "console_errors": sum(len(v.get("console_errors") or []) for v in report["views"]),
        "failed_requests": sum(len(v.get("failed_requests") or []) for v in report["views"]),
        "perf_gate": None if not perf_gate else perf_gate.get("pass"),
    }
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"generated_at": report["generated_at"], "summary": report["summary"],
                      "cold_load_ms": report["cold_load"]["nav_to_heading_ms"],
                      "findings": report["findings"],
                      "soak_deltas": (report["live_soak"].get("final_sse") or {}).get("deltas"),
                      "soak_updated_changed": report["live_soak"].get("updated_changed"),
                      "perf_gate": report.get("perf_gate")}, indent=2))
    gate_ok = (not args.perf_gate) or bool((report.get("perf_gate") or {}).get("pass"))
    return 0 if report["summary"]["hard_findings"] == 0 and gate_ok else 1


if __name__ == "__main__":
    sys.exit(main())
