"""The command line: flags, paths, identities and exit codes."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from functools import partial
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple, TextIO

from rich.console import Console

from inboxview import __version__
from inboxview.app import build_snapshot, triage
from inboxview.ask import answer
from inboxview.claude import DEFAULT_MODEL, ClaudeBackend, ModelBackend
from inboxview.demo import DEMO_NOW, DEMO_OWN, demo_snapshot, materialize_dev, play
from inboxview.draft import draft, outside, write_new
from inboxview.evaluate import evaluate_dev, load_cases, report
from inboxview.mail import normalize_address
from inboxview.manager import launch
from inboxview.model import Action, Entry, Snapshot, snapshot_to_dict
from inboxview.render import render_explanation, render_snapshot, safe
from inboxview.replay import RecordingBackend, ReplayBackend
from inboxview.rules import RulesBackend
from inboxview.watch import Shown, run_watch, signature

COMMANDS = {
    "triage": 0,
    "explain": 1,
    "done": 1,
    "show": 1,
    "eval": 0,
    "ask": 1,
    "draft": 1,
    "manager": 0,
}

USAGE = """\
inboxview --mailbox PATH --me ADDRESS [--me ADDRESS ...] [--json | --watch]
       inboxview triage [--backend rules|claude|replay] [--limit N] [--json]
       inboxview explain LETTER
       inboxview done LETTER
       inboxview show LETTER
       inboxview ask "QUESTION" [--backend claude|replay]
       inboxview draft LETTER [--body TEXT] [--out PATH] [--backend claude|replay]
       inboxview manager [--no-split]
       inboxview --demo [--with-manager | --json]
       inboxview eval [--backend rules|claude|replay]
       with --backend claude|replay: [--model M] [--recordings PATH]"""

EPILOG = """\
The claude backend runs your own claude command, which sends mail to Claude under your account.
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
    parser.add_argument(
        "--watch", action="store_true", help="full screen: arrows select, Enter explains, q quits"
    )
    parser.add_argument("--demo", action="store_true", help="a synthetic mailbox, offline")
    parser.add_argument(
        "--with-manager", action="store_true", help="a scripted session beside it (--demo)"
    )
    parser.add_argument("--backend", choices=["rules", "claude", "replay"], help="what judges")
    parser.add_argument("--model", help=f"the Claude model (default {DEFAULT_MODEL})")
    parser.add_argument("--recordings", metavar="PATH", help="answers to replay or to add to")
    parser.add_argument("--limit", type=int, metavar="N", help="judge at most N (triage)")
    parser.add_argument("--body", metavar="TEXT", help="your own words; asks no model (draft)")
    parser.add_argument("--out", metavar="PATH", help="a new file for the draft")
    parser.add_argument("--no-split", action="store_true", help="open no pane (manager)")
    parser.add_argument("--state-dir", metavar="PATH", help="where letters and calls are kept")
    parser.add_argument("--version", action="version", version=f"inboxview {__version__}")
    return parser


class Setting(NamedTuple):
    """What a command takes from its surroundings, so the demo can give its own."""

    out: TextIO | None = None
    now: datetime | None = None
    state_home: Path | None = None
    width: int | None = None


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


def _check_options(args: argparse.Namespace, command: str, parser: argparse.ArgumentParser) -> None:
    """Refuse an option that would otherwise be ignored."""
    asks = command in ("ask", "draft")
    if args.backend and not asks and command not in ("triage", "eval"):
        parser.error("--backend goes with triage, ask, draft and eval")
    args.backend = args.backend or ("claude" if asks else "rules")
    options = args.model or args.recordings or args.limit is not None
    if args.backend == "rules" and (asks or options):
        parser.error("ask, draft and the model options need --backend claude or replay")
    if args.limit is not None and (command != "triage" or args.limit < 1):
        parser.error("--limit goes with triage and is at least 1")
    if (args.body is not None or args.out) and command != "draft":
        parser.error("--body and --out go with draft")
    if args.backend == "replay" and not args.recordings:
        parser.error("--backend replay needs --recordings PATH")


def _model_backend(args: argparse.Namespace, mailbox: Path | None) -> ModelBackend | None:
    if args.backend == "rules":
        return None
    backend = ClaudeBackend(args.model or DEFAULT_MODEL)
    if not args.recordings:
        return backend
    path = Path(args.recordings).expanduser().absolute()
    if mailbox is not None:
        outside(path, mailbox)
    if args.backend == "replay":
        return ReplayBackend(path, backend.model)
    return RecordingBackend(backend, path)


def _evaluate(backend: ModelBackend) -> str:
    """The development report with a model judging, and what became of its calls."""
    cases, version = load_cases()
    with TemporaryDirectory(prefix="inboxview-", ignore_cleanup_errors=True) as temporary:
        home = Path(temporary).resolve()
        materialize_dev(home / "mail")
        mail, state = home / "mail", home / "state"
        result = triage(mail, state_home=state, own=DEMO_OWN, backend=backend, now=DEMO_NOW)
    entries = result.snapshot.entries
    # An unrecorded answer is no answer: its thread is scored as missing, not as the rules' call.
    scored = [e for e in entries if e.conversation.revision not in result.missed]
    missed = [e for e in entries if e.conversation.revision in result.missed]
    # Evaluation has no user calls, so whatever is not Claude's is the rules' standing in.
    fallbacks = sum(e.decision.actor != "claude" for e in scored)
    lines = [
        f"BACKEND {backend.name} {backend.model}",
        f"  calls          {result.calls}",
        f"  fallbacks      {fallbacks} (scored with the rules' answer)",
        f"  replay misses  {len(result.missed)} (scored as failures, shown as missing)",
        *(f"  ! {safe(notice)}" for notice in result.snapshot.notices),
    ]
    top = []
    if result.stopped:  # before the scores, which are not the model's alone
        failed = fallbacks - result.unasked
        top = [
            f"! {backend.name} stopped early: {safe(result.stopped)}. The remaining {result.unasked} of "
            f"{len(entries)} threads",
            "! were scored with the rules' answers, so every number below is a mixed result:",
            f"! {len(scored) - fallbacks} threads by {backend.name}, {fallbacks} by the rules "
            f"({result.unasked} not answered before the stop, {failed} refused or failed).",
            "",
        ]
    return "\n".join([*top, report(cases, scored, version, missed), "", *lines])


def _ask(question: str, shown: Snapshot, backend: ModelBackend, own: frozenset[str]) -> str:
    found = answer(question, [e.conversation for e in shown.entries], backend.raw, own=own)
    if found.refused:
        return found.reason
    lines = []
    for claim in found.claims:
        sent = claim.message.sent_at
        when = f"{sent.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC" if sent else "undated"
        who = safe(claim.message.from_header) or "unknown sender"
        lines += [safe(claim.text), f"  “{safe(claim.quote)}”  {who}, {when}"]
    return "\n".join(lines)


def _run(
    args: argparse.Namespace,
    words: list[str],
    parser: argparse.ArgumentParser,
    given: Setting,
) -> int:
    command = words[0] if words else "triage"
    if command not in COMMANDS:
        parser.error(f"unknown command or option: {safe(command)}")
    if len(words) - 1 > COMMANDS[command]:
        parser.error(f"unexpected argument: {safe(words[-1])}")
    if len(words) - 1 < COMMANDS[command] and words:
        parser.error(f"{command} needs a {'question' if command == 'ask' else 'letter'}")
    if args.demo and (words or args.mailbox or args.me):
        parser.error("--demo takes no command, mailbox or address")
    if args.json and command != "triage":
        parser.error("--json goes with the readout, triage and --demo")
    if args.watch and (words or args.demo or args.json):
        parser.error("--watch goes with the readout alone")
    if args.with_manager and (not args.demo or args.json):
        parser.error("--with-manager goes with --demo, and not with --json")
    if args.no_split and command != "manager":
        parser.error("--no-split goes with manager")
    if args.state_dir and (args.demo or command == "eval"):
        parser.error("--state-dir goes with a mailbox")
    _check_options(args, words[0] if words else "", parser)

    if command == "eval":
        judge = _model_backend(args, None)
        print(_evaluate(judge) if judge else evaluate_dev())
        return 0

    letter = words[1].lower() if len(words) > 1 else ""
    action: tuple[Action, str] | None = None
    if command == "done":
        action = ("done", letter)
    elif command == "show":
        action = ("show", letter)

    if args.with_manager:
        return play(Console(file=given.out, width=given.width, markup=False, highlight=False))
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
        root = Path(mailbox).expanduser().absolute()
        home = given.state_home or _state_home()
        if args.state_dir:
            home = Path(args.state_dir).expanduser().absolute()
        if command == "manager":
            return launch(root, sorted(own), home, env=os.environ, split=not args.no_split)
        now = given.now or datetime.now().astimezone()
        judge = _model_backend(args, root)

        def look(at: datetime = now, **more: Any) -> Snapshot:
            rules = RulesBackend()
            return build_snapshot(root, state_home=home, own=own, backend=rules, now=at, **more)

        if args.watch:
            screen = Console(markup=False, highlight=False, emoji=False)
            if not screen.is_terminal:
                return _error("--watch needs an interactive terminal", 2)
            if not root.is_dir():
                return _error("that mailbox is not a folder", 1)
            return run_watch(
                screen,
                lambda: Shown(look(datetime.now().astimezone())),
                changed=partial(signature, root),
            )

        try:
            if command == "triage" and judge is not None:
                snapshot = triage(
                    root, state_home=home, own=own, backend=judge, now=now, limit=args.limit
                ).snapshot
            else:
                snapshot = look(action=action)
        except LookupError:
            if action is None:
                raise
            return _error(f"no conversation {letter}", 2)
        if command == "ask":
            assert judge is not None
            print(_ask(words[1], snapshot, judge, own), file=given.out)
            return 0
        if command == "draft":
            assert judge is not None
            entry = _find(snapshot, letter)
            if entry is None:
                return _error(f"no conversation {letter}", 2)
            out = Path(args.out) if args.out else None
            if out is not None and os.path.lexists(outside(out, root)):
                return _error("that file already exists", 1)
            text = draft(entry, own, judge.raw, args.body).text()
            if out is not None:
                write_new(out, root, text)
                text = f"draft written to {safe(str(out))}\n"
            print(text, end="", file=given.out)
            look(drafted=1)
            return 0

    console = Console(file=given.out, width=given.width, markup=False, highlight=False, emoji=False)
    if args.json:
        print(json.dumps(snapshot_to_dict(snapshot)), file=given.out)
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


def main(argv: Sequence[str] | None = None, given: Setting | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe may use a code page that lacks the readout's own symbols.
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = _parser()
    try:
        args, words = parser.parse_known_args(argv)
        return _run(args, words, parser, given or Setting())
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 0
    except Exception as error:  # the boundary: report any failure without a traceback of mail
        return _error(str(error) or type(error).__name__, 1)
