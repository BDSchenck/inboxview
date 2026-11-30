"""The full-screen readout: fitting, selecting, opening and re-reading."""

from __future__ import annotations

import io
import os
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from inboxview import cli, watch
from inboxview.demo import DEMO_NOW, DEMO_OWN, demo_snapshot, materialize_demo, materialize_dev
from inboxview.model import WAITING, Snapshot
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


@pytest.mark.parametrize("height", [10, 24, 42])
def test_every_conversation_can_be_selected_and_is_then_on_screen(height: int) -> None:
    view, seen = View(), []
    for _ in SNAPSHOT.entries:
        press("down", view, SNAPSHOT)
        seen.append(view.selected)
        console = Console(
            file=io.StringIO(),
            width=77,
            height=height,
            force_terminal=True,
            color_system="truecolor",
        )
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


@pytest.mark.parametrize("more", [("--json",), ("--demo",), ("explain", "c")])
def test_watch_goes_with_nothing_else(more: tuple[str, ...], capsys: Any) -> None:
    assert cli.main(["--watch", "--mailbox", "x", "--me", "a@b.example", *more]) == 2


def test_watch_needs_a_terminal(capsys: Any, tmp_path: Path) -> None:
    assert cli.main(["--watch", "--mailbox", str(tmp_path), "--me", "a@b.example"]) == 2
    assert "interactive terminal" in capsys.readouterr().err
