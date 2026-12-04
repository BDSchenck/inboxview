"""The full-screen readout: fitting, selecting, opening and re-reading."""

from __future__ import annotations

import io
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from rich.console import Console, Group
from rich.style import Style
from rich.text import Text

from inboxview import cli, keys, watch
from inboxview.demo import DEMO_NOW, DEMO_OWN, demo_snapshot, materialize_demo, materialize_dev
from inboxview.keys import MODES_OFF, MODES_ON
from inboxview.model import WAITING, Snapshot
from inboxview.render import SELECTED as ROW
from inboxview.render import reading_order, render_layout
from inboxview.watch import Shown, View, draw_readout, press, run_watch, signature

SNAPSHOT = demo_snapshot()


def text(renderable: Any, width: int, height: int = 200) -> list[str]:
    console = Console(file=io.StringIO(), width=width, height=height, legacy_windows=False)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get().splitlines()


@pytest.mark.parametrize("width", [40, 59, 60, 77, 99, 100, 160])
@pytest.mark.parametrize("height", [8, 15, 24, 42, 60, 120])
def test_the_readout_is_exactly_the_screen(width: int, height: int) -> None:
    lines = text(render_layout(SNAPSHOT, width=width, height=height), width)
    assert len(lines) == height and all(len(line) <= width for line in lines)


NOTICES = ("files skipped: 1 unreadable", "not judged: 2")
MANY = replace(
    SNAPSHOT,
    entries=tuple(
        replace(e, conversation=replace(e.conversation, id=f"{e.conversation.id}{n}", letter=x))
        for n in range(3)
        for e, x in ((e, f"{e.conversation.letter}{n}") for e in SNAPSHOT.entries)
    ),
)
NONE = replace(SNAPSHOT, entries=(), activity=())
FEW = replace(SNAPSHOT, entries=SNAPSHOT.entries[:3])
SIZES = [(w, h) for w in (40, 60, 77, 156) for h in (2, 3, 5, 8, 15, 24, 42)]
HINT = "↑↓ select · Enter why · q quit"


@pytest.mark.parametrize("notes", [(), NOTICES])
@pytest.mark.parametrize("snapshot", [NONE, FEW, SNAPSHOT, MANY], ids="none few some many".split())
@pytest.mark.parametrize(("width", "height"), SIZES)
def test_the_footer_is_the_last_two_rows_and_there_is_no_header(
    snapshot: Snapshot, notes: tuple[str, ...], width: int, height: int
) -> None:
    shown = replace(snapshot, notices=notes)
    lines = text(render_layout(shown, width=width, height=height), width)
    assert len(lines) == height and all(cell_len(line) <= width for line in lines)
    assert lines[-2].startswith("TODAY ─") and lines[-2].endswith(f"─ {HINT}")
    assert cell_len(lines[-2]) == width and " judged" in lines[-1]
    assert sum(line.startswith("TODAY ─") for line in lines) == 1
    assert not any(re.search(r"inboxview|DEMO|\d\d:\d\d:\d\d|\d waiting +·", x) for x in lines)
    if not notes and height >= 8:
        assert lines[0].startswith("NEEDS YOU ─")


@pytest.mark.parametrize(("width", "height"), SIZES)
def test_notices_come_first_however_short_the_screen(width: int, height: int) -> None:
    shown = replace(MANY, notices=NOTICES)
    for conversation in (None, *reading_order(shown)[::33]):
        lines = text(render_layout(shown, width=width, height=height, selected=conversation), width)
        room = height - 2
        assert len(lines) == height
        if room >= len(NOTICES):
            assert [line.rstrip() for line in lines[:2]] == [f"! {n}" for n in NOTICES]
        elif room:
            assert lines[0].startswith("! … 2 more notices")


@pytest.mark.parametrize("notes", [(), NOTICES])
@pytest.mark.parametrize(
    ("width", "height"), [(40, 5), (40, 24), (77, 8), (77, 42), (156, 5), (156, 42)]
)
def test_the_highlight_is_on_the_selected_conversation_at_every_size(
    width: int, height: int, notes: tuple[str, ...]
) -> None:
    for snapshot in (SNAPSHOT, MANY):
        shown, view = replace(snapshot, notices=notes), View()
        for at, conversation in enumerate(reading_order(shown)):
            press("down", view, shown)
            assert view.selected == conversation
            if snapshot is MANY and at % 7:
                continue
            drawn = draw_readout(Shown(shown), view, width, height)
            assert isinstance(drawn, Group)
            marked = [x.plain for x in drawn.renderables if isinstance(x, Text) and x.style == ROW]
            letter = next(
                e.conversation.letter for e in shown.entries if e.conversation.id == conversation
            )
            assert marked and letter in marked[0].split()[:2], (conversation, marked)


def test_a_single_row_is_the_rule_with_its_hint() -> None:
    for notes in ((), NOTICES):
        drawn = render_layout(replace(SNAPSHOT, notices=notes), width=77, height=1)
        (line,) = text(drawn, 77)
        assert line.startswith("TODAY ─") and line.endswith(HINT)


def test_the_freed_rows_go_to_the_sections() -> None:
    # Exactly as tall as everything, with the line above the footer.
    whole = text(render_layout(SNAPSHOT, width=77, height=200), 77)
    used = max(i for i, line in enumerate(whole[:-2]) if line.strip()) + 1
    assert whole[0].startswith("NEEDS YOU ─")
    tight = text(render_layout(SNAPSHOT, width=77, height=used + 3), 77)
    assert tight[:used] == whole[:used] and not tight[used].strip()
    assert tight[-2:] == whole[-2:]


@pytest.mark.parametrize("width", [40, 60, 77, 156])
def test_whatever_the_hint_row_showed_is_on_the_rule(width: int) -> None:
    def rule(**more: Any) -> str:
        return text(render_layout(SNAPSHOT, width=width, height=24, **more), width)[-2]

    assert rule().endswith(f"─ {HINT}")
    assert rule(keys=False).endswith("─ Ctrl+C quits")
    assert rule(hint="could not read: busy").endswith("─ could not read: busy")
    assert rule(hint=" ") == "TODAY " + "─" * (width - 6)  # the still frame of the demo
    for long in ("could not read: " + "x" * 300, "読めません" * 60, "bad\x1b[2J" * 60):
        line = rule(hint=long)
        assert cell_len(line) <= width and line.endswith("…") and line.startswith("TODAY ──")
        assert "\x1b" not in line


def test_the_hint_on_the_rule_is_dim() -> None:
    drawn = render_layout(SNAPSHOT, width=77, height=24)
    assert isinstance(drawn, Group)
    rule = drawn.renderables[-2]
    assert isinstance(rule, Text)
    at = rule.plain.index(HINT)
    assert any(s.style == "dim" and s.start <= at and s.end >= at + len(HINT) for s in rule.spans)


def test_the_screen_before_the_first_reading_has_no_product_name() -> None:
    console, out = terminal()
    gate = threading.Event()

    def look() -> Shown:
        gate.wait(5)
        return Shown(SNAPSHOT)

    assert run_watch(console, look, reader=Keys(pause(0.1))) == 0
    gate.set()
    assert "reading…" in out.getvalue() and "inboxview" not in out.getvalue()


def test_a_screen_too_narrow_only_asks_for_more_room() -> None:
    lines = text(render_layout(SNAPSHOT, width=39, height=24), 39)
    assert lines[0].startswith("Resize") and "inboxview" not in "\n".join(lines)


def test_a_failed_reading_is_said_on_the_rule_and_the_footer_stays() -> None:
    view = View(hint="could not read: busy")
    lines = text(draw_readout(Shown(SNAPSHOT), view, 77, 24), 77)
    assert lines[-2].endswith("─ could not read: busy") and " judged" in lines[-1]
    assert not any(HINT in line for line in lines)


def truecolor(height: int) -> Console:
    """A console whose escapes depend on nothing around it.

    NO_COLOR would take the colour out even of a console with an explicit color system. And Rich
    shares its styles between consoles, each with the escape it was first drawn with.
    """
    Style.parse.cache_clear()
    Style._add.cache_clear()
    return Console(
        file=io.StringIO(),
        width=77,
        height=height,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
    )


@pytest.mark.parametrize("around", ["nothing", "NO_COLOR", "a 256-color console"])
@pytest.mark.parametrize("height", [10, 24, 42])
def test_every_conversation_can_be_selected_and_is_then_on_screen(
    height: int, around: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    if around == "NO_COLOR":
        monkeypatch.setenv("NO_COLOR", "1")
    if around == "a 256-color console":
        view = View()
        press("down", view, SNAPSHOT)
        other = Console(file=io.StringIO(), width=77, force_terminal=True, color_system="256")
        Style.parse.cache_clear()
        Style._add.cache_clear()
        with other.capture() as capture:
            other.print(draw_readout(Shown(SNAPSHOT), view, 77, height))
        assert "48;5;236" in capture.get()
    view, seen = View(), []
    for _ in SNAPSHOT.entries:
        press("down", view, SNAPSHOT)
        seen.append(view.selected)
        console = truecolor(height)
        with console.capture() as capture:
            console.print(draw_readout(Shown(SNAPSHOT), view, 77, height))
        assert "48;2;48;48;48" in capture.get(), view.selected
    assert seen == reading_order(SNAPSHOT) and len(set(seen)) == len(SNAPSHOT.entries)


def test_flagged_cleared_mail_keeps_its_row_when_cleared_is_folded() -> None:
    entries = tuple(
        replace(e, decision=replace(e.decision, suspicious=e.conversation.letter == "n"))
        for e in SNAPSHOT.entries
    )
    lines = text(render_layout(replace(SNAPSHOT, entries=entries), width=77, height=42), 77)
    assert any("suspicious" in line and "Revised depot hours" in line for line in lines)


def test_arrows_stop_at_the_ends_and_escape_lets_go() -> None:
    order, view = reading_order(SNAPSHOT), View()
    press("up", view, SNAPSHOT)
    assert view.selected == order[-1]
    press("down", view, SNAPSHOT)
    assert view.selected == order[-1]
    press("escape", view, SNAPSHOT)
    assert view.selected is None
    press("enter", view, SNAPSHOT)
    assert not view.opened


def test_enter_opens_the_explanation_in_place_and_goes_back() -> None:
    view = View(
        selected=next(e for e in SNAPSHOT.entries if e.conversation.letter == "b").conversation.id
    )
    press("enter", view, SNAPSHOT)
    lines = text(draw_readout(Shown(SNAPSHOT), view, 77, 30), 77)
    assert len(lines) == 30 and "from Lucía Ferrer <lucia@inkwellprint.example>" in lines[1]
    assert "I need your sign-off by end of Friday" in "\n".join(lines)
    press("escape", view, SNAPSHOT)
    assert "NEEDS YOU" in "\n".join(text(draw_readout(Shown(SNAPSHOT), view, 77, 30), 77))
    assert view.selected is not None


def test_a_long_explanation_scrolls_and_stops_at_its_end() -> None:
    waiting = next(e for e in SNAPSHOT.entries if e.decision.kind in WAITING)
    view = View(selected=waiting.conversation.id, opened=True)
    first = text(draw_readout(Shown(SNAPSHOT), view, 50, 6), 50)
    for _ in range(50):
        press("down", view, SNAPSHOT)
    last = text(draw_readout(Shown(SNAPSHOT), view, 50, 6), 50)
    assert first != last and view.top < 50 and any(line.strip() for line in last[:-1])


class Keys:
    """Stands in for the terminal's keys: each call to ``poll`` runs one step of a script."""

    def __init__(self, *steps: Callable[[], list[str]]) -> None:
        self.steps, self.active, self.foreground, self.left = list(steps), True, True, False

    def __call__(self, stream: Any) -> Keys:
        return self

    def __enter__(self) -> Keys:
        return self

    def __exit__(self, *exc: object) -> None:
        self.left = True

    def poll(self) -> list[str]:
        return self.steps.pop(0)() if self.steps else ["quit"]


def terminal() -> tuple[Console, io.StringIO]:
    out = io.StringIO()
    console = Console(
        file=out, width=77, height=30, force_terminal=True, legacy_windows=False, color_system=None
    )
    return console, out


def pause(seconds: float) -> Callable[[], list[str]]:
    def step() -> list[str]:
        time.sleep(seconds)
        return []

    return step


def test_watch_reads_draws_and_quits() -> None:
    console, out = terminal()
    keys = Keys(pause(0.1), lambda: ["down"], lambda: ["enter"], pause(0))
    assert run_watch(console, lambda: Shown(SNAPSHOT), reader=keys) == 0
    assert keys.left and "NEEDS YOU" in out.getvalue() and "EVIDENCE" in out.getvalue()


def test_ctrl_c_leaves_the_screen_and_the_key_mode() -> None:
    def interrupt() -> list[str]:
        raise KeyboardInterrupt

    console, out = terminal()
    keys = Keys(pause(0.1), interrupt)
    assert run_watch(console, lambda: Shown(SNAPSHOT), reader=keys) == 0
    assert keys.left and out.getvalue().rstrip().endswith(("\x1b[?25h", "\x1b[?1049l"))
    assert out.getvalue().count("\x1b[?1049h") == out.getvalue().count("\x1b[?1049l") == 1


def _reads(changes: list[int], interval: float, steps: int) -> int:
    reads = 0

    def look() -> Shown:
        nonlocal reads
        reads += 1
        return Shown(SNAPSHOT)

    def changed() -> int:
        return changes[0]

    console, _ = terminal()
    keys = Keys(*[pause(0.05)] * (steps // 2), lambda: changes.append(changes.pop() + 1) or [])
    keys.steps += [pause(0.05)] * (steps // 2)
    run_watch(console, look, changed=changed, interval=interval, reader=keys)
    return reads


def test_a_change_in_the_mailbox_is_read_at_once_not_at_the_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(watch, "LOOK", 0.05)
    assert _reads([0], interval=60.0, steps=16) == 2


def test_the_mailbox_is_re_read_at_every_interval_anyway() -> None:
    assert watch.REREAD <= 2.0
    assert _reads([0], interval=0.1, steps=16) >= 3


def test_a_failed_reading_keeps_the_last_screen_and_says_so() -> None:
    answers: list[Shown | Exception] = [Shown(SNAPSHOT), OSError("busy\x1b[2J")]

    def look() -> Shown:
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    console, out = terminal()
    run_watch(console, look, interval=0.1, reader=Keys(*[pause(0.05)] * 12))
    last = out.getvalue().rpartition("NEEDS YOU")[2]
    assert "could not read: busy" in last and "busy\x1b[2J" not in out.getvalue()


def test_a_new_message_changes_the_signature_and_reading_does_not(tmp_path: Path) -> None:
    box = tmp_path / "box"
    materialize_dev(box)
    os.utime(box, ns=(1, 1))
    before = signature(box)
    (box / "060.eml").read_bytes()
    assert signature(box) == before
    (box / "new.eml").write_bytes(b"From: a@b.example\r\n\r\nhello\r\n")
    assert signature(box) != before


def test_the_command_line_watches_the_mailbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path.resolve()
    materialize_demo(home / "mail")
    monkeypatch.setenv("INBOXVIEW_STATE_DIR", str(home / "state"))
    seen: list[Snapshot] = []

    def fake(console: Console, look: Callable[[], Shown], **more: Any) -> int:
        seen.append(look().snapshot)
        assert more["changed"]() == signature(home / "mail")
        return 0

    monkeypatch.setattr(cli, "run_watch", fake)
    monkeypatch.setattr(Console, "is_terminal", True)
    argv = ["--watch", "--mailbox", str(home / "mail")]
    argv += [part for address in sorted(DEMO_OWN) for part in ("--me", address)]
    assert cli.main(argv) == 0
    assert len(seen[0].entries) == len(SNAPSHOT.entries) and seen[0].generated_at > DEMO_NOW


def test_the_demo_can_be_explored(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Snapshot] = []

    def fake(console: Console, look: Callable[[], Shown], **more: Any) -> int:
        seen.extend([look().snapshot, look().snapshot])
        return 0

    monkeypatch.setattr(cli, "run_watch", fake)
    monkeypatch.setattr(Console, "is_terminal", True)
    assert cli.main(["--demo", "--watch"]) == 0
    assert seen[0] is seen[1] and seen[0].demo  # judged once, offline
    assert [e.conversation.letter for e in seen[0].entries] == [
        e.conversation.letter for e in SNAPSHOT.entries
    ]


@pytest.mark.parametrize("more", [("--json",), ("--with-manager",), ("explain", "c")])
def test_the_demo_is_watched_alone(more: tuple[str, ...], capsys: Any) -> None:
    assert cli.main(["--demo", "--watch", *more]) == 2


def test_the_explored_demo_says_what_it_is_on_every_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    draws: list[Any] = []

    def fake(console: Console, look: Callable[[], Shown], **more: Any) -> int:
        draws.append(more["draw"])
        return 0

    monkeypatch.setattr(cli, "run_watch", fake)
    monkeypatch.setattr(Console, "is_terminal", True)
    assert cli.main(["--demo", "--watch"]) == 0
    for width, height in ((156, 42), (77, 30), (45, 12)):
        for view, label in (
            (View(), True),
            (View(hint=" "), True),
            (View(keys=False), True),
            (View(hint="could not read: x"), False),  # a hint takes its place
        ):
            console = Console(width=width, record=True, color_system=None)
            console.print(draws[0](Shown(SNAPSHOT), view, width, height))
            text = console.export_text()
            assert ("scripted demo, invented mail" in text) is label, (width, view)
            assert ("could not read: x" in text) is not label


def test_the_explored_demo_says_what_it_is_with_a_message_open_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draws: list[Any] = []
    monkeypatch.setattr(cli, "run_watch", lambda *a, **more: draws.append(more["draw"]) or 0)
    monkeypatch.setattr(Console, "is_terminal", True)
    assert cli.main(["--demo", "--watch"]) == 0
    chosen = reading_order(SNAPSHOT)[0]
    for width, height in ((156, 42), (77, 30), (45, 12), (40, 8)):
        for hint in (None, " ", "could not read: x"):
            view = View(selected=chosen, opened=True, hint=hint)
            out = Console(file=io.StringIO(), width=width, record=True, color_system=None)
            out.print(draws[0](Shown(SNAPSHOT), view, width, height))
            lines = out.export_text().splitlines()
            assert "because" in "\n".join(lines) and len(lines) == height
            assert lines[-1].startswith("scripted demo, invented mail"), (width, hint)
            if width >= 77:  # and after it, what there is to say
                said = "could not read: x" if hint and hint.strip() else watch.BACK
                assert lines[-1].endswith(said)
    # Scrolling still stops at the end of the explanation.
    view = View(selected=chosen, opened=True, top=999)
    draws[0](Shown(SNAPSHOT), view, 77, 8)
    assert 0 < view.top < 999


@pytest.mark.parametrize("more", [("--json",), ("--demo",), ("explain", "c")])
def test_watch_goes_with_nothing_else(more: tuple[str, ...], capsys: Any) -> None:
    assert cli.main(["--watch", "--mailbox", "x", "--me", "a@b.example", *more]) == 2


def test_watch_needs_a_terminal(capsys: Any, tmp_path: Path) -> None:
    assert cli.main(["--watch", "--mailbox", str(tmp_path), "--me", "a@b.example"]) == 2
    assert "interactive terminal" in capsys.readouterr().err


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class Job:
    """A pretend POSIX job. What happens to the terminal and the process lands in one stream, in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.out = Tty()
        self.console = Console(
            file=self.out, width=77, height=30, force_terminal=True, legacy_windows=False
        )
        self.front, self.handlers = True, {}
        self.steps: list[Callable[[], object]] = []
        self.on_stopped: Callable[[], object] = lambda: None
        monkeypatch.setattr(keys, "input_is_terminal", lambda: True)
        monkeypatch.setattr(keys.sys, "stdin", Tty())
        monkeypatch.setattr(keys, "_foreground", lambda stream: self.front)
        monkeypatch.setattr(keys, "_read_mode", lambda: "before")
        monkeypatch.setattr(keys, "_set_mode", lambda mode: self.out.write("<restored>"))
        monkeypatch.setattr(keys, "_set_raw", lambda baseline: self.out.write("<raw>"))
        monkeypatch.setattr(keys, "_read_available", self.read)
        monkeypatch.setattr(keys, "_stop_process", self.stopped)
        # No real handler is installed: the test sends the signals itself.
        monkeypatch.setattr(keys.signal, "signal", self.handlers.__setitem__)
        for number, name in enumerate(("SIGTSTP", "SIGCONT"), 1000):
            monkeypatch.setattr(keys.signal, name, number, raising=False)
        monkeypatch.setattr(keys.sys, "platform", "linux")

    def read(self) -> str:
        time.sleep(0.02)
        if not self.steps:
            return "q"
        self.steps.pop(0)()
        return ""

    def stopped(self) -> None:
        self.out.write("<stopped>")
        self.on_stopped()

    def send(self, name: str) -> None:
        self.handlers[getattr(keys.signal, name)](0, None)

    def wait(self, seconds: float = 0.1) -> Callable[[], None]:
        return lambda: time.sleep(seconds)

    def run(self) -> str:
        assert run_watch(self.console, lambda: Shown(SNAPSHOT), interval=60.0) == 0
        return self.out.getvalue()


def in_order(text: str, *parts: str) -> None:
    at = 0
    for part in parts:
        found = text.find(part, at)
        assert found >= 0, f"{part!r} is missing or too early"
        at = found + len(part)


ALT_ON, ALT_OFF, CURSOR_ON, CURSOR_OFF = "\x1b[?1049h", "\x1b[?1049l", "\x1b[?25h", "\x1b[?25l"


def test_ctrl_z_leaves_everything_before_stopping_and_draws_again_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job(monkeypatch)
    job.steps = [job.wait(), lambda: None, lambda: job.send("SIGTSTP"), lambda: None]
    out = job.run()
    before, _, after = out.partition("<stopped>")
    in_order(before, "<raw>", MODES_ON, ALT_ON, CURSOR_OFF, "NEEDS YOU")
    left = before[before.rindex("NEEDS YOU") :]
    assert all(x in left for x in (ALT_OFF, CURSOR_ON))
    in_order(left, ALT_OFF, MODES_OFF, "<restored>")
    in_order(left, CURSOR_ON, MODES_OFF)
    in_order(after, "<raw>", MODES_ON, ALT_ON, CURSOR_OFF, "NEEDS YOU", ALT_OFF, "<restored>")


def test_continued_in_the_background_it_waits_for_the_foreground(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job(monkeypatch)
    polls = 0

    def stopped() -> None:
        job.front = False

    real_sleep = time.sleep

    def sleep(seconds: float) -> None:
        nonlocal polls
        if not job.front:
            polls += 1
            assert job.out.getvalue().endswith("<stopped>"), "a background job drew or set modes"
            job.front = polls > 5
        real_sleep(seconds)

    job.on_stopped = stopped
    monkeypatch.setattr(watch.time, "sleep", sleep)
    job.steps = [job.wait(), lambda: job.send("SIGTSTP"), lambda: None]
    after = job.run().partition("<stopped>")[2]
    assert polls > 5
    in_order(after, "<raw>", ALT_ON, "NEEDS YOU")


def test_stopped_without_warning_it_enters_the_screen_and_mode_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job(monkeypatch)
    job.steps = [
        job.wait(),
        lambda: job.out.write("<killed and continued>"),
        lambda: job.send("SIGCONT"),
        lambda: None,
    ]
    after = job.run().partition("<killed and continued>")[2]
    in_order(after, "<raw>", MODES_ON, ALT_ON, "NEEDS YOU")


def test_killed_and_continued_in_the_background_it_touches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job(monkeypatch)
    job.steps = [job.wait()]
    polls = 0
    real_sleep = time.sleep

    def continued() -> None:
        job.send("SIGCONT")
        job.front = False
        job.out.write("<bg>")

    def sleep(seconds: float) -> None:
        nonlocal polls
        if not job.front:
            polls += 1
            if polls > 1:  # the first is the one that ran continued()
                assert job.out.getvalue().endswith("<bg>"), "a background job touched the terminal"
            job.front = polls > 5
        real_sleep(seconds)

    monkeypatch.setattr(watch.time, "sleep", sleep)
    job.steps += [continued, lambda: None]
    in_order(job.run().partition("<bg>")[2], "<raw>", ALT_ON, "NEEDS YOU")


def test_sigterm_leaves_the_screen_and_then_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    job = Job(monkeypatch)
    job.steps = [job.wait(), lambda: job.send("SIGTERM")]
    with pytest.raises(SystemExit):
        job.run()
    out = job.out.getvalue()
    in_order(out[out.rindex("NEEDS YOU") :], ALT_OFF, MODES_OFF, "<restored>")
    assert out.rindex(CURSOR_ON) < out.rindex("<restored>")


def test_sigterm_is_handled_before_the_screen_is_entered(monkeypatch: pytest.MonkeyPatch) -> None:
    job = Job(monkeypatch)
    start = watch._Screen.start

    def noted(self: Any) -> None:
        assert keys.signal.SIGTERM in job.handlers
        start(self)

    monkeypatch.setattr(watch._Screen, "start", noted)
    assert ALT_ON in job.run()


def test_an_interrupt_while_entering_the_screen_is_undone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job(monkeypatch)
    start = watch.Live.start

    def interrupted(self: Any, refresh: bool = False) -> None:
        start(self, refresh)
        raise KeyboardInterrupt

    monkeypatch.setattr(watch.Live, "start", interrupted)
    in_order(job.run(), ALT_ON, ALT_OFF, MODES_OFF, "<restored>")


@pytest.mark.parametrize("stdin", [True, False])
def test_a_background_start_is_refused_before_the_terminal_is_touched(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, stdin: bool
) -> None:
    job = Job(monkeypatch)
    job.front = False
    monkeypatch.setattr(keys, "input_is_terminal", lambda: stdin)  # or stdin from /dev/null

    def started(seconds: float) -> None:
        raise AssertionError("it started in the background")

    monkeypatch.setattr(watch.time, "sleep", started)
    assert run_watch(job.console, lambda: Shown(SNAPSHOT)) == 2
    assert job.out.getvalue() == "" and not job.handlers
    assert "foreground" in capsys.readouterr().err
