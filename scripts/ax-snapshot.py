#!/usr/bin/env python3
"""ax-snapshot.py - read-only accessibility-tree snapshot for UX evidence.

Web UX is covered by Playwright and the Chrome DevTools Protocol. Native
windows, dialogs, and the terminal user interface have no equivalent. This
prints the Assistive Technology Service Provider Interface (AT-SPI) tree:
roles, names, bounds, states, and available actions. It never synthesizes
input, and it redacts text-bearing roles (name and text become length plus a
SHA-256 prefix).

Usage:
  ./scripts/ax-snapshot.py --list-apps
  ./scripts/ax-snapshot.py --app Chrome --max-depth 4
  ./scripts/ax-snapshot.py --json --limit 200
  ./scripts/ax-snapshot.py --self-test

Exit 0 ok, 1 no matching application, 2 runtime or usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys

REDACT_ROLE_PARTS = ("text", "entry", "password", "terminal", "document")
STATE_NAMES = ("showing", "visible", "enabled", "sensitive", "focusable", "focused")


def digest(value: str) -> str:
    raw = str(value or "").encode("utf-8", "replace")
    return "len=%d sha256=%s" % (len(raw), hashlib.sha256(raw).hexdigest()[:16])


def call(obj, method: str, default=None, *args):
    fn = getattr(obj, method, None)
    if not callable(fn):
        return default
    try:
        return fn(*args)
    except Exception:
        return default


def role_of(obj) -> str:
    return str(call(obj, "getRoleName", "?") or "?")


def name_of(obj) -> str:
    return str(getattr(obj, "name", "") or "")


def extents_of(obj) -> str:
    component = call(obj, "queryComponent", None)
    value = call(component, "getExtents", None, 0) if component is not None else None
    if value is None:
        value = call(obj, "getExtents", None, 0)
    if isinstance(value, (tuple, list)) and len(value) == 4:
        try:
            return "bounds=%d,%d,%d,%d" % tuple(int(x) for x in value)
        except Exception:
            return "bounds=?"
    return "bounds=?"


def actions_of(obj) -> int:
    action = call(obj, "queryAction", None)
    if action is None:
        return 0
    try:
        return int(getattr(action, "nActions", 0) or 0)
    except Exception:
        return 0


def state_flags(obj, tokens: dict) -> list:
    state = call(obj, "getState", None)
    contains = getattr(state, "contains", None)
    if not callable(contains):
        return []
    out = []
    for name in STATE_NAMES:
        token = tokens.get(name)
        if token is None:
            continue
        try:
            if contains(token):
                out.append(name)
        except Exception:
            continue
    return out


def text_meta(obj) -> str:
    text = call(obj, "queryText", None)
    if text is None:
        return ""
    try:
        count = int(getattr(text, "characterCount", 0) or 0)
    except Exception:
        count = 0
    try:
        value = text.getText(0, min(count, 200))
    except Exception:
        value = ""
    return "text[%s]" % digest(value) if value else "text[chars=%d]" % count


def redact_role(role: str) -> bool:
    low = role.lower()
    return any(part in low for part in REDACT_ROLE_PARTS)


def children(obj) -> list:
    out = []
    try:
        count = int(getattr(obj, "childCount", 0) or 0)
    except Exception:
        count = 0
    getter = getattr(obj, "getChildAtIndex", None)
    if callable(getter):
        for i in range(count):
            try:
                out.append(getter(i))
            except Exception:
                continue
        return out
    try:
        return list(obj)
    except Exception:
        return out


def walk(obj, depth: int, max_depth: int, limit: int, tokens: dict, rows: list) -> None:
    if len(rows) >= limit or depth > max_depth:
        return
    role = role_of(obj)
    raw_name = name_of(obj)
    if raw_name and redact_role(role):
        name = "[redacted %s]" % digest(raw_name)
    else:
        name = raw_name.replace("\n", " ")[:120]
    row = {
        "depth": depth,
        "role": role,
        "name": name,
        "extents": extents_of(obj),
        "states": state_flags(obj, tokens),
        "actions": actions_of(obj),
    }
    text = text_meta(obj)
    if text:
        row["text"] = text
    rows.append(row)
    for child in children(obj):
        walk(child, depth + 1, max_depth, limit, tokens, rows)


def render(rows: list, as_json: bool) -> str:
    if as_json:
        return json.dumps({"rows": rows}, indent=1, sort_keys=True)
    lines = []
    for row in rows:
        extra = (" " + row["text"]) if row.get("text") else ""
        lines.append("%s%-14s %-40s %s states=%s actions=%d%s" % (
            "  " * row["depth"], row["role"], row["name"], row["extents"],
            ",".join(row["states"]), row["actions"], extra))
    return "\n".join(lines)


def real_tokens(pyatspi) -> dict:
    return {name: getattr(pyatspi, "STATE_" + name.upper(), None) for name in STATE_NAMES}


def real_main(args) -> int:
    try:
        import pyatspi
    except Exception as exc:
        print("FAIL: pyatspi unavailable: %s" % exc, file=sys.stderr)
        return 2
    try:
        desktop = pyatspi.Registry.getDesktop(0)
    except Exception as exc:
        print("FAIL: cannot reach the AT-SPI desktop: %s" % exc, file=sys.stderr)
        return 2
    tokens = real_tokens(pyatspi)
    apps = []
    for app in children(desktop):
        if args.app and args.app.lower() not in name_of(app).lower():
            continue
        apps.append(app)
    if args.list_apps:
        for app in apps:
            print("%s | %s" % (role_of(app), name_of(app)))
        return 0 if apps else 1
    if not apps:
        print("no matching application", file=sys.stderr)
        return 1
    rows = []
    for app in apps:
        walk(app, 0, args.max_depth, args.limit, tokens, rows)
    print(render(rows, args.json))
    return 0


class FakeState:
    def __init__(self, on):
        self.on = set(on)

    def contains(self, token):
        return token in self.on


class FakeAction:
    def __init__(self, n):
        self.nActions = n


class FakeText:
    def __init__(self, value):
        self.value = value
        self.characterCount = len(value)

    def getText(self, start, end):
        return self.value[start:end]


class FakeNode:
    def __init__(self, name, role, kids=(), states=(), actions=0, text=None):
        self.name = name
        self.role = role
        self.kids = list(kids)
        self.states = states
        self.actions = actions
        self.text = text
        self.childCount = len(self.kids)

    def getRoleName(self):
        return self.role

    def getExtents(self, _coord):
        return (10, 20, 30, 40)

    def getState(self):
        return FakeState(self.states)

    def queryAction(self):
        return FakeAction(self.actions)

    def queryText(self):
        return FakeText(self.text) if self.text is not None else None

    def getChildAtIndex(self, index):
        return self.kids[index]


def self_test() -> int:
    failures = 0

    def case(name: str, ok: bool) -> None:
        nonlocal failures
        print(("PASS " if ok else "FAIL ") + name)
        failures += 0 if ok else 1

    entry = FakeNode("hunter2", "entry text", states=("showing", "enabled"),
                     actions=2, text="hunter2")
    button = FakeNode("Save", "push button", states=("showing", "focusable"), actions=1)
    app = FakeNode("demo", "application", kids=(button, entry), states=("showing",))
    tokens = {name: name for name in STATE_NAMES}
    rows = []
    walk(app, 0, 3, 10, tokens, rows)
    blob = render(rows, True)
    case("walks the tree", len(rows) == 3)
    case("counts actions", rows[1]["actions"] == 1)
    case("redacts text-role name", rows[2]["name"].startswith("[redacted ") and "hunter2" not in blob)
    case("hashes text value", "sha256" in rows[2].get("text", "") and "hunter2" not in blob)
    case("json parses", bool(json.loads(blob).get("rows")))
    case("state flags", "showing" in rows[0]["states"])
    print("ax-snapshot: self-test %s" % ("PASS" if failures == 0 else "FAIL %d" % failures))
    return 0 if failures == 0 else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="read-only AT-SPI accessibility snapshot")
    parser.add_argument("--app", default="", help="case-insensitive application-name filter")
    parser.add_argument("--list-apps", action="store_true", help="list matching applications only")
    parser.add_argument("--max-depth", type=int, default=6, help="tree depth bound (default 6)")
    parser.add_argument("--limit", type=int, default=400, help="node count bound (default 400)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--self-test", action="store_true", help="offline fake-tree test")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.max_depth < 0 or args.limit < 1:
        print("FAIL: --max-depth must be >= 0 and --limit >= 1", file=sys.stderr)
        return 2
    return real_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
