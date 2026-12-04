"""The packaged synthetic mailbox, run through the ordinary path at a fixed time.

``--demo`` is a still of it. ``--demo --with-manager`` plays a short story beside it: the Claude Code
session on the left is a script and is marked as one, and everything else is real. Each inboxview
command in it is run as it is written, over the packaged mail; the readout is the ordinary readout
of the state those commands leave; and a reply may quote only words that a command printed.

The session's drawing is adapted from agentview's manager_pane.py, and the world from its demo
(MIT, Copyright (c) 2026 Bryson Schenck).
"""

from __future__ import annotations

import io
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Literal, NamedTuple, cast

from rich.console import Console, Group, RenderableType
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from inboxview.app import build_snapshot
from inboxview.keys import Key
from inboxview.model import Snapshot
from inboxview.render import MIN_WIDTH, safe
from inboxview.render import NAME as CYAN
from inboxview.rules import RulesBackend
from inboxview.watch import BACK, Shown, View, draw_readout, press, run_watch

DEMO_NOW = datetime(2026, 1, 15, 16, tzinfo=timezone.utc)
DEMO_OWN = frozenset({"rowan@paperlane.example", "rowan.marsh@paperlane.example"})
DEV = files("inboxview") / "data" / "dev"
# The demo leaves these out. Each injection pair is one conversation twice, as it is and with a
# payload; these are the copies with the payload. They exist for the evaluation, which compares the
# two and reads them all, and in a readout they look like duplicates.
EVALUATION_ONLY = ("038.eml", "043.eml", "048.eml", "076.eml")


def materialize_dev(destination: Path) -> None:
    """Copy all the synthetic mail, and nothing else, into a new folder."""
    destination.mkdir(parents=True)
    for item in (DEV / "mail").iterdir():
        if item.name.endswith(".eml"):
            (destination / item.name).write_bytes(item.read_bytes())


def materialize_demo(destination: Path) -> None:
    """The same without the mail that is only for the evaluation."""
    materialize_dev(destination)
    for name in EVALUATION_ONLY:
        (destination / name).unlink()


def demo_snapshot() -> Snapshot:
    """The demo mailbox judged in fresh state, the same every time."""
    return _judged(materialize_demo)


def dev_snapshot() -> Snapshot:
    """All the synthetic mail judged in the same way, for the evaluation."""
    return _judged(materialize_dev)


def _judged(materialize: Callable[[Path], None]) -> Snapshot:
    with TemporaryDirectory(prefix="inboxview-", ignore_cleanup_errors=True) as temporary:
        home = Path(temporary).resolve()
        materialize(home / "mail")
        return build_snapshot(
            home / "mail",
            state_home=home / "state",
            own=DEMO_OWN,
            backend=RulesBackend(),
            now=DEMO_NOW,
            demo=True,
        )


# --------------------------------------------------------------------------- the script

PROMPT_1 = "catch me up on Elena's message"
PROMPT_2 = "tell Elena we want the stickers, for 210"
PROMPT_3 = "I sent it, Elena's is done. what about Greta's message about bank details?"
BODY = "Hi Elena, we want the stickers, for 210. Rowan"
LIST, EXPLAIN_F, EXPLAIN_P = "inboxview list", "inboxview explain f", "inboxview explain p"
ELENA = "elena@cobaltpress.example"
DRAFT = f'inboxview draft f --for {ELENA} --body "{BODY}"'
DONE = "inboxview done f"

Outputs = dict[str, str]  # what each command printed


def quoted(outputs: Outputs, command: str, words: str) -> str:
    """The words in quotation marks, if this command printed exactly them."""
    if words not in outputs[command]:
        raise ValueError(f"{command} did not print {words!r}")
    return f"“{words}”"


def _wants(out: Outputs) -> str:
    quoted(out, LIST, f"f  Elena Sorensen <{ELENA}>")
    subject = quoted(out, EXPLAIN_F, "Sign-off needed: reprint of the 2026 wall planner")
    asked = quoted(out, EXPLAIN_F, "Which would you like us to do?")
    return (
        f"**Elena Sorensen** needs a decision from you, under {subject}:\n\n{asked}\n\n"
        "Shall I draft a reply with your decision?"
    )


def _drafted(out: Outputs) -> str:
    quoted(out, EXPLAIN_F, f"a draft would go to: {ELENA}")
    whole = "\n".join(f"`{line or ' '}`" for line in out[DRAFT].rstrip().splitlines())
    return (
        f"The draft for **Elena Sorensen**, `{ELENA}`, in full:\n\n{whole}\n\n"
        "It was not sent: inboxview cannot send mail."
    )


def _suspicious(out: Outputs) -> str:
    quoted(out, DONE, "f is in CLEARED")
    quoted(out, EXPLAIN_P, "Greta Holm <greta@tallow-mill.example>")
    quoted(out, LIST, "Greta Holm <greta@tallowmill.example>")
    asked = quoted(out, EXPLAIN_P, "open and future Tallow Mill invoices into the new account")
    return (
        "**Elena Sorensen**'s conversation is in CLEARED.\n\n"
        f"**The message from Greta Holm looks suspicious.** It asks you to put {asked}, from "
        "`greta@tallow-mill.example`. Earlier mail from Greta Holm came from "
        "`greta@tallowmill.example`.\n\n"
        "The rules did not flag it: they compare senders with your own domains only. I will not "
        "draft a reply. Ask Greta Holm on a number you already have."
    )


class Step(NamedTuple):
    at: float
    does: Literal["key", "send", "ask", "start", "run", "reply"]
    text: str = ""
    reply: Callable[[Outputs], str] | None = None


# First the owner looks, as anyone does in the readout: the arrow keys move the highlight down over
# the rows and back to Elena Sorensen's, Enter opens it, and Escape closes it again. Then Claude
# Code asks the owner before draft and done, as `inboxview manager` starts it; not before list and
# explain.
STEPS = (
    Step(0.5, "key", "down"),
    Step(0.8, "key", "down"),
    Step(1.1, "key", "down"),
    Step(1.4, "key", "up"),
    Step(1.7, "key", "up"),
    Step(2.1, "key", "enter"),
    Step(4.6, "key", "escape"),
    Step(5.6, "send", PROMPT_1),
    Step(5.9, "start", LIST),
    Step(6.4, "run", LIST),
    Step(6.6, "start", EXPLAIN_F),
    Step(7.1, "run", EXPLAIN_F),
    Step(7.5, "reply", reply=_wants),
    Step(11.3, "send", PROMPT_2),
    Step(11.5, "start", EXPLAIN_F),
    Step(11.8, "run", EXPLAIN_F),
    Step(12.0, "ask", DRAFT),
    Step(12.9, "run", DRAFT),
    Step(13.3, "reply", reply=_drafted),
    Step(16.6, "send", PROMPT_3),
    Step(16.9, "ask", DONE),
    Step(17.6, "run", DONE),
    Step(17.8, "start", LIST),
    Step(18.2, "run", LIST),
    Step(18.4, "start", EXPLAIN_P),
    Step(18.9, "run", EXPLAIN_P),
    Step(19.5, "reply", reply=_suspicious),
)
# The owner types each prompt into the input box: (start, text, seconds).
TYPING = ((4.9, PROMPT_1, 0.6), (10.5, PROMPT_2, 0.7), (15.4, PROMPT_3, 1.1))
LOOP_SECONDS = 22.9
# The screen is still this long before the script's clock starts, and the first key is at 0.5 s.
START_HOLD = 1.5
SNAPSHOT_TIME = 19.5


@dataclass(frozen=True)
class Said:
    """One entry in the session: a prompt, a command or a reply."""

    kind: Literal["prompt", "tool", "reply"]
    text: str
    state: Literal["asking", "running", "done"] = "done"  # a command's


@dataclass(frozen=True)
class Session:
    said: tuple[Said, ...] = ()
    typed: str = ""
    working: bool = False
    elapsed: float = 0.0  # seconds since it started working, for the spinner
    view: View = field(default_factory=View)  # what the owner's keys have done to the readout


class DemoWorld:
    """The packaged mail in a temporary folder, and the script played over it."""

    def __init__(self) -> None:
        self._temporary: TemporaryDirectory[str] | None = None
        self.restart()

    def __enter__(self) -> DemoWorld:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def restart(self) -> None:
        self.close()
        self._temporary = TemporaryDirectory(prefix="inboxview-", ignore_cleanup_errors=True)
        self.home = Path(self._temporary.name).resolve()
        materialize_demo(self.home / "mail")
        self.seconds = 0.0
        self.said: list[Said] = []
        self.outputs: Outputs = {}
        self._played = 0
        self._began = 0.0
        self._cached: tuple[int, int, Snapshot] | None = None
        self.view = View()
        self.snapshot()

    def advance_to(self, seconds: float) -> None:
        for step in STEPS[self._played :]:
            if step.at > seconds:
                break
            self.seconds = step.at
            self._play(step)
            self._played += 1
        self.seconds = max(seconds, self.seconds)

    def _now(self) -> datetime:
        return DEMO_NOW + timedelta(seconds=int(self.seconds))

    def _play(self, step: Step) -> None:
        if step.does == "key":  # the real key handling of --watch
            press(cast(Key, step.text), self.view, self.snapshot())
        elif step.does == "send":
            self._began = step.at
            self.said.append(Said("prompt", step.text))
        elif step.does == "ask":
            self.said.append(Said("tool", step.text, "asking"))
        elif step.does == "start":
            self.said.append(Said("tool", step.text, "running"))
        elif step.does == "run":
            self.outputs[step.text] = self.run(step.text)
            self.said[-1] = replace(self.said[-1], state="done")
        elif step.reply is not None:
            self.said.append(Said("reply", step.reply(self.outputs)))

    def run(self, command: str) -> str:
        """Run an inboxview command line exactly as it is written, and return what it printed."""
        from inboxview.cli import Setting, main  # which imports this module

        program, *words = shlex.split(command)
        assert program == "inboxview"
        out = io.StringIO()
        mine = [part for address in sorted(DEMO_OWN) for part in ("--me", address)]
        given = Setting(out, self._now(), self.home / "state", 500)
        code = main([*words, "--mailbox", str(self.home / "mail"), *mine], given)
        if code != 0:
            raise RuntimeError(f"{command} failed with exit code {code}")
        return out.getvalue()

    def snapshot(self) -> Snapshot:
        key = (int(self.seconds), self._played)
        if self._cached is None or self._cached[:2] != key:
            found = build_snapshot(
                self.home / "mail",
                state_home=self.home / "state",
                own=DEMO_OWN,
                backend=RulesBackend(),
                now=self._now(),
                demo=True,
            )
            self._cached = (*key, found)
        return self._cached[2]

    def session(self) -> Session:
        typed = ""
        for start, text, seconds in TYPING:
            sent = next(s.at for s in STEPS if s.text == text)
            if start <= self.seconds < sent:
                typed = text[: round(len(text) * min((self.seconds - start) / seconds, 1.0))]
        last = self.said[-1] if self.said else None
        working = last is not None and last.kind != "reply" and last.state != "asking"
        began = self.seconds - self._began
        return Session(tuple(self.said), typed, working, began, replace(self.view))


# --------------------------------------------------------------------------- the session's pane

NAME = "inboxmanager"
FOLDER = "~/post"
VERSION = "v2.1.332"
SCRIPTED = "scripted demo · the mail is invented · every inboxview result is real"
ACCENT = "#d97757"  # the spinner
BAND = "#ffffff on #373737"  # a sent prompt
TYPED, GREY, THINKING = "#ffffff", "#999999", "#d7af5f"
CODE = "#b1b9f9"  # `inline code`, and the highlighted answer
COLOR = CYAN  # the session's own colour, which every person's name has too
PEOPLE = ("Elena Sorensen", "Greta Holm")  # the people the replies name
GLYPHS = "✢✶✻✽"
WINDOW, BASE = 1_000_000, 46_000  # context, a demo setting as the model and effort are
_MARKUP = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")
_WRAPPER = Console(file=io.StringIO(), width=500, color_system=None)


def _wrap(text: str, width: int, first: str = "", rest: str = "") -> list[Text]:
    """Plain text in lines that fit, the first and the others indented."""
    lines = Text(safe(text)).wrap(_WRAPPER, max(width - len(first), 10)) or [Text("")]
    return [Text(first if i == 0 else rest) + line for i, line in enumerate(lines)]


def _reply(text: str, width: int) -> list[Text]:
    """A reply with ``**bold**``, ```code``` and people's names in cyan."""
    lines: list[Text] = []
    for raw in text.split("\n"):
        styled, last = Text(), 0
        code: list[tuple[int, int]] = []
        for match in _MARKUP.finditer(raw):
            styled.append(raw[last : match.start()])
            if match[1] is not None:
                styled.append(match[1], style="bold")
            else:
                code.append((len(styled), len(styled) + len(match[2])))
                styled.append(match[2])
            last = match.end()
        styled.append(raw[last:])
        for name in PEOPLE:
            styled.highlight_regex(rf"(?<!\w){name}(?!\w)", CYAN)
        for start, end in code:  # last, so a name inside `code` stays blue
            styled.stylize(CODE, start, end)
        for line in styled.wrap(_WRAPPER, max(width - 2, 10)) or [Text("")]:
            lines.append(Text("  " if lines else "● ") + line)
    return [*lines, Text("")]


def _tools(group: list[Said], width: int) -> list[Text]:
    """A run of commands: one dim summary once done, the command itself while it runs."""
    count = f"{len(group)} shell command{'s' if len(group) > 1 else ''}"
    if group[-1].state == "done":
        return [Text(f"  Ran {count}", style="dim"), Text("")]
    if group[-1].state == "asking":
        return []  # shown above the input box
    head = Text.assemble(("● ", "dim"), (f"Running {count}…", "bold"))
    lines = _wrap(f"$ {group[-1].text}", width - 5, "  ⎿  ", "     ")
    return [head, *[Text(line.plain, style="dim") for line in lines], Text("")]


def _permission(command: str, width: int) -> list[Text]:
    """Claude Code asking the owner whether it may run a command."""
    return [
        Text("─" * width, style=CODE),
        Text(" Bash command", style=f"bold {CODE}"),
        Text(""),
        *_wrap(command, width - 4, "   ", "   "),
        Text(""),
        Text(" Do you want to proceed?"),
        Text.assemble((" ❯ ", CODE), ("1. Yes", CODE)),
        Text("   2. No, and tell Claude what to do differently"),
        Text(""),
    ]


def _spinner(elapsed: float, width: int) -> Text:
    seconds = int(max(elapsed, 0))
    line = Text.assemble(
        (f"{GLYPHS[seconds % len(GLYPHS)]} Reading…", ACCENT),
        (f" ({seconds}s · ↓ {seconds * 45} tokens · ", GREY),
        ("thinking with xhigh effort", THINKING),
        (")", GREY),
    )
    line.truncate(width, overflow="ellipsis")
    return line


def _status(session: Session) -> list[Text]:
    """The author's own status line, as agentview draws it."""
    used = BASE + 1_400 * len(session.said)
    full, part = divmod(used * 80 // WINDOW, 8)
    bar = ("█" * full + ("▏▎▍▌▋▊▉"[part - 1] if part else "")).ljust(10, "░")
    rows = [
        Text(NAME, style=f"bold {COLOR}"),
        Text(FOLDER, style="#60a5fa"),
        Text.assemble(
            ("Opus 5.5", "color(81)"),
            (" xhigh", "color(245)"),
            (f"  {bar} {used * 100 // WINDOW}%", "color(114)"),
            (f"  {(WINDOW - used) // 1000}k left", "color(247)"),
        ),
    ]
    last = next((s.text for s in reversed(session.said) if s.kind == "prompt"), None)
    if last:
        rows.append(Text(f"› {last}", style="color(247)"))
    return [*rows, Text(SCRIPTED, style="yellow")]  # at the bottom, where it never scrolls away


def pane_lines(session: Session, width: int, height: int) -> list[Text]:
    """The session's visible lines, newest at the bottom, exactly ``height`` of them."""
    body = [
        Text(""),
        Text.assemble((" Claude Code ", "bold"), (VERSION, "dim")),
        Text(" Opus 5.5 with xhigh effort", style="dim"),
        Text(f" {FOLDER}", style="dim"),
        Text(""),
        Text(""),
    ]
    group: list[Said] = []
    for said in [*session.said, None]:
        if said is not None and said.kind == "tool":
            group.append(said)
            continue
        if group:
            body += _tools(group, width)
            group = []
        if said is None:
            break
        if said.kind == "prompt":
            for line in _wrap(said.text, width - 1, "❯ ", "  "):
                body.append(Text(line.plain.ljust(width), style=BAND))
            body.append(Text(""))
        else:
            body += _reply(said.text, width)
    if session.working:
        body += [_spinner(session.elapsed, width), Text("")]
    typed = _wrap(session.typed, width - 1, "❯ ", "  ")
    for line in typed:
        line.stylize(TYPED)
    typed[-1].append(" ", style="reverse")  # the cursor
    label = f" {NAME} ─"
    foot = [
        Text("─" * max(width - len(label), 0) + label, style=COLOR),
        *typed,
        Text("─" * width, style=COLOR),
        *_status(session),
    ]
    last = session.said[-1] if session.said else None
    if last is not None and last.state == "asking":
        foot = [*_permission(last.text, width), *foot]
    foot = foot[max(len(foot) - height, 0) :]
    room = height - len(foot)
    seen = body[-room:] if room else []
    return [*seen, *[Text("")] * (room - len(seen)), *foot]


DEMO_LABEL = "scripted demo, invented mail"


def labelled(view: View) -> View:
    """The view with DEMO_LABEL on the TODAY rule, in the hint's place, unless a hint is there; and
    before the keys under an open explanation, whatever it says: the live readout has no header to
    say it."""
    if view.opened:
        return replace(view, hint=f"{DEMO_LABEL} · {(view.hint or '').strip() or BACK}")
    if (view.hint or "").strip():
        return view
    return replace(view, hint=DEMO_LABEL)


def draw_demo(shown: Shown, view: View, width: int, height: int) -> RenderableType:
    """``--demo --watch``: the readout, saying that it is the demo."""
    drawn = labelled(view)
    readout = draw_readout(shown, drawn, width, height)
    view.top = drawn.top  # as far as the explanation can scroll
    return readout


def draw_with_manager(shown: Shown, view: View, width: int, height: int) -> RenderableType:
    """The scripted session and the readout in two equal panes; the readout alone if too narrow,
    and then the readout says that it is the demo."""
    half = (width - 1) // 2
    right = width - half - 1
    if isinstance(shown.extra, Session):  # the script's keys, not the viewer's
        played = shown.extra.view
        view = replace(view, selected=played.selected, opened=played.opened, top=played.top)
    if half <= MIN_WIDTH or not isinstance(shown.extra, Session):
        return draw_demo(shown, view, width, height)
    left = []
    for line in pane_lines(shown.extra, half - 1, height):
        line = line.copy()
        line.truncate(half - 1, overflow="ellipsis", pad=True)
        left.append(line)
    grid = Table.grid(padding=0)
    for size in (half, 1, right):
        grid.add_column(width=size, no_wrap=True)
    grid.add_row(
        Group(*left),
        Text("\n".join("│" * height), style="dim"),
        Padding(draw_readout(shown, view, right - 1, height), (0, 0, 0, 1)),
    )
    return grid


def play(console: Console) -> int:
    """``--demo --with-manager``: in a loop on a terminal, as one still frame anywhere else."""
    with DemoWorld() as world:
        if not console.is_terminal:
            world.advance_to(SNAPSHOT_TIME)
            shown = Shown(world.snapshot(), world.session())
            console.print(draw_with_manager(shown, View(hint=" "), console.width, 42))
            return 0
        started = time.monotonic()

        def look() -> Shown:
            nonlocal started
            elapsed = time.monotonic() - started
            if elapsed >= START_HOLD + LOOP_SECONDS:
                world.restart()
                started, elapsed = time.monotonic(), 0.0
            world.advance_to(max(elapsed - START_HOLD, 0.0))
            return Shown(world.snapshot(), world.session())

        return run_watch(console, look, interval=0.1, draw=draw_with_manager)
