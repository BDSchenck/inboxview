"""Turn a snapshot, or one entry of it, into Rich text.

Four sections, NEEDS YOU, CLEARED, ACTIVITY and TODAY, under a one-line header. The look and the
layout widths are agentview's. Mail is data: everything that came from a message, a file or an
error passes through :func:`safe`, so none of it can put an escape sequence on the terminal.
"""

from __future__ import annotations

import re
import unicodedata
import zlib
from datetime import datetime, timezone
from email.utils import parseaddr

from rich.console import Group, RenderableType
from rich.text import Text

from inboxview.model import WAITING, Decision, Entry, Evidence, Message, Snapshot

WIDE = 100
NARROW = 60
MIN_WIDTH = 40

DIM = "dim"
WARN = "bold yellow"

_COLORS = "#ef4444 #60a5fa #4ade80 #facc15 #c084fc #fb923c #f472b6 #22d3ee".split()
_REASONS = {
    "answered": "you answered",
    "automatic": "automatic mail",
    "bulk": "bulk mail",
    "receipt": "receipts",
    "informational": "nothing asked",
    "insufficient_context": "too little to judge",
    "user_done": "you marked it done",
    "user_show": "you asked to see it",
}
_BECAUSE = {
    "answered": "{who}'s request already has a later reply from you",
    "automatic": "its headers say it was sent automatically",
    "bulk": "its headers say it was sent to a list or in bulk",
    "receipt": "it reads as a receipt from an automatic sender",
    "informational": "nothing in it asks you for anything",
    "insufficient_context": "the message gives too little to judge",
    "user_done": "you marked it done",
    "user_show": "you asked to see it",
}
_ACTORS = {"rules": "the rules", "claude": "Claude"}

_ANSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")


def safe(value: str) -> str:
    """Text from outside, fit for one terminal line: no escapes, controls or invisible formatting."""
    text = re.sub(r"\s+", " ", _ANSI.sub("", value))
    kept = (
        "�" if category == "Cs" else char
        for char, category in ((c, unicodedata.category(c)) for c in text)
        if category not in ("Cc", "Cf")
    )
    return " ".join("".join(kept).split())


def format_age(at: datetime | None, now: datetime) -> str:
    """``42s``, ``5m``, ``3h`` or ``2d``; ``?`` when unknown; future times read as ``0s``."""
    if at is None:
        return "?"
    seconds = max(0, int((now - at).total_seconds()))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


# --------------------------------------------------------------------------- reading an entry


def _latest(entry: Entry) -> Message:
    """The newest message; undated ones count as oldest, and ties go to the later in the thread."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return max(reversed(entry.conversation.messages), key=lambda m: m.sent_at or oldest)


def _message(entry: Entry, message_id: str) -> Message:
    return next(m for m in entry.conversation.messages if m.id == message_id)


def _request(entry: Entry) -> Evidence | None:
    """The words someone is waiting on: the first body quote of a waiting judgement."""
    shown_by_user = entry.decision.actor == "user" and entry.baseline.kind not in WAITING
    if entry.decision.kind not in WAITING or shown_by_user:
        return None
    return next((e for e in entry.decision.evidence if e.field == "body"), None)


def _subject_of(entry: Entry) -> Message:
    """The message a row is about: the one that asks, otherwise the newest."""
    request = _request(entry)
    return _message(entry, request.message_id) if request else _latest(entry)


def _who(message: Message) -> str:
    name, address = parseaddr(message.from_header)
    return safe(name) or safe(address) or safe(message.from_header) or "unknown sender"


def _color(message: Message) -> str:
    key = message.sender or message.from_header
    return _COLORS[zlib.crc32(key.encode("utf-8", "replace")) % len(_COLORS)]


def _title(entry: Entry) -> str:
    return safe(_subject_of(entry).subject) or "(no subject)"


def _reason(reason: str) -> str:
    return _REASONS.get(reason) or safe(reason.replace("_", " "))


# --------------------------------------------------------------------------- pieces


def _cell(value: str, width: int, style: str = "") -> Text:
    text = Text(value, style=style)
    text.truncate(width, overflow="ellipsis", pad=True)
    return text


def _clip(line: Text, width: int) -> Text:
    line.no_wrap = True
    line.truncate(width, overflow="ellipsis")
    return line


def _rule(title: str, width: int) -> Text:
    return Text.assemble((title, "bold"), " ", ("─" * max(width - len(title) - 1, 0), DIM))


def _spread(left: Text, right: Text, width: int) -> Text | None:
    gap = width - left.cell_len - right.cell_len
    return Text.assemble(left, " " * gap, right) if gap >= 2 else None


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


# --------------------------------------------------------------------------- sections


class _Renderer:
    def __init__(self, snapshot: Snapshot, width: int) -> None:
        self.snap = snapshot
        self.width = width
        self.now = snapshot.generated_at
        self.waiting = [e for e in snapshot.entries if e.decision.kind in WAITING]
        self.cleared = [e for e in snapshot.entries if e.decision.kind not in WAITING]
        self.letters = max([1, *(len(e.conversation.letter) for e in snapshot.entries)])

    def header(self) -> Text:
        tz = timezone.utc if self.snap.demo else None
        clock = self.now.astimezone(tz).strftime("%H:%M:%S")
        total = len(self.snap.entries)
        for gap, noun, show_clock in (
            ("  ·  ", _plural(total, "conversation"), True),
            (" · ", f"{total} conv", True),
            (" · ", f"{total} conv", False),
        ):
            left = Text.assemble(
                ("inboxview", "bold"), (f"{gap}{len(self.waiting)} waiting{gap}{noun}", DIM)
            )
            right = Text(clock if show_clock else "", style=DIM)
            if self.snap.demo:
                right.append(gap if show_clock else "", style=DIM)
                right.append("DEMO", style=WARN)
            if line := _spread(left, right, self.width):
                return line
        return _clip(left, self.width)

    def notices(self) -> list[Text]:
        lines = [f"{_plural(self.snap.skipped, 'file')} skipped"] if self.snap.skipped else []
        if self.snap.incomplete:
            lines.append("incomplete: part of this mailbox was not read")
        lines += [safe(n) for n in self.snap.notices]
        return [_clip(Text(f"! {line}", style=DIM), self.width) for line in lines]

    def needs_you(self) -> list[Text]:
        who_width = 22 if self.width >= WIDE else 16
        lines: list[Text] = []
        for entry in self.waiting:
            about, request = _subject_of(entry), _request(entry)
            color, flagged = _color(about), entry.decision.suspicious
            first = Text.assemble(
                ("● ", color), _cell(entry.conversation.letter, self.letters, "bold"), "  "
            )
            marker = "! " if self.width < NARROW and flagged else ""
            first.append(marker, style=WARN)
            kind = entry.decision.kind
            first.append_text(_cell(_who(about), who_width - len(marker), f"bold {color}"))
            first.append("  ")
            first.append_text(_cell(kind, 6, "bold" if kind == "decide" else ""))
            first.append(f"  {format_age(about.sent_at, self.now).rjust(4)}", style=DIM)
            title = Text.assemble(("suspicious", WARN), (" · ", DIM)) if flagged else Text()
            title.append(_title(entry))
            if self.width >= NARROW:
                lines.append(_clip(Text.assemble(first, "  ", title), self.width))
            else:
                lines += [_clip(first, self.width), _clip(Text("  ") + title, self.width)]
            lines += self._said(entry, request)
        return lines or [Text("nobody is waiting on you", style=DIM)]

    def _said(self, entry: Entry, request: Evidence | None) -> list[Text]:
        wanted = safe(request.quote) if request else ""
        lines = [Text(f"  ? {wanted}", style="yellow")] if wanted else []
        latest = _latest(entry)
        words = safe(" ".join(latest.body[s.start : s.end] for s in latest.authored))
        if self.width >= NARROW and words and words != wanted:
            lines.append(Text(f"  › {words}", style=DIM))
        return [_clip(line, self.width) for line in lines]

    def cleared_groups(self) -> list[Text]:
        groups: dict[str, list[Entry]] = {}
        for entry in self.cleared:
            groups.setdefault(entry.decision.reason, []).append(entry)
        lines: list[Text] = []
        for reason, entries in groups.items():
            heading = Text.assemble((_reason(reason), "bold"), (f"  ·  {len(entries)}", DIM))
            rows = entries
            if self.width < NARROW:
                rows = [e for e in entries if e.decision.suspicious]
                rest = [e.conversation.letter for e in entries if not e.decision.suspicious]
                if rest:
                    heading.append("  ·  " + " ".join(rest), style=DIM)
            lines += [_clip(heading, self.width), *(self._cleared_row(e) for e in rows)]
        return lines or [Text("nothing cleared", style=DIM)]

    def _cleared_row(self, entry: Entry) -> Text:
        about = _subject_of(entry)
        row = Text.assemble("  ", _cell(entry.conversation.letter, self.letters), "  ")
        if self.width >= WIDE:
            row.append_text(_cell(_who(about), 22, _color(about)))
            row.append("  ")
        row.append_text(_cell(entry.decision.actor, 6, DIM))
        row.append("  ")
        if entry.decision.suspicious:
            row.append("suspicious" if self.width >= NARROW else "!", style=WARN)
            row.append(" · " if self.width >= NARROW else " ", style=DIM)
        row.append(_title(entry))
        return _clip(row, self.width)

    def activity(self) -> list[Text]:
        limit = 8 if self.width >= WIDE else 5
        titles = {e.conversation.id: _title(e) for e in self.snap.entries}
        newest = sorted(self.snap.activity, key=lambda a: a.at, reverse=True)
        lines: list[Text] = []
        for act in newest[:limit]:
            line = Text.assemble(
                (format_age(act.at, self.now).rjust(4), DIM),
                "  ",
                _cell(act.letter, self.letters, "bold"),
                "  ",
                _cell(act.actor, 6),
                "  ",
                _cell(act.kind, 6, "bold" if act.kind == "decide" else ""),
                "  ",
            )
            if self.width >= WIDE:
                line.append_text(_cell(_reason(act.reason), 22, DIM))
                line.append("  " + titles.get(act.conversation_id, ""))
            else:
                line.append(_reason(act.reason), style=DIM)
            lines.append(_clip(line, self.width))
        if len(newest) > limit:
            lines.append(Text(f"… {len(newest) - limit} more", style=DIM))
        return lines or [Text("no decisions yet", style=DIM)]

    def today(self) -> Text:
        t = self.snap.today
        noun = "message" if self.width >= NARROW else "msg"
        when = " today" if self.width >= WIDE else ""
        left = Text(f"{_plural(t.messages, noun)}{when} · {t.judged} judged")
        right = Text(f"{t.cleared} cleared · {_plural(t.drafts, 'draft')}")
        line = _spread(left, right, self.width)
        return line or _clip(Text.assemble(left, " · ", right), self.width)

    def render(self) -> RenderableType:
        if self.width < MIN_WIDTH:
            resize = Text(f"Resize terminal to at least {MIN_WIDTH} columns")
            return Group(
                _clip(Text("inboxview", style="bold"), self.width), _clip(resize, self.width)
            )
        lines = [self.header(), *self.notices()]
        for title, body in (
            ("NEEDS YOU", self.needs_you()),
            ("CLEARED", self.cleared_groups()),
            ("ACTIVITY", self.activity()),
            ("TODAY", [self.today()]),
        ):
            lines += [Text(""), _rule(title, self.width), *body]
        return Group(*lines)


def render_snapshot(snapshot: Snapshot, *, width: int) -> RenderableType:
    """The still readout for a terminal ``width`` columns wide."""
    return _Renderer(snapshot, width).render()


# --------------------------------------------------------------------------- explain


def _because(entry: Entry, decision: Decision) -> str:
    known = _BECAUSE.get(decision.reason)
    quoted = next((e for e in decision.evidence if e.field == "body"), None)
    who = _who(_message(entry, quoted.message_id) if quoted else _latest(entry))
    if known:
        return known.format(who=who)
    if decision.kind not in WAITING:
        return _reason(decision.reason)
    wants = "asks for a decision" if decision.kind == "decide" else "asks a question"
    if decision.actor != "rules":
        return f"{who} {wants} ({_reason(decision.reason)})"
    direct = any(e.rule == "direct_to" for e in decision.evidence)
    sent = " sent directly to you" if direct else ""
    return f"{who} {wants}{sent}, and no later reply from you was found"


def render_explanation(entry: Entry, *, width: int) -> RenderableType:
    """Why one conversation is where it is: prose first, then every quote in full."""
    decision, baseline = entry.decision, entry.baseline
    lines = [
        Text.assemble((entry.conversation.letter, "bold"), "  ", _title(entry)),
        Text(""),
        Text.assemble((decision.kind, "bold"), f", because {_because(entry, decision)}."),
    ]
    if decision.actor == "user":
        lines.append(Text("Your own call, until a new message arrives.", style=DIM))
    else:
        by = f"Decided by {_ACTORS[decision.actor]} ({_reason(decision.reason)})."
        lines.append(Text(by, style=DIM))
    if decision.actor != "rules":
        lines.append(Text(f"The rules say {baseline.kind}, because {_because(entry, baseline)}."))
    if decision.suspicious:
        lines.append(Text("Suspicious: it may not be what it claims to be.", style=WARN))
    if decision.protected:
        lines.append(Text("Protected: a direct question that Claude alone cannot clear."))
    lines += [Text(""), _rule("EVIDENCE", width)]
    for evidence in decision.evidence:
        message = _message(entry, evidence.message_id)
        sent = message.sent_at
        when = f"{sent.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC" if sent else "undated"
        field = evidence.field.replace("_header", "").replace("_", "-")
        where = f"  ·  {field}  ·  {_who(message)}  ·  {when}  ·  {message.id[-64:][:12]}"
        lines.append(Text.assemble((_reason(evidence.rule), "bold"), (where, DIM)))
        lines.append(Text(f"  “{safe(evidence.quote)}”", style="yellow"))
    if not decision.evidence:
        lines.append(Text("no quoted evidence", style=DIM))
    return Group(*lines)
