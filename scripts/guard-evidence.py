#!/usr/bin/env python3
"""guard-evidence.py -- turn the :5099 guard API into a reviewable evidence set.

The observability dashboard at :5099 exposes the same guard log the agent sees.
This tool reads that API, counts blocked patterns and 2>/dev/null rewrites, and
writes JSON, Markdown, and an SVG chart. It is read-only and never prints the
server password.

Usage:
  python3 scripts/guard-evidence.py --out-dir docs/evidence
  python3 scripts/guard-evidence.py --url http://127.0.0.1:5099 --limit 10000
"""
from __future__ import annotations

import argparse
import base64
import collections
import datetime as dt
import html
import json
import os
import pathlib
import sys
import urllib.parse
import urllib.request

DEFAULT_URL = os.environ.get("GUARD_EVIDENCE_URL", "http://127.0.0.1:5099")
FIX_REDIRECT = "removed 2>/dev/null (stderr restored)"


def fetch_guard(base: str, limit: int, timeout: float) -> dict:
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    if not password:
        raise SystemExit("OPENCODE_SERVER_PASSWORD is not set; refusing to guess credentials")
    auth = base64.b64encode(f"opencode:{password}".encode()).decode()
    query = urllib.parse.urlencode({"limit": limit})
    request = urllib.request.Request(
        f"{base.rstrip('/')}/api/guard?{query}",
        headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def week_start(day: str) -> str:
    value = dt.date.fromisoformat(day[:10])
    return (value - dt.timedelta(days=value.weekday())).isoformat()


def analyze(payload: dict, source_url: str) -> dict:
    actions = payload.get("actions") or []
    verdicts = collections.Counter(a.get("verdict", "unknown") for a in actions)
    blocks = [a for a in actions if a.get("verdict") == "block"]
    patterns = collections.Counter(
        pattern for action in blocks for pattern in (action.get("patterns") or [])
    )
    fixes = collections.Counter(
        a.get("message", "") for a in actions if a.get("verdict") in ("fix", "fix-advisory")
    )
    weeks = collections.Counter(week_start(a["ts"]) for a in blocks if a.get("ts"))
    block_times = sorted(a["ts"] for a in blocks if a.get("ts"))
    return {
        "source": f"{source_url.rstrip('/')}/api/guard (limit={len(actions)})",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "events": len(actions),
        "verdicts": dict(verdicts),
        "blocks": len(blocks),
        "block_patterns": dict(patterns),
        "redirect_rewrites": fixes.get(FIX_REDIRECT, 0),
        "fix_messages": dict(fixes),
        "blocks_by_week": dict(sorted(weeks.items())),
        "first_block": block_times[0] if block_times else None,
        "last_block": block_times[-1] if block_times else None,
    }


def build_svg(evidence: dict) -> str:
    width, height = 960, 640
    patterns = sorted(evidence["block_patterns"].items(), key=lambda item: (-item[1], item[0]))
    if not patterns:
        patterns = [("none", 0)]
    max_count = max(count for _, count in patterns) or 1
    colors = ["#f97316", "#f59e0b", "#ef4444", "#38bdf8", "#a78bfa"]
    rows = []
    top = 118
    bar_height = 22
    left = 190
    chart_width = 650
    for index, (name, count) in enumerate(patterns):
        y = top + index * 28
        bar_w = max(2, round((count / max_count) * chart_width))
        color = colors[index % len(colors)]
        rows.append(
            f'<text x="18" y="{y + 15}" fill="#c9dde8" font-size="12">{html.escape(name)}</text>'
            f'<rect x="{left}" y="{y}" width="{bar_w}" height="{bar_height}" rx="3" fill="{color}"/>'
            f'<text x="{left + bar_w + 8}" y="{y + 15}" fill="#e2f4ff" font-size="12">{count}</text>'
        )

    weeks = list(evidence["blocks_by_week"].items())
    if not weeks:
        weeks = [("2026-01-01", 0)]
    max_week = max(count for _, count in weeks) or 1
    timeline_top = 500
    timeline_h = 78
    gap = 8
    bar_w = max(18, (width - 80) // max(1, len(weeks)) - gap)
    timeline = []
    for index, (week, count) in enumerate(weeks):
        x = 40 + index * (bar_w + gap)
        h = max(2, round((count / max_week) * timeline_h))
        y = timeline_top + timeline_h - h
        timeline.append(
            f'<rect x="{x}" y="{y}" width="{bar_w}" height="{h}" rx="2" fill="#38bdf8"/>'
            f'<text x="{x + bar_w / 2}" y="{timeline_top + timeline_h + 14}" '
            f'fill="#94c3df" font-size="9" text-anchor="middle">{html.escape(week[5:])}</text>'
            f'<text x="{x + bar_w / 2}" y="{y - 5}" fill="#e2f4ff" font-size="10" '
            f'text-anchor="middle">{count}</text>'
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect width="100%" height="100%" fill="#08131c"/>
  <text x="18" y="34" fill="#e2f4ff" font-size="22" font-weight="700">Blacklist-guard blocks</text>
  <text x="18" y="56" fill="#94c3df" font-size="12">Source: {html.escape(evidence["source"])} · generated {html.escape(evidence["generated_at"])}</text>
  <text x="18" y="78" fill="#c9dde8" font-size="13">Events {evidence["events"]} · blocks {evidence["blocks"]} · 2&gt;/dev/null rewrites {evidence["redirect_rewrites"]}</text>
  <text x="18" y="100" fill="#94c3df" font-size="11">First block {html.escape(str(evidence["first_block"]))} · last block {html.escape(str(evidence["last_block"]))}</text>
  <text x="18" y="500" fill="#e2f4ff" font-size="14" font-weight="600">Blocks by week · persistence, not a one-off mistake</text>
  {''.join(rows)}
  {''.join(timeline)}
  <text x="{width - 18}" y="{height - 12}" fill="#5e8fa8" font-size="10" text-anchor="end">read-only :5099 /api/guard · same data the dashboard shows</text>
</svg>
'''


def build_markdown(evidence: dict, svg_name: str) -> str:
    patterns = sorted(evidence["block_patterns"].items(), key=lambda item: (-item[1], item[0]))
    lines = [
        "# Guard evidence",
        "",
        f"Source: `{evidence['source']}` · generated `{evidence['generated_at']}`.",
        "",
        f"![Blacklist-guard blocks]({svg_name})",
        "",
        "| Blocked pattern | Count |",
        "|---|---:|",
    ]
    for name, count in patterns:
        lines.append(f"| `{name}` | {count} |")
    lines.extend([
        "",
        f"`2>/dev/null` removals (rewritten, not blocked): **{evidence['redirect_rewrites']}**.",
        "",
        f"Blocks by week: `{json.dumps(evidence['blocks_by_week'], sort_keys=True)}`.",
        "",
        "This is evidence of a repeated compliance-failure class, not a single bad command.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--out-dir", default=str(pathlib.Path(__file__).resolve().parent.parent / "docs" / "evidence"))
    args = parser.parse_args()

    payload = fetch_guard(args.url, args.limit, args.timeout)
    evidence = analyze(payload, args.url)
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "guard-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
    (out_dir / "guard-evidence.svg").write_text(build_svg(evidence))
    (out_dir / "guard-evidence.md").write_text(build_markdown(evidence, "guard-evidence.svg"))
    print(f"wrote {out_dir}/guard-evidence.json")
    print(f"wrote {out_dir}/guard-evidence.svg")
    print(f"wrote {out_dir}/guard-evidence.md")
    print(f"blocks={evidence['blocks']} sed={evidence['block_patterns'].get('sed', 0)} "
          f"redirect_rewrites={evidence['redirect_rewrites']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
