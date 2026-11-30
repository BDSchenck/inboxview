"""From a mailbox on disk to one snapshot."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from inboxview.mail import read_mailbox
from inboxview.model import SCHEMA_VERSION, WAITING, Action, Backend, Entry, Snapshot
from inboxview.rules import ASK_RULES
from inboxview.state import transact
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
) -> Snapshot:
    read = read_mailbox(root)
    entries, activity, today, notices = transact(
        root,
        state_home,
        group_messages(read.messages),
        own=own,
        backend=backend,
        now=now,
        action=action,
        incomplete=read.incomplete,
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
        read.notices + notices,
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
