"""Claude's recorded answers, so that a run can be repeated without asking again."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from inboxview.claude import ModelBackend
from inboxview.draft import outside
from inboxview.model import BackendError

MAX_RECORDINGS = 32 * 1024 * 1024

_KEY = re.compile(r"[0-9a-f]{64}")
_START = b'{"key": "' + b"0" * 64 + b'", "answer": {'
# The text of an answer, as json.dumps writes it: ASCII, with one space after each comma and colon.
_OPEN_TEXT = r'"(?:[ !#-\[\]-~]|\\(?:["\\bfnrt]|u[0-9a-f]{4}))*'
_CUT_TEXT = _OPEN_TEXT + r"(?:\\(?:u[0-9a-f]{0,3})?)?"
_WORDS = ("true", "false", "null", "NaN", "Infinity", "-Infinity")
_CUT_WORDS = "|".join(word[:size] for word in _WORDS for size in range(1, len(word) + 1))
_NUMBER = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:e[+-][0-9]+)?"
_CUT_NUMBER = r"-?(?:(?:0|[1-9][0-9]*)(?:\.|(?:\.[0-9]+)?(?:e(?:[+-][0-9]*)?)?))?"
_NAME = re.compile(f'{_OPEN_TEXT}": '.encode())
_CUT_NAME = re.compile(f'(?:{_CUT_TEXT}|{_OPEN_TEXT}":?)?'.encode())
_VALUE = re.compile(f'{_OPEN_TEXT}"|{_NUMBER}|{"|".join(_WORDS)}'.encode())
_CUT_VALUE = re.compile(f'(?:{_CUT_TEXT}|{_OPEN_TEXT}"|{_CUT_NUMBER}|{_CUT_WORDS})?'.encode())
_FOREIGN = "that file exists and is not a recordings file from inboxview"


class ReplayMiss(BackendError):
    """Nothing was recorded for exactly this question."""


def recording_key(model: str, system: str, schema: str, prompt: str) -> str:
    return hashlib.sha256(json.dumps([model, system, schema, prompt]).encode()).hexdigest()


def check_recordings(path: Path, mailbox: Path | None) -> None:
    """ValueError if recording to path could change mail or a file that is not a recording.

    Without a mailbox, as in eval, the one in INBOXVIEW_MAILBOX is still protected.
    """
    configured = os.environ.get("INBOXVIEW_MAILBOX", "").strip()
    for folder in (mailbox, Path(configured).expanduser() if configured else None):
        if folder is not None:
            outside(path, folder)
    try:
        # Looked at first, because opening a pipe or a device can wait or act.
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError(_FOREIGN)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return
    except OSError:
        raise ValueError("the recordings file cannot be read") from None
    try:
        _appendable(descriptor)
    finally:
        os.close(descriptor)


def _appendable(descriptor: int) -> tuple[int, bytes]:
    """The length of a recordings file to keep, and what to write before the next line."""
    found = os.fstat(descriptor)
    # With a second name, the file may be a message in some mailbox.
    if not stat.S_ISREG(found.st_mode) or found.st_nlink > 1:
        raise ValueError(_FOREIGN)
    if found.st_size > MAX_RECORDINGS:
        raise ValueError("the recordings file is too large")
    os.lseek(descriptor, 0, os.SEEK_SET)
    with os.fdopen(descriptor, "rb", closefd=False) as file:
        data = file.read(MAX_RECORDINGS + 1)
    *lines, tail = data.split(b"\n")
    if not data or not all(map(_is_row, lines)):
        raise ValueError(_FOREIGN)
    if not tail:
        return len(data), b""
    if _is_row(tail):
        return len(data), b"\n"
    # What a write that did not finish left behind. Alone in its file it must be beyond doubt.
    if not _is_broken_off(tail) or not (lines or len(tail) >= len(_START)):
        raise ValueError(_FOREIGN)
    return len(data) - len(tail), b""


def _is_row(line: bytes) -> bool:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return False
    if not isinstance(row, dict) or set(row) != {"key", "answer"}:
        return False
    key, answer = row["key"], row["answer"]
    return isinstance(key, str) and bool(_KEY.fullmatch(key)) and isinstance(answer, dict)


def _is_start(line: bytes) -> bool:
    """Whether the line begins as the recorder's lines do, as far as it goes."""
    head = line[: len(_START)]
    return _START.startswith(head[:9] + re.sub(rb"[0-9a-f]", b"0", head[9:73]) + head[73:])


def _is_broken_off(line: bytes) -> bool:
    """Whether the line is a row as the recorder writes it, all but some of its end.

    Looking like the beginning of one is not enough: what follows may be somebody's own document.
    """
    if not _is_start(line):
        return False
    at, closers, first = len(_START), [b"}", b"}"], True  # what ends the row, and the answer in it
    while at < len(line) and closers:
        if line.startswith(closers[-1], at):
            at, first = at + 1, False
            closers.pop()
            continue
        if len(closers) == 1:  # nothing but its end follows the answer in a row
            return False
        if not first:
            if line[at:] == b",":
                return True
            if not line.startswith(b", ", at):
                return False
            at += 2
        if closers[-1] == b"}":
            name = _NAME.match(line, at)
            if name is None:
                return _CUT_NAME.fullmatch(line, at) is not None
            at = name.end()
        opened = line[at : at + 1]
        if opened in (b"{", b"["):
            closers.append(b"}" if opened == b"{" else b"]")
            at, first = at + 1, True
            continue
        value = _VALUE.match(line, at)
        if _CUT_VALUE.fullmatch(line, at):
            return True
        if value is None:
            return False
        at, first = value.end(), False
    return bool(closers)


def _append(path: Path, line: bytes) -> None:
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0)
    try:
        descriptor, created = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600), True
    except FileExistsError:
        descriptor, created = os.open(path, flags), False
    done = False
    try:
        # Asked of the open file, whatever was found under its name earlier.
        size, before = (0, b"") if created else _appendable(descriptor)
        data = before + line
        if size + len(data) > MAX_RECORDINGS:
            raise ValueError("the recordings file is full")
        try:
            os.ftruncate(descriptor, size)
            rest = memoryview(data)
            while rest:
                rest = rest[os.write(descriptor, rest) :]
        except BaseException:
            os.ftruncate(descriptor, size)
            raise
        done = True
    finally:
        os.close(descriptor)
        if created and not done:
            path.unlink(missing_ok=True)


class RecordingBackend(ModelBackend):
    """Another backend, writing down each answer it gives but none of what it was asked."""

    def __init__(self, inner: ModelBackend, path: Path, mailbox: Path | None = None) -> None:
        check_recordings(path, mailbox)
        self.inner, self.path = inner, path
        self.name, self.model = inner.name, inner.model

    def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
        answer = self.inner.raw(system, schema, prompt)
        key = recording_key(self.model, system, schema, prompt)
        line = json.dumps({"key": key, "answer": answer}) + "\n"
        try:
            _append(self.path, line.encode())
        except (OSError, ValueError):
            raise BackendError("the answer could not be recorded") from None
        return answer


class ReplayBackend(ModelBackend):
    name = "replay"

    def __init__(self, path: Path, model: str) -> None:
        self.model = model
        with path.open("rb") as file:
            data = file.read(MAX_RECORDINGS + 1)
        if len(data) > MAX_RECORDINGS:
            raise ValueError("the recordings file is too large")
        self.answers: dict[str, dict[str, Any]] = {}
        lines = data.splitlines()
        for number, line in enumerate(lines, start=1):
            try:
                row = json.loads(line)
                key, answer = row["key"], row["answer"]
                if not isinstance(key, str) or not isinstance(answer, dict):
                    raise ValueError
            except (ValueError, TypeError, KeyError, RecursionError):
                # A last line that was only partly written costs that one answer.
                if number == len(lines) and not data.endswith(b"\n") and _is_broken_off(line):
                    break
                raise ValueError(f"recordings line {number} is not a recorded answer") from None
            self.answers[key] = answer

    def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
        answer = self.answers.get(recording_key(self.model, system, schema, prompt))
        if answer is None:
            raise ReplayMiss("no recorded answer for this model, prompt and mail")
        return answer
