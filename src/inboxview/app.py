"""From a mailbox on disk to one snapshot."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from inboxview.claude import UsageLimit
from inboxview.mail import read_mailbox
from inboxview.model import (
    SCHEMA_VERSION,
    WAITING,
    Action,
    Backend,
    BackendError,
    BackendName,
    Conversation,
    Decision,
    Entry,
    Snapshot,
)
from inboxview.replay import ReplayMiss
from inboxview.rules import ASK_RULES, RulesBackend
from inboxview.state import PARTLY_SEEN, NotAsked, fingerprint, transact
from inboxview.threads import group_messages


def build_snapshot(
    root: Path,
    *,
    state_home: Path,
    own: frozenset[str],
    backend: Backend,
    now: datetime,
    demo: bool = False,
    action: tuple[Action, str] | None = None,
    drafted: int = 0,
) -> Snapshot:
    # Taken before the mail is read: a call must not land on a state newer than what it rests on.
    before = fingerprint(root, state_home) if action else None
    read = read_mailbox(root)
    entries, activity, today, notices = transact(
        root,
        state_home,
        group_messages(read.messages),
        own=own,
        backend=backend,
        now=now,
        action=action,
        # A skipped file may be a message of any conversation, so for the state it is a gap too.
        incomplete=read.incomplete or read.skipped > 0,
        gaps=read.skipped + read.incomplete,
        expected=before,
        drafted=drafted,
    )
    return Snapshot(
        SCHEMA_VERSION,
        now,
        demo,
        tuple(sorted(entries, key=_display_order)),
        activity,
        today,
        read.skipped,
        read.incomplete,
        read.notices + notices + _placed_by(entries),
    )


class Triage(NamedTuple):
    snapshot: Snapshot
    missed: frozenset[str]  # revisions a replay had no answer for
    calls: int
    stopped: str = ""  # why the batch ended early, if it did
    unasked: int = 0  # how many were then left without an answer


class _Collected:
    """Answers got while the state was unlocked, handed over while it is locked."""

    def __init__(self, name: BackendName, answers: dict[str, Decision | BackendError]) -> None:
        self.name, self.answers = name, answers

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision:
        answer = self.answers.get(conversation.revision, NotAsked())
        if isinstance(answer, BackendError):
            raise answer
        return answer


def triage(
    root: Path,
    *,
    state_home: Path,
    own: frozenset[str],
    backend: Backend,
    now: datetime,
    limit: int | None = None,
) -> Triage:
    """Ask the backend about what only the rules have judged, newest first."""

    def look(judge: Backend) -> Snapshot:
        return build_snapshot(root, state_home=state_home, own=own, backend=judge, now=now)

    # Where the user has used done or show, no answer could change the outcome: none is asked for.
    first = look(RulesBackend())
    pending = [e.conversation for e in first.entries if e.decision.actor == "rules"]
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    pending.sort(key=lambda c: max(m.sent_at or oldest for m in c.messages), reverse=True)
    pending = pending[:limit]
    answers: dict[str, Decision | BackendError] = {}
    calls, stopped = 0, ""
    for conversation in pending:
        calls += 1
        try:
            answers[conversation.revision] = backend.judge(conversation, own=own)
        except UsageLimit:
            stopped = "usage limit reached"
        except KeyboardInterrupt:
            stopped = "interrupted"
        except Exception as error:
            failed = error if isinstance(error, BackendError) else None
            answers[conversation.revision] = failed or BackendError(type(error).__name__)
        if stopped:
            break
    snapshot = look(_Collected(backend.name, answers))
    # The first look dropped an earlier answer. Unless a new one came, that is why the rules' stands.
    given = {r for r, found in answers.items() if not isinstance(found, BackendError)}
    unanswered = {c.letter for e in first.entries if (c := e.conversation).revision not in given}
    why = [n for n in first.notices if PARTLY_SEEN in n and n.partition(":")[0] in unanswered]
    snapshot = replace(snapshot, notices=(*snapshot.notices, *why))
    left = len(pending) - len(answers)
    if stopped:
        notice = f"{backend.name} stopped: {stopped}; the rules' answer stands for {left}"
        snapshot = replace(snapshot, notices=(*snapshot.notices, notice))
    missed = frozenset(r for r, found in answers.items() if isinstance(found, ReplayMiss))
    return Triage(snapshot, missed, calls, stopped, left)


def _placed_by(entries: tuple[Entry, ...]) -> tuple[str, ...]:
    """Who put a row in NEEDS YOU when the rules did not. CLEARED rows name their actor."""
    waiting = sorted((e for e in entries if e.decision.kind in WAITING), key=_display_order)
    names = {
        name: [e.conversation.letter for e in waiting if e.decision.actor == actor]
        for actor, name in (("claude", "Claude"), ("user", "you"))
    }
    return tuple(
        f"put in NEEDS YOU by {name}: {', '.join(found)}" for name, found in names.items() if found
    )


def _display_order(entry: Entry) -> tuple[bool, bool, bool, datetime, int, str]:
    decision = entry.decision
    letter = entry.conversation.letter
    waiting = decision.kind in WAITING
    since = _waiting_since(entry) if waiting else None
    return (
        not waiting,
        decision.suspicious,
        waiting and decision.kind != "decide",
        since or datetime.max.replace(tzinfo=timezone.utc),
        len(letter),
        letter,
    )


def _waiting_since(entry: Entry) -> datetime | None:
    decision = entry.decision
    sent = {m.id: m.sent_at for m in entry.conversation.messages}
    asked = [e for e in decision.evidence if e.rule in ASK_RULES]
    if not asked and decision.actor == "claude":
        asked = list(decision.evidence)
    if asked:
        return sent[asked[0].message_id]
    return max((at for at in sent.values() if at is not None), default=None)
