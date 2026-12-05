"""Pure helpers for reading WhatsApp's accessibility labels. No macOS imports: testable anywhere.

WhatsApp (macOS, Catalyst) exposes chats and messages as labelled elements, e.g.
  chat row:  "Sam Lee '28, 2 unread messages | Your message, hi, 8:27 PM, … | Double tap to open chat, …"
  message:   "Your message, hello, 8:27 PM, Sent to Sam Lee '28, Delivered | Double tap and hold …"
             "message, No problem, 24 November at 11:40 PM, Received from Sam Lee '28 | …"
             "Message from Alex Kim, Hi all, 8:38 PM, Received in Family, Muted | …"
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from .guard import normalize_name

OPEN_CHAT_HINT = "Double tap to open chat"
SYNC_PAUSED = "Syncing paused"

TIME = r"(?:(?:[A-Z][a-z]{2}, )?\d{1,2} [A-Z][a-z]+(?: \d{4})? at )?\d{1,2}:\d{2}\s?[AP]M"
_UNREAD = re.compile(r", \d+ unread (?:message|messages|chat|chats)$")


class NodeLike(Protocol):
    depth: int
    role: str
    label: str
    element: Any


def name_part(label: str) -> str:
    """The element's own name: the label up to the first ' | '."""
    return normalize_name(label).split(" | ")[0]


def row_name(label: str) -> str:
    """Chat name from a chat-list/search row label, without the unread counter."""
    return _UNREAD.sub("", name_part(label))


def header_name(row: str) -> str:
    """The name WhatsApp shows in the open chat's header for a chat-list row. They differ only for
    your own chat: the row reads "My notes (You)", the header (and trusted list) just "You"."""
    return "You" if row.endswith("(You)") else row


def section(nodes: Sequence[NodeLike], group_label: str) -> list[NodeLike]:
    """Descendants of the first node whose name is `group_label` (flat DFS list with depths)."""
    for i, n in enumerate(nodes):
        if name_part(n.label) == group_label:
            out = []
            for m in nodes[i + 1:]:
                if m.depth <= n.depth:
                    break
                out.append(m)
            return out
    return []


def chat_rows(nodes: Sequence[NodeLike]) -> list[tuple[str, NodeLike]]:
    """(name, node) for every element that opens a chat."""
    return [(row_name(n.label), n) for n in nodes if OPEN_CHAT_HINT in normalize_name(n.label)]


@dataclass
class Match:
    name: str
    node: Any


def pick_chat(rows: Sequence[tuple[str, NodeLike]], wanted: str) -> tuple[Match | None, list[str]]:
    """Exact name match wins. Otherwise a single case-insensitive prefix match is accepted.
    Returns (match or None, candidate names when ambiguous or not found)."""
    want = normalize_name(wanted)
    names: list[str] = []
    seen: set[str] = set()
    for name, _ in rows:
        if name not in seen:
            seen.add(name)
            names.append(name)
    exact = [(n, node) for n, node in rows if want in (n, header_name(n))]
    if len(exact) == 1:
        return Match(*exact[0]), []
    if len(exact) > 1:  # two different chats share this exact name: ask, never guess
        return None, [f"{want} (appears {len(exact)} times)"]
    fold = want.casefold()
    prefix = [(n, node) for n, node in rows if n.casefold().startswith(fold)]
    if len(prefix) == 1:
        return Match(*prefix[0]), []
    contains = [n for n in names if fold in n.casefold()]
    return None, ([n for n, _ in prefix] or contains)[:10]


@dataclass
class Message:
    sender: str  # "You", a contact name, or "?" when WhatsApp did not say
    text: str
    time: str
    reply_to: str | None = None
    forwarded: bool = False

    def line(self) -> str:
        extra = (" (forwarded)" if self.forwarded else "") + (
            f" (replying to {self.reply_to})" if self.reply_to else ""
        )
        return f"[{self.time}] {self.sender}: {self.text}{extra}"


_PATTERNS = [
    (re.compile(rf"^Your message, (?P<text>.*), (?P<time>{TIME}), Sent to .*$"), "You"),
    (re.compile(rf"^message, (?P<text>.*), (?P<time>{TIME}), Received from (?P<sender>.*?)(?:, .*)?$"), None),
    (re.compile(rf"^Message from (?P<sender>.+?), (?P<text>.*), (?P<time>{TIME}), Received in .*$"), None),
    (re.compile(rf"^Your (?P<text>[A-Za-z ]+?)(?: with: .*?)?(?:, (?P<caption>.*?))?, (?P<time>{TIME}), Sent to .*$"), "You"),
    (re.compile(rf"^(?P<text>.+?) from (?P<sender>.+?), (?P<time>{TIME}), Received in .*$"), None),
]
_VOICE = re.compile(
    rf"^(?:Your voice message|Voice message from (?P<sender>.+?)), Duration: (?P<dur>[^,]+), (?P<time>{TIME})(?:, .*)?$"
)
_ANY_TIME = re.compile(rf"^(?P<text>.*), (?P<time>{TIME})(?:, .*)?$")


def parse_message(label: str) -> Message | None:
    s = name_part(label)
    reply_to = None
    m = re.match(r"^Replying to (.+?)\. (.*)$", s)
    if m:
        reply_to, s = m.group(1), m.group(2)
    forwarded = s.startswith("Forwarded. ")
    if forwarded:
        s = s[len("Forwarded. "):]
    m = _VOICE.match(s)
    if m:
        return Message(m.group("sender") or "You", f"[voice message, {m.group('dur')}]",
                       m.group("time"), reply_to, forwarded)
    for pattern, fixed_sender in _PATTERNS:
        m = pattern.match(s)
        if m:
            sender = fixed_sender or m.groupdict().get("sender") or "?"
            text = m.group("text")
            if fixed_sender == "You" and pattern is _PATTERNS[3][0]:
                text = f"[{text}]"  # e.g. "[Sticker]", "[photo]"
                if m.group("caption"):
                    text += " " + m.group("caption")
            return Message(sender, text, m.group("time"), reply_to, forwarded)
    m = _ANY_TIME.match(s)
    if m:
        return Message("?", m.group("text"), m.group("time"), reply_to, forwarded)
    return None
