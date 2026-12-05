import pytest

from desktop_mcp.wa_parse import Message, parse_message, pick_chat, row_name, section


@pytest.mark.parametrize(
    "label, want",
    [
        ("‎Your message, hello, 8:27 PM, ‎Sent to Sam Lee '28, ‎Delivered | ‎Double tap",
         Message("You", "hello", "8:27 PM")),
        ("‎message, No problem, 24 November at 11:40 PM, ‎Received from Alex Kim | x",
         Message("Alex Kim", "No problem", "24 November at 11:40 PM")),
        ("Message from Jordan Park, Hi, all, 8:38 PM, ‎Received in Family, ‎Muted",
         Message("Jordan Park", "Hi, all", "8:38 PM")),
        ("‎Your message, at 7:00 PM, ok?, 8:00 PM, ‎Sent to X", Message("You", "at 7:00 PM, ok?", "8:00 PM")),
        ("‎Replying to ‎You. Message from Jordan Park, sure, 8:40 PM, Received in Family",
         Message("Jordan Park", "sure", "8:40 PM", reply_to="You")),
        ("‎Forwarded. ‎Your photo, 3:55 PM, ‎Sent to Sam | x", Message("You", "[photo]", "3:55 PM", forwarded=True)),
        ("Funny sticker from Jordan Park, 8:45 PM, ‎Received in Family", Message("Jordan Park", "Funny sticker", "8:45 PM")),
    ],
)
def test_parse_message(label, want):
    assert parse_message(label) == want


@pytest.mark.parametrize("label", ["‎Today", "Search", "Jordan Park is typing..."])
def test_non_messages_ignored(label):
    assert parse_message(label) is None


def test_row_name_strips_unread_and_hints():
    assert row_name("‎Family, ‎2 unread messages | preview | Double tap") == "Family"
    assert row_name("Sam Lee '28 | x") == "Sam Lee '28"


class N:
    def __init__(self, depth, label, role="AXButton"):
        self.depth, self.label, self.role, self.element = depth, label, role, object()


def test_section_stops_at_sibling():
    nodes = [N(7, "List of chats", "AXGroup"), N(8, "a | Double tap to open chat"), N(7, "Messages in chat with a"), N(8, "m")]
    assert [n.label for n in section(nodes, "List of chats")] == ["a | Double tap to open chat"]


def test_pick_chat_rules():
    rows = [(n, N(8, n)) for n in ["Sam Lee", "Sam Roy", "Alex Kim"]]
    assert pick_chat(rows, "Alex Kim")[0].name == "Alex Kim"
    assert pick_chat(rows, "alex")[0].name == "Alex Kim"
    match, cands = pick_chat(rows, "Sam")
    assert match is None and cands == ["Sam Lee", "Sam Roy"]
    match, cands = pick_chat(rows, "Kim")
    assert match is None and cands == ["Alex Kim"]  # contains-only matches are suggested, never opened


def test_voice_message():
    m = parse_message("Voice message from Alex Kim, Duration: 4 seconds, 4 December at 10:54 PM, Listened")
    assert (m.sender, m.text, m.time) == ("Alex Kim", "[voice message, 4 seconds]", "4 December at 10:54 PM")


def test_long_label_is_parsed_whole():
    text = "word " * 40
    m = parse_message(f"Your message, {text.strip()}, 8:27 PM, Sent to Family, Read")
    assert m.text == text.strip()


def test_pick_own_chat_by_you():
    rows = [("My notes (You)", "a"), ("Youssef", "b")]
    match, _ = pick_chat(rows, "You")
    assert match.name == "My notes (You)"


def test_own_photo_with_caption():
    m = parse_message("Your photo, look at this, 11:36 AM, Sent to Family")
    assert (m.sender, m.text, m.time) == ("You", "[photo] look at this", "11:36 AM")
