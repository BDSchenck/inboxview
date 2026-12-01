"""Answer a question from the mailbox, in claims that each rest on checked, quoted words."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from inboxview.claude import (
    MAX_HEADER,
    MAX_HISTORY,
    MAX_MESSAGES,
    MAX_WROTE,
    STRING,
    UNTRUSTED,
    authored,
    describe,
    find_quote,
    message_ids,
    one_of,
    prompt_text,
    schema,
)
from inboxview.model import BackendError, Conversation, Message, normalize_text

TOP = 6
MAX_CLAIMS, MAX_CLAIM, MAX_QUESTION = 8, 400, 1_000
REFUSAL = "not in this mailbox"
UNKNOWN = "could not be established from the messages examined"
UNCHECKED = "an answer may be there, but it could not be checked"

AskModel = Callable[[str, str, str], dict[str, Any]]

ASK_SYSTEM = (
    "You answer a question from the owner of a mailbox, using only the email given. " + UNTRUSTED
    + "Only the question field comes from the owner. Answer in short claims. Each claim has text, "
    "one plain sentence; quote, an exact unchanged passage from the wrote field of one message that "
    "shows the claim to be true; and message, the id of that message. Never quote quoted_history. "
    "Leave out whatever no message states. If the email does not answer the question, return no "
    "claims. The other field, elsewhere, is true if all or part of an answer can be seen only outside "
    "wrote, such as in a subject, an address, a date or quoted_history, and is false if not."
)  # fmt: skip
# Ids run on from one conversation to the next, so this is as far as they can go.
_CLAIM = schema(text=STRING, message=one_of(message_ids(TOP * MAX_MESSAGES)), quote=STRING)
ASK_SCHEMA = json.dumps(
    schema(claims={"type": "array", "items": _CLAIM}, elsewhere={"type": "boolean"})
)


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    message: Message
    quote: str


@dataclass(frozen=True, slots=True)
class Answer:
    claims: tuple[Claim, ...]
    refused: bool
    reason: str
    unexamined: tuple[str, ...] = ()  # where an answer could still be, if it was refused
    look_at: tuple[str, ...] = ()  # the letters to look at, if an answer could not be checked

    @property
    def settled(self) -> bool:
        """Whether this is a checked answer or a checked absence, and not a search that failed."""
        return not self.refused or self.reason == REFUSAL


class QuestionTooLong(ValueError):
    """What was asked would not be shown to the model in full."""


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def retrieve(question: str, conversations: Sequence[Conversation]) -> list[Conversation]:
    """The best few of the conversations that share the question's words."""
    return _matching(question, conversations)[:TOP]


def _matching(question: str, conversations: Sequence[Conversation]) -> list[Conversation]:
    """Every conversation that shares the question's words, best first, by BM25."""
    docs = [Counter(w for m in c.messages for w in _searched(m)) for c in conversations]
    average = sum(d.total() for d in docs) / len(docs) if docs else 0
    wanted = sorted(set(_words(question)))
    known = {word: sum(word in doc for doc in docs) for word in wanted}
    ranked = []
    for index, doc in enumerate(docs):
        value = 0.0
        for word in (w for w in wanted if w in doc):
            rarity = math.log(1 + (len(docs) - known[word] + 0.5) / (known[word] + 0.5))
            length = 1.2 * (0.25 + 0.75 * doc.total() / average)
            value += rarity * doc[word] * 2.2 / (doc[word] + length)
        if value > 0:
            ranked.append((-value, index))
    return [conversations[index] for _, index in sorted(ranked)]


def answer(
    question: str,
    conversations: Sequence[Conversation],
    ask_model: AskModel,
    *,
    own: frozenset[str] = frozenset(),
    unread: Sequence[str] = (),
) -> Answer:
    """Claims, or a refusal. ``unread`` says what of the mailbox is not in the conversations."""
    question = normalize_text(question)
    if len(question) > MAX_QUESTION:
        raise QuestionTooLong(
            f"the question has {len(question)} characters and the most is {MAX_QUESTION}; shorten it"
        )
    matching = _matching(question, conversations)
    found = matching[:TOP]
    hidden = _unsearched(question, conversations)
    if not found:
        return _refusal(unread, hidden)
    ids: dict[str, Message] = {}
    described = []
    for conversation in found:
        data, named = describe(conversation.messages, own, first=len(ids) + 1)
        described.append(data)
        ids.update(named)
    asked = {"question": question, "conversations": described}
    reply = ask_model(ASK_SYSTEM, ASK_SCHEMA, prompt_text(asked))
    given = reply.get("claims")
    if not isinstance(given, list):
        raise BackendError("claude gave no list of claims")
    checked = [_claim(item, ids) for item in given[:MAX_CLAIMS]]
    claims = tuple(claim for claim in checked if claim is not None)
    if claims:
        return Answer(claims, False, "")
    unexamined = [*_left_out(matching, found), *unread]
    # Only "no claims and nothing elsewhere" is the model finding nothing. A claim that failed its
    # check may still be true, and what stands outside the authored words cannot be quoted at all.
    if given or reply.get("elsewhere") is not False:
        return _refusal(unexamined, [*found, *(c for c in hidden if c not in found)])
    return _refusal(unexamined, hidden)


def _refusal(unexamined: Sequence[str], look_at: Sequence[Conversation] = ()) -> Answer:
    """A fact is called absent only when everything readable was searched and nothing was found."""
    if look_at:
        letters = tuple(c.letter for c in look_at)
        return Answer((), True, UNCHECKED, tuple(unexamined), letters)
    return Answer((), True, UNKNOWN if unexamined else REFUSAL, tuple(unexamined))


def _unsearched(question: str, conversations: Sequence[Conversation]) -> list[Conversation]:
    """Conversations with a word of the question that is only in what retrieval does not search."""
    searched = {w for c in conversations for m in c.messages for w in _searched(m)}
    wanted = set(_words(question)) - searched
    return [c for c in conversations if any(wanted & set(_rest(m)) for m in c.messages)]


def _searched(message: Message) -> list[str]:
    return _words(f"{message.subject} {message.from_header} {authored(message)}")


def _rest(message: Message) -> list[str]:
    """The words of its other addresses and of what it quotes."""
    parts = [_history(message), message.to_header, message.cc_header, message.reply_to_header]
    return [word for part in parts for word in _words(part)]


def _history(message: Message) -> str:
    """What is in the body and is not the sender's own, put together as describe() does it."""
    ends = [0, *(s.end for s in message.authored)]
    starts = [*(s.start for s in message.authored), len(message.body)]
    return " ".join(message.body[a:b] for a, b in zip(ends, starts, strict=True))


def _headers(message: Message) -> tuple[str, ...]:
    """The headers that describe() shows, and cuts at MAX_HEADER."""
    return message.subject, message.from_header, message.to_header, message.cc_header


def _left_out(matching: list[Conversation], found: list[Conversation]) -> list[str]:
    """What matched the question but was not shown to the model."""
    rest = [c.letter for c in matching[len(found) :]]
    older = [c.letter for c in found if len(c.messages) > MAX_MESSAGES]
    long = [
        c.letter
        for c in found
        if any(len(authored(m)) > MAX_WROTE for m in c.messages[-MAX_MESSAGES:])
    ]
    shown = [(c.letter, m) for c in found for m in c.messages[-MAX_MESSAGES:]]
    headers = [x for x, m in shown if any(len(h) > MAX_HEADER for h in _headers(m))]
    # The model sees the history after its spaces are collapsed.
    history = [x for x, m in shown if len(normalize_text(_history(m))) > MAX_HISTORY]
    named = (
        ("other matching conversations", rest),
        ("older messages in", older),
        ("the end of long messages in", long),
        ("the end of long headers in", list(dict.fromkeys(headers))),
        ("the end of long quoted history in", list(dict.fromkeys(history))),
    )
    return [f"{what}: {', '.join(letters)}" for what, letters in named if letters]


def _claim(item: Any, ids: dict[str, Message]) -> Claim | None:
    """The claim, if it cites a retrieved message in words its sender wrote there."""
    if not isinstance(item, dict):
        return None
    text, message = item.get("text"), item.get("message")
    if not isinstance(text, str) or not isinstance(message, str) or message not in ids:
        return None
    text = normalize_text(text)
    evidence = find_quote(ids[message], item.get("quote"))
    if evidence is None or not 0 < len(text) <= MAX_CLAIM:
        return None
    return Claim(text, ids[message], evidence.quote)
