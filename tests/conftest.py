"""Install the fake macOS layer before any desktop_mcp module that needs it is imported."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakemac import FakeMac  # noqa: E402

FAKE = FakeMac()
sys.modules["desktop_mcp.macos"] = FAKE  # type: ignore[assignment]

from desktop_mcp import core, guard  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.01)


@pytest.fixture
def wa(tmp_path, monkeypatch):
    """A fresh fake Mac with WhatsApp open, isolated config/log/lock, instant time."""
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        'allowed_apps = ["net.whatsapp.WhatsApp"]\n'
        'whatsapp_trusted_chats = ["Alex Kim", "Family"]\n'
        "type_delay = 0\nclick_delay = 0\n"
    )
    monkeypatch.setattr(guard, "CONFIG_PATH", cfg)
    monkeypatch.setattr(guard, "LOG_PATH", tmp_path / "actions.jsonl")
    monkeypatch.setattr(core, "LOCK_PATH", tmp_path / "action.lock")
    monkeypatch.setattr(core, "INTERACTIVE", True)
    core._typed.clear()
    clock = Clock()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    answers: list[bool] = []
    asked: list[str] = []

    def fake_confirm(message, timeout=60):
        asked.append(message)
        return answers.pop(0) if answers else False

    monkeypatch.setattr(guard, "confirm", fake_confirm)
    FAKE.reset()
    FAKE.answers, FAKE.asked, FAKE.cfg_path = answers, asked, cfg
    return FAKE


def log_actions(path: Path) -> list[str]:
    import json

    if not path.exists():
        return []
    return [json.loads(line)["action"] for line in path.read_text().splitlines()]
