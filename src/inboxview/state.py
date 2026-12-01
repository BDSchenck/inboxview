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
from dataclasses import MISSING, asdict, dataclass, field, fields, is_dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal, get_args, get_origin, get_type_hints

from inboxview.claude import Judged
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
MAX_KEPT = 4
LOCK_TIMEOUT = 2.0
PARTLY_SEEN = "may not clear what was not seen in full"


class StateError(OSError):
    """The state could not be read, locked or saved; nothing was changed."""


class UnreadableError(StateError, ValueError):
    """Not every message of the conversation could be read, so done or show was refused."""


class UnknownLetterError(LookupError):
    """No visible conversation has this letter."""


class NotAsked(BackendError):
    """This conversation was not put to the backend, so the rules judge it and nobody failed."""


# These four records are the state file: their fields are its keys. A field with a default is one
# that files written before it existed lack.
@dataclass
class _Override:
    action: Action
    at: datetime
    # The files read when the call was made. A call from before this was kept covers those of its
    # conversation that are there the first time it is looked at again.
    covered: list[str] | None = None


@dataclass
class _Cache:
    revision: str
    policy_key: str
    baseline: Decision
    proposal: Decision | None  # another backend's accepted answer
    # Whether the proposal was made on all of the conversation. Files from before this do not say.
    whole: bool = False
    # What of the conversation was away when this was last the judgement.
    away: Literal["nothing", "deleted", "unread"] = "unread"

    @property
    def overreaches(self) -> bool:
        """Whether the proposal clears what its backend is not known to have seen in full."""
        proposal = self.proposal
        return proposal is not None and not self.whole and _clears(self.baseline, proposal)

    @property
    def decision(self) -> Decision:
        return self.baseline if self.overreaches else self.proposal or self.baseline


@dataclass
class _Thread:
    letter: str
    aliases: list[str]
    seen: list[str]
    override: _Override | None
    cache: _Cache | None
    # The files of ``seen`` that were not read, and whether each may still be there, unreadable.
    absent: dict[str, bool] = field(default_factory=dict)
    # Answers of another backend from before part of the conversation could not be read.
    kept: list[_Cache] = field(default_factory=list)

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
    gaps: int | None = None  # how many files the last look could not read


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
    gaps: int | None = None,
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
        gaps = int(incomplete) if gaps is None else gaps
        for thread, messages, previous in _reconcile(state, groups, gaps, notices):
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


def _file(entry: str) -> str:
    return entry.partition(" ")[0]


class _Known:
    """Which conversation each message belongs to.

    An entry of ``seen`` is "FILE CONTENT", the two identities of one message, or only "FILE" for
    one last read before its content identity was kept. Separate files may have the same content.
    """

    def __init__(self, state: _State, groups: tuple[tuple[Message, ...], ...]) -> None:
        self.threads = state.threads
        self.owner: dict[str, str] = {}  # by the file that was read
        self.was: dict[str, str] = {}  # the file a message was before it was edited
        self.unsure: set[str] = set()  # conversations whose call may be about another message
        self.home = {_file(e): key for key, t in state.threads.items() for e in t.seen}
        self.old = False  # whether one has just gone whose content is not known
        self.group = {m.id: group for group in groups for m in group}
        lost: dict[str, list[str]] = {}  # the files that were not read, by content
        for key, thread in state.threads.items():
            for entry in thread.seen:
                file, _, content = entry.partition(" ")
                if file in self.group:
                    self.owner[file] = key
                elif content:
                    lost.setdefault(content, []).append(file)
                else:
                    self.old |= file not in thread.absent
        found: dict[str, list[str]] = {}
        for m in (m for group in groups for m in group if m.id not in self.owner):
            found.setdefault(_content(m), []).append(m.id)
        # Those that can be only one message come first: the rest may be told apart by their company.
        for content in sorted(found, key=lambda c: (len(found[c]), len(lost.get(c, ())), c)):
            self._match(sorted(found[content]), lost.get(content, []))

    def _company(self, file: str) -> set[str]:
        """The conversations that other messages grouped with this one belong to."""
        return {self.owner[m.id] for m in self.group[file] if m.id in self.owner}

    def _match(self, found: list[str], lost: list[str]) -> None:
        company = {file: self._company(file) for file in found}
        for key in sorted({self.home[file] for file in lost}):
            here = [file for file in found if company[file] == {key}]
            there = [file for file in lost if self.home[file] == key]
            if here and there:
                self._pair(here, there)
        found = [file for file in found if file not in self.owner]
        lost = [file for file in lost if file not in self.was.values()]
        if found and lost:
            self._pair(found, lost)

    def _pair(self, found: list[str], lost: list[str]) -> None:
        # What was there the last time is what was edited, rather than something long gone.
        recent = [f for f in lost if f not in self.threads[self.home[f]].absent] or lost
        homes = {self.home[file] for file in lost}
        sure = len(found) == len(recent) == 1 and not self.old
        if not sure and len(homes) == 1 and len(found) <= len(lost):
            # Whichever is which, all are of one conversation and its call covers them all.
            call = self.threads[min(homes)].override
            sure = call is not None and set(lost) <= set(call.covered or ())
        if not sure:
            # It could be a message the user never dismissed, so no call may hide it.
            self.unsure |= homes
            # Nor may a guess join it to another conversation than its own.
            found = [f for f in found if not self._company(f) or self._company(f) == homes]
        order = sorted(recent, key=lambda f: (_index(self.threads[self.home[f]].letter), f))
        order += [file for file in lost if file not in recent]
        for file, before in zip(found, order, strict=False):
            self.owner[file], self.was[file] = self.home[before], before


def _reconcile(
    state: _State, groups: tuple[tuple[Message, ...], ...], gaps: int, notices: list[str]
) -> list[tuple[_Thread, list[Message], Decision | None]]:
    """Each visible conversation with its messages and what was decided about it before."""
    known = _Known(state, groups)
    placed: list[tuple[set[str], list[Message]]] = []
    for group in groups:
        keys = {known.owner[m.id] for m in group if m.id in known.owner}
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
        before = {known.was.get(m.id, m.id): m.id for m in messages}
        for thread in (first, *rest):
            _follow(thread, before)
        if rest:
            _merge(first, rest, before, notices)
            for joined in rest:
                del state.threads[joined.id]
        # Any message the call was not made on ends it, whether it is new or has come back.
        call = first.override
        uncovered = call and not {m.id for m in messages} <= set(call.covered or ())
        if uncovered or keys & known.unsure:
            first.override = None
        # An edited file takes the place of the one it was.
        kept = [entry for entry in first.seen if _file(entry) not in before]
        first.seen = sorted([*kept, *(f"{m.id} {_content(m)}" for m in messages)])
        visible.append((first, messages, previous))
    for key in known.unsure & state.threads.keys():
        state.threads[key].override = None
    _note_absent(state, {m.id for group in groups for m in group}, gaps)
    return visible


def _follow(thread: _Thread, before: dict[str, str]) -> None:
    """Let the call cover its messages under the names their files have now."""
    call = thread.override
    if call is not None:
        if call.covered is None:
            call.covered = [file for file in map(_file, thread.seen) if file in before]
        call.covered = sorted(before.get(file, file) for file in call.covered)


def _note_absent(state: _State, read: set[str], gaps: int) -> None:
    """Tell a message that may be one of the unreadable files from one that was deleted.

    Only a message that went missing when more files became unreadable may be one of them. A wrong
    guess hides nothing: a call does not cover a message that was not there.
    """
    last = gaps if state.gaps is None else state.gaps
    for thread in state.threads.values():
        was = thread.absent
        thread.absent = {
            file: was[file] and gaps >= last if file in was else gaps > last
            for file in map(_file, thread.seen)
            if file not in read
        }
    state.gaps = gaps


def _merge(first: _Thread, rest: list[_Thread], before: dict[str, str], notices: list[str]) -> None:
    threads = [first, *rest]
    calls = [t.override for t in threads if t.override is not None]
    decisions = [t.effective() for t in threads]
    covered = {file for call in calls for file in call.covered or ()}
    for thread in (t for t in threads if t.override is None):
        # What agrees with the call it covers too, except what was missing then or is now.
        files = set(map(_file, thread.seen)) - thread.absent.keys()
        covered |= {before[file] for file in files if file in before}
    first.override = replace(calls[0], covered=sorted(covered)) if calls else None
    # A call on one part must not clear a request in another that the user never dismissed.
    if calls and len({d is not None and d.kind in WAITING for d in decisions}) > 1:
        first.override = None
        letters = ", ".join(t.letter for t in rest)
        notices.append(f"{letters} joined {first.letter}; your done or show no longer applies")
    for other in rest:
        first.aliases += [other.letter, *other.aliases]
        first.seen += other.seen
        first.absent.update(other.absent)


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
    for cache in (old, *thread.kept):
        if cache and cache.revision == conversation.revision and cache.overreaches:
            notices.append(
                f"{thread.letter}: kept the rules' answer (an earlier one {PARTLY_SEEN})"
            )
            break
    for cache in (old, *thread.kept):
        if cache is not None and _still_good(cache, conversation, own, backend):
            _keep(thread, cache)
            effective = _apply(cache.decision, thread.override)
            if cache is not old and previous != effective:
                _record(state, thread, previous, effective, at)
            return cache
    baseline = RulesBackend().judge(conversation, own=own)
    if not _grounded(conversation, baseline):
        raise BackendError("the rules cited words that are not in the message")
    proposal, whole = None, False
    if backend.name != "rules":
        try:
            answer = backend.judge(conversation, own=own)
            proposal, whole = _accept(conversation, baseline, answer), _saw_all(answer)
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
    cache = _Cache(conversation.revision, key, baseline, proposal, whole)
    _keep(thread, cache)
    effective = _apply(cache.decision, thread.override)
    if old is None or old.revision != conversation.revision or previous != effective:
        _record(state, thread, previous, effective, at)
    return cache


def _still_good(
    cache: _Cache, conversation: Conversation, own: frozenset[str], backend: Backend
) -> bool:
    # A model's answer outlives a later look that asks no model, or asks it another way.
    names = {backend.name, *(("claude", "replay") if cache.proposal else ())}
    return (
        cache.revision == conversation.revision
        and not cache.overreaches
        and cache.policy_key in {_policy_key(own, name) for name in names}
        and _grounded(conversation, cache.baseline)
        and _grounded(conversation, cache.decision)
    )


def _keep(thread: _Thread, cache: _Cache) -> None:
    """Make this the judgement. A model's earlier one stays until every message is there again.

    What the rules decided need not be kept: they would decide it again.
    """
    others = [c for c in (thread.cache, *thread.kept) if c and c.proposal]
    others = [c for c in others if c.revision != cache.revision]
    # The latest on a complete conversation stays, however many on parts of it came since. A message
    # gone from the listing may have been deleted or only missed, so the latest of each kind does.
    latest = {c.away: c.revision for c in reversed(others) if c.away != "unread"}.values()
    others.sort(key=lambda c: c.revision not in latest)  # a stable sort: otherwise the newest first
    thread.kept = others[:MAX_KEPT] if thread.absent else []
    if any(thread.absent.values()):
        cache.away = "unread"
    else:
        cache.away = "deleted" if thread.absent else "nothing"
    thread.cache = cache


def _policy_key(own: frozenset[str], backend: str) -> str:
    return _digest(json.dumps([RULES_VERSION, sorted(own), backend]))[:16]


def _grounded(conversation: Conversation, decision: Decision) -> bool:
    evidence = decision.evidence
    return bool(evidence) and all(validate_evidence(conversation, e) for e in evidence)


def _clears(baseline: Decision, proposal: Decision) -> bool:
    return baseline.kind in WAITING and proposal.kind not in WAITING


def _saw_all(answer: Decision) -> bool:
    return isinstance(answer, Judged) and not answer.cut


def _accept(conversation: Conversation, baseline: Decision, proposal: Decision) -> Decision:
    if proposal.kind not in get_args(Kind):
        raise BackendError("unknown class")
    if not 0 < len(proposal.reason) <= MAX_REASON:
        raise BackendError("unusable reason")
    if not _grounded(conversation, proposal):
        raise BackendError("quote not in the message")
    if baseline.protected and proposal.kind not in WAITING:
        raise BackendError("may not clear a direct question")
    if _clears(baseline, proposal) and not _saw_all(proposal):
        cut = proposal.cut if isinstance(proposal, Judged) else ()
        raise BackendError(f"{PARTLY_SEEN}: {', '.join(cut) or 'it did not say what it saw'}")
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
    if any(thread.absent.values()):
        raise UnreadableError(
            f"not every message of {letter!r} could be read, so nothing was changed"
        )
    if thread.override is not None and thread.override.action == call:
        return
    previous = thread.effective()
    thread.override = _Override(call, at, sorted(m.id for m in conversation.messages))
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
    seen = [_file(entry) for t in state.threads.values() for entry in t.seen]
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
        defaults = [(f.name, f.default, f.default_factory) for f in fields(kind)]
        needed = {name for name, *default in defaults if default == [MISSING, MISSING]}
        if not needed <= set(value) <= set(hints):
            raise ValueError("unexpected fields")
        return kind(**{key: _typed(hints[key], item) for key, item in value.items()})
    if kind is datetime and isinstance(value, str) and value.endswith("Z"):
        return datetime.fromisoformat(value[:-1] + "+00:00")
    if kind is date and isinstance(value, str):
        return date.fromisoformat(value)
    if kind in (str, bool, int) and type(value) is kind and (kind is not int or value >= 0):
        return value
    raise ValueError("unexpected value")
