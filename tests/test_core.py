import fcntl
import os

import pytest
from conftest import log_actions

from desktop_mcp import core, guard
from desktop_mcp.guard import GuardError

WA = guard.WHATSAPP


def open_compose(wa, chat="Alex Kim", draft=""):
    wa.s.open_chat, wa.s.focus = chat, "compose"
    if draft:
        wa.s.drafts[chat] = draft
    return core.target(WA)


def last_sent(wa, chat="Alex Kim"):
    msgs = wa.s.messages.get(chat, [])
    return msgs[-1] if msgs else None


def test_types_and_sends_in_trusted_chat_without_dialog(wa):
    pid = open_compose(wa)
    core.type_into_focused(WA, pid, "hello there", submit=True)
    assert "hello there" in last_sent(wa)
    assert wa.asked == []
    assert "auto_approved" in log_actions(guard.LOG_PATH)


def test_untrusted_chat_asks_and_sends_on_allow(wa):
    pid = open_compose(wa, "Sam Lee '28")
    wa.answers.append(True)
    core.type_into_focused(WA, pid, "hi", submit=True)
    assert len(wa.asked) == 1 and "exactly what will be sent" in wa.asked[0]
    assert "hi" in last_sent(wa, "Sam Lee '28")


def test_untrusted_chat_denied_sends_nothing(wa):
    pid = open_compose(wa, "Sam Lee '28")
    wa.answers.append(False)
    with pytest.raises(GuardError, match="denied"):
        core.type_into_focused(WA, pid, "hi", submit=True)
    assert last_sent(wa, "Sam Lee '28") is None


def test_unattended_never_opens_a_dialog(wa, monkeypatch):
    monkeypatch.setattr(core, "INTERACTIVE", False)
    pid = open_compose(wa, "Sam Lee '28")
    with pytest.raises(GuardError, match="unattended"):
        core.type_into_focused(WA, pid, "hi", submit=True)
    assert wa.asked == [] and last_sent(wa, "Sam Lee '28") is None


def test_refuses_to_type_over_a_draft(wa):
    pid = open_compose(wa, draft="half written")
    with pytest.raises(GuardError, match="already contains: 'half written'"):
        core.type_into_focused(WA, pid, "hi", submit=True)
    assert wa.s.drafts["Alex Kim"] == "half written"
    assert last_sent(wa) is None


def test_clear_existing_discards_draft_and_logs_it(wa):
    pid = open_compose(wa, draft="old")
    core.type_into_focused(WA, pid, "new", submit=True, clear_existing=True)
    assert "Your message, new, " in last_sent(wa)
    assert "cleared_field" in log_actions(guard.LOG_PATH)


def test_focus_loss_stops_typing_and_never_sends(wa):
    pid = open_compose(wa)
    wa.s.steal_focus_after = 3
    with pytest.raises(GuardError, match="Focus left the text field after 3"):
        core.type_into_focused(WA, pid, "hello world", submit=True)
    assert wa.s.drafts["Alex Kim"] == "hel"
    assert last_sent(wa) is None


def test_field_mismatch_blocks_send(wa):
    pid = open_compose(wa)
    wa.s.autocorrect = {"teh": "the"}
    with pytest.raises(GuardError, match="not exactly"):
        core.type_into_focused(WA, pid, "teh", submit=True)
    assert last_sent(wa) is None


def test_smart_quotes_still_count_as_exact(wa):
    pid = open_compose(wa)
    wa.s.autocorrect = {"it's": "it’s"}
    core.type_into_focused(WA, pid, "it's", submit=True)
    assert last_sent(wa) is not None and wa.asked == []


def test_multiline_uses_shift_return(wa):
    pid = open_compose(wa)
    core.type_into_focused(WA, pid, "line one\nline two", submit=True)
    assert ("return", ("shift",)) in wa.s.keys
    assert "line one\nline two" in last_sent(wa)


def test_empty_text_refused(wa):
    pid = open_compose(wa)
    with pytest.raises(GuardError, match="empty"):
        core.type_into_focused(WA, pid, "   ", submit=True)


def test_locked_screen_refused(wa):
    pid = open_compose(wa)
    wa.s.locked = True
    with pytest.raises(GuardError, match="locked"):
        core.type_into_focused(WA, pid, "hi", submit=True)


def test_minimised_window_refused(wa):
    pid = open_compose(wa)
    wa.s.window = False
    with pytest.raises(GuardError, match="no visible window"):
        core.type_into_focused(WA, pid, "hi", submit=True)


def test_app_that_wont_come_forward_refused(wa, monkeypatch):
    pid = open_compose(wa)
    wa.s.frontmost = False
    monkeypatch.setattr(wa, "activate", lambda b, timeout=3.0: False)
    with pytest.raises(GuardError, match="front"):
        core.type_into_focused(WA, pid, "hi", submit=True)


def test_press_return_needs_matching_typed_text(wa):
    pid = open_compose(wa, draft="something the user wrote")
    with pytest.raises(GuardError, match="denied"):  # not what Claude typed -> asks -> default deny
        core.approve_return(WA, pid, "press return")
    assert "something the user wrote" in wa.asked[0]


def test_cross_process_lock_times_out(wa, monkeypatch):
    monkeypatch.setattr(core, "LOCK_TIMEOUT", 0.5)
    core.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(core.LOCK_PATH, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)  # "another session" holds the desktop
    try:
        with pytest.raises(GuardError, match="Another Claude session"):
            with core.action():
                pass
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    with core.action():  # free again
        pass


def test_apple_menu_is_off_limits(wa):
    pid = open_compose(wa)
    with pytest.raises(GuardError, match="Apple menu"):
        core.press_menu(WA, pid, ["Apple", "Shut Down…"])
