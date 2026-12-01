"""Read a folder of .eml files, or a Maildir, into bounded messages. Never writes to it."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import stringprep
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from email import message_from_bytes
from email.headerregistry import HeaderRegistry
from email.message import Message as RawMessage
from email.policy import EmailPolicy
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, NamedTuple

from inboxview.model import Message, ReadResult, Span, normalize_text

MAX_ENTRIES = 10_000
MAX_FILES = 2_000
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_HEADERS = 200
# The stdlib's structured header parser is quadratic: 64 KiB of commas takes 14 seconds.
MAX_HEADER_VALUE = 16 * 1024
MAX_PARTS = 64
MAX_DEPTH = 12
MAX_BODY = 32_768
# The stdlib's MIME parser tests every line against every open container.
MAX_LINE_TESTS = 2_000_000
MAX_DASH_LINES = 1024

_UNIQUE = ("from", "reply-to", "message-id", "in-reply-to", "references", "date", "subject")
_LINK_TOKEN = re.compile(r"<([^<>\s]+)>")
_LOCAL = re.compile(r"[^\s@<>(),:;\\\"\[\]]+")
_DOMAIN = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")
_CONTAINER = re.compile(rb"(?:multipart|message)\s*/", re.IGNORECASE)
_SEPARATOR = re.compile(
    r"-{2,}\s*(original message|forwarded message|forwarded by\b.*)\s*-*|begin forwarded message:",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)")
_REGISTRY = HeaderRegistry()
# What reply_to_header says of a Reply-To that is there and empty. An absent one is "".
EMPTY_REPLY_TO = "<>"
# Scripts whose letters can pass for one another's.
_ALIKE = frozenset({"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC"})


class _Skip(Exception):
    """This file is not read; the argument is the reason to count it under."""


class _DomainRefused(ValueError):
    """The domain is not ASCII, and its ASCII form could be somebody else's."""


class _Found(NamedTuple):
    addresses: tuple[str, ...]
    clean: bool  # the whole value was well formed
    refused: str  # why an address in it is not used, if one is not

    def all_or_none(self) -> tuple[str, ...]:
        """For a header that says who to write to: part of it would be a choice they did not make."""
        return () if self.refused else self.addresses


class _Policy(EmailPolicy):
    """policy.default, refusing header values that are expensive to parse."""

    def header_fetch_parse(self, name: str, value: str) -> Any:
        if len(value) > MAX_HEADER_VALUE:
            raise _Skip("over limits")
        return super().header_fetch_parse(name, value)


_POLICY = _Policy()


def read_mailbox(root: Path) -> ReadResult:
    """Every readable message once, ordered by id. Raises OSError if root cannot be listed."""
    names = _candidates(root)
    if names is None:
        notice = f"mailbox not read: more than {MAX_ENTRIES} directory entries"
        return ReadResult((), 0, True, (notice,))

    messages: dict[str, Message] = {}
    skipped: Counter[str] = Counter()
    truncated: set[str] = set()
    refused: set[str] = set()
    examined = 0
    remaining = MAX_TOTAL_BYTES
    for name in names[:MAX_FILES]:
        limit = min(MAX_FILE_BYTES, remaining)
        try:
            raw = _read_file(root / name, limit)
            if len(raw) > limit and limit < MAX_FILE_BYTES:
                break
            remaining -= min(len(raw), limit)
            if len(raw) > limit:
                raise _Skip("too large")
            message, cut, unused = _parse(raw)
        except _Skip as skip:
            skipped[str(skip)] += 1
        except OSError:
            skipped["unreadable"] += 1
        except Exception:  # The stdlib parser raises many types on hostile input.
            skipped["malformed"] += 1
        else:
            messages[message.id] = message
            if cut:
                truncated.add(message.id)
            if unused:
                refused.add(message.id)
        examined += 1

    unexamined = len(names) - examined
    notices: list[str] = []
    if unexamined:
        notices.append(f"files not examined, mailbox over the file or size limit: {unexamined}")
    if skipped:
        reasons = ", ".join(f"{count} {reason}" for reason, count in sorted(skipped.items()))
        notices.append(f"files skipped: {reasons}")
    mids = Counter(m.mid for m in messages.values() if m.mid)
    for text, count in (
        ("messages without readable plain text", sum(not m.body for m in messages.values())),
        ("long messages cut short", len(truncated)),
        (
            "messages with an address not used, its domain does not convert exactly",
            len(refused),
        ),
        ("Message-IDs used by different messages, not linked", sum(n > 1 for n in mids.values())),
    ):
        if count:
            notices.append(f"{text}: {count}")
    ordered = tuple(messages[key] for key in sorted(messages))
    return ReadResult(ordered, skipped.total(), unexamined > 0, tuple(notices))


def normalize_address(value: str) -> str:
    """The one address in value, with its domain in lower-case IDNA. ValueError otherwise."""
    try:
        found = _addresses(value)
    except Exception:  # As in read_mailbox.
        found = _Found((), False, "")
    if found.refused:
        raise ValueError(found.refused)
    if not found.clean or not value.isprintable() or len(found.addresses) != 1:
        raise ValueError("not a single email address")
    return found.addresses[0]


def _is_link(info: os.stat_result) -> bool:
    attributes: int = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _candidates(root: Path) -> list[str] | None:
    """Sorted relative names, or None if there are too many entries to list."""
    maildir = (root / "cur").is_dir() and (root / "new").is_dir()
    # new first: a message a mail client moves between the two listings is then seen at least once.
    folders = ["new/", "cur/"] if maildir else [""]
    if any(_is_link(os.lstat(root / folder)) for folder in ["", *folders]):
        raise OSError("the mailbox, or a folder in it, is a link")
    seen = 0
    names = []
    for folder in folders:
        with os.scandir(root / folder) as entries:
            for entry in entries:
                seen += 1
                if seen > MAX_ENTRIES:
                    return None
                if maildir or entry.name.lower().endswith(".eml"):
                    names.append(folder + entry.name)
    return sorted(names)


def _read_file(path: Path, limit: int) -> bytes:
    """At most limit + 1 bytes of a regular file that is the one lstat saw."""
    before = os.lstat(path)
    if _is_link(before) or not stat.S_ISREG(before.st_mode):
        raise _Skip("not a regular file")
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):
        flags |= getattr(os, name, 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        after = os.fstat(file.fileno())
        if not os.path.samestat(before, after) or not stat.S_ISREG(after.st_mode):
            raise _Skip("changed while reading")
        return file.read(limit + 1)


def _parse(raw: bytes) -> tuple[Message, bool, bool]:
    """The message, whether its body was cut, and whether an address in it was refused."""
    _precheck(raw)
    parsed = message_from_bytes(raw, policy=_POLICY)
    headers: dict[str, list[str]] = {}
    for name, value in parsed.raw_items():
        unfolded = re.sub(r"[\r\n]+", "", str(value))
        text = unfolded.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        headers.setdefault(name.lower(), []).append(text.strip())
    if any(len(set(headers.get(name, ()))) > 1 for name in _UNIQUE):
        raise _Skip("malformed")

    def first(name: str) -> str:
        return headers.get(name, [""])[0]

    def every(name: str) -> str:
        return ", ".join(headers.get(name, ()))

    if not any(every(name) for name in ("from", "to", "cc", "subject")):
        raise _Skip("malformed")
    from_, reply_to = _addresses(first("from")), _addresses(first("reply-to"))
    to, cc = _addresses(every("to")), _addresses(every("cc"))
    senders = from_.all_or_none()
    reply_to_header = _decode_header(first("reply-to"))
    if "reply-to" in headers:
        reply_to_header = reply_to_header or EMPTY_REPLY_TO
    mids = _LINK_TOKEN.findall(first("message-id"))
    in_reply_to = first("in-reply-to")
    if _LINK_TOKEN.sub("", in_reply_to).strip():
        # The old "message of Monday from <address>" form names a person, not a message.
        in_reply_to = ""
    body, authored, cut = _canonical_body(_plain_text(parsed))
    return (
        Message(
            id="sha256:" + hashlib.sha256(raw).hexdigest(),
            mid=_link(mids[0]) if len(mids) == 1 else None,
            references=tuple(map(_link, _LINK_TOKEN.findall(first("references")))),
            in_reply_to=tuple(map(_link, _LINK_TOKEN.findall(in_reply_to))),
            sent_at=_date(first("date")),
            from_header=_decode_header(first("from")),
            to_header=_decode_header(every("to")),
            cc_header=_decode_header(every("cc")),
            reply_to_header=reply_to_header,
            sender=senders[0] if len(senders) == 1 else None,
            # The user may be one of several, and must not be lost with another's address.
            to=to.addresses,
            cc=cc.addresses,
            # Without a sender there is nobody whose word it is that a reply should go there.
            reply_to=reply_to.all_or_none() if senders else (),
            subject=_decode_header(first("subject")),
            auto_submitted=_decode_header(first("auto-submitted")),
            list_id=_decode_header(first("list-id")),
            precedence=_decode_header(first("precedence")),
            body=body,
            authored=authored,
        ),
        cut,
        any(found.refused for found in (from_, reply_to, to, cc)),
    )


def _precheck(raw: bytes) -> None:
    """Refuse what would make the stdlib parser slow, before it runs."""
    lines = raw[: MAX_HEADER_BYTES + 1].splitlines()
    end = lines.index(b"") if b"" in lines else len(lines)
    unfinished = end == len(lines) and len(raw) > MAX_HEADER_BYTES
    fields = sum(not line.startswith((b" ", b"\t")) for line in lines[:end])
    containers = len(_CONTAINER.findall(raw))
    tests = containers * (raw.count(b"\n") + raw.count(b"\r"))
    dashes = len(re.findall(rb"(?:^|[\r\n])--", raw)) if containers else 0
    slow_body = containers > MAX_PARTS or tests > MAX_LINE_TESTS or dashes > MAX_DASH_LINES
    if unfinished or fields > MAX_HEADERS or slow_body:
        raise _Skip("over limits")


def _link(token: str) -> str:
    return "mid:" + hashlib.sha256(token.encode()).hexdigest()


def _date(value: str) -> datetime | None:
    try:
        sent = parsedate_to_datetime(value)
        # A date without a usable offset parses as naive.
        return sent.astimezone(timezone.utc) if sent.tzinfo else None
    except (ValueError, TypeError, IndexError, OverflowError):
        return None


def _scrub(value: str) -> str:
    """Replace lone surrogates, which UTF-8 output downstream would refuse."""
    return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _decode_header(value: str) -> str:
    if len(value) > MAX_HEADER_VALUE:
        raise _Skip("over limits")
    # Address headers too: the structured form drops whatever it cannot parse.
    return normalize_text(_scrub(str(_REGISTRY("subject", value))))


def _addresses(value: str) -> _Found:
    """Addresses in header order."""
    if len(value) > MAX_HEADER_VALUE:
        raise _Skip("over limits")
    refused = ""

    def usable(local: str, domain: str) -> str | None:
        nonlocal refused
        try:
            return _address(local, domain)
        except _DomainRefused as error:
            refused = refused or str(error)
            return ""  # Not used, but not a sign that the header is malformed either.

    parsed: Any = _REGISTRY("to", value)
    found = [usable(item.username, item.domain) for item in parsed.addresses]
    clean = None not in found
    if not clean:
        # "boss@own.example <x@other.example>" parses as the boss. Believe the brackets.
        bracketed = [usable(*token.rpartition("@")[::2]) for token in _LINK_TOKEN.findall(value)]
        alone = len(bracketed) == 1 and value.endswith(">")
        found = bracketed if alone else found + bracketed
    return _Found(tuple(dict.fromkeys(item for item in found if item)), clean, refused)


def _address(local: str, domain: str) -> str | None:
    if not _LOCAL.fullmatch(local) or not local.isprintable() or len(domain) > 253:
        return None
    if not domain.isascii():
        domain = _ascii_domain(domain)
    try:
        # ASCII, an xn-- name included, is only checked: nothing in it is converted.
        domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    return f"{local}@{domain}" if _DOMAIN.fullmatch(domain) else None


def _ascii_domain(domain: str) -> str:
    """The xn-- form of a domain, if that stands for exactly this domain and no other.

    The stdlib's codec is IDNA 2003 on Unicode 3.2. What it would fold, drop, compose or does not
    know, such as a sharp s or a newer letter, can be another domain. A plain capital cannot.
    """
    shown = ascii(domain)
    try:
        converted = domain.encode("idna").decode("ascii")
        back = converted.encode("ascii").decode("idna")
    except UnicodeError:
        raise _DomainRefused(f"the domain {shown} cannot be converted to ASCII") from None
    # Only letters that upper() gives back: not the Kelvin sign, the long s or a capital sharp s.
    folded = "".join(c.lower() if c.lower().upper() == c else c for c in domain)
    same = folded == "".join(c.lower() if c.isascii() else c for c in back)
    if not same or any(stringprep.in_table_a1(c) for c in domain):
        raise _DomainRefused(
            f"the domain {shown} changes or is ambiguous in ASCII; use its xn-- form"
        )
    for label in domain.split("."):
        names = (unicodedata.name(c, "").partition(" ")[0] for c in label if c.isalpha())
        if len(_ALIKE.intersection(names)) > 1:
            raise _DomainRefused(
                f"the domain {shown} mixes scripts that look alike; use its xn-- form"
            )
    return converted


def _plain_text(root: RawMessage) -> str:
    """The first nonblank inline text/plain part, ignoring attached messages."""
    text, parts = "", 0
    stack: list[tuple[Any, int, bool]] = [(root, 1, True)]
    while stack:
        part, depth, eligible = stack.pop()
        parts += 1
        if parts > MAX_PARTS or depth > MAX_DEPTH:
            raise _Skip("over limits")
        eligible = eligible and part.get_content_disposition() != "attachment"
        if part.is_multipart():
            inline = eligible and part.get_content_maintype() == "multipart"
            stack += [(child, depth + 1, inline) for child in reversed(part.get_payload())]
        elif eligible and not text and part.get_content_type() == "text/plain":
            if part.get_filename() is None:
                text = _decode_part(part)
    return text


def _decode_part(part: Any) -> str:
    data: bytes = part.get_payload(decode=True)
    charset = str(part.get_param("charset", "utf-8"))
    if charset.lower() in ("us-ascii", "ascii", "punycode", "idna"):
        # ASCII mail often is not; the other two are quadratic and not mail charsets.
        charset = "utf-8"
    try:
        text = data.decode(charset, "replace")
    except (LookupError, ValueError):
        text = data.decode("utf-8", "replace")
    return _scrub(text) if text.strip() else ""


def _canonical_body(text: str) -> tuple[str, tuple[Span, ...], bool]:
    """The normalized body, the ranges its sender wrote, and whether it was cut."""
    lines = text.splitlines()
    pieces: list[str] = []
    spans: list[Span] = []
    length = 0
    previous = False
    for line, authored in zip(lines, _authored_lines(lines), strict=True):
        piece = normalize_text(line)
        if not piece:
            continue
        start = length + 1 if pieces else 0
        length = start + len(piece)
        pieces.append(piece)
        if authored and previous:
            spans[-1] = Span(spans[-1].start, length)
        elif authored:
            spans.append(Span(start, length))
        previous = authored
    body = " ".join(pieces)
    if length <= MAX_BODY:
        return body, tuple(spans), False
    kept = body[:MAX_BODY].rstrip()
    whole = []
    for span in spans:
        if span.end > len(kept):
            # A half-read sentence could ask for the opposite of the whole one.
            ends = list(_SENTENCE_END.finditer(body, span.start, len(kept) + 1))
            span = Span(span.start, ends[-1].end() if ends else span.start)
        if span.start < span.end:
            whole.append(span)
    return kept, tuple(whole), True


def _authored_lines(lines: list[str]) -> list[bool]:
    """Which lines the sender wrote, rather than quoted, forwarded or signed with."""
    flags: list[bool] = []
    signature = False
    while len(flags) < len(lines):
        i = len(flags)
        line = lines[i].strip()
        attribution = _attribution_size(lines, i)
        if line.startswith(">"):
            signature = False
            flags.append(False)
        elif attribution:
            signature = False
            flags += [False] * attribution
            following = next((text for text in lines[len(flags) :] if text.strip()), "")
            if not following.strip().startswith(">"):
                break
        elif _SEPARATOR.fullmatch(line) or _starts_header_block(lines, i):
            break
        elif lines[i].rstrip() == "--":
            signature = True
            flags.append(False)
        else:
            flags.append(not signature)
    return flags + [False] * (len(lines) - len(flags))


def _attribution_size(lines: list[str], i: int) -> int:
    """How many lines, wrapped or not, an "On ... wrote:" at line i takes; 0 if none."""
    if not lines[i].lstrip().startswith("On "):
        return 0
    for size, line in enumerate(lines[i : i + 3], start=1):
        text = " ".join(lines[i : i + size])
        if len(text) > 400 or not line.strip():
            return 0
        if line.rstrip().endswith("wrote:"):
            # Wrapped prose can end this way too; a real attribution is dated.
            return size if size == 1 or re.search(r"\d", text) else 0
    return 0


def _starts_header_block(lines: list[str], i: int) -> bool:
    """Outlook's unmarked quoted header: From: with Sent: or Date: just below."""
    return bool(re.match(r"\s*\*?From:", lines[i])) and any(
        re.match(r"\s*\*?(Sent|Date):", line) for line in lines[i + 1 : i + 3]
    )
