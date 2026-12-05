import pytest

from desktop_mcp import whatsapp
from desktop_mcp.guard import GuardError


def test_open_visible_chat(wa):
    out = whatsapp.open_chat("Sam Lee '28")
    assert wa.s.open_chat == "Sam Lee '28"
    assert "Message box is empty" in out and "Not trusted" in out


def test_open_chat_by_unique_prefix(wa):
    whatsapp.open_chat("sam")
    assert wa.s.open_chat == "Sam Lee '28"


def test_open_chat_via_search_when_not_visible(wa):
    out = whatsapp.open_chat("Jordan Park")  # 4th chat, not in the visible list
    assert wa.s.open_chat == "Jordan Park"
    assert not wa.s.searching  # search closed afterwards
    assert "Opened chat 'Jordan Park'" in out


def test_unknown_chat_lists_close_matches_and_closes_search(wa):
    with pytest.raises(GuardError, match="No chat matches 'Zed'"):
        whatsapp.open_chat("Zed")
    assert not wa.s.searching and wa.s.open_chat is None


def test_ambiguous_prefix_lists_candidates(wa):
    wa.s.chats = ["Sam Lee", "Sam Roy", "Alex Kim"]
    with pytest.raises(GuardError, match="Sam Lee, Sam Roy"):
        whatsapp.open_chat("Sam")


def test_duplicate_exact_names_are_never_guessed(wa):
    wa.s.chats = ["Sam", "Sam", "Alex Kim"]
    with pytest.raises(GuardError, match="More than one chat"):
        whatsapp.open_chat("Sam")
    assert wa.s.open_chat is None


def test_search_box_not_focusing_means_no_typing(wa):
    wa.s.search_focus_works = False
    wa.s.open_chat, wa.s.focus = "Alex Kim", "compose"
    with pytest.raises(GuardError, match="search box did not take focus"):
        whatsapp.open_chat("Jordan Park")
    assert wa.s.drafts.get("Alex Kim", "") == ""  # the name never landed in a chat


def test_logged_out_is_reported(wa):
    wa.s.logged_in = False
    with pytest.raises(GuardError, match="logged out"):
        whatsapp.open_chat("Alex Kim")


def test_syncing_paused_is_a_warning_not_an_error(wa):
    wa.s.sync_paused = True
    assert "Syncing paused" in whatsapp.open_chat("Alex Kim")


def test_open_chat_reports_existing_draft(wa):
    wa.s.drafts["Alex Kim"] = "wip"
    assert "Unsent draft in the message box: 'wip'" in whatsapp.open_chat("Alex Kim")


def test_send_end_to_end_and_confirms_delivery(wa):
    out = whatsapp.send("Alex Kim", "hey!")
    assert "Confirmed in the chat" in out and wa.asked == []


def test_send_to_untrusted_asks(wa):
    wa.answers.append(True)
    whatsapp.send("Jordan Park", "hey")
    assert len(wa.asked) == 1 and "Jordan Park" in wa.asked[0]


def test_send_refuses_draft(wa):
    wa.s.drafts["Alex Kim"] = "mine"
    with pytest.raises(GuardError, match="already contains"):
        whatsapp.send("Alex Kim", "hey")


def test_read_chat_parses_messages(wa):
    wa.s.messages["Alex Kim"] = [
        "‎Your message, see you, 8:01 PM, ‎Sent to Alex Kim, ‎Read | hint",
        "‎message, ok, 8:02 PM, ‎Received from Alex Kim | hint",
    ]
    out = whatsapp.read_chat("Alex Kim", 5)
    assert "[8:01 PM] You: see you" in out and "[8:02 PM] Alex Kim: ok" in out
    assert "untrusted" in out


def test_reply_last_uses_the_menu(wa):
    out = whatsapp.reply_last("Alex Kim", "sure")
    assert "as a reply" in out and "sure" in wa.s.messages["Alex Kim"][-1]


def test_react_matches_skin_tone_variants(wa):
    whatsapp.react_last("Alex Kim", "🙏")
    assert wa.s.reactions == [("Alex Kim", "🙏🏻")]


def test_react_unknown_emoji_closes_picker_but_keeps_chat(wa):
    with pytest.raises(GuardError, match="isn't in the quick reactions"):
        whatsapp.react_last("Alex Kim", "🦄")
    assert not wa.s.picker and wa.s.open_chat == "Alex Kim"  # exactly one Escape


def test_send_file_with_caption_restores_clipboard(wa, tmp_path):
    f = tmp_path / "pic.png"
    f.write_bytes(b"x")
    before = wa.pasteboard_snapshot()
    out = whatsapp.send_file("Alex Kim", str(f), "look")
    assert "Sent pic.png" in out
    assert "[file pic.png] look" in wa.s.messages["Alex Kim"][-1]
    assert wa.s.clipboard == before


def test_send_file_denied_cancels_preview(wa, tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"x")
    wa.answers.append(False)
    with pytest.raises(GuardError, match="denied"):
        whatsapp.send_file("Jordan Park", str(f))
    assert wa.s.preview is None and not wa.s.messages.get("Jordan Park")


def test_send_file_missing(wa):
    with pytest.raises(GuardError, match="No such file"):
        whatsapp.send_file("Alex Kim", "/nope/missing.png")


def test_own_chat_by_header_name(wa):
    # The row reads "My notes (You)"; the header and the trusted list say "You".
    wa.s.drafts["My notes (You)"] = "half typed"
    out = whatsapp.open_chat("You")
    assert "Opened chat 'You'" in out and "'half typed'" in out
    assert wa.s.open_chat == "My notes (You)"
