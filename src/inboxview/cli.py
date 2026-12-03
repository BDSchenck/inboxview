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
from rich.text import Text

from inboxview import __version__
from inboxview.app import build_snapshot, triage
from inboxview.ask import NO_PROOF, UNCHECKED, NoSearchableWords, answer, listed
from inboxview.claude import DEFAULT_MODEL, ClaudeBackend, ModelBackend
from inboxview.demo import DEMO_NOW, DEMO_OWN, demo_snapshot, draw_demo, materialize_dev, play
from inboxview.draft import DraftRefused, UnclearRecipient, destination, draft, outside, write_new
from inboxview.evaluate import evaluate_dev, load_cases, report
from inboxview.mail import CUT, NO_TEXT, PART_UNREAD, normalize_address
from inboxview.manager import launch
from inboxview.model import Action, Entry, Snapshot, snapshot_to_dict
from inboxview.render import (
    list_lines,
    list_rows,
    notices,
    render_explanation,
    render_snapshot,
    safe,
)
from inboxview.replay import RecordingBackend, ReplayBackend
from inboxview.rules import RulesBackend
from inboxview.state import UnknownLetterError, _decode, _lock, _read, _state_path
from inboxview.watch import Shown, run_watch, signature

COMMANDS = {
    "triage": 0,
    "list": 0,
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
       inboxview list [--json]
       inboxview explain LETTER
       inboxview done LETTER
       inboxview show LETTER
       inboxview ask "QUESTION" [--backend claude|replay]
       inboxview draft LETTER [--for ADDRESS] [--body TEXT] [--out PATH] [--backend claude|replay]
       inboxview manager [--no-split]
       inboxview --demo [--with-manager | --json | --watch]
       inboxview eval [--backend rules|claude|replay]
       with --backend claude|replay: [--model M] [--recordings PATH]"""

EPILOG = """\
The claude backend runs your own claude command, which sends mail to Claude under your account.
Every command except --demo and eval needs a mailbox and your own address, from the flags or
from INBOXVIEW_MAILBOX and INBOXVIEW_ME (comma-separated). Nothing is ever written to the mailbox;
letters, done and show are kept in INBOXVIEW_STATE_DIR or your user state directory."""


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
        help="print the whole snapshot, including addresses and message text; list has no text",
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
    parser.add_argument(
        "--for", dest="to", metavar="ADDRESS", help="who the draft must be for, or none is made"
    )
    parser.add_argument("--body", metavar="TEXT", help="your own words; asks no model (draft)")
    parser.add_argument("--out", metavar="PATH", help="a new file for the draft")
    parser.add_argument("--no-split", action="store_true", help="open no pane (manager)")
    parser.add_argument("--state-dir", metavar="PATH", help="where letters, done and show are kept")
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


def _same_path(given: str, fixed: str) -> bool:
    return Path(given).expanduser().resolve() == Path(fixed).expanduser().resolve()


def _same_addresses(given: list[str], fixed: str) -> bool:
    try:
        wanted = {normalize_address(a) for a in given}
        return wanted == {normalize_address(a) for a in fixed.split(",") if a.strip()}
    except ValueError:
        return False


def _check_locked(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """In a locked session the environment says which mailbox this is, and no option may differ."""
    for option, variable, same in (
        ("mailbox", "INBOXVIEW_MAILBOX", _same_path),
        ("me", "INBOXVIEW_ME", _same_addresses),
        ("state_dir", "INBOXVIEW_STATE_DIR", _same_path),
    ):
        given, fixed = getattr(args, option), os.environ.get(variable, "").strip()
        if given is None:
            continue
        if not fixed or not same(given, fixed):
            flag = "--" + option.replace("_", "-")
            parser.error(f"INBOXVIEW_LOCKED is set, so {flag} must be what {variable} says")
        setattr(args, option, None)  # what was checked is what is used
    if args.out and not Path(args.out).is_absolute():
        parser.error(
            "INBOXVIEW_LOCKED is set, so --out must be an absolute path: "
            "this session's own folder is temporary"
        )


def _find(snapshot: Snapshot, letter: str, root: Path, home: Path) -> Entry:
    """The conversation with this letter, or that the one with this letter has joined."""
    entries = {e.conversation.letter: e for e in snapshot.entries}
    if letter not in entries:
        path = _state_path(root, home)
        with _lock(path.with_suffix(".lock")):
            data = _read(path)
        threads = _decode(path, data).threads.values() if data is not None else ()
        letter = next((t.letter for t in threads if letter in t.aliases), letter)
    if letter in entries:
        return entries[letter]
    partly = snapshot.incomplete or snapshot.skipped
    hint = "; the mailbox could not be read completely" if partly else ""
    raise UnknownLetterError(f"no conversation {letter!r}{hint}")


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
    if args.to is not None and command != "draft":
        parser.error("--for goes with draft")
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
    return RecordingBackend(backend, path, mailbox)


def _evaluate(backend: ModelBackend) -> str:
    """The development report with a model judging, and what became of its calls."""
    cases, version = load_cases()
    with TemporaryDirectory(prefix="inboxview-", ignore_cleanup_errors=True) as temporary:
        home = Path(temporary).resolve()
        materialize_dev(home / "mail")
        mail, state = home / "mail", home / "state"
        result = triage(mail, state_home=state, own=DEMO_OWN, backend=backend, now=DEMO_NOW)
    entries = result.snapshot.entries
    # An unrecorded answer is no answer: its thread is scored as missing, not with the rules' answer.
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


def _unread(shown: Snapshot) -> list[str]:
    """What the mailbox holds that is in no conversation, or not in full."""
    unread = [f"files that could not be read: {shown.skipped}"] if shown.skipped else []
    if shown.incomplete:
        unread.append("part of this mailbox, which was not read")
    partial = (NO_TEXT, PART_UNREAD, CUT)
    return unread + [notice for notice in shown.notices if notice.startswith(partial)]


def _ask(
    question: str, shown: Snapshot, backend: ModelBackend, own: frozenset[str]
) -> tuple[str, int]:
    """What to print, and the exit code: 0 for checked claims, and 3 without any."""
    found = answer(question, [e.conversation for e in shown.entries], backend.raw, own=own)
    if not found.claims:
        if found.reason == UNCHECKED:
            return f"{found.reason}; look at {listed(found.letters)}", 3
        lines = [found.reason]
        if found.letters:
            lines.append(f"  not read: {listed(found.letters)}")
        lines += [f"  not read: {safe(each)}" for each in _unread(shown)]
        return "\n".join([*lines, NO_PROOF]), 3
    lines = []
    for claim in found.claims:
        sent = claim.message.sent_at
        when = f"{sent.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC" if sent else "undated"
        who = safe(claim.message.from_header) or "unknown sender"
        lines += [safe(claim.text), f"  “{safe(claim.quote)}”  {who}, {when}"]
    return "\n".join(lines), 0


def _candidates(letter: str, refused: UnclearRecipient) -> str:
    """Why there is no draft, and the people it could have been for."""
    lines = [f"inboxview: no draft for {letter}: {safe(str(refused))}"]
    for message in refused.candidates:
        sent = message.sent_at
        when = f"{sent.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC" if sent else "undated"
        who = safe(message.from_header) or "unknown sender"
        lines.append(f"  {who}  {when}  {safe(message.subject) or '(no subject)'}")
    return "\n".join([*lines, "write to the one you mean yourself"])


def _gap(shown: Snapshot) -> str:
    """Why this read cannot be drafted from: a message that is missing could change who is meant."""
    if not shown.skipped and not shown.incomplete:
        return ""
    reasons = [n for n in shown.notices if n.startswith(("files ", "mailbox not read"))]
    return ": ".join(["the mailbox could not be read completely", *reasons])


def _would_go_to(entry: Entry, own: frozenset[str], gap: str) -> str:
    """What explain says of a draft, on the same grounds that draft goes by."""
    try:
        if gap:
            raise DraftRefused(gap)
        to = ", ".join(destination(entry, own)[1])
    except DraftRefused as refused:
        return f"no draft would be made: {safe(str(refused))}"
    return f"a draft would go to: {safe(to)}"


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
    if args.json and command not in ("triage", "list"):
        parser.error("--json goes with the readout, triage, list and --demo")
    if args.watch and (words or args.json or args.with_manager):
        parser.error("--watch goes with the readout or --demo alone")
    if args.with_manager and (not args.demo or args.json):
        parser.error("--with-manager goes with --demo, and not with --json")
    if args.no_split and command != "manager":
        parser.error("--no-split goes with manager")
    if args.state_dir and (args.demo or command == "eval"):
        parser.error("--state-dir goes with a mailbox")
    _check_options(args, words[0] if words else "", parser)
    # The demo gives its own state, and then the options are its own too.
    if os.environ.get("INBOXVIEW_LOCKED", "").strip() == "1" and given.state_home is None:
        _check_locked(args, parser)
        if command == "draft" and args.to is None:
            parser.error(
                "INBOXVIEW_LOCKED is set, so draft needs --for ADDRESS: the address that explain "
                "says a draft would go to"
            )

    if command == "eval":
        # Its mail is synthetic, but the recordings must not land in a mailbox that is the user's.
        real = args.mailbox or os.environ.get("INBOXVIEW_MAILBOX", "").strip()
        judge = _model_backend(args, Path(real).expanduser().absolute() if real else None)
        print(_evaluate(judge) if judge else evaluate_dev())
        return 0

    lettered = len(words) > 1 and command != "ask"
    letter = words[1].lower() if lettered else ""
    action: tuple[Action, str] | None = None
    if command == "done":
        action = ("done", letter)
    elif command == "show":
        action = ("show", letter)

    if args.with_manager:
        return play(Console(file=given.out, width=given.width, markup=False, highlight=False))
    entry: Entry | None = None
    joined = ""  # which conversation the one asked for is part of now
    if args.demo:
        snapshot = demo_snapshot()
        if args.watch:
            screen = Console(markup=False, highlight=False, emoji=False)
            if not screen.is_terminal:
                return _error("--watch needs an interactive terminal", 2)
            return run_watch(screen, lambda: Shown(snapshot), draw=draw_demo)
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
        if root.is_file():
            return _error(
                "the mailbox is a file, and must be a folder of .eml files or a Maildir. "
                "For an .mbox export, see 'Use it on your own mail' in the README",
                1,
            )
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
            entry = _find(snapshot, letter, root, home) if lettered else None
        except UnknownLetterError as error:
            return _error(str(error), 2)
        if entry is not None and entry.conversation.letter != letter:
            joined = f"{letter} joined {entry.conversation.letter}"
            letter = entry.conversation.letter
        if command == "ask":
            assert judge is not None
            try:
                text, code = _ask(words[1], snapshot, judge, own)
            except NoSearchableWords as error:
                return _error(str(error), 2)  # nothing was searched
            print(text, file=given.out)
            return code
        if command == "draft":
            assert judge is not None and entry is not None
            if joined:  # stdout is the draft and nothing else
                print(f"inboxview: {joined}", file=sys.stderr)
            if gap := _gap(snapshot):
                return _error(f"no draft for {letter}: {gap}", 1)
            out = Path(args.out) if args.out else None
            if out is not None and os.path.lexists(outside(out, root)):
                return _error("that file already exists", 1)
            try:
                made = draft(entry, own, judge.raw, args.body, args.to)
            except UnclearRecipient as error:
                print(_candidates(letter, error), file=sys.stderr)
                return 2
            if made.note:
                print(f"inboxview: {made.note}", file=sys.stderr)
            text = made.text()
            if out is not None:
                write_new(out, root, text)
                text = f"draft written to {safe(str(out))}\nTo: {', '.join(made.to)}\n"
            print(text, end="", file=given.out)
            look(drafted=1)
            return 0

    console = Console(file=given.out, width=given.width, markup=False, highlight=False, emoji=False)
    if command == "list":
        if args.json:
            listed = {"conversations": list_rows(snapshot), "notices": notices(snapshot)}
            print(json.dumps(listed), file=given.out)
        else:  # one line each, however long
            console.print(Text("\n".join(list_lines(snapshot))), soft_wrap=True)
    elif args.json:
        print(json.dumps(snapshot_to_dict(snapshot)), file=given.out)
    elif command == "explain":
        assert entry is not None
        if joined:
            console.print(joined)
        console.print(render_explanation(entry, width=console.width))
        console.print(Text(f"\n{_would_go_to(entry, own, _gap(snapshot))}"), soft_wrap=True)
    elif action:
        section = "NEEDS YOU" if command == "show" else "CLEARED"
        prefix = f"{joined}. " if joined else ""
        console.print(f"{prefix}{letter} is in {section}. See why: inboxview explain {letter}")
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
