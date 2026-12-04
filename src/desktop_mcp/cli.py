"""Command line: send a WhatsApp message unattended, and schedule such sends with launchd.

  desktop-mcp-cli send --chat "Sam Lee '28" --text "Good morning!"
  desktop-mcp-cli schedule add --chat "Sam Lee '28" --text "Good morning!" --at 08:00 [--days mon-fri]
  desktop-mcp-cli schedule list
  desktop-mcp-cli schedule remove <id>

Unattended sends only go to chats in `whatsapp_trusted_chats`; anything that would need a
confirmation dialog is refused (nobody is there to answer it).
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
import uuid
from pathlib import Path

from . import guard

LABEL_PREFIX = "dev.desktop-mcp.send."
AGENTS_DIR = Path(os.environ.get("DESKTOP_MCP_AGENTS_DIR", "~/Library/LaunchAgents")).expanduser()
DAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def parse_at(at: str) -> tuple[int, int]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", at.strip())
    if not m:
        raise ValueError(f"--at must be HH:MM (24h), got {at!r}")
    return int(m.group(1)), int(m.group(2))


def parse_days(days: str | None) -> list[int] | None:
    """'mon-fri', 'sat,sun', 'daily'/None -> launchd weekday numbers (0=Sunday), None = every day."""
    if not days or days.strip().lower() in ("daily", "every", "all"):
        return None
    out: list[int] = []
    for part in days.lower().replace(" ", "").split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            if a not in DAYS or b not in DAYS:
                raise ValueError(f"Unknown day range {part!r}")
            i, j = DAYS[a], DAYS[b]
            out += list(range(i, j + 1)) if i <= j else list(range(i, 7)) + list(range(0, j + 1))
        elif part in DAYS:
            out.append(DAYS[part])
        else:
            raise ValueError(f"Unknown day {part!r}")
    return sorted(set(out))


def build_plist(job_id: str, chat: str, text: str, hour: int, minute: int,
                weekdays: list[int] | None, python: str, log_dir: Path) -> dict:
    if weekdays is None:
        interval: list[dict] | dict = {"Hour": hour, "Minute": minute}
    else:
        interval = [{"Weekday": d, "Hour": hour, "Minute": minute} for d in weekdays]
    return {
        "Label": LABEL_PREFIX + job_id,
        "ProgramArguments": [python, "-m", "desktop_mcp.cli", "send", "--chat", chat, "--text", text],
        "StartCalendarInterval": interval,
        "StandardOutPath": str(log_dir / f"schedule-{job_id}.log"),
        "StandardErrorPath": str(log_dir / f"schedule-{job_id}.log"),
        "ProcessType": "Interactive",
    }


def cmd_send(args: argparse.Namespace) -> int:
    from . import core, whatsapp  # imported lazily: macOS-only

    cfg = guard.load_config()
    if not guard.is_trusted_chat(guard.WHATSAPP, args.chat, cfg):
        print(f"Refusing: {args.chat!r} is not in whatsapp_trusted_chats; unattended sends need a trusted chat.",
              file=sys.stderr)
        return 2
    core.INTERACTIVE = False
    try:
        with core.action():
            print(whatsapp.send(args.chat, args.text))
        return 0
    except guard.GuardError as e:
        guard.log_action("cli_send_failed", chat=args.chat, error=str(e))
        print(f"Not sent: {e}", file=sys.stderr)
        return 1


def cmd_schedule(args: argparse.Namespace) -> int:
    if args.action == "list":
        jobs = sorted(AGENTS_DIR.glob(LABEL_PREFIX + "*.plist"))
        if not jobs:
            print("No scheduled messages.")
        for p in jobs:
            d = plistlib.loads(p.read_bytes())
            argv = d["ProgramArguments"]
            chat, text = argv[argv.index("--chat") + 1], argv[argv.index("--text") + 1]
            iv = d["StartCalendarInterval"]
            first = iv if isinstance(iv, dict) else iv[0]
            days = "daily" if isinstance(iv, dict) else ",".join(
                k for k, v in DAYS.items() if v in {x["Weekday"] for x in iv})
            print(f"{d['Label'].removeprefix(LABEL_PREFIX)}  {first['Hour']:02d}:{first['Minute']:02d} {days}  -> {chat!r}: {text!r}")
        return 0
    if args.action == "remove":
        p = AGENTS_DIR / f"{LABEL_PREFIX}{args.id}.plist"
        if not p.exists():
            print(f"No scheduled message {args.id}", file=sys.stderr)
            return 1
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(p)], capture_output=True)
        p.unlink()
        print(f"Removed {args.id}.")
        return 0
    # add
    cfg = guard.load_config()
    if not guard.is_trusted_chat(guard.WHATSAPP, args.chat, cfg):
        print(f"Refusing: {args.chat!r} is not in whatsapp_trusted_chats (exact name needed).", file=sys.stderr)
        return 2
    hour, minute = parse_at(args.at)
    weekdays = parse_days(args.days)
    job_id = uuid.uuid4().hex[:8]
    log_dir = guard.LOG_PATH.parent
    log_dir.mkdir(parents=True, exist_ok=True)
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    plist = build_plist(job_id, args.chat, args.text, hour, minute, weekdays, sys.executable, log_dir)
    path = AGENTS_DIR / f"{plist['Label']}.plist"
    path.write_bytes(plistlib.dumps(plist))
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        path.unlink()
        print(f"launchctl failed: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"Scheduled {job_id}: {hour:02d}:{minute:02d} {args.days or 'daily'} -> {args.chat!r}")
    print(f"Grant Accessibility to {os.path.realpath(sys.executable)} so it can type when you're not in a terminal.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="desktop-mcp-cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send", help="send a WhatsApp message to a trusted chat now")
    s.add_argument("--chat", required=True)
    s.add_argument("--text", required=True)
    s.set_defaults(fn=cmd_send)
    sc = sub.add_parser("schedule", help="manage scheduled messages")
    ssub = sc.add_subparsers(dest="action", required=True)
    a = ssub.add_parser("add")
    a.add_argument("--chat", required=True)
    a.add_argument("--text", required=True)
    a.add_argument("--at", required=True, help="HH:MM, 24h")
    a.add_argument("--days", help="daily (default), mon-fri, sat,sun ...")
    ssub.add_parser("list")
    r = ssub.add_parser("remove")
    r.add_argument("id")
    sc.set_defaults(fn=cmd_schedule)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
