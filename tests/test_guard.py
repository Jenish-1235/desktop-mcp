from pathlib import Path

import pytest

from desktop_mcp import guard


def write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(body)
    return p


def test_missing_config_allows_nothing(tmp_path):
    cfg = guard.load_config(tmp_path / "nope.toml")
    assert cfg.allowed_apps == frozenset()
    with pytest.raises(guard.GuardError, match="not in allowed_apps"):
        guard.check_allowed("net.whatsapp.WhatsApp", cfg)


def test_allowlisted_app_passes(tmp_path):
    cfg = guard.load_config(write(tmp_path, 'allowed_apps = ["net.whatsapp.WhatsApp"]'))
    guard.check_allowed("net.whatsapp.WhatsApp", cfg)
    assert guard.app_status("com.apple.Notes", cfg) == "not-allowed"


@pytest.mark.parametrize(
    "bundle_id",
    ["com.apple.Terminal", "com.googlecode.iterm2", "com.jetbrains.pycharm", "com.microsoft.VSCode",
     "com.anthropic.claudefordesktop", "com.apple.SecurityAgent", "com.1password.1password", None, ""],
)
def test_blocklist_beats_allowlist_and_allow_all(tmp_path, bundle_id):
    cfg = guard.load_config(
        write(tmp_path, f'allow_all = true\nallowed_apps = ["{bundle_id or ""}"]')
    )
    assert guard.app_status(bundle_id, cfg) == "blocked"
    if bundle_id:
        with pytest.raises(guard.GuardError, match="blocklist"):
            guard.check_allowed(bundle_id, cfg)


@pytest.mark.parametrize(
    "bundle_id",
    ["com.google.Chrome", "com.apple.Safari", "com.apple.systempreferences", "com.apple.Notes",
     "com.google.Chrome.app.cinhimbnkkaeohfgghhklpknlkffjgod"],
)
def test_allow_all(tmp_path, bundle_id):
    cfg = guard.load_config(write(tmp_path, "allow_all = true"))
    guard.check_allowed(bundle_id, cfg)
    assert guard.app_status(bundle_id, guard.load_config(write(tmp_path, ""))) == "not-allowed"


def test_trusted_chats(tmp_path):
    cfg = guard.load_config(
        write(tmp_path, 'whatsapp_trusted_chats = ["Alex Kim", "Sam Lee \'28", "You"]')
    )
    wa = guard.WHATSAPP
    assert guard.is_trusted_chat(wa, "Alex Kim", cfg)
    assert guard.is_trusted_chat(wa, "‎You", cfg)  # WhatsApp prefixes labels with LRM marks
    assert guard.is_trusted_chat(wa, "Sam  Lee '28", cfg)
    assert not guard.is_trusted_chat(wa, "Alex", cfg)  # exact match only
    assert not guard.is_trusted_chat(wa, "Jordan Park", cfg)
    assert not guard.is_trusted_chat(wa, None, cfg)
    assert not guard.is_trusted_chat("com.apple.MobileSMS", "You", cfg)  # WhatsApp only


def test_same_text():
    assert guard.same_text("hello 🫶", "hello 🫶")
    assert guard.same_text("‎hello", "hello")
    assert guard.same_text("it’s", "it's")  # smart quotes
    assert not guard.same_text("draft text hello", "hello")  # leftover draft
    assert not guard.same_text("", "hello")


def test_bad_config_rejected(tmp_path):
    with pytest.raises(guard.GuardError):
        guard.load_config(write(tmp_path, 'allowed_apps = "net.whatsapp.WhatsApp"'))


def test_type_delay_clamped(tmp_path):
    assert guard.load_config(write(tmp_path, "type_delay = 9")).type_delay == 0.5


@pytest.mark.parametrize(
    "label", ["Send", "send message", "Delete chat", "Pay now", "Sign in", "Confirm | button"]
)
def test_risky_labels(label):
    assert guard.is_risky(label)


@pytest.mark.parametrize("label", ["", None, "Search", "Sam", "Message", "Sender name", "Settings"])
def test_safe_labels(label):
    assert not guard.is_risky(label)


@pytest.mark.parametrize(
    "role, label, risky",
    [
        ("AXButton", "Send", True),
        ("AXMenuItem", "Delete chat", True),
        ("AXButton", "‎Start voice call with Sam Lee '28", True),
        # chat rows: only the name counts, not the preview that mentions a call
        ("AXButton", "Sam Lee '28 | ‎Voice call , ‎No answer, 7:03 PM | Double tap to open chat", False),
        ("AXStaticText", "Your message, call me, 8:00 PM", False),  # message bubbles aren't controls
        ("AXGroup", "Send", False),
        ("", "Send", True),  # unknown role: cautious
        ("AXButton", "x" * 70 + " send", False),  # long names are content, not a control name
    ],
)
def test_risky_control(role, label, risky):
    assert guard.is_risky_control(role, label) is risky
