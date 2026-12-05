"""Shared action layer used by the MCP server and the CLI.

Everything that touches the desktop runs inside `action()`: one action at a time within this
process (threads) AND across processes (several Claude sessions or a scheduled job each run
their own server), so keystrokes from two sources can never interleave.
"""

from __future__ import annotations

import fcntl
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import guard, macos
from .guard import GuardError

LOCK_PATH = Path(
    os.environ.get("DESKTOP_MCP_LOCK", "~/.local/state/desktop-mcp/action.lock")
).expanduser()
LOCK_TIMEOUT = 150.0  # longer than a confirmation dialog (60s) plus a slow send

# False for unattended runs (scheduled jobs): anything that would need the user's approval is
# refused instead of opening a dialog nobody will answer.
INTERACTIVE = True

_thread_lock = threading.RLock()
_typed: dict[str, str] = {}  # text Claude typed per app since the last approval


@contextmanager
def action() -> Iterator[None]:
    with _thread_lock:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise GuardError(
                            "Another Claude session or scheduled job has been controlling the "
                            "desktop for too long; try again shortly."
                        ) from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


# ---------------------------------------------------------------- checks


def preflight() -> None:
    """Refuse input when it cannot land where we think it will."""
    if macos.screen_locked():
        raise GuardError("The screen is locked; keystrokes would not reach any app. Unlock the Mac first.")


def target(bundle_id: str) -> int:
    guard.check_allowed(bundle_id, guard.load_config())
    pid = macos.pid_for_bundle(bundle_id)
    if pid is None:
        raise GuardError(f"{bundle_id} is not running. Call open_app first.")
    return pid


def bring_front(bundle_id: str, pid: int) -> None:
    preflight()
    if macos.frontmost_bundle_id() != bundle_id:
        macos.activate(bundle_id)
    front = macos.frontmost_bundle_id()
    if front != bundle_id:
        raise GuardError(
            f"Could not bring {bundle_id} to the front (frontmost is {front}); refusing to send input."
        )
    if macos.main_window(pid) is None:
        raise GuardError(
            f"{bundle_id} has no visible window (minimised or closed?). Call open_app, then retry."
        )


def check_hit(pid: int, x: float, y: float) -> tuple[str, str]:
    """Make sure the point lands on the target app (not an overlapping window).
    Returns the (role, label) of the element there."""
    el = macos.element_at(x, y)
    if el is None:
        return "", ""
    hit_pid = macos.ax_pid(el)
    if hit_pid is not None and hit_pid != pid:
        raise GuardError(
            f"That point is covered by another app ({macos.bundle_id_for_pid(hit_pid)}); not clicking."
        )
    return macos.element_role(el), macos.element_label(el)


# ---------------------------------------------------------------- approvals


def confirm(bundle_id: str, what: str, shown: str | None = None) -> None:
    """Ask the user with a native dialog; raise if they deny or nobody can answer."""
    if shown is None:
        shown, heading = _typed.get(bundle_id, ""), "Text typed there since your last approval:"
    else:
        heading = "This is exactly what will be sent:"
    if len(shown) > 400:
        shown = shown[:400] + "…"
    if not INTERACTIVE:
        guard.log_action("confirm", bundle_id=bundle_id, what=what, approved=False, reason="unattended")
        raise GuardError(f"'{what}' needs the user's approval, which an unattended run cannot get.")
    ok = guard.confirm(f"Claude wants to {what} in {bundle_id}.\n\n{heading}\n{shown or '(none)'}")
    guard.log_action("confirm", bundle_id=bundle_id, what=what, approved=ok)
    if not ok:
        raise GuardError(
            f"The user denied (or didn't answer within 60s): {what}. Stop and check with them."
        )
    _typed[bundle_id] = ""


def open_chat_name(bundle_id: str, pid: int) -> str | None:
    if bundle_id != guard.WHATSAPP:
        return None
    label = macos.find_label(pid, guard.WHATSAPP_CHAT_PREFIX)
    return label[len(guard.WHATSAPP_CHAT_PREFIX):] if label else None


def approve_send(bundle_id: str, pid: int, what: str, shown: str, exact: bool,
                 chat: str | None = None) -> str | None:
    """Auto-approve only when the WhatsApp chat is trusted AND `exact` (what will go out is exactly
    what Claude intended); otherwise ask the user, showing the real content. Returns the chat.
    Pass `chat` when a picker or preview is covering the chat header (read it before opening those)."""
    chat = chat or open_chat_name(bundle_id, pid)
    if exact and guard.is_trusted_chat(bundle_id, chat, guard.load_config()):
        guard.log_action("auto_approved", bundle_id=bundle_id, chat=chat, what=what, text=shown)
        _typed[bundle_id] = ""
        return chat
    confirm(bundle_id, what + (f" in chat '{chat}'" if chat else ""), shown)
    return chat


def approve_return(bundle_id: str, pid: int, what: str) -> None:
    """Approval for pressing Return: compares the focused field to what Claude typed."""
    el = macos.focused_text_field(pid)
    field = macos.field_text(el) if el is not None else None
    typed = _typed.get(bundle_id, "")
    exact = field is not None and bool(typed.strip()) and guard.same_text(field, typed)
    approve_send(bundle_id, pid, what, field if field is not None else typed, exact)


# ---------------------------------------------------------------- typing


def type_into_focused(
    bundle_id: str,
    pid: int,
    text: str,
    *,
    submit: bool = False,
    clear_existing: bool = False,
    what: str = "press Return (this usually sends or submits)",
) -> str:
    """Type into the focused text field with every safety check; optionally send with Return."""
    cfg = guard.load_config()
    if not text.strip():
        raise GuardError("Refusing to type an empty message.")
    bring_front(bundle_id, pid)
    el = macos.focused_text_field(pid)
    if el is None:
        raise GuardError("No text field is focused in the app. Click the message box first.")
    existing = macos.field_text(el)
    if existing.strip():
        if not clear_existing:
            raise GuardError(
                f"The text field already contains: {existing[:300]!r}. Nothing was typed. "
                "Tell the user and ask whether to discard it (clear_existing=True) or keep it."
            )
        macos.press_key("a", ["cmd"])
        macos.press_key("delete", [])
        if macos.field_text(el).strip():
            raise GuardError("Could not clear the existing text; nothing was typed.")
        guard.log_action("cleared_field", bundle_id=bundle_id, discarded=existing)
    _typed[bundle_id] = ""

    def still_in_field() -> bool:
        return macos.frontmost_pid() == pid and macos.same_element(macos.focused_text_field(pid), el)

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    typed_so_far = ""
    for i, line in enumerate(lines):
        if i:
            if not still_in_field():
                break
            macos.press_key("return", ["shift"])  # line break, not send
            typed_so_far += "\n"
        done = macos.type_text(line, cfg.type_delay, still_ok=still_in_field)
        typed_so_far += line[:done]
        if done < len(line):
            break
    _typed[bundle_id] = typed_so_far
    complete = typed_so_far == "\n".join(lines)
    guard.log_action("type_text", bundle_id=bundle_id, text=typed_so_far, complete=complete)
    if not complete:
        raise GuardError(
            f"Focus left the text field after {len(typed_so_far)} of {len(text)} characters; stopped "
            f"typing. The field now contains {macos.field_text(el)[:300]!r} (unsent). Tell the user."
        )
    if not submit:
        return f"Typed {len(text)} characters."
    actual = macos.field_text(el)
    if not guard.same_text(actual, text):
        raise GuardError(
            f"After typing, the field contains {actual[:300]!r}, not exactly {text!r}. "
            "Not sending; tell the user."
        )
    approve_send(bundle_id, pid, what, actual, exact=True)
    bring_front(bundle_id, pid)
    if not macos.same_element(macos.focused_text_field(pid), el):
        raise GuardError("Focus moved away from the field after approval; not sending. Tell the user.")
    macos.press_key("return", [])
    guard.log_action("press_key", bundle_id=bundle_id, key="return", modifiers=[])
    return f"Typed {len(text)} characters and pressed Return."


def press_menu(bundle_id: str, pid: int, path: list[str], *, send_guarded_later: bool = False) -> None:
    """Press a menu-bar item by its titles, e.g. ["Chat", "Reply to Last Message"].
    `send_guarded_later` is only for workflows whose item merely prepares an action (opening the
    reply box) and whose actual send is approved separately afterwards."""
    if not path or guard.normalize_name(path[0]) == "Apple":
        raise GuardError("The Apple menu (log out, restart, shut down, ...) is off limits.")
    item = macos.menu_item(pid, path)
    if item is None:
        raise GuardError(f"No enabled menu item {' > '.join(path)} in {bundle_id} right now.")
    label = path[-1]
    if not send_guarded_later and guard.is_risky_control("AXMenuItem", label):
        confirm(bundle_id, f"choose menu item {' > '.join(path)}", "")
    bring_front(bundle_id, pid)
    if not macos.press(item):
        raise GuardError(f"Pressing {' > '.join(path)} failed.")
    guard.log_action("menu_item", bundle_id=bundle_id, path=path)
