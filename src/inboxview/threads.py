"""Group messages into conversations, parents before children."""

from __future__ import annotations

import heapq
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from inboxview.model import Message, normalize_text

SUBJECT_WINDOW = timedelta(days=14)
_REPLY_PREFIX = re.compile(r"^(?:\s*(?:re|aw|sv|antw)(?:\[\d+\])?\s*:)+", re.IGNORECASE)
_LATEST = datetime.max.replace(tzinfo=timezone.utc)


def group_messages(messages: tuple[Message, ...]) -> tuple[tuple[Message, ...], ...]:
    """Conversations, each in causal order, independent of the order of the input."""
    unique = sorted({m.id: m for m in messages}.values(), key=_order)
    groups, parents = _linked(unique)
    _join_by_subject(groups, parents)
    ordered = [_causal(group, parents) for group in groups if group]
    return tuple(sorted(ordered, key=lambda group: _order(group[0])))


def _order(message: Message) -> tuple[datetime, str]:
    return (message.sent_at or _LATEST, message.id)


def _linked(messages: list[Message]) -> tuple[list[list[Message]], dict[str, str]]:
    """Components joined by shared tokens, and each message's nearest present parent."""
    owners = Counter(m.mid for m in messages if m.mid)
    mentions: Counter[str] = Counter()
    for m in messages:
        mentions.update({*m.references, *m.in_reply_to})
    # A token two messages claim identifies neither.
    by_mid = {m.mid: m.id for m in messages if m.mid and owners[m.mid] == 1}
    root: dict[str, str] = {}
    parents: dict[str, str] = {}
    for m in messages:
        links = [t for t in m.references if owners[t] < 2 and t != m.mid]
        if not any(t in by_mid or mentions[t] > 1 for t in links):
            links += [t for t in m.in_reply_to if owners[t] < 2 and t != m.mid]
        own = [m.mid] if m.mid in by_mid else []
        for token in (*links, *own):
            root[_find(root, token)] = _find(root, m.id)
        for token in reversed(links):
            if token in by_mid and not _descends(by_mid[token], m.id, parents):
                parents[m.id] = by_mid[token]
                break
    components: dict[str, list[Message]] = {}
    for m in messages:
        components.setdefault(_find(root, m.id), []).append(m)
    return list(components.values()), parents


def _find(root: dict[str, str], node: str) -> str:
    root.setdefault(node, node)
    while root[node] != node:
        root[node] = root[root[node]]
        node = root[node]
    return node


def _descends(node: str, ancestor: str, parents: dict[str, str]) -> bool:
    while node != ancestor:
        if node not in parents:
            return False
        node = parents[node]
    return True


def _join_by_subject(groups: list[list[Message]], parents: dict[str, str]) -> None:
    """Move each isolated reply into the one existing thread it plainly belongs to."""
    by_subject: dict[str, list[tuple[int, Message]]] = {}
    isolated: list[int] = []
    for index, group in enumerate(groups):
        if len(group) == 1 and _REPLY_PREFIX.match(group[0].subject):
            isolated.append(index)
            continue
        for m in group:
            by_subject.setdefault(_base_subject(m), []).append((index, m))
    for index in isolated:
        reply = groups[index][0]
        base = _base_subject(reply)
        fits = [(i, m) for i, m in by_subject.get(base, ()) if base and _answers(reply, m)]
        if len({i for i, _ in fits}) == 1:
            target, parent = max(fits, key=lambda fit: _order(fit[1]))
            groups[target].append(reply)
            parents[reply.id] = parent.id
            groups[index] = []


def _base_subject(message: Message) -> str:
    return normalize_text(_REPLY_PREFIX.sub("", message.subject)).casefold()


def _answers(reply: Message, earlier: Message) -> bool:
    if reply.sent_at is None or earlier.sent_at is None:
        return False
    # The user's own address is in nearly all of their mail and is not known here, so one
    # address in common says nothing; with two, someone else is shared as well.
    shared = _participants(reply) & _participants(earlier)
    return len(shared) >= 2 and timedelta(0) <= reply.sent_at - earlier.sent_at <= SUBJECT_WINDOW


def _participants(message: Message) -> set[str]:
    addresses = (message.sender or "", *message.to, *message.cc)
    return {address.lower() for address in addresses if address}


def _causal(group: list[Message], parents: dict[str, str]) -> tuple[Message, ...]:
    children: dict[str, list[Message]] = {}
    ready: list[tuple[tuple[datetime, str], Message]] = []
    for m in group:
        if m.id in parents:
            children.setdefault(parents[m.id], []).append(m)
        else:
            ready.append((_order(m), m))
    heapq.heapify(ready)
    ordered = []
    while ready:
        _, m = heapq.heappop(ready)
        ordered.append(m)
        for child in children.get(m.id, ()):
            heapq.heappush(ready, (_order(child), child))
    return tuple(ordered)
