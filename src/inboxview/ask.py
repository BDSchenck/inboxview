"""Answer a question from the mailbox, in claims that each rest on checked, quoted words."""

from __future__ import annotations

import json
import math
import re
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
from inboxview.mail import PartlyRead
from inboxview.model import BackendError, Conversation, Message, normalize_text

# The most mail in a prompt: 8 conversations of 12 messages, each 4,000 characters of its own, 800
# quoted and 4 headers of 200, which is 537,600. JSON spells a character in at most 12 bytes.
TOP = 8
LISTED = 8  # letters in one line
MAX_CLAIMS, MAX_CLAIM, MAX_QUESTION = 8, 400, 1_000
NONE_FOUND = "no answer found in the {read} conversations read, of {of}"
NO_PROOF = "This is not proof that there is none: the search is by words, and it can miss."
UNCHECKED = "an answer may be there, but it could not be checked"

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
    reason: str = ""  # why there are no claims, if there are none
    letters: tuple[str, ...] = ()  # then: those to look at, or those that were not read


class QuestionTooLong(ValueError):
    """What was asked would not be shown to the model in full."""


class NoSearchableWords(ValueError):
    """What was asked is made of function words only, so there is nothing to search for."""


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


def retrieve(question: str, conversations: Sequence[Conversation]) -> list[Conversation]:
    """The best few of the conversations that share the question's words."""
    return _matching(_terms(question), conversations)[:TOP]


def _matching(terms: Sequence[str], conversations: Sequence[Conversation]) -> list[Conversation]:
    """Every conversation with a term in it, best first, by BM25 over all the terms."""
    docs = [Counter(w for m in c.messages for w in _searched(m)) for c in conversations]
    average = sum(d.total() for d in docs) / len(docs) if docs else 0
    known = {term: sum(term in doc for doc in docs) for term in terms}
    ranked = []
    for index, doc in enumerate(docs):
        words = {t for t in terms if t in doc}
        if not words:
            continue
        value = 0.0
        for term in sorted(words):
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
) -> Answer:
    """Claims that were checked, or why there are none. It never says that something is absent."""
    question = normalize_text(question)
    if len(question) > MAX_QUESTION:
        raise QuestionTooLong(
            f"the question has {len(question)} characters and the most is {MAX_QUESTION}; shorten it"
        )
    terms = _terms(question)
    if not terms:
        raise NoSearchableWords(
            "the question has no searchable words; add some that say what it is about"
        )
    matching = _matching(terms, conversations)
    found = matching[:TOP]
    if not found:
        return _none([], conversations)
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
        return Answer(claims)
    # A claim that failed its check may still be true, and what stands outside the authored words
    # cannot be quoted at all.
    if given or reply.get("elsewhere") is not False:
        return Answer((), UNCHECKED, tuple(c.letter for c in found))
    return _none([c for c in found if _shown_whole(c)], [*matching, *conversations])


def _none(read: Sequence[Conversation], everything: Sequence[Conversation]) -> Answer:
    """No answer, with how much was read. The letters of the rest come in the order given."""
    rest = {c.id: c.letter for c in everything}
    total = len(rest)
    for conversation in read:
        del rest[conversation.id]
    return Answer((), NONE_FOUND.format(read=len(read), of=total), tuple(rest.values()))


def _searched(message: Message) -> list[str]:
    return _words(f"{message.subject} {message.from_header} {authored(message)}")


def _shown_whole(conversation: Conversation) -> bool:
    """Whether all its text was read and describe() cuts nothing, so that it counts as read."""
    return len(conversation.messages) <= MAX_MESSAGES and all(
        m.body
        and not isinstance(m, PartlyRead)
        and len(authored(m)) <= MAX_WROTE
        and len(_history(m)) <= MAX_HISTORY
        and all(
            len(header) <= MAX_HEADER
            for header in (m.subject, m.from_header, m.to_header, m.cc_header)
        )
        for m in conversation.messages
    )


def _history(message: Message) -> str:
    """What is in the body and is not the sender's own, put together as describe() does it."""
    ends = [0, *(s.end for s in message.authored)]
    starts = [*(s.start for s in message.authored), len(message.body)]
    return normalize_text(" ".join(message.body[a:b] for a, b in zip(ends, starts, strict=True)))


def listed(letters: Sequence[str]) -> str:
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
