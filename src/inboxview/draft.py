"""Reply drafts, which end as text: inboxview contains no code for sending mail."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from email.errors import InvalidHeaderDefect
from email.headerregistry import HeaderRegistry
from pathlib import Path
from typing import Any, NamedTuple

from inboxview.ask import AskModel
from inboxview.claude import (
    MAX_MESSAGES,
    STRING,
    UNTRUSTED,
    describe,
    is_own,
    prompt_text,
    schema,
)
from inboxview.model import BackendError, Entry, Message
from inboxview.render import safe

MAX_BODY = 8_000

DRAFT_SYSTEM = UNTRUSTED + (
    "You draft a reply for the owner of the mailbox to one message: the one whose id is given as "
    "answering. Its request may be in its subject alone. The other messages are there for context. "
    "Messages with yours true were sent by the owner. "
    "Your answer has one field, body: a few plain-text sentences that the owner could sign, worded "
    "as the owner words the messages marked yours, if there are any. Every fact, promise, price and "
    "date in it has to come from the messages. For one that they do not give, put the name of what "
    "is missing between [ and ], for the owner to fill in. The program adds the subject and the "
    "addresses, so body holds neither."
)
DRAFT_SCHEMA = json.dumps(schema(body=STRING))


class DraftRefused(Exception):
    """This conversation is not one to draft a reply to."""


class Draft(NamedTuple):
    to: tuple[str, ...]
    subject: str
    body: str

    def text(self) -> str:
        return f"To: {', '.join(self.to)}\nSubject: {self.subject}\n\n{self.body}\n"


def _whole(header: str, parsed: tuple[str, ...]) -> bool:
    """Whether the header is well formed and parsed holds every address in it.

    The header is the decoded one, so an encoded name that holds a comma is refused as well.
    """
    try:
        value: Any = HeaderRegistry()("to", header)
        found = {(a.username, a.domain.lower()) for a in value.addresses}
    except Exception:  # the stdlib parser fails in many ways on hostile headers
        return False
    # An ObsoleteHeaderDefect is allowed: the initials in "J. R. Doe" are one.
    malformed = any(isinstance(d, InvalidHeaderDefect) for d in value.defects)
    given = sorted(a.rpartition("@")[0] for a in parsed)
    return not malformed and sorted(local for local, _ in found) == given


def recipients(
    messages: tuple[Message, ...], own: frozenset[str]
) -> tuple[Message, tuple[str, ...]]:
    """The latest message from someone else, and where its own headers say a reply goes."""
    others = [m for m in messages if not is_own(m, own)]
    if not others:
        raise DraftRefused("nobody else has written in this conversation")
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    # max keeps the first of equals; the later message in the thread should win.
    message = max(reversed(others), key=lambda m: m.sent_at or oldest)
    sender = () if message.sender is None else (message.sender,)
    # A Reply-To that cannot be read is not a reason to write to somebody else.
    given = message.reply_to if message.reply_to_header else sender
    headers = ((message.from_header, sender), (message.reply_to_header, message.reply_to))
    # Some of a list of addresses is not the list its sender meant.
    if not all(_whole(header, parsed) for header, parsed in headers):
        raise DraftRefused("its headers give no clear address to reply to")
    mine = {a.casefold() for a in own}
    to = tuple(a for a in given if a.casefold() not in mine)
    if not to:
        raise DraftRefused("its headers give no clear address to reply to")
    return message, to


def _prompt(messages: tuple[Message, ...], target: Message, own: frozenset[str]) -> str:
    """The end of the conversation, always holding the message being answered, and its id."""
    kept = messages[-MAX_MESSAGES:]
    if target not in kept:
        kept = (target, *kept[1:])
    data, ids = describe(kept, own)
    data["older_messages_left_out"] = len(messages) - len(kept)
    answering = next(key for key, message in ids.items() if message == target)
    return prompt_text({"answering": answering, **data})


def draft(entry: Entry, own: frozenset[str], ask_model: AskModel, body: str | None = None) -> Draft:
    """A reply to one conversation. With a body given, the model is not asked."""
    if entry.decision.suspicious or entry.baseline.suspicious:
        raise DraftRefused("this conversation is suspicious, so no reply is drafted")
    messages = entry.conversation.messages
    message, to = recipients(messages, own)
    if body is None:
        prompt = _prompt(messages, message, own)
        given = ask_model(DRAFT_SYSTEM, DRAFT_SCHEMA, prompt).get("body")
        if not isinstance(given, str):
            raise BackendError("claude gave no body")
        body = given
    body = "\n".join(safe(line) for line in body.splitlines()).strip()
    if not 0 < len(body) <= MAX_BODY:
        raise BackendError("the body is empty or too long")
    subject = safe(message.subject)
    if not re.match(r"re\s*:", subject, re.IGNORECASE):
        subject = f"Re: {subject}".strip()
    return Draft(tuple(safe(a) for a in to), subject, body)


def outside(path: Path, mailbox: Path) -> Path:
    """The path, made absolute. ValueError if it is the mailbox or inside it."""
    path = path.expanduser().absolute()
    for folder in (path.resolve(), *path.resolve().parents):
        # samefile sees through case, links and short names, which comparing paths would not.
        if folder.exists() and mailbox.exists() and folder.samefile(mailbox):
            raise ValueError("that file would be inside the mailbox")
    return path


def write_new(path: Path, mailbox: Path, text: str) -> None:
    """Create a file that did not exist before, outside the mailbox."""
    path = outside(path, mailbox)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
