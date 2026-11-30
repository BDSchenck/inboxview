"""The command line: flags, paths, identities and exit codes."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from io import TextIOWrapper
from pathlib import Path

from rich.console import Console

from inboxview import __version__
from inboxview.app import build_snapshot
from inboxview.demo import demo_snapshot
from inboxview.evaluate import evaluate_dev
from inboxview.mail import normalize_address
from inboxview.model import Action, Entry, Snapshot, snapshot_to_dict
from inboxview.render import render_explanation, render_snapshot, safe
from inboxview.rules import RulesBackend

COMMANDS = {"triage": 0, "explain": 1, "done": 1, "show": 1, "eval": 0}

USAGE = """\
inboxview --mailbox PATH --me ADDRESS [--me ADDRESS ...] [--json]
       inboxview triage [--backend rules] [--json]
       inboxview explain LETTER
       inboxview done LETTER
       inboxview show LETTER
       inboxview --demo [--json]
       inboxview eval"""

EPILOG = """\
Every command except --demo and eval needs a mailbox and your own address, from the flags or
from INBOXVIEW_MAILBOX and INBOXVIEW_ME (comma-separated). Nothing is ever written to the mailbox;
letters and your own calls are kept in INBOXVIEW_STATE_DIR or your user state directory."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inboxview",
        usage=USAGE,
        description="Who is waiting on you in a mailbox.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--mailbox", metavar="PATH", help="a folder of .eml files, or a Maildir")
    parser.add_argument("--me", action="append", metavar="ADDRESS", help="one of your addresses")
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the whole snapshot, including addresses and message text",
    )
    parser.add_argument("--demo", action="store_true", help="a synthetic mailbox, offline")
    parser.add_argument("--backend", choices=["rules"], help="what judges new mail (triage)")
    parser.add_argument("--version", action="version", version=f"inboxview {__version__}")
    return parser


def _state_home() -> Path:
    if configured := os.environ.get("INBOXVIEW_STATE_DIR", "").strip():
        return Path(configured).expanduser().absolute()
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "inboxview"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "inboxview"
    return Path(os.environ.get("XDG_STATE_HOME") or home / ".local" / "state") / "inboxview"


def _error(message: str, code: int) -> int:
    print(f"inboxview: {safe(message)}", file=sys.stderr)
    return code


def _find(snapshot: Snapshot, letter: str) -> Entry | None:
    return next((e for e in snapshot.entries if e.conversation.letter == letter), None)


def _run(args: argparse.Namespace, words: list[str], parser: argparse.ArgumentParser) -> int:
    command = words[0] if words else "triage"
    if command not in COMMANDS:
        parser.error(f"unknown command or option: {safe(command)}")
    if len(words) - 1 > COMMANDS[command]:
        parser.error(f"unexpected argument: {safe(words[-1])}")
    if len(words) - 1 < COMMANDS[command] and words:
        parser.error(f"{command} needs a letter")
    if args.demo and (words or args.mailbox or args.me):
        parser.error("--demo takes no command, mailbox or address")
    if args.json and command != "triage":
        parser.error("--json goes with the readout, triage and --demo")
    if args.backend and words != ["triage"]:
        parser.error("--backend goes with triage")

    if command == "eval":
        print(evaluate_dev())
        return 0

    letter = words[1].lower() if len(words) > 1 else ""
    action: tuple[Action, str] | None = None
    if command == "done":
        action = ("done", letter)
    elif command == "show":
        action = ("show", letter)

    if args.demo:
        snapshot = demo_snapshot()
    else:
        mailbox = args.mailbox or os.environ.get("INBOXVIEW_MAILBOX", "").strip()
        listed = args.me or os.environ.get("INBOXVIEW_ME", "").split(",")
        addresses = [a for a in listed if a.strip()]
        if not mailbox or not addresses:
            parser.error("needs --mailbox PATH and --me ADDRESS (or try inboxview --demo)")
        try:
            own = frozenset(normalize_address(a) for a in addresses)
        except ValueError as error:
            parser.error(f"not a usable --me address: {safe(str(error))}")
        try:
            snapshot = build_snapshot(
                Path(mailbox).expanduser().absolute(),
                state_home=_state_home(),
                own=own,
                backend=RulesBackend(),
                now=datetime.now().astimezone(),
                action=action,
            )
        except LookupError:
            if action is None:
                raise
            return _error(f"no conversation {letter}", 2)

    console = Console(markup=False, highlight=False, emoji=False)
    if args.json:
        print(json.dumps(snapshot_to_dict(snapshot)))
    elif command == "explain":
        entry = _find(snapshot, letter)
        if entry is None:
            return _error(f"no conversation {letter}", 2)
        console.print(render_explanation(entry, width=console.width))
    elif action:
        section = "NEEDS YOU" if command == "show" else "CLEARED"
        console.print(f"{letter} is in {section}. See why: inboxview explain {letter}")
    else:
        console.print(render_snapshot(snapshot, width=console.width))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe may use a code page that lacks the readout's own symbols.
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = _parser()
    try:
        args, words = parser.parse_known_args(argv)
        return _run(args, words, parser)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 0
    except Exception as error:  # the boundary: report any failure without a traceback of mail
        return _error(str(error) or type(error).__name__, 1)
