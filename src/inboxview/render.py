"""Turn a snapshot, or one entry of it, into Rich text.

Four sections, NEEDS YOU, CLEARED, ACTIVITY and TODAY. The one-shot readout has a one-line header
above them; the live one has none, and keeps TODAY and the key hints on its last two rows. The look
and the layout widths are agentview's. Mail is data: everything that came from a message, a file or an
error passes through :func:`safe`, so none of it can put an escape sequence on the terminal.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

from rich.console import Group, RenderableType
from rich.text import Text

from inboxview.mail import sender_name
from inboxview.model import WAITING, Decision, Entry, Evidence, Message, Snapshot

WIDE = 100
NARROW = 60
MIN_WIDTH = 40

DIM = "dim"
WARN = "bold yellow"
# Every person's name, and inboxmanager's: one cyan for all. The letter and the name tell rows apart.
NAME = "#22d3ee"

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


def _winner(entry: Entry, decision: Decision) -> Message:
    """The message a decision rests on: every judgement puts the evidence that won first."""
    evidence = decision.evidence
    return _message(entry, evidence[0].message_id) if evidence else _latest(entry)


def _asking(entry: Entry) -> Message | None:
    """The message someone is waiting on an answer to, if a judgement found one."""
    shown_by_user = entry.decision.actor == "user" and entry.baseline.kind not in WAITING
    if entry.decision.kind not in WAITING or shown_by_user or not entry.decision.evidence:
        return None
    return _winner(entry, entry.decision)


def _request(entry: Entry) -> Evidence | None:
    """The asking message's own words. An ask in the subject alone is already the row's title."""
    asking = _asking(entry)
    if asking is None:
        return None
    quotes = (e for e in entry.decision.evidence if e.message_id == asking.id)
    return next((e for e in quotes if e.field == "body"), None)


def _subject_of(entry: Entry) -> Message:
    """The message a row is about: the one that asks, otherwise the newest."""
    return _asking(entry) or _latest(entry)


def _who(message: Message) -> str:
    name = sender_name(message.from_header, message.sender)
    if name is None or message.sender is None:
        return safe(message.from_header) or "unknown sender"
    # A name that looks like an address would pass for the one it is from.
    shown = safe(name)
    plain = shown and "@" not in unicodedata.normalize("NFKC", shown)
    return shown if plain else safe(message.sender)


def _named(value: str, name: str, style: str = "") -> Text:
    """``value`` in ``style``, with each ``name`` in it, as a word, in the names' cyan."""
    line = Text()
    parts = re.split(rf"(?<!\w){re.escape(name)}(?!\w)", value) if name else [value]
    for i, part in enumerate(parts):
        line.append(Text(name, style=NAME) if i else Text())
        line.append(part, style=style)
    return line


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


def _rule(title: str, width: int, note: str = "") -> Text:
    """A section's rule, with a dim note at its right end, clipped to leave some of the rule."""
    end = Text(f" {note}" if note else "", style=DIM)
    end.truncate(max(width - len(title) - 3, 0), overflow="ellipsis")
    line = "─" * max(width - len(title) - 1 - end.cell_len, 0)
    return Text.assemble((title, "bold"), " ", (line, DIM), end)


def _spread(left: Text, right: Text, width: int) -> Text | None:
    gap = width - left.cell_len - right.cell_len
    return Text.assemble(left, " " * gap, right) if gap >= 2 else None


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def notices(snapshot: Snapshot) -> list[str]:
    """What was not read, and whatever else there is to say about the whole mailbox."""
    lines = []
    # The reader's own notice gives the count with the reasons.
    if snapshot.skipped and not any(n.startswith("files skipped") for n in snapshot.notices):
        lines.append(f"{_plural(snapshot.skipped, 'file')} skipped")
    if snapshot.incomplete:
        lines.append("incomplete: part of this mailbox was not read")
    return lines + [safe(n) for n in snapshot.notices]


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
        lines = notices(self.snap)
        return [_clip(Text(f"! {line}", style=DIM), self.width) for line in lines]

    def needs_you(self) -> list[Text]:
        who_width = 22 if self.width >= WIDE else 16
        lines: list[Text] = []
        for entry in self.waiting:
            about, request = _subject_of(entry), _request(entry)
            flagged = entry.decision.suspicious
            first = Text.assemble(
                ("● ", NAME), _cell(entry.conversation.letter, self.letters, "bold"), "  "
            )
            marker = "! " if self.width < NARROW and flagged else ""
            first.append(marker, style=WARN)
            kind = entry.decision.kind
            first.append_text(_cell(_who(about), who_width - len(marker), f"bold {NAME}"))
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
        return lines or [Text("no one needs an answer or a decision", style=DIM)]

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
        return lines or [Text("empty", style=DIM)]

    def _cleared_row(self, entry: Entry) -> Text:
        about = _subject_of(entry)
        row = Text.assemble("  ", _cell(entry.conversation.letter, self.letters), "  ")
        if self.width >= WIDE:
            row.append_text(_cell(_who(about), 22, NAME))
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

    def resize(self) -> Text:
        return _clip(Text(f"Resize terminal to at least {MIN_WIDTH} columns"), self.width)

    def render(self) -> RenderableType:
        if self.width < MIN_WIDTH:
            return Group(_clip(Text("inboxview", style="bold"), self.width), self.resize())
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


# --------------------------------------------------------------------------- full screen

SELECTED = "on #303030"
# What gives way, in this order, until the readout fits: ACTIVITY lines, CLEARED rows, lines under a
# waiting row.
_FITS = ((True, 2, 8), (True, 2, 3), (False, 2, 3), (False, 1, 3), (False, 1, 1), (False, 0, 1))


def reading_order(snapshot: Snapshot) -> list[str]:
    """Conversation ids in the order the readout lists them, top to bottom."""
    waiting = [e.conversation.id for e in snapshot.entries if e.decision.kind in WAITING]
    groups: dict[str, list[str]] = {}
    for entry in snapshot.entries:
        if entry.decision.kind not in WAITING:
            groups.setdefault(entry.decision.reason, []).append(entry.conversation.id)
    return waiting + [i for group in groups.values() for i in group]


def render_layout(
    snapshot: Snapshot,
    *,
    width: int,
    height: int,
    selected: str | None = None,
    hint: str | None = None,
    keys: bool = True,
) -> RenderableType:
    """The readout in exactly ``height`` lines, with one conversation highlighted."""
    layout = _Layout(snapshot, width, selected)
    if width < MIN_WIDTH:
        return layout.resize()
    foot = layout.footer(hint, keys)[:height]
    top = layout.notices()
    room = height - len(foot)
    if len(top) > room:
        more = Text(f"! … {len(top) - room + 1} more notices", style=DIM)
        top = [*top[: room - 1], more] if room else []
    room -= len(top)
    lines: list[Text] = []
    for rows, said, acts in _FITS:
        lines = layout.lines(rows, said, acts, None)
        if len(lines) < room:  # with a blank line above the footer
            break
    if len(lines) > room:
        lines = layout.lines(False, 0, 1, room)
        # On a very short screen, keep the selected row in sight.
        start = max(0, min(layout.marked - room + 1, len(lines) - room))
        lines = lines[start : start + room]
    blank = [Text("")] * (room - len(lines))
    return Group(*top, *lines, *blank, *foot)


class _Layout(_Renderer):
    def __init__(self, snapshot: Snapshot, width: int, selected: str | None) -> None:
        super().__init__(snapshot, width)
        self.selected = selected
        self.marked = 0  # the line the selected conversation starts on

    def lines(self, rows: bool, said: int, acts: int, room: int | None) -> list[Text]:
        needs = [self._waiting_row(e, said) for e in self.waiting]
        rest = [
            *self._section("CLEARED", self._cleared(rows)),
            *self._section("ACTIVITY", self.activity()[:acts]),
        ]
        body = [line for row in needs for line in row] or self.needs_you()
        head = [Text("")] if self.notices() else []
        if room is not None and needs:
            body = self._window(needs, room - len(head) - len(rest) - 1)
        lines = [*head, _rule("NEEDS YOU", self.width), *body, *rest]
        self.marked = next((i for i, line in enumerate(lines) if line.style == SELECTED), 0)
        return lines

    def footer(self, hint: str | None, keys: bool) -> list[Text]:
        """TODAY, with the key hints, or a message in their place, at the end of its rule."""
        does = "↑↓ select · Enter why · q quit" if keys else "Ctrl+C quits"
        return [_rule("TODAY", self.width, safe(hint) if hint else does), self.today()]

    def _section(self, title: str, body: list[Text]) -> list[Text]:
        return [Text(""), _rule(title, self.width), *body]

    def _mark(self, entry: Entry, lines: list[Text]) -> list[Text]:
        if entry.conversation.id != self.selected:
            return lines
        marked = []
        for line in lines:
            line.truncate(self.width, pad=True)
            marked.append(Text.assemble(line, style=SELECTED))
        return marked

    def _waiting_row(self, entry: Entry, said: int) -> list[Text]:
        # The one-shot readout's own lines for this row, less the ones there is no room for.
        everyone, self.waiting = self.waiting, [entry]
        lines = self.needs_you()
        self.waiting = everyone
        request = _request(entry)
        under = self._said(entry, request)
        kept = under if said == 2 else under[:said] if request else []
        return self._mark(entry, lines[: len(lines) - len(under)] + kept)

    def _window(self, needs: list[list[Text]], room: int) -> list[Text]:
        """As many waiting rows as there is room for, around the selected one."""
        ids = [e.conversation.id for e in self.waiting]
        count = max((room - 1) // len(needs[0]), 1)
        at = ids.index(self.selected) if self.selected in ids else 0
        first = max(0, min(at - count // 2, len(needs) - count))
        shown = needs[first : first + count]
        more = Text(f"… {len(needs) - len(shown)} more waiting", style=DIM)
        return [line for row in shown for line in row] + [more]

    def _cleared(self, rows: bool) -> list[Text]:
        groups: dict[str, list[Entry]] = {}
        for entry in self.cleared:
            groups.setdefault(entry.decision.reason, []).append(entry)
        full = rows and self.width >= NARROW
        lines: list[Text] = []
        for reason, entries in groups.items():
            # Flagged mail always has its own row, and so does the one being selected.
            own = [
                e
                for e in entries
                if full or e.decision.suspicious or e.conversation.id == self.selected
            ]
            heading = Text.assemble((_reason(reason), "bold"), (f"  ·  {len(entries)}", DIM))
            short = [e.conversation.letter for e in entries if e not in own]
            if short:
                heading.append("  ·  " + " ".join(short), style=DIM)
            lines.append(_clip(heading, self.width))
            for entry in own:
                lines += self._mark(entry, [self._cleared_row(entry)])
        return lines or [Text("empty", style=DIM)]


# --------------------------------------------------------------------------- list


def list_rows(snapshot: Snapshot) -> list[dict[str, str | bool]]:
    """Every conversation by its headers: nothing of any body, and no quote."""
    rows: list[dict[str, str | bool]] = []
    for entry in snapshot.entries:
        about = _subject_of(entry)
        rows.append(
            {
                "letter": entry.conversation.letter,
                # With the address, which tells two people of one name apart.
                "who": safe(about.from_header) or "unknown sender",
                "class": entry.decision.kind,
                "age": format_age(about.sent_at, snapshot.generated_at),
                "subject": _title(entry),
                "suspicious": entry.decision.suspicious,
            }
        )
    return rows


def list_lines(snapshot: Snapshot) -> list[str]:
    """One line for each conversation, after what the reader has to say about the mailbox."""
    lines = [f"! {notice}" for notice in notices(snapshot)]
    for row in list_rows(snapshot):
        flag = "suspicious · " if row["suspicious"] else ""
        cells = (row["letter"], row["who"], row["class"], row["age"], f"{flag}{row['subject']}")
        lines.append("  ".join(str(cell) for cell in cells))
    return lines if snapshot.entries else [*lines, "no conversations"]


# --------------------------------------------------------------------------- explain


def _because(entry: Entry, decision: Decision) -> str:
    who = _who(_winner(entry, decision))
    if decision.actor == "claude":
        # Claude cites words, and whoever wrote them need not be the one who is waiting.
        return f"Claude judged it so ({_reason(decision.reason)}), quoting {who}"
    known = _BECAUSE.get(decision.reason)
    if known:
        return known.format(who=who)
    if decision.kind not in WAITING:
        return _reason(decision.reason)
    wants = "asks for a decision" if decision.kind == "decide" else "asks a question"
    direct = any(e.rule == "direct_to" for e in decision.evidence)
    where = " in a message addressed to you" if direct else ""
    return f"{who} {wants}{where}, and no later reply from you was found"


def render_explanation(entry: Entry, *, width: int) -> RenderableType:
    """Why one conversation is where it is: prose first, then every quote in full."""
    decision, baseline = entry.decision, entry.baseline
    about = _winner(entry, decision)
    sender = safe(about.from_header) or "unknown sender"
    lines = [
        Text.assemble(
            (entry.conversation.letter, "bold"), "  ", safe(about.subject) or "(no subject)"
        ),
        _named(f"from {sender}", _who(about), DIM),
        Text(""),
        Text.assemble(
            (decision.kind, "bold"),
            _named(f", because {_because(entry, decision)}.", _who(about)),
        ),
    ]
    if decision.actor == "user":
        lines.append(
            Text("You put it here. If more mail comes in it, it is judged afresh.", style=DIM)
        )
    else:
        by = f"Decided by {_ACTORS[decision.actor]} ({_reason(decision.reason)})."
        lines.append(Text(by, style=DIM))
    if decision.actor != "rules":
        says = f"The rules say {baseline.kind}, because {_because(entry, baseline)}."
        lines.append(_named(says, _who(_winner(entry, baseline))))
    if decision.suspicious:
        lines.append(Text("Suspicious: it could be posing as something it is not.", style=WARN))
    if decision.protected:
        lines.append(Text("Protected: it asks you directly, so Claude may not move it to CLEARED."))
    lines += [Text(""), _rule("EVIDENCE (line breaks and spacing normalized)", width)]
    for evidence in decision.evidence:
        message = _message(entry, evidence.message_id)
        sent = message.sent_at
        when = f"{sent.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC" if sent else "undated"
        field = evidence.field.replace("_header", "").replace("_", "-")
        lines.append(
            Text.assemble(
                (_reason(evidence.rule), "bold"),
                (f"  ·  {field}  ·  ", DIM),
                (_who(message), NAME),
                (f"  ·  {when}  ·  {message.id[-64:][:12]}", DIM),
            )
        )
        lines.append(Text(f"  “{safe(evidence.quote)}”", style="yellow"))
    if not decision.evidence:
        lines.append(Text("no quoted evidence", style=DIM))
    return Group(*lines)
