"""Letters, done and show marks and cached judgements, in a locked file outside the mailbox."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal, get_args, get_origin, get_type_hints

from inboxview.model import (
    WAITING,
    Action,
    Activity,
    Backend,
    BackendError,
    Conversation,
    Decision,
    Entry,
    Kind,
    Message,
    Today,
    validate_evidence,
)
from inboxview.rules import RULES_VERSION, SUSPICION_RULES, RulesBackend

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

MAX_STATE_BYTES = 4 * 1024 * 1024
MAX_ACTIVITY = 32
MAX_REASON = 200
LOCK_TIMEOUT = 2.0


class StateError(OSError):
    """The state could not be read, locked or saved; nothing was changed."""


class UnreadableError(StateError, ValueError):
    """Not every message of the conversation could be read, so done or show was refused."""


class UnknownLetterError(LookupError):
    """No visible conversation has this letter."""


class NotAsked(BackendError):
    """This conversation was not put to the backend, so the rules judge it and nobody failed."""


# These four records are the state file: their fields are its keys.
@dataclass
class _Override:
    action: Action
    at: datetime


@dataclass
class _Cache:
    revision: str
    policy_key: str
    baseline: Decision
    proposal: Decision | None  # another backend's accepted answer

    @property
    def decision(self) -> Decision:
        return self.proposal or self.baseline


@dataclass
class _Thread:
    letter: str
    aliases: list[str]
    seen: list[str]
    override: _Override | None
    cache: _Cache | None

    @property
    def id(self) -> str:
        return f"c{_index(self.letter)}"

    def effective(self) -> Decision | None:
        return _apply(self.cache.decision, self.override) if self.cache else None


@dataclass
class _State:
    version: int
    next_index: int
    threads: dict[str, _Thread]
    activity: list[Activity]
    day: date
    judged: int
    cleared: int
    drafts: int


def transact(
    root: Path,
    state_home: Path,
    groups: tuple[tuple[Message, ...], ...],
    *,
    own: frozenset[str],
    backend: Backend,
    now: datetime,
    action: tuple[Action, str] | None,
    incomplete: bool,
    expected: str | None = None,
    drafted: int = 0,
) -> tuple[tuple[Entry, ...], tuple[Activity, ...], Today, tuple[str, ...]]:
    day = now.date()
    at = now.astimezone(timezone.utc)
    at = at.replace(microsecond=at.microsecond // 1000 * 1000)
    path = _state_path(root, state_home)
    notices: list[str] = []
    with _lock(path.with_suffix(".lock")):
        before = _read(path)
        if expected is not None and _fingerprint(before) != expected:
            raise StateError("the mailbox changed meanwhile, so nothing was changed; look again")
        state = _State(1, 1, {}, [], day, 0, 0, 0) if before is None else _decode(path, before)
        if state.day != day:
            state.day, state.judged, state.cleared, state.drafts = day, 0, 0, 0
        judged: list[tuple[_Thread, Conversation, _Cache]] = []
        for thread, messages, previous in _reconcile(state, groups, notices):
            ids = json.dumps(sorted(m.id for m in messages))
            conversation = Conversation(thread.id, thread.letter, _digest(ids), tuple(messages))
            cache = _refresh(state, thread, conversation, previous, own, backend, at, notices)
            judged.append((thread, conversation, cache))
        if action is not None:
            _act(state, judged, action, at, incomplete)
        state.drafts += drafted
        state.activity = state.activity[-MAX_ACTIVITY:]
        after = json.dumps(asdict(state), separators=(",", ":"), default=_stamp).encode()
        if len(after) > MAX_STATE_BYTES:
            raise StateError(f"{path} would pass its {MAX_STATE_BYTES}-byte limit; nothing saved")
        if after != before:
            _write(path, after)
    entries = tuple(Entry(c, k.baseline, _apply(k.decision, t.override)) for t, c, k in judged)
    sent = [m.sent_at for e in entries for m in e.conversation.messages if m.sent_at is not None]
    messages_today = sum(s.astimezone(now.tzinfo).date() == day for s in sent)
    today = Today(day, messages_today, state.judged, state.cleared, state.drafts)
    return entries, tuple(state.activity), today, tuple(notices)


def fingerprint(root: Path, state_home: Path) -> str:
    """What the state is now. A call made on mail read before another commit is refused."""
    path = _state_path(root, state_home)
    # Under the lock: on Windows an open reader would make another process's replace fail.
    with _lock(path.with_suffix(".lock")):
        return _fingerprint(_read(path))


def _fingerprint(data: bytes | None) -> str:
    return "none" if data is None else hashlib.sha256(data).hexdigest()


def _letter(index: int) -> str:
    letters = ""
    while index > 0:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("a") + rest) + letters
    return letters


def _index(letter: str) -> int:
    index = 0
    for c in letter:
        index = index * 26 + "abcdefghijklmnopqrstuvwxyz".find(c) + 1
    return index if _letter(index) == letter else 0


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _content(message: Message) -> str:
    """What makes this the message it was, whatever a mail client has since done to the file.

    It covers the Message-ID, From, Date, Subject and body as inboxview reads them, and nothing
    else: not the file's name or flags, not a header such as Status, and not the recipients.
    ``Message.id`` is a digest of the whole file and stays what JSON, evidence and eval use.
    """
    sent = message.sent_at.isoformat() if message.sent_at else None
    parts = [message.mid, message.from_header, sent, message.subject, message.body]
    return "content:" + _digest(json.dumps(parts))


class _Known:
    """Which conversation each message belongs to.

    An entry of ``seen`` is "FILE CONTENT", the two identities of one message, or only "FILE" for
    one seen before there was a content identity and for a copy of a message that has it already.
    """

    def __init__(self, state: _State, messages: list[Message]) -> None:
        self.owner: dict[str, str] = {}
        for key, thread in state.threads.items():
            self.owner.update((part, key) for entry in thread.seen for part in entry.split(" "))
        self.parts: dict[str, list[str]] = {}
        claimed: set[str] = set()
        # Of several copies, the one whose file is known is the message. The rest are new ones.
        for m in sorted(messages, key=lambda m: (m.id not in self.owner, m.id)):
            content = _content(m)
            here, there = self.owner.get(m.id), self.owner.get(content)
            mine = content not in claimed and (here is None or there in (None, here))
            self.parts[m.id] = [m.id, content] if mine else [m.id]
            if mine:
                claimed.add(content)

    def thread(self, message: Message) -> str | None:
        found = (self.owner.get(part) for part in self.parts[message.id])
        return next((key for key in found if key is not None), None)


def _reconcile(
    state: _State, groups: tuple[tuple[Message, ...], ...], notices: list[str]
) -> list[tuple[_Thread, list[Message], Decision | None]]:
    """Each visible conversation with its messages and what was decided about it before."""
    known = _Known(state, [m for group in groups for m in group])
    placed: list[tuple[set[str], list[Message]]] = []
    for group in groups:
        keys = {key for m in group if (key := known.thread(m)) is not None}
        messages = list(group)
        # A conversation that now reads as several groups keeps its one letter.
        for other in [p for p in placed if p[0] & keys]:
            placed.remove(other)
            keys |= other[0]
            messages = other[1] + messages
        placed.append((keys, messages))
    visible = []
    for keys, messages in placed:
        if not keys:
            new = _Thread(_letter(state.next_index), [], [], None, None)
            state.next_index += 1
            state.threads[new.id] = new
            keys = {new.id}
        first, *rest = sorted((state.threads[k] for k in keys), key=lambda t: _index(t.letter))
        previous = first.effective()
        if rest:
            _merge(first, rest, notices)
            for joined in rest:
                del state.threads[joined.id]
        if any(known.thread(m) is None for m in messages):
            first.override = None
        present = {part for m in messages for part in known.parts[m.id]}
        # An edited file takes the place of the one it was.
        kept = [entry for entry in first.seen if not present.intersection(entry.split(" "))]
        first.seen = sorted([*kept, *(" ".join(known.parts[m.id]) for m in messages)])
        visible.append((first, messages, previous))
    return visible


def _merge(first: _Thread, rest: list[_Thread], notices: list[str]) -> None:
    threads = [first, *rest]
    calls = [t.override for t in threads if t.override is not None]
    decisions = [t.effective() for t in threads]
    first.override = calls[0] if calls else None
    # A call on one part must not clear a request in another that the user never dismissed.
    if calls and len({d is not None and d.kind in WAITING for d in decisions}) > 1:
        first.override = None
        letters = ", ".join(t.letter for t in rest)
        notices.append(f"{letters} joined {first.letter}; your done or show no longer applies")
    for other in rest:
        first.aliases += [other.letter, *other.aliases]
        first.seen += other.seen


def _refresh(
    state: _State,
    thread: _Thread,
    conversation: Conversation,
    previous: Decision | None,
    own: frozenset[str],
    backend: Backend,
    at: datetime,
    notices: list[str],
) -> _Cache:
    old = thread.cache
    key = _policy_key(own, backend.name)
    # A model's answer outlives a later look that asks no model, or asks it another way.
    keys = {key, *(_policy_key(own, n) for n in ("claude", "replay") if old and old.proposal)}
    if old is not None and old.revision == conversation.revision and old.policy_key in keys:
        if _grounded(conversation, old.baseline) and _grounded(conversation, old.decision):
            return old
    baseline = RulesBackend().judge(conversation, own=own)
    if not _grounded(conversation, baseline):
        raise BackendError("the rules cited words that are not in the message")
    proposal = None
    if backend.name != "rules":
        try:
            proposal = _accept(conversation, baseline, backend.judge(conversation, own=own))
        except NotAsked:
            rules = RulesBackend()
            return _refresh(state, thread, conversation, previous, own, rules, at, notices)
        except Exception as error:
            # Whatever went wrong, the conversation keeps what the rules decided. It is cached under
            # the rules' key, which makes the next triage ask the backend again.
            what = str(error) if isinstance(error, BackendError) else type(error).__name__
            notices.append(f"{thread.letter}: kept the rules' answer ({backend.name}: {what})")
            key = _policy_key(own, "rules")
    if proposal is not None or backend.name == "rules":
        state.judged += 1
    thread.cache = _Cache(conversation.revision, key, baseline, proposal)
    effective = _apply(thread.cache.decision, thread.override)
    if old is None or old.revision != conversation.revision or previous != effective:
        _record(state, thread, previous, effective, at)
    return thread.cache


def _policy_key(own: frozenset[str], backend: str) -> str:
    return _digest(json.dumps([RULES_VERSION, sorted(own), backend]))[:16]


def _grounded(conversation: Conversation, decision: Decision) -> bool:
    evidence = decision.evidence
    return bool(evidence) and all(validate_evidence(conversation, e) for e in evidence)


def _accept(conversation: Conversation, baseline: Decision, proposal: Decision) -> Decision:
    if proposal.kind not in get_args(Kind):
        raise BackendError("unknown class")
    if not 0 < len(proposal.reason) <= MAX_REASON:
        raise BackendError("unusable reason")
    if not _grounded(conversation, proposal):
        raise BackendError("quote not in the message")
    if baseline.protected and proposal.kind not in WAITING:
        raise BackendError("may not clear a direct question")
    flags = tuple(e for e in baseline.evidence if e.rule in SUSPICION_RULES)
    evidence = tuple(e for e in proposal.evidence if e not in flags) + flags
    return replace(
        baseline, kind=proposal.kind, actor="claude", reason=proposal.reason, evidence=evidence
    )


def _apply(decision: Decision, override: _Override | None) -> Decision:
    if override is None:
        return decision
    kind = decision.kind
    if (override.action == "show") != (kind in WAITING):
        kind = "reply" if override.action == "show" else "fyi"
    reason = f"user_{override.action}"
    return replace(decision, kind=kind, actor="user", reason=reason)


def _record(
    state: _State, thread: _Thread, previous: Decision | None, decision: Decision, at: datetime
) -> None:
    if decision.kind not in WAITING and (previous is None or previous.kind in WAITING):
        state.cleared += 1
    state.activity.append(
        Activity(at, thread.id, thread.letter, decision.actor, decision.kind, decision.reason)
    )


def _act(
    state: _State,
    judged: list[tuple[_Thread, Conversation, _Cache]],
    action: tuple[Action, str],
    at: datetime,
    incomplete: bool,
) -> None:
    call, letter = action
    found = [entry for entry in judged if letter in (entry[0].letter, *entry[0].aliases)]
    if not found:
        hint = "; the mailbox could not be read completely" if incomplete else ""
        raise UnknownLetterError(f"no conversation {letter!r}{hint}")
    thread, conversation, cache = found[0]
    present = {m.id for m in conversation.messages}
    if incomplete and any(present.isdisjoint(entry.split(" ")) for entry in thread.seen):
        raise UnreadableError(
            f"not every message of {letter!r} could be read, so nothing was changed"
        )
    if thread.override is not None and thread.override.action == call:
        return
    previous = thread.effective()
    thread.override = _Override(call, at)
    _record(state, thread, previous, _apply(cache.decision, thread.override), at)


def _state_path(root: Path, state_home: Path) -> Path:
    mailbox = root.resolve(strict=True)
    home = state_home.resolve()
    # samefile sees through case, links and short names, which comparing paths would not.
    if any(p.exists() and p.samefile(mailbox) for p in (home, *home.parents)):
        raise StateError(f"the state directory {home} is inside the mailbox")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home / f"{_digest(os.path.normcase(mailbox))[:32]}.json"


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT
        while not _claim(descriptor):
            if time.monotonic() >= deadline:
                raise StateError("another inboxview is using this mailbox; try again")
            time.sleep(0.05)
        yield
    finally:
        # The lock belongs to the open file. If we crash before this, the system closes the file.
        os.close(descriptor)


def _claim(descriptor: int) -> bool:
    try:
        if sys.platform == "win32":
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _read(path: Path) -> bytes | None:
    try:
        with path.open("rb") as file:
            data = file.read(MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _broken(path, error) from error
    if len(data) > MAX_STATE_BYTES:
        raise _broken(path, "too large")
    return data


def _write(path: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.stem, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except OSError as error:
        Path(temporary).unlink(missing_ok=True)
        raise StateError(f"could not save {path}: {error}") from error


def _broken(path: Path, why: object) -> StateError:
    return StateError(
        f"cannot use the state file {path} ({why}). To recover, move it to a backup and run "
        "again; letters will be given out afresh and done and show forgotten."
    )


def _stamp(value: date) -> str:
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return value.isoformat()


def _decode(path: Path, data: bytes) -> _State:
    try:
        state: _State = _typed(_State, json.loads(data))
    except (ValueError, TypeError, RecursionError) as error:
        raise _broken(path, error) from error
    letters = [x for t in state.threads.values() for x in (t.letter, *t.aliases)]
    seen = [part for t in state.threads.values() for entry in t.seen for part in entry.split(" ")]
    if (
        state.version != 1
        or len(state.activity) > MAX_ACTIVITY
        or any(key != t.id or not t.seen for key, t in state.threads.items())
        or not all(0 < _index(x) < state.next_index for x in letters)
        or len(set(letters)) != len(letters)
        or len(set(seen)) != len(seen)
    ):
        raise _broken(path, "its contents are inconsistent or from another version")
    return state


def _typed(kind: Any, value: Any) -> Any:
    """The JSON value as exactly this type, or ValueError."""
    origin, args = get_origin(kind), get_args(kind)
    if type(None) in args:
        return None if value is None else _typed(args[0], value)
    if origin is Literal and isinstance(value, str) and value in args:
        return value
    if origin in (list, tuple) and isinstance(value, list):
        return origin(_typed(args[0], item) for item in value)
    if origin is dict and isinstance(value, dict):
        return {key: _typed(args[1], item) for key, item in value.items()}
    if is_dataclass(kind) and isinstance(kind, type) and isinstance(value, dict):
        hints = get_type_hints(kind)
        if set(value) != set(hints):
            raise ValueError("unexpected fields")
        return kind(**{key: _typed(hints[key], item) for key, item in value.items()})
    if kind is datetime and isinstance(value, str) and value.endswith("Z"):
        return datetime.fromisoformat(value[:-1] + "+00:00")
    if kind is date and isinstance(value, str):
        return date.fromisoformat(value)
    if kind in (str, bool, int) and type(value) is kind and (kind is not int or value >= 0):
        return value
    raise ValueError("unexpected value")
