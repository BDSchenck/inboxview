"""The full-screen readout: select a conversation, open its explanation in place, quit.

The loop is adapted from agentview's cli.py (MIT, Copyright (c) 2026 Bryson Schenck): the mailbox is
read on a background thread, so a slow disk never holds up a key or Ctrl+C.
"""

from __future__ import annotations

import io
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.text import Text

from inboxview.keys import Key, KeyReader
from inboxview.model import Entry, Snapshot
from inboxview.render import reading_order, render_explanation, render_layout, safe

REREAD = 2.0  # seconds, when nothing seems to have changed
LOOK = 0.25  # how often the folders' times are checked
_WRAPPER = Console(file=io.StringIO(), width=500, color_system=None)
BACK = "Esc back · ↑↓ scroll · q quit"  # the keys, under an explanation


class Shown(NamedTuple):
    """What one reading of the mailbox found, and whatever a caller's drawing needs with it."""

    snapshot: Snapshot
    extra: Any = None


@dataclass
class View:
    """What the user has done to the screen."""

    selected: str | None = None  # a conversation id
    opened: bool = False  # its explanation is on screen
    top: int = 0  # how far that is scrolled
    hint: str | None = None
    keys: bool = True  # whether keys can be read at all


Draw = Callable[[Shown, View, int, int], RenderableType]


def draw_readout(shown: Shown, view: View, width: int, height: int) -> RenderableType:
    entry = _selected(shown.snapshot, view) if view.opened else None
    if entry is not None:
        return _explanation(entry, view, width, height)
    return render_layout(
        shown.snapshot,
        width=width,
        height=height,
        selected=view.selected,
        hint=view.hint,
        keys=view.keys,
    )


def _explanation(entry: Entry, view: View, width: int, height: int) -> RenderableType:
    whole = render_explanation(entry, width=width)
    assert isinstance(whole, Group)
    lines: list[Text] = []
    for text in whole.renderables:
        assert isinstance(text, Text)
        lines += list(text.wrap(_WRAPPER, width)) or [Text("")]
    room = max(height - 1, 1)
    view.top = max(0, min(view.top, len(lines) - room))
    seen = lines[view.top : view.top + room]
    seen += [Text("")] * (room - len(seen))
    foot = Text(view.hint or BACK, style="dim")
    foot.truncate(width, overflow="ellipsis")
    return Group(*seen, foot)


def _selected(snapshot: Snapshot, view: View) -> Entry | None:
    return next((e for e in snapshot.entries if e.conversation.id == view.selected), None)


def press(key: Key, view: View, snapshot: Snapshot) -> None:
    """What one key, other than quit, does."""
    if key in ("up", "down"):
        step = -1 if key == "up" else 1
        if view.opened:
            view.top = max(view.top + step, 0)
            return
        order = reading_order(snapshot)
        if view.selected in order:
            at = order.index(view.selected) + step
            view.selected = order[min(max(at, 0), len(order) - 1)]
        elif order:
            view.selected = order[0] if step > 0 else order[-1]
    elif view.opened:
        view.opened = False  # Enter and Escape both go back
    elif key == "escape":
        view.selected = None
    elif key == "enter" and _selected(snapshot, view) is not None:
        view.opened, view.top = True, 0


def signature(root: Path) -> tuple[int, ...]:
    """Changes when a message is added, removed or renamed. An edit in place waits for REREAD."""
    times = []
    for folder in (root, root / "cur", root / "new"):
        try:
            times.append(folder.stat().st_mtime_ns)
        except OSError:
            times.append(0)
    return tuple(times)


class _Reading:
    """One reading of the mailbox on a daemon thread."""

    def __init__(self, look: Callable[[], Shown]) -> None:
        self.shown: Shown | None = None
        self.error: Exception | None = None
        self.done = threading.Event()
        threading.Thread(target=self._run, args=(look,), daemon=True).start()

    def _run(self, look: Callable[[], Shown]) -> None:
        try:
            self.shown = look()
        except Exception as error:  # shown by the watch loop
            self.error = error
        finally:
            self.done.set()


class _Screen:
    """The alternate screen. A Live cannot be reused once stopped, so each start has a new one."""

    def __init__(self, console: Console) -> None:
        self._console = console
        self._live: Live | None = None
        self.stale = True  # nothing has been drawn since it was entered

    def start(self) -> None:
        self.stale = True
        # Kept before it is started, so an interrupt on the way in is undone too.
        self._live = Live(console=self._console, screen=True, auto_refresh=False, transient=True)
        self._live.start()

    def stop(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def update(self, what: RenderableType) -> None:
        if self._live is not None:
            self._live.update(what, refresh=True)
            self.stale = False


@contextmanager
def _left(screen: _Screen) -> Iterator[None]:
    try:
        yield
    finally:
        screen.stop()


def run_watch(
    console: Console,
    look: Callable[[], Shown],
    *,
    changed: Callable[[], object] = lambda: None,
    interval: float = REREAD,
    draw: Draw = draw_readout,
    reader: Callable[[Any], Any] = KeyReader,
) -> int:
    """Show the mailbox until q or Ctrl+C, re-reading on any change and every ``interval``."""
    view = View()
    shown: Shown | None = None
    size = (0, 0)
    keys = reader(console.file)
    if not keys.foreground:
        print("inboxview: --watch needs the foreground; bring it there first.", file=sys.stderr)
        return 2
    keys.screen = screen = _Screen(console)
    try:
        # The keys come first: their signal handlers must be there before the screen is.
        with keys, _left(screen):
            screen.start()
            screen.update(Text("reading…", style="dim"))
            seen, reading = changed(), _Reading(look)
            started = checked = time.monotonic()
            while True:
                now = time.monotonic()
                redraw = False
                if reading.done.is_set():
                    if reading.shown is not None:
                        shown, view.hint, redraw = reading.shown, None, True
                        reading.shown = None
                    elif reading.error is not None:  # keep showing the last good reading
                        why = safe(str(reading.error)) or type(reading.error).__name__
                        view.hint, reading.error, redraw = f"could not read: {why}", None, True
                    due = now - started >= interval
                    if not due and now - checked >= LOOK:
                        checked = now
                        due = changed() != seen
                    if due:
                        # The signature is taken first: a change during the read is seen later.
                        seen, reading, started = changed(), _Reading(look), now
                        checked = now
                for key in keys.poll():
                    if key == "quit":
                        return 0
                    if shown is not None:
                        press(key, view, shown.snapshot)
                        redraw = True
                if view.keys != keys.active:
                    view.keys, redraw = keys.active, True
                if shown is not None and _selected(shown.snapshot, view) is None:
                    view.selected, view.opened = None, False  # it has left the mailbox
                current = (console.width, console.height)
                # A background job must not draw over the shell; it catches up in front.
                if keys.foreground and (redraw or screen.stale or current != size):
                    if shown is not None:
                        screen.update(draw(shown, view, *current))
                        size = current
                    else:
                        waiting = view.hint or "reading…"
                        screen.update(Text(waiting, style="" if view.hint else "dim"))
                time.sleep(0.03)
    except KeyboardInterrupt:
        pass
    return 0
