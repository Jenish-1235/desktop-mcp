"""Safety layer: app allowlist, hard blocklist, risky-action detection, user confirmation, audit log.

Nothing in here depends on pyobjc so it can be unit-tested anywhere.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

CONFIG_PATH = Path(
    os.environ.get("DESKTOP_MCP_CONFIG", "~/.config/desktop-mcp/config.toml")
).expanduser()
LOG_PATH = Path(
    os.environ.get("DESKTOP_MCP_LOG", "~/.local/state/desktop-mcp/actions.jsonl")
).expanduser()

# Apps that can never be controlled, even with allow_all = true. This is the minimal floor:
# Terminals/IDEs/Claude: Claude could type into its own session and approve its own permission prompts.
# Password prompts, keychains and password managers: Claude must never enter passwords.
HARD_BLOCKED: frozenset[str] = frozenset(
    {
        # terminals
        "com.apple.Terminal",
        "com.googlecode.iterm2",
        "com.mitchellh.ghostty",
        "dev.warp.Warp-Stable",
        "net.kovidgoyal.kitty",
        "io.alacritty",
        "org.alacritty",
        "com.github.wez.wezterm",
        "co.zeit.hyper",
        # editors / IDEs
        "com.microsoft.VSCode",
        "com.microsoft.VSCodeInsiders",
        "com.todesktop.230313mzl4w4u92",  # Cursor
        "dev.zed.Zed",
        "com.exafunction.windsurf",
        "com.apple.dt.Xcode",
        # Claude itself
        "com.anthropic.claudefordesktop",
        # password prompts, keychains, password managers
        "com.apple.keychainaccess",
        "com.apple.Passwords",
        "com.apple.SecurityAgent",
        "com.apple.loginwindow",
        "com.1password.1password",
        "com.agilebits.onepassword7",
        "com.bitwarden.desktop",
    }
)
HARD_BLOCKED_PREFIXES: tuple[str, ...] = ("com.jetbrains.", "com.apple.dt.")

# Labels of controls whose activation has outside effects. Matching ones need the user's OK.
RISKY_LABEL = re.compile(
    r"\b(send|submit|post|publish|reply|forward|share|delete|remove|erase|trash|"
    r"pay|buy|purchase|order|checkout|transfer|confirm|allow|accept|agree|install|"
    r"sign ?in|log ?in|sign ?up|subscribe|unsubscribe|call|invite)\b",
    re.IGNORECASE,
)


class GuardError(ToolError):
    """Raised when an action is refused by the safety layer. Subclasses ToolError so the MCP SDK
    passes the message through to Claude instead of a bare 'Error executing tool'."""


@dataclass(frozen=True)
class Config:
    allowed_apps: frozenset[str] = field(default_factory=frozenset)
    allow_all: bool = False
    whatsapp_trusted_chats: frozenset[str] = field(default_factory=frozenset)
    type_delay: float = 0.03
    click_delay: float = 0.5


def load_config(path: Path | None = None) -> Config:
    """Read the config fresh on every call so edits apply without restarting the server."""
    path = path or CONFIG_PATH
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        data = tomllib.load(f)
    apps = data.get("allowed_apps", [])
    if not isinstance(apps, list) or not all(isinstance(a, str) for a in apps):
        raise GuardError(f"{path}: allowed_apps must be a list of bundle id strings")
    allow_all = data.get("allow_all", False)
    if not isinstance(allow_all, bool):
        raise GuardError(f"{path}: allow_all must be true or false")
    trusted = data.get("whatsapp_trusted_chats", [])
    if not isinstance(trusted, list) or not all(isinstance(t, str) for t in trusted):
        raise GuardError(f"{path}: whatsapp_trusted_chats must be a list of chat names")
    delay = float(data.get("type_delay", 0.03))
    click_delay = float(data.get("click_delay", 0.5))
    return Config(
        allowed_apps=frozenset(apps),
        allow_all=allow_all,
        whatsapp_trusted_chats=frozenset(normalize_name(t) for t in trusted if t.strip()),
        type_delay=max(0.0, min(delay, 0.5)),
        click_delay=max(0.0, min(click_delay, 5.0)),
    )


_BIDI = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"))


def normalize_name(name: str) -> str:
    """Drop invisible direction marks and collapse whitespace so UI labels compare reliably."""
    return " ".join(name.translate(_BIDI).split())


_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def same_text(field: str, typed: str) -> bool:
    """Field content equals what was typed, ignoring direction marks, whitespace runs and the
    smart-quote substitution macOS may apply while typing."""
    return normalize_name(field).translate(_QUOTES) == normalize_name(typed).translate(_QUOTES)


WHATSAPP = "net.whatsapp.WhatsApp"
WHATSAPP_CHAT_PREFIX = "Messages in chat with "


def is_trusted_chat(bundle_id: str, open_chat: str | None, cfg: Config) -> bool:
    """True only for WhatsApp when the open chat's exact name is in whatsapp_trusted_chats."""
    if bundle_id != WHATSAPP or not open_chat:
        return False
    return normalize_name(open_chat) in cfg.whatsapp_trusted_chats


def is_blocked(bundle_id: str | None) -> bool:
    if not bundle_id:
        return True
    return bundle_id in HARD_BLOCKED or bundle_id.startswith(HARD_BLOCKED_PREFIXES)


def app_status(bundle_id: str | None, cfg: Config) -> str:
    if is_blocked(bundle_id):
        return "blocked"
    return "allowed" if cfg.allow_all or bundle_id in cfg.allowed_apps else "not-allowed"


def check_allowed(bundle_id: str, cfg: Config) -> None:
    status = app_status(bundle_id, cfg)
    if status == "blocked":
        raise GuardError(f"{bundle_id} is on the hard blocklist and cannot be controlled.")
    if status == "not-allowed":
        raise GuardError(
            f"{bundle_id} is not in allowed_apps in {CONFIG_PATH}. "
            "Ask the user to add it themselves if they want Claude to control it."
        )


def is_risky(label: str | None) -> bool:
    return bool(label and RISKY_LABEL.search(label))


# Roles a person actually activates. Static text, groups and message bubbles are excluded, so a
# chat preview that merely mentions "call" or "send" no longer triggers a dialog.
CONTROL_ROLES = frozenset(
    {"AXButton", "AXMenuItem", "AXMenuButton", "AXLink", "AXPopUpButton", "AXCheckBox",
     "AXRadioButton", "AXMenuBarItem", ""}  # "" = unknown role: stay cautious
)
MAX_CONTROL_NAME = 60


def is_risky_control(role: str | None, label: str | None) -> bool:
    """Risky only when a real control's own name (the part before ' | ', which is usually a
    preview or a hint) reads like send/delete/pay/... ."""
    if not label or (role or "") not in CONTROL_ROLES:
        return False
    name = normalize_name(label).split(" | ")[0]
    return len(name) <= MAX_CONTROL_NAME and is_risky(name)


def confirm(message: str, timeout: int = 60) -> bool:
    """Ask the user with a native macOS dialog. Default button is Deny; timing out denies."""
    script = [
        "on run argv",
        'set r to display dialog (item 1 of argv) with title "desktop-mcp: confirm action" '
        'buttons {"Deny", "Allow"} default button "Deny" cancel button "Deny" '
        f"with icon caution giving up after {int(timeout)}",
        'if gave up of r then return "Deny"',
        "return button returned of r",
        "end run",
    ]
    cmd = ["osascript"]
    for line in script:
        cmd += ["-e", line]
    cmd.append(message)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "Allow"


def log_action(action: str, **fields: object) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "action": action, **fields}
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
