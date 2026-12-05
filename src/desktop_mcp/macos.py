"""Thin wrappers over macOS APIs: apps, windows, accessibility tree, screen capture, input events.

No policy lives here; server.py calls guard.py before anything in this module that acts.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import Quartz
from AppKit import NSRunningApplication, NSWorkspace
from CoreFoundation import CFEqual
from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyAttributeValue,
    AXUIElementCopyElementAtPosition,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementGetPid,
    AXUIElementPerformAction,
    AXValueGetValue,
)

try:
    from ApplicationServices import kAXValueCGPointType, kAXValueCGSizeType
except ImportError:  # older pyobjc names
    kAXValueCGPointType, kAXValueCGSizeType = 1, 2

from .guard import normalize_name
from .pacing import keystroke_delay

AX_OK = 0

# ---------------------------------------------------------------- permissions


def accessibility_trusted() -> bool:
    return bool(AXIsProcessTrusted())


def screen_recording_allowed() -> bool | None:
    fn = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
    return bool(fn()) if fn else None


# ---------------------------------------------------------------- apps


def bundle_id_for_pid(pid: int) -> str | None:
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return app.bundleIdentifier() if app else None


def pid_for_bundle(bundle_id: str) -> int | None:
    for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id):
        if not app.isTerminated():
            return int(app.processIdentifier())
    return None


def frontmost_pid() -> int | None:
    # The system-wide AX element is always current; NSWorkspace can be stale without a run loop.
    err, app_el = AXUIElementCopyAttributeValue(
        AXUIElementCreateSystemWide(), "AXFocusedApplication", None
    )
    if err == AX_OK and app_el is not None:
        err, pid = AXUIElementGetPid(app_el, None)
        if err == AX_OK:
            return int(pid)
    # The system-wide query can fail (kAXErrorCannotComplete), and NSWorkspace goes stale in a
    # long-running process without a run loop. LaunchServices' `lsappinfo` is always current.
    pid = _lsappinfo_front_pid()
    if pid is not None:
        return pid
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(app.processIdentifier()) if app else None


def _lsappinfo_front_pid() -> int | None:
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                             timeout=2).stdout.strip()
        if not asn or asn == "[ NULL ]":
            return None
        out = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True,
                             text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"?pid"?\s*=\s*(\d+)', out)
    return int(m.group(1)) if m else None


def frontmost_bundle_id() -> str | None:
    pid = frontmost_pid()
    return bundle_id_for_pid(pid) if pid is not None else None


def activate(bundle_id: str, timeout: float = 6.0) -> bool:
    """Launch or bring the app forward; True once it is frontmost. macOS can ignore a single
    activation request (focus-stealing protection), so escalate: LaunchServices, then
    NSRunningApplication, then AppleScript's `activate`."""

    def native() -> None:
        for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id):
            app.unhide()
            app.activateWithOptions_(1 | 2)  # all windows | ignoring other apps (pre-14 flag; harmless)

    def applescript() -> None:
        subprocess.run(["osascript", "-e", f'tell application id "{bundle_id}" to activate'],
                       check=False, capture_output=True, timeout=10)

    attempts = [lambda: subprocess.run(["open", "-b", bundle_id], check=False, capture_output=True),
                native, applescript]
    deadline = time.monotonic() + timeout
    step_wait = max(timeout / len(attempts), 1.0)
    for attempt in attempts:
        attempt()
        until = min(deadline, time.monotonic() + step_wait)
        while time.monotonic() < until:
            if frontmost_bundle_id() == bundle_id:
                time.sleep(0.15)  # let the window settle before input
                return True
            time.sleep(0.1)
    # The last request (AppleScript) can land just after the deadline; give it a moment.
    grace = time.monotonic() + 1.5
    while time.monotonic() < grace:
        if frontmost_bundle_id() == bundle_id:
            time.sleep(0.15)
            return True
        time.sleep(0.1)
    return False


def windowed_apps() -> list[dict[str, Any]]:
    """Apps that currently have an on-screen window, front to back."""
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    seen: dict[int, dict[str, Any]] = {}
    for w in infos or []:
        if w.get(Quartz.kCGWindowLayer) != 0:
            continue
        pid = int(w.get(Quartz.kCGWindowOwnerPID))
        if pid not in seen:
            seen[pid] = {
                "pid": pid,
                "name": w.get(Quartz.kCGWindowOwnerName),
                "bundle_id": bundle_id_for_pid(pid),
            }
    return list(seen.values())


# ---------------------------------------------------------------- windows & capture


@dataclass
class Window:
    id: int
    x: float
    y: float
    w: float
    h: float
    title: str | None


def main_window(pid: int) -> Window | None:
    """The app's front-most normal on-screen window (global top-left-origin points)."""
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    for w in infos or []:
        if int(w.get(Quartz.kCGWindowOwnerPID, -1)) != pid or w.get(Quartz.kCGWindowLayer) != 0:
            continue
        b = w.get(Quartz.kCGWindowBounds)
        if b["Width"] < 80 or b["Height"] < 80:
            continue
        return Window(
            id=int(w[Quartz.kCGWindowNumber]),
            x=float(b["X"]),
            y=float(b["Y"]),
            w=float(b["Width"]),
            h=float(b["Height"]),
            title=w.get(Quartz.kCGWindowName),
        )
    return None


def capture_window(window_id: int) -> bytes:
    """PNG of one window only (not the whole screen), without its shadow."""
    fd, path = tempfile.mkstemp(suffix=".png", prefix="desktop-mcp-")
    os.close(fd)
    try:
        proc = subprocess.run(
            ["screencapture", "-x", "-o", "-l", str(window_id), path],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0 or os.path.getsize(path) == 0:
            raise RuntimeError(
                "screencapture failed; grant Screen Recording to the app running Claude Code. "
                + proc.stderr.strip()
            )
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


# ---------------------------------------------------------------- accessibility tree


def ax_attr(el: Any, name: str) -> Any:
    err, value = AXUIElementCopyAttributeValue(el, name, None)
    return value if err == AX_OK else None


def ax_pid(el: Any) -> int | None:
    err, pid = AXUIElementGetPid(el, None)
    return int(pid) if err == AX_OK else None


def ax_frame(el: Any) -> tuple[float, float, float, float] | None:
    pos, size = ax_attr(el, "AXPosition"), ax_attr(el, "AXSize")
    if pos is None or size is None:
        return None
    ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
    ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    if not (ok1 and ok2):
        return None
    return (float(p.x), float(p.y), float(s.width), float(s.height))


def _text(v: Any, limit: int = 4000) -> str | None:
    # Keep labels whole: parsing and send verification need the full text. ui_tree shortens for display.
    if v is None:
        return None
    if not isinstance(v, str):
        try:
            v = str(v) if isinstance(v, (int, float)) else None
        except Exception:
            v = None
    if not v:
        return None
    v = " ".join(v.split())
    return v if len(v) <= limit else v[: limit - 1] + "…"


def element_label(el: Any) -> str:
    parts = [
        _text(ax_attr(el, a))
        for a in ("AXTitle", "AXDescription", "AXValue", "AXHelp", "AXPlaceholderValue")
    ]
    return " | ".join(p for p in parts if p)


@dataclass
class Node:
    ref: str
    depth: int
    role: str
    label: str
    frame: tuple[float, float, float, float] | None
    focused: bool
    enabled: bool
    element: Any


INTERACTIVE_ROLES = {
    "AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXCheckBox", "AXRadioButton",
    "AXPopUpButton", "AXMenuButton", "AXComboBox", "AXMenuItem", "AXLink", "AXCell", "AXRow",
    "AXTab", "AXSlider", "AXDisclosureTriangle", "AXIncrementor",
}


def focused_window_element(pid: int) -> Any:
    app = AXUIElementCreateApplication(pid)
    win = ax_attr(app, "AXFocusedWindow") or ax_attr(app, "AXMainWindow")
    if win is None:
        wins = ax_attr(app, "AXWindows") or []
        win = wins[0] if wins else None
    return win


def walk_tree(pid: int, max_nodes: int = 300, max_depth: int = 30) -> list[Node]:
    """Depth-first walk of the focused window, keeping nodes that are labelled or interactive."""
    root = focused_window_element(pid)
    if root is None:
        return []
    out: list[Node] = []
    stack: list[tuple[Any, int]] = [(root, 0)]
    visited = 0
    while stack and len(out) < max_nodes and visited < max_nodes * 20:
        el, depth = stack.pop()
        visited += 1
        role = ax_attr(el, "AXRole") or "?"
        label = element_label(el)
        if label or role in INTERACTIVE_ROLES or depth == 0:
            out.append(
                Node(
                    ref=f"e{len(out) + 1}",
                    depth=depth,
                    role=role,
                    label=label,
                    frame=ax_frame(el),
                    focused=bool(ax_attr(el, "AXFocused")),
                    enabled=ax_attr(el, "AXEnabled") is not False,
                    element=el,
                )
            )
        if depth < max_depth:
            children = ax_attr(el, "AXChildren") or []
            for child in reversed(list(children)):
                stack.append((child, depth + 1))
    return out


TEXT_ROLES = {"AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"}
TEXT_SUBROLES = {"AXSearchField", "AXSecureTextField"}


def focused_element(pid: int) -> Any:
    return ax_attr(AXUIElementCreateApplication(pid), "AXFocusedUIElement")


def element_role(el: Any) -> str:
    return ax_attr(el, "AXRole") or ""


def element_subrole(el: Any) -> str:
    return ax_attr(el, "AXSubrole") or ""


def focused_text_field(pid: int) -> Any:
    """The app's focused element if it is a text input, else None. WhatsApp's search box is an
    AXStaticText with subrole AXSearchField, so subroles count too. Secure (password) fields are
    never returned: Claude must not type into them."""
    el = focused_element(pid)
    if el is None or element_subrole(el) == "AXSecureTextField":
        return None
    if element_role(el) in TEXT_ROLES or element_subrole(el) in TEXT_SUBROLES:
        return el
    return None


def screen_locked() -> bool:
    info = Quartz.CGSessionCopyCurrentDictionary() or {}
    return bool(info.get("CGSSessionScreenIsLocked", False)) or not info.get("kCGSSessionOnConsoleKey", True)


def menu_item(pid: int, path: list[str]) -> Any:
    """Enabled menu-bar item at `path` (titles compared without direction marks), else None."""
    bar = ax_attr(AXUIElementCreateApplication(pid), "AXMenuBar")
    current = bar
    for depth, title in enumerate(path):
        want = normalize_name(title)
        found = None
        stack = list(ax_attr(current, "AXChildren") or [])
        while stack:
            el = stack.pop(0)
            role = element_role(el)
            if role == "AXMenu":  # titles live on the menu's items
                stack[:0] = list(ax_attr(el, "AXChildren") or [])
                continue
            if role in ("AXMenuBarItem", "AXMenuItem") and normalize_name(ax_attr(el, "AXTitle") or "") == want:
                found = el
                break
        if found is None:
            return None
        current = found
    return current if ax_attr(current, "AXEnabled") is not False else None


# ---------------------------------------------------------------- clipboard


def pasteboard_snapshot() -> list[dict[str, Any]]:
    from AppKit import NSPasteboard

    pb = NSPasteboard.generalPasteboard()
    return [{t: it.dataForType_(t) for t in it.types()} for it in (pb.pasteboardItems() or [])]


def pasteboard_restore(snapshot: list[dict[str, Any]]) -> None:
    from AppKit import NSPasteboard, NSPasteboardItem

    pb = NSPasteboard.generalPasteboard()
    pb.clearContents()
    items = []
    for kinds in snapshot:
        item = NSPasteboardItem.alloc().init()
        for kind, data in kinds.items():
            if data is not None:
                item.setData_forType_(data, kind)
        items.append(item)
    if items:
        pb.writeObjects_(items)


def pasteboard_set_file(path: str) -> None:
    from AppKit import NSURL, NSPasteboard

    pb = NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.writeObjects_([NSURL.fileURLWithPath_(path)])


def field_text(el: Any) -> str:
    """Current contents of a text input ('' when empty; WhatsApp reports no value when empty)."""
    v = ax_attr(el, "AXValue")
    return v if isinstance(v, str) else ""


def find_label(pid: int, prefix: str, max_visit: int = 4000) -> str | None:
    """First label in the focused window that starts with `prefix` (bidi marks ignored)."""
    root = focused_window_element(pid)
    stack = [root] if root is not None else []
    visited = 0
    while stack and visited < max_visit:
        el = stack.pop()
        visited += 1
        for attr in ("AXDescription", "AXTitle"):
            v = ax_attr(el, attr)
            if isinstance(v, str):
                clean = normalize_name(v)
                if clean.startswith(prefix):
                    return clean
        stack.extend(reversed(list(ax_attr(el, "AXChildren") or [])))
    return None


def element_at(x: float, y: float) -> Any:
    err, el = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), x, y, None)
    return el if err == AX_OK else None


def press(el: Any) -> bool:
    return AXUIElementPerformAction(el, "AXPress") == AX_OK


# ---------------------------------------------------------------- input events


def _post(ev: Any) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def click_at(x: float, y: float, double: bool = False) -> None:
    pt = (x, y)
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, pt, Quartz.kCGMouseButtonLeft))
    time.sleep(0.05)
    for n in range(1, (2 if double else 1) + 1):
        for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            ev = Quartz.CGEventCreateMouseEvent(None, kind, pt, Quartz.kCGMouseButtonLeft)
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
            _post(ev)
            time.sleep(0.02)


def scroll_at(x: float, y: float, lines: int) -> None:
    """Positive lines scroll up, negative scroll down."""
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft))
    time.sleep(0.05)
    _post(Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, lines))


def same_element(a: Any, b: Any) -> bool:
    return a is not None and b is not None and bool(CFEqual(a, b))


def type_text(text: str, delay: float, still_ok: Callable[[], bool] | None = None) -> int:
    """Type text one character at a time. If `still_ok` returns False before a character, stop
    immediately (e.g. focus left the field) and return how many characters were typed."""
    for i, ch in enumerate(text):
        if still_ok is not None and not still_ok():
            return i
        units = len(ch.encode("utf-16-le")) // 2
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventSetFlags(ev, 0)
            Quartz.CGEventKeyboardSetUnicodeString(ev, units, ch)
            _post(ev)
        if delay:
            time.sleep(keystroke_delay(ch, delay))
    return len(text)


# ANSI US layout virtual key codes.
KEYCODES: dict[str, int] = {
    "return": 36, "enter": 76, "tab": 48, "space": 49, "delete": 51, "forwarddelete": 117,
    "escape": 53, "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31,
    "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}
MODIFIERS: dict[str, int] = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
}


def press_key(key: str, modifiers: list[str]) -> None:
    code = KEYCODES[key]
    flags = 0
    for m in modifiers:
        flags |= MODIFIERS[m]
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        _post(ev)
        time.sleep(0.02)
