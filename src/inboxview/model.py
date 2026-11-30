"""The frozen records and wire contract shared by every inboxview module."""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timezone
from typing import Literal, Protocol, get_args

SCHEMA_VERSION = 1

Kind = Literal["reply", "decide", "fyi", "noise"]
Actor = Literal["rules", "claude", "user"]
BackendName = Literal["rules", "claude", "replay"]
Field = Literal[
    "from_header",
    "to_header",
    "cc_header",
    "reply_to_header",
    "subject",
    "auto_submitted",
    "list_id",
    "precedence",
    "body",
]
Action = Literal["done", "show"]

WAITING: frozenset[Kind] = frozenset({"reply", "decide"})


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    mid: str | None
    references: tuple[str, ...]
    in_reply_to: tuple[str, ...]
    sent_at: datetime | None
    from_header: str
    to_header: str
    cc_header: str
    reply_to_header: str
    sender: str | None
    to: tuple[str, ...]
    cc: tuple[str, ...]
    reply_to: tuple[str, ...]
    subject: str
    auto_submitted: str
    list_id: str
    precedence: str
    body: str
    authored: tuple[Span, ...]


@dataclass(frozen=True, slots=True)
class Conversation:
    id: str
    letter: str
    revision: str
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class Evidence:
    rule: str
    message_id: str
    field: Field
    start: int
    end: int
    quote: str


@dataclass(frozen=True, slots=True)
class Decision:
    kind: Kind
    actor: Actor
    reason: str
    evidence: tuple[Evidence, ...]
    suspicious: bool
    protected: bool


@dataclass(frozen=True, slots=True)
class Entry:
    conversation: Conversation
    baseline: Decision
    decision: Decision


@dataclass(frozen=True, slots=True)
class Activity:
    at: datetime
    conversation_id: str
    letter: str
    actor: Actor
    kind: Kind
    reason: str


@dataclass(frozen=True, slots=True)
class Today:
    day: date
    messages: int
    judged: int
    cleared: int
    drafts: int


@dataclass(frozen=True, slots=True)
class ReadResult:
    messages: tuple[Message, ...]
    skipped: int
    incomplete: bool
    notices: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Snapshot:
    schema_version: int
    generated_at: datetime
    demo: bool
    entries: tuple[Entry, ...]
    activity: tuple[Activity, ...]
    today: Today
    skipped: int
    incomplete: bool
    notices: tuple[str, ...]


class Backend(Protocol):
    @property
    def name(self) -> BackendName: ...

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision: ...


class BackendError(Exception):
    """A judgement could not be obtained or validated."""


def normalize_text(value: str) -> str:
    """Collapse each whitespace run to one space and trim the ends."""
    return " ".join(value.split())


def validate_evidence(conversation: Conversation, evidence: Evidence) -> bool:
    """Whether the quote is exactly the cited slice of a message in the conversation."""
    if evidence.field not in get_args(Field):
        return False
    for message in conversation.messages:
        if message.id == evidence.message_id:
            text: str = getattr(message, evidence.field)
            return (
                0 <= evidence.start < evidence.end <= len(text)
                and text[evidence.start : evidence.end] == evidence.quote
            )
    return False


def snapshot_to_dict(snapshot: Snapshot) -> dict[str, object]:
    """The JSON v1 tree, ready for json.dumps."""
    return {f.name: _to_json(getattr(snapshot, f.name)) for f in fields(snapshot)}


def _to_json(value: object) -> object:
    if value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        utc = value.astimezone(timezone.utc)
        return utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, tuple):
        return [_to_json(item) for item in value]
    if is_dataclass(value):
        return {f.name: _to_json(getattr(value, f.name)) for f in fields(value)}
    raise TypeError(f"cannot serialize {type(value).__name__}")
