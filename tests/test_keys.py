"""Decoding input, and restoring the terminal whatever happens."""

from __future__ import annotations

import io
from typing import Any

import pytest

from inboxview import keys
from inboxview.keys import ESCAPE_WAIT, MODES_OFF, MODES_ON, SEQUENCE_WAIT, Decoder, KeyReader


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("\x1b[A\x1b[B", ["up", "down"]),
        ("\x1bOA\x1bOB", ["up", "down"]),
        ("\xe0H\xe0P\x00H", ["up", "down", "up"]),
        ("kj\r\n", ["up", "down", "enter", "enter"]),
        ("qQ\x03", ["quit", "quit", "quit"]),
        ("xyz\x1b[5~\x1b[1;5C\x1bOP", []),
        ("\x1b\x1b[A", ["escape", "up"]),
        ("\x1b[200~q\r\x1b[A\x1b[201~k", ["up"]),
    ],
)
def test_input_becomes_keys(data: str, expected: list[str]) -> None:
    assert Decoder().feed(data, 0.0) == expected


def test_a_sequence_may_arrive_in_pieces() -> None:
    decoder = Decoder()
    assert decoder.feed("\x1b", 0.0) == [] and decoder.feed("[", 0.01) == []
    assert decoder.feed("A", 0.02) == ["up"]


def test_a_lone_escape_is_the_key_once_nothing_follows() -> None:
    decoder = Decoder()
    assert decoder.feed("\x1b", 0.0) == []
    assert decoder.feed("", ESCAPE_WAIT / 2) == []
    assert decoder.feed("", ESCAPE_WAIT * 2) == ["escape"]


def test_an_unfinished_sequence_is_dropped() -> None:
    decoder = Decoder()
    decoder.feed("\x1b[", 0.0)
    assert decoder.feed("", SEQUENCE_WAIT * 2) == []
    assert decoder.feed("k", SEQUENCE_WAIT * 2) == ["up"]


def test_a_paste_split_anywhere_is_never_a_command() -> None:
    whole = "\x1b[200~q\rq\x1b[201~"
    for cut in range(1, len(whole)):
        decoder = Decoder()
        assert decoder.feed(whole[:cut], 0.0) + decoder.feed(whole[cut:], 0.01) == []
        assert decoder.feed("q", 0.02) == ["quit"]


@pytest.fixture
def modes(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """A pretend terminal: the modes it was put in, in order."""
    changes: list[Any] = []
    monkeypatch.setattr(keys, "input_is_terminal", lambda: True)
    monkeypatch.setattr(keys, "_foreground", lambda stream: True)
    monkeypatch.setattr(keys, "_read_mode", lambda: "before")
    monkeypatch.setattr(keys, "_set_mode", changes.append)
    monkeypatch.setattr(keys, "_set_raw", lambda baseline: changes.append("raw"))
    monkeypatch.setattr(keys, "_read_available", lambda: "k")
    return changes


def test_the_terminal_is_restored_on_leaving(modes: list[Any]) -> None:
    out = io.StringIO()
    with KeyReader(out) as reader:
        assert reader.active and reader.poll() == ["up"]
    assert modes == ["raw", "before"] and out.getvalue() == MODES_ON + MODES_OFF


@pytest.mark.parametrize("stop", [KeyboardInterrupt, RuntimeError, SystemExit])
def test_the_terminal_is_restored_on_any_exception(
    modes: list[Any], stop: type[BaseException]
) -> None:
    with pytest.raises(stop), KeyReader(io.StringIO()):
        raise stop
    assert modes[-1] == "before"


def test_an_interrupt_while_entering_is_undone(
    modes: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(baseline: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(keys, "_set_raw", interrupted)
    with pytest.raises(KeyboardInterrupt):
        KeyReader(io.StringIO()).__enter__()
    assert modes == ["before"]


def test_the_mode_is_restored_even_if_the_screen_cannot_be_written(modes: list[Any]) -> None:
    out = io.StringIO()
    with KeyReader(out):
        out.close()
    assert modes[-1] == "before"


def test_without_a_terminal_there_are_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keys, "input_is_terminal", lambda: False)
    with KeyReader(io.StringIO()) as reader:
        assert not reader.active and reader.poll() == []
