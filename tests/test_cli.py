import pytest

from desktop_mcp import cli


def test_parse_at():
    assert cli.parse_at("08:05") == (8, 5)
    assert cli.parse_at("23:59") == (23, 59)
    for bad in ("24:00", "8", "08:60", "noon"):
        with pytest.raises(ValueError):
            cli.parse_at(bad)


def test_parse_days():
    assert cli.parse_days(None) is None and cli.parse_days("daily") is None
    assert cli.parse_days("mon-fri") == [1, 2, 3, 4, 5]
    assert cli.parse_days("sat,sun") == [0, 6]
    assert cli.parse_days("fri-mon") == [0, 1, 5, 6]  # wraps over the weekend
    with pytest.raises(ValueError):
        cli.parse_days("funday")


def test_build_plist(tmp_path):
    p = cli.build_plist("ab12", "Alex Kim", "gm", 8, 0, [1, 2], "/venv/bin/python", tmp_path)
    assert p["Label"] == "dev.desktop-mcp.send.ab12"
    assert p["ProgramArguments"] == ["/venv/bin/python", "-m", "desktop_mcp.cli", "send", "--chat", "Alex Kim", "--text", "gm"]
    assert p["StartCalendarInterval"] == [{"Weekday": 1, "Hour": 8, "Minute": 0}, {"Weekday": 2, "Hour": 8, "Minute": 0}]
    daily = cli.build_plist("x", "A", "t", 7, 30, None, "py", tmp_path)
    assert daily["StartCalendarInterval"] == {"Hour": 7, "Minute": 30}


def test_send_refuses_untrusted_chat(wa, capsys):
    assert cli.main(["send", "--chat", "Jordan Park", "--text", "hi"]) == 2
    assert "not in whatsapp_trusted_chats" in capsys.readouterr().err
    assert not wa.s.messages


def test_send_to_trusted_chat_unattended(wa):
    assert cli.main(["send", "--chat", "Alex Kim", "--text", "good morning"]) == 0
    assert "good morning" in wa.s.messages["Alex Kim"][-1]


def test_schedule_add_refuses_untrusted(wa, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "AGENTS_DIR", tmp_path / "agents")
    assert cli.main(["schedule", "add", "--chat", "Jordan Park", "--text", "x", "--at", "08:00"]) == 2
    assert not (tmp_path / "agents").exists()
