"""From read messages to one ordered snapshot, through the real rules and state."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import inboxview
from inboxview.model import Message, ReadResult, Snapshot, Span, snapshot_to_dict
from inboxview.rules import RulesBackend

ME = "sam@paperworks.example"
NOW = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)

Build = Callable[..., Snapshot]


def msg(id: str, body: str, hours_ago: int | None, sender: str = "n@reedprint.example") -> Message:
    return Message(
        id=id,
        mid=f"h-{id}",
        references=(),
        in_reply_to=(),
        sent_at=None if hours_ago is None else NOW - timedelta(hours=hours_ago),
        from_header=sender,
        to_header=ME,
        cc_header="",
        reply_to_header="",
        sender=sender,
        to=(ME,),
        cc=(),
        reply_to=(),
        subject="Re: Catalogue",
        auto_submitted="",
        list_id="",
        precedence="",
        body=body,
        authored=(Span(0, len(body)),),
    )


@pytest.fixture
def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Build:
    """build_snapshot over the given messages, each its own conversation unless grouped."""
    root = tmp_path / "mail"
    root.mkdir()

    # The reader and the grouper belong to another package, so stand-ins take their place on import.
    mail: Any = ModuleType("inboxview.mail")
    threads: Any = ModuleType("inboxview.threads")
    mail.read_mailbox = None
    threads.group_messages = None
    monkeypatch.setitem(sys.modules, "inboxview.mail", mail)
    monkeypatch.setitem(sys.modules, "inboxview.threads", threads)
    path = Path(inboxview.__file__).with_name("app.py")
    spec = importlib.util.spec_from_file_location("app_under_test", path)
    assert spec is not None and spec.loader is not None
    app: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)

    def run(*messages: Message, read: ReadResult | None = None, **options: Any) -> Snapshot:
        result = read or ReadResult(messages, 0, False, ())

        def read_mailbox(asked: Path) -> ReadResult:
            assert asked == root
            return result

        monkeypatch.setattr(app, "read_mailbox", read_mailbox)
        groups = options.pop("groups", tuple((m,) for m in result.messages))
        monkeypatch.setattr(app, "group_messages", lambda _: groups)
        snapshot: Snapshot = app.build_snapshot(
            root,
            state_home=tmp_path / "state",
            own=frozenset({ME}),
            backend=options.pop("backend", RulesBackend()),
            now=NOW,
            **options,
        )
        return snapshot

    return run


def order(snapshot: Snapshot) -> list[str]:
    return [e.conversation.messages[0].id for e in snapshot.entries]


def test_decisions_come_first_then_the_oldest_ask_then_unknown_dates(build: Build) -> None:
    snapshot = build(
        msg("fyi", "Boxes arrived.", 90),
        msg("undated", "When is it due?", None),
        msg("newer", "When is it due?", 1),
        msg("older", "When is it due?", 50),
        msg("decide", "Can you approve it?", 0),
    )
    assert order(snapshot) == ["decide", "older", "newer", "undated", "fyi"]


def test_suspicious_mail_comes_last_in_its_section_even_when_shown(build: Build) -> None:
    messages = (
        msg("odd-ask", "Can you approve it?", 90, "o@paperwoks.example"),
        msg("odd-fyi", "Boxes arrived.", 90, "o@paperwoks.example"),
        msg("ask", "When is it due?", 1),
        msg("fyi", "Boxes arrived.", 1),
    )
    assert order(build(*messages)) == ["ask", "odd-ask", "fyi", "odd-fyi"]
    shown = build(*messages, action=("show", "b"))
    assert order(shown) == ["ask", "odd-ask", "odd-fyi", "fyi"]


def test_something_shown_without_an_ask_is_placed_by_its_latest_message(build: Build) -> None:
    messages = (
        msg("new", "When is it due?", 1),
        msg("old", "When is it due?", 50),
        msg("shown", "Boxes arrived.", 20),
    )
    assert order(build(*messages, action=("show", "c"))) == ["old", "shown", "new"]


def test_a_shown_answered_conversation_is_placed_by_its_latest_message(build: Build) -> None:
    asked = msg("shown", "When is it due?", 90)
    answered = replace(
        msg("own", "Friday.", 20, ME), to=("n@reedprint.example",), references=("h-shown",)
    )
    old, new = msg("old", "When is it due?", 50), msg("new", "When is it due?", 1)
    snapshot = build(groups=((asked, answered), (old,), (new,)), action=("show", "a"))
    assert order(snapshot) == ["old", "shown", "new"]


def test_equal_asks_are_placed_by_letter_in_the_order_given_out(build: Build) -> None:
    messages = [msg(f"m{i:02}", "When is it due?", 5) for i in range(30)]
    assert order(build(*messages)) == [m.id for m in messages]


def test_what_the_reader_reports_reaches_the_snapshot(build: Build) -> None:
    class Broken(RulesBackend):
        name: Any = "claude"

        def judge(self, conversation: Any, *, own: Any) -> Any:
            raise TimeoutError

    read = ReadResult((msg("m1", "When is it due?", 1),), 3, True, ("3 files skipped",))
    snapshot = build(read=read, backend=Broken(), demo=True)
    assert (snapshot.skipped, snapshot.incomplete, snapshot.demo) == (3, True, True)
    assert snapshot.notices[0] == "3 files skipped"
    assert "TimeoutError" in snapshot.notices[1]
    assert snapshot.generated_at == NOW


def test_a_second_look_is_the_same_snapshot_and_every_quote_resolves(build: Build) -> None:
    messages = (msg("m1", "When is it due?", 1), msg("m2", "Boxes arrived.", 2))
    first = build(*messages)
    assert build(*messages) == first
    tree = json.loads(json.dumps(snapshot_to_dict(first)))
    for entry in tree["entries"]:
        by_id = {m["id"]: m for m in entry["conversation"]["messages"]}
        for e in entry["decision"]["evidence"]:
            assert by_id[e["message_id"]][e["field"]][e["start"] : e["end"]] == e["quote"]


def test_done_then_a_new_arrival_brings_it_back(build: Build) -> None:
    ask = msg("m1", "When is it due?", 5)
    assert build(ask, action=("done", "a")).entries[0].decision.kind == "fyi"
    assert build(ask).entries[0].decision.reason == "user_done"
    reply = msg("m2", "Thanks for the boxes.", 1)
    snapshot = build(groups=((ask, reply),))
    assert [len(e.conversation.messages) for e in snapshot.entries] == [2]
    assert snapshot.entries[0].decision.reason == "question"
