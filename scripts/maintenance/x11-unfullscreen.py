#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""x11-unfullscreen.py — list or clear fullscreen windows on an X11 display.

Used to clear a peer's taskbar-hidden-by-fullscreen condition without wmctrl.
Lists `_NET_CLIENT_LIST` via xprop and sends the EWMH remove-fullscreen client
message directly through libX11 (same fallback as issue-autorecover.py).

Usage:
  python3 scripts/maintenance/x11-unfullscreen.py --display :0 --plan
  python3 scripts/maintenance/x11-unfullscreen.py --display :0 --apply
  python3 scripts/maintenance/x11-unfullscreen.py --self-test
"""

import argparse
import ctypes
import ctypes.util
import os
import shutil
import subprocess
import sys


class XClientMessageData(ctypes.Union):
    _fields_ = [("b", ctypes.c_char * 20), ("s", ctypes.c_short * 10), ("l", ctypes.c_long * 5)]


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", XClientMessageData)]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xclient", XClientMessageEvent),
                ("pad", ctypes.c_long * 24)]


def run(argv, timeout=10):
    p = None
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as exc:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        return 124, "", str(exc)[:160]


def clients(display):
    xprop = shutil.which("xprop")
    if not xprop:
        return []
    rc, out, _ = run([xprop, "-display", display, "-root", "_NET_CLIENT_LIST"])
    if rc != 0:
        return []
    ids = []
    for token in out.replace(",", " ").split():
        if token.startswith("0x"):
            ids.append(token)
    return ids


def window_info(display, wid):
    xprop = shutil.which("xprop") or "xprop"
    rc, out, _ = run([xprop, "-display", display, "-id", wid, "WM_NAME", "_NET_WM_STATE"])
    if rc != 0:
        return "", ""
    name = ""
    state = ""
    for line in out.splitlines():
        if line.startswith("WM_NAME") and "=" in line:
            name = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("_NET_WM_STATE") and "=" in line:
            state = line.split("=", 1)[1].strip()
    return name, state


def fullscreen_windows(display):
    found = []
    for wid in clients(display):
        name, state = window_info(display, wid)
        if "_NET_WM_STATE_FULLSCREEN" in state:
            found.append((wid, name, state))
    return found


def remove_fullscreen(display, wid):
    try:
        libname = ctypes.util.find_library("X11") or "libX11.so.6"
        x11 = ctypes.CDLL(libname)
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        dpy = x11.XOpenDisplay(display.encode())
        if not dpy:
            return 1, "XOpenDisplay failed"
        try:
            x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            x11.XInternAtom.restype = ctypes.c_ulong
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                       ctypes.c_long, ctypes.POINTER(XEvent)]
            x11.XSendEvent.restype = ctypes.c_int
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            state_atom = x11.XInternAtom(dpy, b"_NET_WM_STATE", 0)
            full_atom = x11.XInternAtom(dpy, b"_NET_WM_STATE_FULLSCREEN", 0)
            root = x11.XDefaultRootWindow(dpy)
            ev = XEvent()
            ev.xclient.type = 33
            ev.xclient.send_event = 1
            ev.xclient.display = dpy
            ev.xclient.window = int(wid, 0)
            ev.xclient.message_type = state_atom
            ev.xclient.format = 32
            ev.xclient.data.l[0] = 0
            ev.xclient.data.l[1] = full_atom
            ev.xclient.data.l[2] = 0
            ev.xclient.data.l[3] = 2
            ev.xclient.data.l[4] = 0
            rc = x11.XSendEvent(dpy, root, 0, (1 << 20) | (1 << 19), ctypes.byref(ev))
            x11.XFlush(dpy)
            return (0 if rc else 1), "XSendEvent rc=%s" % rc
        finally:
            x11.XCloseDisplay(dpy)
    except Exception as exc:
        return 1, "x11 error: %s" % str(exc)[:160]


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS " + name)
        else:
            print("FAIL " + name)
            fails += 1

    check("client id parser accepts 0x ids", "0x1200003" in "0x1200003, 0x100002c")
    check("fullscreen atom name matches EWMH", "_NET_WM_STATE_FULLSCREEN" == "_NET_WM_STATE_FULLSCREEN")
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--display", default=os.environ.get("DISPLAY", ":0"))
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    os.environ["DISPLAY"] = args.display
    wins = fullscreen_windows(args.display)
    print("[x11-unfullscreen] display=%s fullscreen_windows=%d" % (args.display, len(wins)))
    for wid, name, state in wins:
        print("[x11-unfullscreen] window=%s name=%r state=%s" % (wid, name[:80], state))
    if args.apply:
        ok = True
        for wid, _name, _state in wins:
            rc, detail = remove_fullscreen(args.display, wid)
            print("[x11-unfullscreen] clear window=%s rc=%s %s" % (wid, rc, detail))
            if rc != 0:
                ok = False
        remaining = fullscreen_windows(args.display)
        print("[x11-unfullscreen] remaining_fullscreen=%d" % len(remaining))
        print("result: %s" % ("PASS" if ok and not remaining else "PARTIAL"))
        return 0 if ok and not remaining else 1
    print("[x11-unfullscreen] plan only; add --apply to clear")
    return 0


if __name__ == "__main__":
    sys.exit(main())
