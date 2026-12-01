"""Answer a question from the mailbox, in claims that each rest on checked, quoted words."""

from __future__ import annotations

import json
import math
import re
import sys
import unicodedata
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
LISTED = 8  # letters in one line of what was not examined
MAX_CLAIMS, MAX_CLAIM, MAX_QUESTION = 8, 400, 1_000
REFUSAL = "not in this mailbox"
UNKNOWN = "could not be established from the messages examined"
UNCHECKED = "an answer may be there, but it could not be checked"

FEW = 8  # with fewer conversations than this, being in most of them says nothing about a word
# Words that hold an English question together and are in most mail whatever it is about. "May" is
# left out because it is a month. A word that could be the subject of a question does not belong.
FUNCTION_WORDS = frozenset(
    "what which who whom whose when where why how "
    "a an the this that these those there here "
    "am is are was were be been being do does did have has had "
    "can could will would shall should must "
    "i me my we us our you your he him his she her they them their it its "
    "in on at by to from of for with about into "
    "and or but if than then so because as not no any some many much".split()
)
_CONTRACTED = frozenset(
    "don't doesn't didn't isn't aren't wasn't weren't haven't hasn't hadn't can't couldn't won't "
    "wouldn't shouldn't".split()
)
_WORD = re.compile(r"\w+(?:'\w+)*")
_CLITIC = re.compile(r"'(?:s|re|ve|ll|d|m)$", re.IGNORECASE)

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


class NoSearchableWords(SystemExit):
    """Nothing in what was asked can tell one conversation from another. Like argparse's, exit 2."""

    def __init__(self, message: str) -> None:
        super().__init__(2)
        self.message = message

    def __str__(self) -> str:
        return self.message


def _plain(text: str) -> str:
    """Without accents, however they are encoded."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if unicodedata.category(c) != "Mn"
    )


def _fold(text: str) -> str:
    return _plain(text).casefold()


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", _fold(text))


def _terms(question: str) -> list[str]:
    """The question's content words, which are the only ones a conversation can match through.

    A function word that starts with a capital where none is due (IT, US, Will) is a name and stays.
    """
    given = [*_WORD.finditer(_plain(question).replace("’", "'"))]
    titled = all(m[0][0].isupper() for m in given if len(m[0]) > 1)
    terms: set[str] = set()
    for m in given:
        word = _CLITIC.sub("", m[0])
        first = m.string[: m.start()].rstrip()[-1:] in ("", ".", "?", "!", ":")
        name = len(word) > 1 and word[0].isupper() and (word.isupper() or not first)
        if (titled or not name) and (_fold(word) in FUNCTION_WORDS or _fold(m[0]) in _CONTRACTED):
            continue
        terms.update(_words(word))
    return sorted(terms)


def _frequent(terms: Sequence[str], docs: Sequence[Counter[str]]) -> set[str]:
    """The terms in more than half of the conversations, if there are enough to tell."""
    if len(docs) < FEW:
        return set()
    return {t for t in terms if sum(t in d for d in docs) * 2 > len(docs)}


def _docs(
    conversations: Sequence[Conversation], words: Callable[[Message], list[str]]
) -> list[Counter[str]]:
    return [Counter(w for m in c.messages for w in words(m)) for c in conversations]


def retrieve(question: str, conversations: Sequence[Conversation]) -> list[Conversation]:
    """The best few of the conversations that share the question's words."""
    return _matching(_terms(question), conversations)[:TOP]


def _matching(terms: Sequence[str], conversations: Sequence[Conversation]) -> list[Conversation]:
    """Every conversation that a term picks out, best first, by BM25 over all the terms."""
    docs = _docs(conversations, _searched)
    frequent = _frequent(terms, docs)
    average = sum(d.total() for d in docs) / len(docs) if docs else 0
    known = {term: sum(term in doc for doc in docs) for term in terms}
    ranked = []
    for index, doc in enumerate(docs):
        if not any(t in doc and t not in frequent for t in terms):
            continue
        value = 0.0
        for term in (t for t in terms if t in doc):
            rarity = math.log(1 + (len(docs) - known[term] + 0.5) / (known[term] + 0.5))
            length = 1.2 * (0.25 + 0.75 * doc.total() / average)
            value += rarity * doc[term] * 2.2 / (doc[term] + length)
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
    terms = _terms(question)
    if not _telling(terms, conversations):
        message = (
            "the question has no searchable words, only ones found almost everywhere; add others"
        )
        print(f"inboxview: {message}", file=sys.stderr)
        raise NoSearchableWords(message)
    matching = _matching(terms, conversations)
    found = matching[:TOP]
    hidden = _unsearched(terms, conversations)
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


def _unsearched(terms: Sequence[str], conversations: Sequence[Conversation]) -> list[Conversation]:
    """Conversations with a term that is only in what retrieval does not search."""
    searched = {w for doc in _docs(conversations, _searched) for w in doc}
    rest = _docs(conversations, _rest)
    wanted = set(terms) - searched - _frequent(terms, rest)
    return [c for c, d in zip(conversations, rest, strict=True) if any(w in d for w in wanted)]


def _telling(terms: Sequence[str], conversations: Sequence[Conversation]) -> bool:
    """Whether some term can tell conversations apart, or is in none of them."""
    docs = _docs(conversations, _searched)
    searched = {w for doc in docs for w in doc}
    elsewhere = [t for t in terms if t not in searched]
    useless = _frequent(terms, docs) | _frequent(elsewhere, _docs(conversations, _rest))
    return any(t not in useless for t in terms)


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
    return [f"{what}: {_listed(letters)}" for what, letters in named if letters]


def _listed(letters: Sequence[str]) -> str:
    over = len(letters) - LISTED
    return ", ".join(letters[:LISTED]) + (f", and {over} more" if over > 0 else "")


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
