"""Keys for the full-screen readout, without any dependency.

Adapted and simplified from agentview's keys.py (MIT, Copyright (c) 2026 Bryson Schenck).

The terminal delivers keys one at a time as VT sequences: on Windows through the console input mode
and ``msvcrt``, elsewhere through ``termios`` cbreak mode and ``select``. Ctrl+C still interrupts.
Bracketed paste is on, so pasted text is never a command. The mode the terminal had before is read
once and is what is restored: on exit, on any error, on SIGTERM and around Ctrl+Z.
The POSIX branches have not been run.
"""

from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
from typing import IO, Any, Literal, get_args

Key = Literal["up", "down", "enter", "escape", "quit"]

MODES_ON, MODES_OFF = "\x1b[?2004h", "\x1b[?2004l"  # bracketed paste
ESCAPE_WAIT = 0.05  # a lone Escape this old is the Escape key, not the start of a sequence
SEQUENCE_WAIT = 0.5  # any other unfinished sequence this old will never be finished
MAX_PENDING = 64

_PASTE_START, _PASTE_END = "\x1b[200~", "\x1b[201~"
_KEYS: dict[str, Key] = {
    "\x1b[A": "up",
    "\x1bOA": "up",
    "\x1b[B": "down",
    "\x1bOB": "down",
    "\xe0H": "up",  # Windows' own codes, when a console ignores VT input
    "\xe0P": "down",
    "\x00H": "up",
    "\x00P": "down",
    "\r": "enter",
    "\n": "enter",
    "k": "up",
    "j": "down",
    "q": "quit",
    "Q": "quit",
    "\x03": "quit",  # Ctrl+C delivered as a byte rather than a signal
    "\x1b": "escape",
}
# One whole unit of input: a CSI or SS3 sequence, a Windows key code, or one character.
_UNIT = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1bO[ -~]|[\xe0\x00][\s\S]|[^\x1b\xe0\x00]")
_UNFINISHED = re.compile(r"\x1b(\[[0-?]*[ -/]*|O)?|[\xe0\x00]")


class Decoder:
    """Turns terminal input into keys, keeping unfinished sequences and paste state."""

    def __init__(self) -> None:
        self.pending = ""
        self.since = 0.0
        self.pasting = False

    def feed(self, data: str, now: float) -> list[Key]:
        if data:
            if not self.pending:
                self.since = now
            self.pending += data
        keys: list[Key] = []
        while self.pending:
            if self.pasting:
                end = self.pending.find(_PASTE_END)
                if end < 0:
                    self.pending = self.pending[-(len(_PASTE_END) - 1) :]  # may be half of the end
                    break
                self.pasting = False
                self.pending = self.pending[end + len(_PASTE_END) :]
                continue
            if _UNFINISHED.fullmatch(self.pending) and len(self.pending) <= MAX_PENDING:
                if data or now - self.since < self._patience():
                    break
                if self.pending == "\x1b":
                    keys.append("escape")
                self.pending = ""
                break
            unit = _UNIT.match(self.pending)
            text = unit.group() if unit else self.pending[0]
            self.pending = self.pending[len(text) :]
            self.since = now
            if text == _PASTE_START:
                self.pasting = True
            elif text in _KEYS:
                keys.append(_KEYS[text])
        return keys

    def _patience(self) -> float:
        return ESCAPE_WAIT if self.pending == "\x1b" else SEQUENCE_WAIT


assert set(_KEYS.values()) == set(get_args(Key))


def input_is_terminal() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return False


class KeyReader:
    """Keys from the terminal while it is entered. ``active`` is False when there are none to read."""

    def __init__(self, stream: IO[str] | None = None) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self.active = False
        self._decoder = Decoder()
        self._baseline: Any = None  # the mode before the readout started; read exactly once
        self._paused = False  # in the background, or stopped by Ctrl+Z
        self._signals: dict[int, Any] = {}

    def __enter__(self) -> KeyReader:
        try:
            self._install_signals()
            self._start()
        except BaseException:  # an interrupt at any point while entering
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._paused = False
        try:
            self._stop()
            if self.active:
                print("inboxview: could not restore the terminal; run `reset`.", file=sys.stderr)
        finally:
            self._remove_signals()

    @property
    def foreground(self) -> bool:
        """Whether this process may draw on the terminal (not as a background job)."""
        return not input_is_terminal() or _foreground()

    def poll(self) -> list[Key]:
        """Every key that has arrived; never blocks."""
        if self._paused and not self.active:
            self._start()
        if not self.active:
            return []
        try:
            data = _read_available()
        except (OSError, ValueError):
            data = ""
        return self._decoder.feed(data, time.monotonic())

    def _start(self) -> None:
        if self.active or not input_is_terminal():
            return
        if not _foreground():
            self._paused = True  # poll tries again
            return
        try:
            if self._baseline is None:
                self._baseline = _read_mode()
        except _RAW_ERRORS:
            return  # not a usable console: the readout still works, just without keys
        self._decoder = Decoder()
        self._paused = False
        self.active = True  # before the mode changes, so an interrupt anywhere is undone
        try:
            _set_raw(self._baseline)
            self.stream.write(MODES_ON)
            self.stream.flush()
        except _RAW_ERRORS:
            self._stop()
        except BaseException:
            self._stop()
            raise

    def _stop(self) -> None:
        """Restore the original mode. ``active`` stays True if even a second try failed."""
        if not self.active:
            return
        try:
            self.stream.write(MODES_OFF)
            self.stream.flush()
        except (OSError, ValueError):
            pass  # the input mode is restored regardless
        finally:
            for _ in range(2):
                try:
                    _set_mode(self._baseline)
                    self.active = False
                    break
                except _RAW_ERRORS:
                    continue

    def _install_signals(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return

        def on_term(signum: int, frame: Any) -> None:
            raise SystemExit(128 + signum)  # unwinds through __exit__, which restores

        wanted: dict[int, Any] = {signal.SIGTERM: on_term}
        if sys.platform != "win32":

            def on_stop(signum: int, frame: Any) -> None:
                self._paused = self._paused or self.active
                self._stop()
                signal.signal(signal.SIGTSTP, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGTSTP)  # really stop, with the terminal restored

            def on_continue(signum: int, frame: Any) -> None:
                signal.signal(signal.SIGTSTP, on_stop)
                if self.active:  # stopped without warning: its mode may have changed
                    self.active, self._paused = False, True
                if self._paused:
                    self._start()

            wanted[signal.SIGTSTP] = on_stop
            wanted[signal.SIGCONT] = on_continue
        for number, handler in wanted.items():
            try:
                self._signals[number] = signal.signal(number, handler)
            except (OSError, ValueError):
                continue

    def _remove_signals(self) -> None:
        for number, previous in self._signals.items():
            try:
                signal.signal(number, previous)
            except (OSError, ValueError, TypeError):
                continue
        self._signals.clear()


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _PROCESSED, _LINE, _ECHO, _QUICK_EDIT = 0x0001, 0x0002, 0x0004, 0x0040
    _EXTENDED, _VIRTUAL_TERMINAL = 0x0080, 0x0200
    _RAW_ERRORS: tuple[type[BaseException], ...] = (OSError, ValueError, AttributeError)

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    _kernel32.GetStdHandle.restype = wintypes.HANDLE
    _kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetConsoleMode.restype = wintypes.BOOL
    _kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetConsoleMode.restype = wintypes.BOOL

    def _console_input() -> Any:
        return _kernel32.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF))  # STD_INPUT_HANDLE

    def _foreground() -> bool:
        return True

    def _read_mode() -> Any:
        mode = wintypes.DWORD()
        if not _kernel32.GetConsoleMode(_console_input(), ctypes.byref(mode)):
            raise OSError("standard input is not a console")
        # Without this flag, restoring would leave Quick Edit as we set it.
        return mode.value | _EXTENDED

    def _set_mode(mode: Any) -> None:
        if not _kernel32.SetConsoleMode(_console_input(), mode):
            raise OSError("could not set the console input mode")

    def _set_raw(baseline: Any) -> None:
        _set_mode((baseline | _VIRTUAL_TERMINAL | _PROCESSED) & ~(_LINE | _ECHO | _QUICK_EDIT))

    def _read_available() -> str:
        chars: list[str] = []
        while msvcrt.kbhit() and len(chars) < 4096:
            chars.append(msvcrt.getwch())
        return "".join(chars)

else:
    import select
    import termios

    _RAW_ERRORS = (OSError, ValueError, AttributeError, termios.error)

    def _foreground() -> bool:
        """Whether this process may touch the terminal; a background job would be stopped."""
        try:
            return os.tcgetpgrp(sys.stdin.fileno()) == os.getpgrp()
        except (OSError, ValueError, AttributeError):
            return False

    def _read_mode() -> Any:
        return termios.tcgetattr(sys.stdin.fileno())

    def _set_mode(mode: Any) -> None:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, mode)

    def _set_raw(baseline: Any) -> None:
        raw = list(baseline)
        raw[3] &= ~(termios.ECHO | termios.ICANON)  # cbreak: Ctrl+C still interrupts
        raw[6] = list(baseline[6])
        raw[6][termios.VMIN], raw[6][termios.VTIME] = 1, 0
        _set_mode(raw)

    def _read_available() -> str:
        fd = sys.stdin.fileno()
        data = b""
        while len(data) < 4096 and select.select([fd], [], [], 0)[0]:
            chunk = os.read(fd, 1024)
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", errors="replace")
