"""The frozen module: evidence checks and the JSON v1 shape."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, get_args

import pytest

from inboxview.model import (
    SCHEMA_VERSION,
    WAITING,
    Activity,
    Conversation,
    Decision,
    Entry,
    Evidence,
    Field,
    Message,
    Snapshot,
    Span,
    Today,
    normalize_text,
    snapshot_to_dict,
    validate_evidence,
)

ASK = "Can you approve?"
BODY = f"Naïve \U0001f4c4 proof \x1b[31mred‮. {ASK} {ASK}"
FIRST = BODY.index(ASK)
SECOND = BODY.index(ASK, FIRST + 1)
PLUS_TWO = timezone(timedelta(hours=2))

MESSAGE = Message(
    id="m1",
    mid="h1",
    references=("h0",),
    in_reply_to=("h0",),
    sent_at=datetime(2026, 1, 15, 17, 30, 0, 123456, tzinfo=PLUS_TWO),
    from_header="Nadia <nadia@paper.example>",
    to_header="sam@paper.example",
    cc_header="cc@paper.example",
    reply_to_header="reply@paper.example",
    sender="nadia@paper.example",
    to=("sam@paper.example",),
    cc=("cc@paper.example",),
    reply_to=("reply@paper.example",),
    subject="Proof",
    auto_submitted="no",
    list_id="<proofs.paper.example>",
    precedence="bulk",
    body=BODY,
    authored=(Span(0, len(BODY)),),
)
BARE = replace(
    MESSAGE,
    id="m2",
    mid=None,
    references=(),
    in_reply_to=(),
    sent_at=None,
    sender=None,
    to=(),
    cc=(),
    reply_to=(),
    body="",
    authored=(),
)
CONVERSATION = Conversation("c1", "a", "r1", (MESSAGE, BARE))
EVIDENCE = Evidence("approval", "m1", "body", FIRST, FIRST + len(ASK), ASK)
BASELINE = Decision("decide", "rules", "approval", (EVIDENCE,), True, False)
DECISION = Decision("fyi", "user", "user_done", (EVIDENCE,), False, True)
SNAPSHOT = Snapshot(
    schema_version=SCHEMA_VERSION,
    generated_at=datetime(2026, 1, 15, 16, tzinfo=timezone.utc),
    demo=True,
    entries=(Entry(CONVERSATION, BASELINE, DECISION),),
    activity=(
        Activity(datetime(2026, 1, 15, 17, tzinfo=PLUS_TWO), "c1", "a", "user", "fyi", "user_done"),
    ),
    today=Today(date(2026, 1, 15), 4, 3, 2, 1),
    skipped=5,
    incomplete=False,
    notices=("5 files skipped",),
)


def dump(snapshot: Snapshot) -> str:
    return json.dumps(snapshot_to_dict(snapshot))


def load(snapshot: Snapshot) -> Any:
    return json.loads(dump(snapshot))


def test_every_wire_key_and_value() -> None:
    message = {
        "id": "m1",
        "mid": "h1",
        "references": ["h0"],
        "in_reply_to": ["h0"],
        "sent_at": "2026-01-15T15:30:00.123Z",
        "from_header": "Nadia <nadia@paper.example>",
        "to_header": "sam@paper.example",
        "cc_header": "cc@paper.example",
        "reply_to_header": "reply@paper.example",
        "sender": "nadia@paper.example",
        "to": ["sam@paper.example"],
        "cc": ["cc@paper.example"],
        "reply_to": ["reply@paper.example"],
        "subject": "Proof",
        "auto_submitted": "no",
        "list_id": "<proofs.paper.example>",
        "precedence": "bulk",
        "body": BODY,
        "authored": [{"start": 0, "end": len(BODY)}],
    }
    bare = message | {
        "id": "m2",
        "mid": None,
        "references": [],
        "in_reply_to": [],
        "sent_at": None,
        "sender": None,
        "to": [],
        "cc": [],
        "reply_to": [],
        "body": "",
        "authored": [],
    }
    evidence = {
        "rule": "approval",
        "message_id": "m1",
        "field": "body",
        "start": FIRST,
        "end": FIRST + len(ASK),
        "quote": ASK,
    }
    assert load(SNAPSHOT) == {
        "schema_version": 1,
        "generated_at": "2026-01-15T16:00:00.000Z",
        "demo": True,
        "entries": [
            {
                "conversation": {
                    "id": "c1",
                    "letter": "a",
                    "revision": "r1",
                    "messages": [message, bare],
                },
                "baseline": {
                    "kind": "decide",
                    "actor": "rules",
                    "reason": "approval",
                    "evidence": [evidence],
                    "suspicious": True,
                    "protected": False,
                },
                "decision": {
                    "kind": "fyi",
                    "actor": "user",
                    "reason": "user_done",
                    "evidence": [evidence],
                    "suspicious": False,
                    "protected": True,
                },
            }
        ],
        "activity": [
            {
                "at": "2026-01-15T15:00:00.000Z",
                "conversation_id": "c1",
                "letter": "a",
                "actor": "user",
                "kind": "fyi",
                "reason": "user_done",
            }
        ],
        "today": {"day": "2026-01-15", "messages": 4, "judged": 3, "cleared": 2, "drafts": 1},
        "skipped": 5,
        "incomplete": False,
        "notices": ["5 files skipped"],
    }


def test_empty_snapshot_has_empty_arrays() -> None:
    data = load(replace(SNAPSHOT, entries=(), activity=(), notices=()))
    assert (data["entries"], data["activity"], data["notices"]) == ([], [], [])


def test_naive_timestamp_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        snapshot_to_dict(replace(SNAPSHOT, generated_at=datetime(2026, 1, 15)))


def test_unknown_type_is_refused() -> None:
    with pytest.raises(TypeError, match="object"):
        snapshot_to_dict(replace(SNAPSHOT, notices=object()))  # type: ignore[arg-type]


def test_json_is_ascii_and_keeps_canonical_text() -> None:
    text = dump(SNAPSHOT)
    assert text.isascii() and "\x1b" not in text
    body = json.loads(text)["entries"][0]["conversation"]["messages"][0]["body"]
    assert body == BODY and "\x1b[31m" in body and "‮" in body


def test_offsets_resolve_after_round_trip() -> None:
    entry = load(SNAPSHOT)["entries"][0]
    cited = entry["decision"]["evidence"][0]
    messages = {m["id"]: m for m in entry["conversation"]["messages"]}
    text = messages[cited["message_id"]][cited["field"]]
    assert text[cited["start"] : cited["end"]] == cited["quote"] == ASK


def test_offsets_count_code_points() -> None:
    # "Naïve " is 6 code points but 7 UTF-8 bytes; the emoji is one code point, two UTF-16 units.
    assert validate_evidence(CONVERSATION, Evidence("r", "m1", "body", 6, 13, "\U0001f4c4 proof"))


@pytest.mark.parametrize("start", [FIRST, SECOND])
def test_each_copy_of_a_repeated_quote_is_valid(start: int) -> None:
    assert validate_evidence(CONVERSATION, replace(EVIDENCE, start=start, end=start + len(ASK)))


@pytest.mark.parametrize("field", get_args(Field))
def test_every_declared_field_can_be_cited(field: Field) -> None:
    text = getattr(MESSAGE, field)
    assert validate_evidence(CONVERSATION, Evidence("r", "m1", field, 0, len(text), text))


@pytest.mark.parametrize(
    "changes",
    [
        {"message_id": "m2"},
        {"message_id": "other"},
        {"field": "subject"},
        {"field": "sender", "start": 0, "end": 5, "quote": "nadia"},
        {"field": "id", "start": 0, "end": 2, "quote": "m1"},
        {"field": "nonsense"},
        {"start": FIRST + 1},
        {"start": FIRST + 1, "end": FIRST + 1 + len(ASK)},
        {"start": FIRST - len(BODY), "end": FIRST + len(ASK) - len(BODY)},
        {"start": SECOND, "end": len(BODY) + 5},
        {"start": FIRST, "end": FIRST, "quote": ""},
        {"start": FIRST + 1, "end": FIRST, "quote": ""},
        {"quote": ""},
        {"quote": ASK.lower()},
    ],
)
def test_wrong_evidence_is_rejected(changes: dict[str, Any]) -> None:
    assert not validate_evidence(CONVERSATION, replace(EVIDENCE, **changes))


def test_normalize_text() -> None:
    assert normalize_text(" \tCan\r\n you  \n approve? ") == "Can you approve?"
    assert normalize_text(" \n ") == ""


def test_waiting_kinds() -> None:
    assert WAITING == {"reply", "decide"}


def test_records_are_frozen_and_slotted() -> None:
    with pytest.raises(FrozenInstanceError):
        MESSAGE.subject = "changed"  # type: ignore[misc]
    assert not hasattr(MESSAGE, "__dict__")
