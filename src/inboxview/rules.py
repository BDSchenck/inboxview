"""The deterministic judge: facts in the mail, and the exact words that show them."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import get_args

from inboxview.mail import read_addresses
from inboxview.model import (
    BackendError,
    BackendName,
    Conversation,
    Decision,
    Evidence,
    Field,
    Kind,
    Message,
)

# Changing any rule or phrase must change this, so that cached judgements are redone.
RULES_VERSION = "4"

# ---------------------------------------------------------------------------------------------------
# Every phrase the rules know. All are matched case-insensitively within one sentence of one authored
# span (or a subject), with curly apostrophes read as straight ones. `~` stands for a short gap that
# does not leave the clause.

# Wanting permission: decide/approval.
APPROVAL_PHRASES = (
    r"\b(?:can|could|would|will|do|have) you\b~\b(?:approved?|authori[sz]ed?|sign(?:ed)? off)\b",
    r"\bplease\b~\b(?:approve|authori[sz]e|sign off)\b",
    r"\b(?:needs?|requires?|want|await(?:s|ing)?|waiting (?:for|on)|pending|request(?:ing)?)\b~\byour\b~"
    r"\b(?:approval|sign-?off|authori[sz]ation|go-ahead|okay|ok|permission)\b",
    r"\b(?:do|can|could|may) (?:we|i) (?:have|get)\b~\byour\b~"
    r"\b(?:approval|sign-?off|authori[sz]ation|go-ahead|okay|ok|permission)\b",
    r"\bneed you to\b~\b(?:approve|authori[sz]e|sign off)\b",
    r"\b(?:are you|is it|is that|would it be) (?:ok|okay|happy|fine|alright|all right|comfortable)"
    r" (?:with|to|for|if)\b",
    r"\b(?:can|may|shall|should) (?:we|i) (?:go ahead|proceed|move forward)\b",
)

# Wanting a choice between things: decide/choice.
CHOICE_PHRASES = (
    r"\bwhich\b~\b(?:do|would|should|shall) (?:you|we|i)\b~"
    r"\b(?:prefer|want|like|choose|pick|rather|recommend|go with|use|order|print|send)\b",
    r"\b(?:would|do) you (?:prefer|rather)\b",
    r"\b(?:should|shall) (?:we|i)\b~\bor\b",
    r"\b(?:do you want|would you like)\b~\bor\b",
    r"\b(?:let (?:me|us) know|tell (?:me|us)|please confirm) which\b",
    r"\b(?:please|can you|could you|would you|need you to)\b~\b(?:choose|pick|decide)\b",
    r"\b(?:it's|it is|this is|needs?|await(?:s|ing)?|waiting (?:for|on)) your (?:call|decision|choice)\b",
    r"\b(?:yes or no|go or no-go|go/no-go)\b",
)

# Asking for something without needing a question mark: reply/request.
REQUEST_PHRASES = (
    r"\bplease (?:\w+ )?(?:confirm|send|reply|respond|review|check|share|call|ring|advise|tell|forward|"
    r"provide|complete|return|update|sign|fill|submit|upload|arrange|book|look|resend|email|answer|"
    r"let (?:me|us) know|get back to)\b",
    r"\b(?:confirm|send|reply|review|check|share|call|forward|provide|return|sign)\b~\bplease\b",
    r"\blet (?:me|us) know (?:if|whether|when|what|which|how|who|where|by|your|as soon as)\b",
    r"\b(?:i|we) (?:still )?need you(?:r|rs)?\b",
    r"\b(?:wondering|wanted to ask|like to ask) (?:if|whether) you\b",
    r"\b(?:appreciate|be grateful) (?:it )?if you (?:could|would|can)\b",
    r"\b(?:waiting|await(?:ing)?|wait) (?:for|on|to hear from)? ?you(?:r|rs)?\b",
    r"\blook(?:ing)? forward to (?:your (?:reply|response|answer)|hearing (?:back )?from you)\b",
    r"\bany (?:update|news|word|progress) (?:on|about|from)\b",
)

# A direct question even when the writer leaves off the question mark.
DIRECT_QUESTION_PHRASES = (r"\b(?:can|could|would) you\b",)

# Closing and opening courtesies. They ask nothing when they come with anything else.
EMPTY_PHRASES = (
    r"\b(?:please |do |just )*let (?:me|us) know if (?:you have|there are) (?:any |further |other |more )*"
    r"(?:questions?|concerns?|queries|comments)\b",
    r"\b(?:please |do |just )*let (?:me|us) know if (?:you need|we can|i can)"
    r" (?:anything|any help|any more|help|be of)\b(?: else)?",
    r"\b(?:if|should) you have (?:any |further |other )*(?:questions?|concerns?|queries),?"
    r" (?:please )?(?:just )?(?:call|reply|contact|email|get in touch|let (?:me|us) know)\b",
    r"\b(?:please )?(?:call|reply|contact|email|get in touch)~ if you have"
    r" (?:any |further |other )*(?:questions?|concerns?|queries)\b",
    r"\b(?:please )?(?:don't|do not) hesitate to \w+\b",
    r"\bfeel free to \w+\b",
    r"\bhow(?:'s| is) (?:it going|everything|life)(?=[?!.,]|$)",
    r"\bhow (?:are you|have you been)(?: doing| keeping)?(?: today)?(?=[?!.,]|$)",
    r"\bhow was your (?:weekend|holiday|break|trip)(?=[?!.,]|$)",
    r"^(?:any )?questions(?=\?)",
)

# A need that is denied. A question that contains one is still a question.
NEGATED_PHRASES = (r"\b(?:don't|do not|doesn't|does not|no longer|won't) (?:need|require|want)\b",)

# Ends any plain request in the same message. It does not end a question: that is still a question.
NO_REPLY_PHRASES = (
    r"\bno (?:need to (?:reply|respond|answer|do anything)|(?:reply|response|action|answer)"
    r" (?:is )?(?:needed|required|necessary))\b",
    r"\byou (?:don't|do not) need to (?:reply|respond|do anything)\b",
)

RECEIPT_SUBJECTS = (
    r"\b(?:receipt|invoice paid|payment (?:received|confirmation|confirmed)|order (?:confirmation|"
    r"confirmed|shipped|delivered)|your order|your purchase|shipping confirmation|"
    r"booking confirmation|thank you for your (?:order|purchase|payment))\b",
)

# Local parts that programs send from.
AUTOMATED_SENDERS = (
    r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|notify|alerts?|mailer[-_.]?daemon|"
    r"postmaster|bounces?|newsletters?|news|updates|marketing|receipts?|billing|orders?|payments?|"
    r"auto[-_.]?confirm|shipping|shipment|automated)(?:[-_.+].*)?$",
)

REPLY_PREFIX = r"\s*(?:re|fwd?|fw|aw|wg|sv)\s*(?:\[\d+\])?\s*:"

# Anyone can have an address here, so these are never "our company" and never a lookalike of it.
PUBLIC_MAIL_DOMAINS = frozenset(
    "gmail.com googlemail.com mail.com ymail.com email.com yahoo.com outlook.com hotmail.com live.com "
    "icloud.com me.com mac.com aol.com gmx.com gmx.net proton.me protonmail.com fastmail.com".split()
)

# Characters that look alike: `rn`/`m`, `1`/`l`, `0`/`o`.
LOOKALIKES = (("rn", "m"), ("1", "l"), ("0", "o"))

BULK_PRECEDENCE = frozenset({"bulk", "junk", "list"})
# ---------------------------------------------------------------------------------------------------

# Rules whose evidence is an ask that is still open.
ASK_RULES = frozenset({"approval", "choice", "question", "request"})
UNSAFE_ADDRESS = "address_cannot_be_used_safely"
OWN_IN_NAME = "own_domain_in_name"
SUSPICION_RULES = frozenset(
    {"lookalike_domain", OWN_IN_NAME, "suspect_from", "suspect_reply_to", UNSAFE_ADDRESS}
)

_MAX_QUOTE = 200
_UNKNOWN_DATE = datetime.max.replace(tzinfo=timezone.utc)


def _compile(phrases: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(phrases).replace("~", r"[^.?!;]{0,60}?"), re.IGNORECASE)


_APPROVAL = _compile(APPROVAL_PHRASES)
_CHOICE = _compile(CHOICE_PHRASES)
_REQUEST = _compile(REQUEST_PHRASES)
_DIRECT_QUESTION = _compile(DIRECT_QUESTION_PHRASES)
_EMPTY = _compile(EMPTY_PHRASES)
_NEGATED = _compile(NEGATED_PHRASES)
_NO_REPLY = _compile(NO_REPLY_PHRASES)
_RECEIPT = _compile(RECEIPT_SUBJECTS)
_AUTOMATED = _compile(AUTOMATED_SENDERS)
_REPLY_PREFIX = _compile((REPLY_PREFIX,))
_SENTENCE = re.compile(r"""[^\s].*?(?:[.?!]+["')\]”’]*(?=\s|$)|$)""", re.DOTALL)
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_SPELLED = re.compile(r"""(?P<local>[^\s<>@,;:"]+)@(?P<domain>[^\s<>@,;:"]+)""")
_BETWEEN = re.compile(r"""[\s<>()\[\]",;:'|/]+""")
_ENDS_AS_QUESTION = re.compile(r"""\?[?!]*["')\]”’]*$""")


@dataclass(frozen=True, slots=True)
class _Ask:
    message: Message
    kind: Kind
    clause: Evidence
    question: Evidence | None
    addressee: Evidence

    @property
    def order(self) -> tuple[bool, datetime, str]:
        return (self.kind != "decide", self.message.sent_at or _UNKNOWN_DATE, self.message.id)


class RulesBackend:
    @property
    def name(self) -> BackendName:
        return "rules"

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision:
        mine = frozenset(address.casefold() for address in own)
        suspicion = [e for m in conversation.messages for e in _suspicion(m, mine)]
        decision = _judge(conversation.messages, mine, {e.message_id for e in suspicion})
        return replace(
            decision,
            evidence=decision.evidence + tuple(suspicion),
            suspicious=bool(suspicion),
        )


def open_asks(messages: tuple[Message, ...], own: frozenset[str]) -> tuple[Message, ...]:
    """The messages that ask the user something and have had no answer, as the rules see it."""
    mine = frozenset(address.casefold() for address in own)
    suspects = {e.message_id for m in messages for e in _suspicion(m, mine)}
    return tuple(
        m
        for m in messages
        if _ask(m, mine) is not None and _answer(m, messages, mine, suspects) is None
    )


def _judge(messages: tuple[Message, ...], own: frozenset[str], suspects: set[str]) -> Decision:
    asks = [ask for m in messages if (ask := _ask(m, own)) is not None]
    answers = {
        ask.message.id: reply
        for ask in asks
        if (reply := _answer(ask.message, messages, own, suspects)) is not None
    }
    outstanding = sorted(
        (ask for ask in asks if ask.message.id not in answers), key=lambda a: a.order
    )
    if outstanding:
        return _waiting(outstanding)
    if asks:
        ask = asks[-1]
        request = replace(ask.clause, rule="answered_request")
        reply = answers[ask.message.id]
        return _cleared(
            "fyi", "answered", request, _address(reply, "from_header", "own_reply", reply.sender)
        )
    external = [m for m in messages if not _is_own(m, own)]
    if external and (noise := _noise(external[-1])) is not None:
        return noise
    for message in reversed(external or messages):
        for start, end in _sentences(message):
            if any(c.isalnum() for c in message.body[start:end]):
                clause = _span(message, "body", "informational", start, end)
                return _cleared("fyi", "informational", clause)
    return _insufficient((external or list(messages))[-1])


def _waiting(outstanding: list[_Ask]) -> Decision:
    winner = outstanding[0]
    evidence = [winner.clause, winner.addressee]
    asked = next((a for a in outstanding if a.question is not None), None)
    if asked is not None and asked.question is not None and winner.question is None:
        evidence += [asked.question, asked.addressee]
    elif winner.question is not None and winner.question != winner.clause:
        evidence.append(winner.question)
    return Decision(
        winner.kind, "rules", winner.clause.rule, tuple(evidence), False, asked is not None
    )


def _cleared(kind: Kind, reason: str, *evidence: Evidence) -> Decision:
    return Decision(kind, "rules", reason, evidence, False, False)


def _noise(message: Message) -> Decision | None:
    automatic = _automatic_header(message)
    if automatic is not None:
        return _cleared("noise", "automatic", _whole(message, automatic, "automatic"))
    if message.list_id:
        return _cleared("noise", "bulk", _whole(message, "list_id", "bulk"))
    if message.precedence.casefold() in BULK_PRECEDENCE:
        return _cleared("noise", "bulk", _whole(message, "precedence", "bulk"))
    subject = _RECEIPT.search(message.subject)
    if subject and _automated_sender(message):
        return _cleared(
            "noise",
            "receipt",
            _span(message, "subject", "receipt", *subject.span()),
            _address(message, "from_header", "automated_sender", message.sender),
        )
    return None


def _insufficient(message: Message) -> Decision:
    for field in ("subject", *get_args(Field)):
        if getattr(message, field):
            cited = _whole(message, field, "insufficient_context")
            return _cleared("fyi", "insufficient_context", cited)
    raise BackendError("a message has no text that could be cited")


# Asks and answers


def _ask(message: Message, own: frozenset[str]) -> _Ask | None:
    addressee = _own_in_to(message, own) or _refused_own_in_to(message, own)
    # A sender whose address was refused still asks; only a message from nobody at all does not.
    if addressee is None or not (message.sender or message.from_header) or _is_own(message, own):
        return None
    if _is_program(message):
        return None
    asks = list(_clauses(message)) or list(_lone_courtesy(message))
    if _declines_reply(message):
        asks = [(e, is_question) for e, is_question in asks if is_question]
    if not asks:
        return None
    decides = [e for e, _ in asks if e.rule in ("approval", "choice")]
    return _Ask(
        message,
        "decide" if decides else "reply",
        decides[0] if decides else asks[0][0],
        next((e for e, is_question in asks if is_question), None),
        _address(message, "to_header", "direct_to", addressee),
    )


def _clauses(message: Message) -> Iterator[tuple[Evidence, bool]]:
    """Each asking sentence as evidence, and whether it is a question rather than a request."""
    for start, end in _sentences(message):
        yield from _clause(message, "body", start, end)
    # A Re: or Fwd: subject repeats someone's earlier words.
    if not _REPLY_PREFIX.match(message.subject):
        yield from _clause(message, "subject", 0, len(message.subject))


def _clause(
    message: Message, field: Field, start: int, end: int
) -> Iterator[tuple[Evidence, bool]]:
    text: str = getattr(message, field)
    sentence = _straight(text[start:end])
    # Blanking keeps every offset valid.
    meant = _EMPTY.sub(lambda m: " " * len(m.group()), sentence)
    if meant != sentence and _words(meant) <= 3:
        return
    meant = _NEGATED.sub(lambda m: " " * len(m.group()), meant)
    ends_as_question = _ENDS_AS_QUESTION.search(sentence) is not None
    is_question = ends_as_question or _DIRECT_QUESTION.search(meant) is not None
    for rule, pattern in (("approval", _APPROVAL), ("choice", _CHOICE), ("request", _REQUEST)):
        found = pattern.search(meant)
        if found is not None:
            named = "question" if rule == "request" and is_question else rule
            yield _around(message, field, named, start, end, start + found.start()), is_question
            return
    if is_question:
        focus = end if ends_as_question else start
        yield _around(message, field, "question", start, end, focus), True


def _lone_courtesy(message: Message) -> Iterator[tuple[Evidence, bool]]:
    """A courtesy is a real question when nothing else is said but a greeting and a name."""
    said = list(_sentences(message))
    asked = [(s, e) for s, e in said if _ENDS_AS_QUESTION.search(message.body[s:e])]
    if all(span in asked or _words(message.body[span[0] : span[1]]) <= 3 for span in said):
        for start, end in asked:
            yield _around(message, "body", "question", start, end, end), True


def _declines_reply(message: Message) -> bool:
    """Whether the sender says no reply is needed. What they quote does not speak for them."""
    written = (message.body[span.start : span.end] for span in message.authored)
    return any(_NO_REPLY.search(_straight(text)) for text in written)


def _words(text: str) -> int:
    return len(re.findall(r"\w+", text))


def _answer(
    ask: Message, messages: tuple[Message, ...], own: frozenset[str], suspects: set[str]
) -> Message | None:
    """A message from the user, below the ask on its branch, that reached whoever asked."""
    if ask.mid is None or sum(m.mid == ask.mid for m in messages) > 1:
        return None
    branch = {ask.mid}
    asker = {a.casefold() for a in (ask.sender, *ask.reply_to) if a is not None}
    pending = [m for m in messages if m.id != ask.id]
    grew = True
    while grew:
        grew = False
        for message in list(pending):
            if branch.isdisjoint(message.references + message.in_reply_to):
                continue
            pending.remove(message)
            grew = True
            if message.mid is not None:
                branch.add(message.mid)
            if (
                _is_own(message, own)
                and message.id not in suspects
                and _automatic_header(message) is None
                and any(a.casefold() in asker for a in message.to + message.cc)
            ):
                return message
    return None


# Who it is to, and who sent it


def _own_in_to(message: Message, own: frozenset[str]) -> str | None:
    return next((a for a in message.to if a.casefold() in own), None)


def _refused_own_in_to(message: Message, own: frozenset[str]) -> str | None:
    """An own address in To as the header spells it, where the reader would not convert it.

    The domains are compared unconverted: an own xn-- name as the letters it stands for, and only
    ASCII letters in lower case, so a sharp s is neither ss nor a capital sharp s.
    """
    mine = _in_letters(own)
    for item in _QUOTED.sub("", message.to_header).split(","):
        # As in the reader: what is in the brackets counts, and a name before them does not.
        found = _SPELLED.search(item.rpartition("<")[2])
        if found is not None:
            domain = "".join(c.lower() if c.isascii() else c for c in found["domain"])
            if not domain.isascii() and (found["local"].casefold(), domain) in mine:
                return found.group()
    return None


def _in_letters(own: frozenset[str]) -> set[tuple[str, str]]:
    """Each own address as its local part and its domain in letters."""
    return {(a.rpartition("@")[0], _spelled_out(_domain(a))) for a in own}


def _spelled_out(domain: str) -> str:
    return ".".join(map(_letters, domain.split(".")))


def _letters(label: str) -> str:
    """The letters an xn-- label stands for. Nothing is folded, unlike in the idna codec."""
    if not label.startswith("xn--"):
        return label
    try:
        return label[4:].encode("ascii").decode("punycode")
    except UnicodeError:
        return label


def _is_own(message: Message, own: frozenset[str]) -> bool:
    return message.sender is not None and message.sender.casefold() in own


def _automatic_header(message: Message) -> Field | None:
    if message.auto_submitted.split(";")[0].strip().casefold() not in ("", "no"):
        return "auto_submitted"
    if message.precedence.casefold() in ("auto_reply", "auto-reply"):
        return "precedence"
    return None


def _automated_sender(message: Message) -> bool:
    return message.sender is not None and bool(_AUTOMATED.search(message.sender.split("@")[0]))


def _is_program(message: Message) -> bool:
    # One bulk signal alone never outweighs a direct ask; people write to lists and from odd addresses.
    signals = (
        bool(message.list_id),
        message.precedence.casefold() in ("bulk", "junk"),
        _automated_sender(message),
    )
    return _automatic_header(message) is not None or sum(signals) >= 2


# Suspicion


def _suspicion(message: Message, own: frozenset[str]) -> list[Evidence]:
    checks = (_unsafe_address, _impersonation, _own_in_name)
    return [e for check in checks for e in check(message, own)]


def _unsafe_address(message: Message, own: frozenset[str]) -> list[Evidence]:
    """An ask from or to an address the reader refused, because it could be somebody else's.

    A From that is only ill-formed, such as `Orr, Nadia <nadia@client.example>`, is not a sign of it.
    """
    ask = _ask(message, own)
    if ask is None:
        return []
    cited = []
    if message.sender is None and _names_unsafe(message.from_header):
        cited.append(_whole(message, "from_header", UNSAFE_ADDRESS))
    if _own_in_to(message, own) is None:
        cited.append(replace(ask.addressee, rule=UNSAFE_ADDRESS))
    return cited


def _names_unsafe(header: str) -> bool:
    """Whether it names two domains, or one that the reader refuses to convert."""
    if any(read_addresses(f"x@{domain}").refused for _, domain in _address_like(header)):
        return True
    return len({domain for _, domain in _shown(header)}) > 1


def _address_like(text: str) -> Iterator[tuple[str, str]]:
    """Whatever looks like an address, however the header is put together, as local part and domain."""
    for word in _BETWEEN.split(text):
        pieces = word.split("@")
        yield from ((a, b) for a, b in zip(pieces, pieces[1:], strict=False) if a and b)


def _shown(text: str) -> Iterator[tuple[str, str]]:
    """The same as a reader would see it: no invisible characters, and each xn-- name as letters."""
    plain = unicodedata.normalize("NFKC", text).replace("\\", "")
    plain = "".join(c for c in plain if unicodedata.category(c) != "Cf").lower()
    for local, rest in _address_like(plain):
        domain = re.match(r"[\w.-]*", rest)
        if domain is not None and domain.group().strip("."):
            yield local, _spelled_out(domain.group().strip("."))


def _own_in_name(message: Message, own: frozenset[str]) -> list[Evidence]:
    """An address of the owner's domain in a From whose real address is not there.

    At a public mail domain, only an address of the owner's counts. The whole header is looked at:
    what it holds besides the sender's address is the name, or a comment that is shown as one.
    """
    mine = _in_letters(own)
    if message.sender is None or any(_within(_domain(message.sender), _domain(a)) for a in own):
        return []
    for local, domain in _shown(message.from_header):
        if (local, domain) in mine or any(
            _within(domain, ours) for _, ours in mine if ours not in PUBLIC_MAIL_DOMAINS
        ):
            return [_whole(message, "from_header", OWN_IN_NAME)]
    return []


def _domain(address: str) -> str:
    return address.rpartition("@")[2].casefold()


def _impersonation(message: Message, own: frozenset[str]) -> list[Evidence]:
    domains = {_domain(a) for a in own} - PUBLIC_MAIL_DOMAINS
    if message.sender is None:
        return []
    domain = _domain(message.sender)
    if not any(_within(domain, d) for d in domains):
        if domain in PUBLIC_MAIL_DOMAINS or not any(_resembles(domain, d) for d in domains):
            return []
        return [_address(message, "from_header", "lookalike_domain", message.sender)]
    for address in message.reply_to:
        reply_domain = _domain(address)
        if address.casefold() not in own and not any(_within(reply_domain, d) for d in domains):
            return [
                _address(message, "from_header", "suspect_from", message.sender),
                _address(message, "reply_to_header", "suspect_reply_to", address),
            ]
    return []


def _within(domain: str, parent: str) -> bool:
    return domain == parent or domain.endswith("." + parent)


def _resembles(domain: str, own_domain: str) -> bool:
    ours = own_domain.split(".")
    theirs = domain.split(".")[-len(ours) :]
    if len(theirs) != len(ours):
        return False
    differing = [(a, b) for a, b in zip(theirs, ours, strict=True) if a != b]
    return len(differing) == 1 and _one_slip(*differing[0])


def _one_slip(a: str, b: str) -> bool:
    if _plain_look(a) == _plain_look(b):
        return True
    while a and b and a[0] == b[0]:
        a, b = a[1:], b[1:]
    while a and b and a[-1] == b[-1]:
        a, b = a[:-1], b[:-1]
    return max(len(a), len(b)) <= 1 or (len(a) == 2 and a == b[::-1])


def _plain_look(label: str) -> str:
    for looks, like in LOOKALIKES:
        label = label.replace(looks, like)
    return label


# Evidence


def _straight(text: str) -> str:
    return text.replace("’", "'")


def _sentences(message: Message) -> Iterator[tuple[int, int]]:
    for span in message.authored:
        for match in _SENTENCE.finditer(message.body, span.start, span.end):
            yield match.span()


def _span(message: Message, field: Field, rule: str, start: int, end: int) -> Evidence:
    end = min(end, start + _MAX_QUOTE)
    text: str = getattr(message, field)
    return Evidence(rule, message.id, field, start, end, text[start:end])


def _around(
    message: Message, field: Field, rule: str, start: int, end: int, focus: int
) -> Evidence:
    """The sentence, or the part of an overlong one that holds the focus."""
    if end - start > _MAX_QUOTE:
        start = max(start, min(focus - _MAX_QUOTE // 4, end - _MAX_QUOTE))
    return _span(message, field, rule, start, end)


def _whole(message: Message, field: Field, rule: str) -> Evidence:
    return _span(message, field, rule, 0, len(getattr(message, field)))


def _address(message: Message, field: Field, rule: str, address: str | None) -> Evidence:
    text: str = getattr(message, field)
    found = re.search(re.escape(address), text, re.IGNORECASE) if address else None
    if found is None:
        # An internationalized domain is written differently in the header.
        return _whole(message, field, rule)
    return _span(message, field, rule, *found.span())
