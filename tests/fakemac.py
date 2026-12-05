"""A fake `desktop_mcp.macos` that simulates the macOS accessibility layer plus a WhatsApp window.

It is installed into sys.modules by conftest.py, so the real server/core/whatsapp code runs
unchanged against it, on any OS. Behaviour mirrors what was observed in WhatsApp 2.26 on macOS:
search box is an AXStaticText/AXSearchField, Escape closes pickers/search/the chat, a pasted file
opens a preview with Send/Cancel, etc.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

WA = "net.whatsapp.WhatsApp"
PID = 4242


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


@dataclass
class Window:
    id: int
    x: float
    y: float
    w: float
    h: float
    title: str | None


class El:
    def __init__(self, kind: str, name: str = ""):
        self.kind, self.name = kind, name

    def __repr__(self) -> str:
        return f"El({self.kind}, {self.name})"


@dataclass
class State:
    chats: list[str] = field(default_factory=lambda: ["Alex Kim", "Sam Lee '28", "Family", "Jordan Park", "My notes (You)"])
    visible: int = 3  # how many chats show in the list without searching
    open_chat: str | None = None
    drafts: dict[str, str] = field(default_factory=dict)
    messages: dict[str, list[str]] = field(default_factory=dict)
    focus: str | None = None  # "compose" | "search" | "caption" | None
    search_text: str = ""
    searching: bool = False
    preview: str | None = None  # file path being previewed
    caption: str = ""
    picker: bool = False
    reply_mode: bool = False
    logged_in: bool = True
    sync_paused: bool = False
    frontmost: bool = True
    locked: bool = False
    window: bool = True
    search_focus_works: bool = True
    steal_focus_after: int | None = None  # chars typed before focus jumps away
    autocorrect: dict[str, str] = field(default_factory=dict)  # typed -> what the field ends up holding
    clipboard: list[dict] = field(default_factory=lambda: [{"public.utf8-plain-text": b"user clipboard"}])
    selected_all: bool = False
    typed_count: int = 0
    reactions: list[tuple[str, str]] = field(default_factory=list)
    keys: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)


class FakeMac:
    Node = Node
    Window = Window
    KEYCODES = {k: i for i, k in enumerate(
        "return enter tab space delete escape left right up down a v c f".split())}
    TEXT_ROLES = {"AXTextArea", "AXTextField"}

    def __init__(self) -> None:
        self.reset()

    def reset(self, **kw: Any) -> State:
        self.s = State(**kw)
        self._els: dict[tuple[str, str], El] = {}
        return self.s

    def el(self, kind: str, name: str = "") -> El:
        return self._els.setdefault((kind, name), El(kind, name))

    # -------------------------------------------------- permissions / apps / windows
    def accessibility_trusted(self) -> bool:
        return True

    def screen_recording_allowed(self) -> bool:
        return True

    def screen_locked(self) -> bool:
        return self.s.locked

    def pid_for_bundle(self, bundle_id: str) -> int | None:
        return PID if bundle_id == WA else None

    def bundle_id_for_pid(self, pid: int) -> str | None:
        return WA if pid == PID else "com.other.App"

    def frontmost_pid(self) -> int | None:
        return PID if self.s.frontmost else 1

    def frontmost_bundle_id(self) -> str | None:
        return WA if self.s.frontmost else "com.other.App"

    def activate(self, bundle_id: str, timeout: float = 3.0) -> bool:
        if bundle_id == WA and not self.s.locked:
            self.s.frontmost = True
        return self.s.frontmost

    def windowed_apps(self) -> list[dict]:
        return [{"pid": PID, "name": "WhatsApp", "bundle_id": WA}]

    def main_window(self, pid: int) -> Window | None:
        return Window(1, 0, 0, 1200, 800, "WhatsApp") if self.s.window else None

    def capture_window(self, window_id: int) -> bytes:
        return b""

    # -------------------------------------------------- tree
    def _row_label(self, name: str) -> str:
        return f"‎{name}, 1 unread message | ‎Your message, hi, 8:00 PM | ‎Double tap to open chat, ‎Double tap and hold for more options"

    def walk_tree(self, pid: int, max_nodes: int = 300, max_depth: int = 30) -> list[Node]:
        s, out = self.s, []

        def add(depth: int, role: str, label: str, el: El | None = None, focused: bool = False):
            out.append(Node(f"e{len(out) + 1}", depth, role, label, None, focused, True, el or self.el(role, label)))

        add(0, "AXWindow", "‎WhatsApp")
        if not s.logged_in:
            add(1, "AXStaticText", "Scan the QR code to log in")
            return out
        if s.sync_paused:
            add(2, "AXStaticText", "‎Syncing paused. Open WhatsApp on your phone to continue syncing.")
        add(6, "AXStaticText", "‎Search", self.el("search"), s.focus == "search")
        if s.searching:
            add(6, "AXButton", "‎Close search", self.el("close_search"))
            add(7, "AXGroup", "‎Search results")
            if s.search_text:
                for name in s.chats:
                    if s.search_text.casefold() in name.casefold():
                        add(8, "AXButton", f"{name} | ‎Double tap to open chat", self.el("result", name))
                add(9, "AXHeading", "‎Messages")
                add(9, "AXStaticText", f"Someone, You: talked about {s.search_text}")
        add(7, "AXGroup", "‎List of chats")
        for name in s.chats[: s.visible]:
            role = "AXStaticText" if name == s.open_chat else "AXButton"
            add(8, role, self._row_label(name), self.el("row", name))
        if s.open_chat:
            chat = s.open_chat
            add(6, "AXButton", _header(chat))
            add(7, "AXGroup", f"‎Messages in chat with ‎{_header(chat)}")
            for label in s.messages.get(chat, []):
                add(8, "AXStaticText", label, self.el("msg", label))
            if s.preview:
                add(7, "AXButton", "Cancel", self.el("cancel"))
                add(7, "AXTextArea", "‎Caption text field | ‎Double tap to edit", self.el("caption"), s.focus == "caption")
                add(7, "AXButton", "Send", self.el("send_btn"))
            if s.picker:
                for e in ["👍", "❤️", "😂", "🙏🏻"]:
                    add(8, "AXButton", e, self.el("emoji", e))
                add(8, "AXButton", "Add custom reaction", self.el("custom_reaction"))
            draft = s.drafts.get(chat, "")
            add(7, "AXTextArea", "‎Compose message" + (f" | {draft}" if draft else ""), self.el("compose"), s.focus == "compose")
        return out[:max_nodes]

    def find_label(self, pid: int, prefix: str, max_visit: int = 4000) -> str | None:
        # Like the real app, the reaction picker and attachment preview hide the chat header.
        if prefix == "Messages in chat with " and self.s.open_chat and not (self.s.picker or self.s.preview):
            return prefix + _header(self.s.open_chat)
        return None

    # -------------------------------------------------- elements
    def element_label(self, el: El) -> str:
        return el.name

    def element_role(self, el: El) -> str:
        return {"row": "AXButton", "compose": "AXTextArea", "search": "AXStaticText"}.get(el.kind, "AXButton")

    def element_subrole(self, el: El) -> str:
        return "AXSearchField" if el.kind == "search" else ""

    def ax_pid(self, el: El) -> int:
        return PID

    def element_at(self, x: float, y: float) -> El | None:
        return None

    def same_element(self, a: Any, b: Any) -> bool:
        return a is not None and a is b

    def focused_text_field(self, pid: int) -> El | None:
        f = self.s.focus
        if f == "search" and not self.s.search_focus_works:
            return None
        return self.el(f) if f in ("compose", "search", "caption") else None

    def field_text(self, el: El) -> str:
        s = self.s
        if el.kind == "compose":
            return s.drafts.get(s.open_chat or "", "")
        if el.kind == "search":
            return s.search_text
        if el.kind == "caption":
            return s.caption
        return ""

    def _set_field(self, kind: str, value: str) -> None:
        s = self.s
        if kind == "compose" and s.open_chat:
            s.drafts[s.open_chat] = value
        elif kind == "search":
            s.search_text = value
        elif kind == "caption":
            s.caption = value

    def press(self, el: El) -> bool:
        s, k = self.s, el.kind
        if k in ("row", "result"):
            s.open_chat, s.focus, s.picker = el.name, "compose", False
        elif k == "search":
            s.searching = True
            s.focus = "search" if s.search_focus_works else None
        elif k == "close_search":
            s.searching, s.search_text = False, ""
            if s.focus == "search":
                s.focus = None
        elif k == "compose":
            s.focus = "compose"
        elif k == "caption":
            s.focus = "caption"
        elif k == "cancel":
            s.preview, s.caption, s.focus = None, "", "compose"
        elif k == "send_btn":
            name = (s.preview or "").rsplit("/", 1)[-1]
            self._append_mine(f"[file {name}]" + (f" {s.caption}" if s.caption else ""))
            s.preview, s.caption = None, ""
        elif k == "emoji":
            s.reactions.append((s.open_chat or "", el.name))
            s.picker = False
        elif k == "menu":
            if el.name == "Reply to Last Message":
                s.reply_mode, s.focus = True, "compose"
            elif el.name == "React to Last Message":
                s.picker = True
        return True

    def menu_item(self, pid: int, path: list[str]) -> El | None:
        if path and path[0] == "Chat" and self.s.open_chat and path[-1] in ("Reply to Last Message", "React to Last Message"):
            return self.el("menu", path[-1])
        return None

    # -------------------------------------------------- input
    def type_text(self, text: str, delay: float, still_ok=None) -> int:
        s = self.s
        for i, ch in enumerate(text):
            if still_ok is not None and not still_ok():
                return i
            if s.focus in ("compose", "search", "caption"):
                cur = self.field_text(self.el(s.focus))
                if s.selected_all:
                    cur, s.selected_all = "", False
                self._set_field(s.focus, cur + ch)
            s.typed_count += 1
            if s.steal_focus_after is not None and s.typed_count >= s.steal_focus_after:
                s.focus = None
        if s.focus == "compose" and s.autocorrect:
            cur = self.field_text(self.el("compose"))
            self._set_field("compose", s.autocorrect.get(cur, cur))
        return len(text)

    def _append_mine(self, text: str) -> None:
        s = self.s
        chat = s.open_chat or ""
        s.messages.setdefault(chat, []).append(
            f"‎Your message, {text}, 9:00 PM, ‎Sent to {chat}, ‎Delivered | ‎Double tap and hold for reactions"
        )

    def press_key(self, key: str, modifiers: list[str]) -> None:
        s = self.s
        s.keys.append((key, tuple(modifiers)))
        if key == "a" and "cmd" in modifiers:
            s.selected_all = True
        elif key == "delete" and s.selected_all and s.focus:
            self._set_field(s.focus, "")
            s.selected_all = False
        elif key == "return" and "shift" in modifiers and s.focus == "compose":
            self._set_field("compose", self.field_text(self.el("compose")) + "\n")
        elif key == "return" and s.focus == "compose" and s.open_chat:
            draft = s.drafts.get(s.open_chat, "")
            if draft:
                self._append_mine(draft)
                s.drafts[s.open_chat] = ""
                s.reply_mode = False
        elif key == "v" and "cmd" in modifiers and s.focus == "compose":
            files = [d.get("public.file-url") for d in s.clipboard if "public.file-url" in d]
            if files:
                s.preview, s.focus = files[0], None
        elif key == "escape":
            if s.picker:
                s.picker = False
            elif s.preview:
                pass  # Escape does not close WhatsApp's attachment preview
            elif s.searching:
                s.searching, s.search_text = False, ""
            else:
                s.open_chat = None

    def click_at(self, x: float, y: float, double: bool = False) -> None:
        pass

    def scroll_at(self, x: float, y: float, lines: int) -> None:
        pass

    # -------------------------------------------------- clipboard
    def pasteboard_snapshot(self) -> list[dict]:
        return [dict(d) for d in self.s.clipboard]

    def pasteboard_restore(self, snapshot: list[dict]) -> None:
        self.s.clipboard = [dict(d) for d in snapshot]

    def pasteboard_set_file(self, path: str) -> None:
        self.s.clipboard = [{"public.file-url": path}]


def _header(row: str) -> str:
    return "You" if row.endswith("(You)") else row
