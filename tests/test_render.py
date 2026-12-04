"""The readout and the explanation, as a person would see them."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest
from rich.cells import cell_len
from rich.console import Console, RenderableType

from inboxview.model import (
    Activity,
    Actor,
    Conversation,
    Decision,
    Entry,
    Evidence,
    Kind,
    Message,
    Snapshot,
    Span,
    Today,
)
from inboxview.render import (
    NAME,
    format_age,
    list_lines,
    render_explanation,
    render_layout,
    render_snapshot,
)

NOW = datetime(2026, 1, 15, 16, tzinfo=timezone.utc)


def message(who: str, subject: str, body: str, age: timedelta | None, number: str = "1") -> Message:
    name = who.split()[0].lower()
    return Message(
        id=f"sha256:{name}{number}",
        mid=None,
        references=(),
        in_reply_to=(),
        sent_at=None if age is None else NOW - age,
        from_header=f"{who} <{name}@harbour.example>",
        to_header="rowan@paperlane.example",
        cc_header="",
        reply_to_header="",
        sender=f"{name}@harbour.example",
        to=("rowan@paperlane.example",),
        cc=(),
        reply_to=(),
        subject=subject,
        auto_submitted="",
        list_id="",
        precedence="",
        body=body,
        authored=(Span(0, len(body)),),
    )


def entry(
    letter: str,
    kind: Kind,
    reason: str,
    first: Message,
    quote: str = "",
    *more: Message,
    actor: Actor = "rules",
    suspicious: bool = False,
    baseline: Decision | None = None,
) -> Entry:
    start = first.body.index(quote)
    evidence = (Evidence(reason, first.id, "body", start, start + len(quote), quote),)
    if not quote:
        subject = first.subject
        evidence = (Evidence(reason, first.id, "subject", 0, len(subject), subject),)
    decision = Decision(kind, actor, reason, evidence, suspicious, False)
    conversation = Conversation("c" + letter, letter, "r", (first, *more))
    return Entry(conversation, baseline or decision, decision)


H, D = timedelta(hours=1), timedelta(days=1)
ENTRIES = (
    entry(
        "c",
        "decide",
        "approval",
        message(
            "Nadia Osei",
            "Cover proof, second round",
            "Hi Rowan, the second proof is attached with the darker green. "
            "Can you approve it by Friday so we keep the press slot?",
            2 * H,
        ),
        "Can you approve it by Friday so we keep the press slot?",
        message(
            "Nadia Osei",
            "Re: Cover proof, second round",
            "One more thing: the press opens at eight.",
            20 * timedelta(minutes=1),
            "2",
        ),
    ),
    entry(
        "a",
        "decide",
        "choice",
        message(
            "Tomas Lindqvist",
            "Kraft or white for the spring boxes",
            "Samples came in. Should we go with kraft or white?",
            3 * D,
        ),
        "Should we go with kraft or white?",
    ),
    entry(
        "f",
        "reply",
        "question",
        message(
            "山田 花子",
            "紙のサンプルについて",
            "サンプルは届きましたか? Did the samples reach you?",
            5 * H,
        ),
        "Did the samples reach you?",
    ),
    entry(
        "i",
        "reply",
        "question",
        message(
            "Paperlane Accounts",
            "Updated bank details",
            "Please confirm the new account today.",
            40 * timedelta(minutes=1),
        ),
        "Please confirm the new account today.",
        suspicious=True,
    ),
    entry(
        "b",
        "fyi",
        "answered",
        message("Ines Calder", "Re: Thursday pickup", "Great, see you then.", 1 * D),
    ),
    entry(
        "d",
        "fyi",
        "informational",
        message("Ravi Menon", "Warehouse closed Monday", "We are closed on Monday.", 6 * H),
    ),
    entry(
        "e",
        "noise",
        "bulk",
        message("Pulp Weekly", "Ten trends in recycled board", "This week in board.", 9 * H),
    ),
    entry(
        "g",
        "noise",
        "bulk",
        message("Boxmakers Forum", "Digest 114", "New topics.", 11 * H),
    ),
    entry(
        "h",
        "noise",
        "receipt",
        message("Courier Desk", "Receipt for label 4471", "Paid in full.", 2 * H),
        suspicious=True,
    ),
)
SNAPSHOT = Snapshot(
    schema_version=1,
    generated_at=NOW,
    demo=True,
    entries=ENTRIES,
    activity=tuple(
        Activity(
            NOW - timedelta(minutes=3 * i),
            e.conversation.id,
            e.conversation.letter,
            e.decision.actor,
            e.decision.kind,
            e.decision.reason,
        )
        for i, e in enumerate(ENTRIES)
    ),
    today=Today(NOW.date(), 8, 9, 5, 0),
    skipped=2,
    incomplete=False,
    notices=(),
)


def plain(renderable: RenderableType, width: int) -> list[str]:
    out = StringIO()
    Console(file=out, width=width, markup=False, highlight=False).print(renderable)
    return [line.rstrip() for line in out.getvalue().splitlines()]


def screen(snapshot: Snapshot = SNAPSHOT, width: int = 100) -> list[str]:
    return plain(render_snapshot(snapshot, width=width), width)


def section(lines: list[str], title: str) -> list[str]:
    start = next(i for i, line in enumerate(lines) if line.startswith(title + " ─"))
    body = lines[start + 1 :]
    return body[: body.index("")] if "" in body else body


def only(shown: Entry, width: int = 100) -> list[str]:
    return screen(replace(SNAPSHOT, entries=(shown,), activity=()), width)


@pytest.mark.parametrize("width", [40, 48, 59, 60, 80, 99, 100, 140])
def test_every_line_fits_and_nobody_waiting_is_lost(width: int) -> None:
    lines = screen(width=width)
    assert max(cell_len(line) for line in lines) <= width
    heads = [line.split()[1] for line in section(lines, "NEEDS YOU") if line.startswith("●")]
    assert heads == ["c", "a", "f", "i"]
    assert "DEMO" in lines[0]


def test_layout_changes_exactly_at_the_boundaries() -> None:
    def row(width: int) -> str:
        return section(screen(width=width), "NEEDS YOU")[0]

    assert "Cover proof" not in row(59) and "Cover proof" in row(60)
    assert "Ravi Menon" not in "".join(section(screen(width=99), "CLEARED"))
    assert "Ravi Menon" in "".join(section(screen(width=100), "CLEARED"))
    assert "›" in "".join(screen(width=60)) and "›" not in "".join(screen(width=59))


def test_below_forty_only_asks_for_more_room() -> None:
    text = "\n".join(screen(width=39))
    assert "Resize" in text and "Nadia" not in text


def test_header_counts_and_skips() -> None:
    lines = screen()
    assert "4 waiting" in lines[0] and "9 conversations" in lines[0] and "16:00:00" in lines[0]
    assert "2 files skipped" in lines[1]


@pytest.mark.parametrize("width", [40, 60, 77, 156])
def test_only_the_one_shot_readout_has_a_header(width: int) -> None:
    head = screen(width=width)[0]
    assert head.startswith("inboxview") and head.endswith("DEMO") and "4 waiting" in head
    live = plain(render_layout(replace(SNAPSHOT, skipped=0), width=width, height=42), width)
    assert live[0].startswith("NEEDS YOU ─") and "DEMO" not in "\n".join(live)


def test_one_unreadable_file_is_one_notice() -> None:
    lines = screen(replace(SNAPSHOT, skipped=1, notices=("files skipped: 1 unreadable",)))
    assert lines[1] == "! files skipped: 1 unreadable" and lines[2] == ""


def test_incomplete_coverage_and_every_notice_are_shown() -> None:
    lines = screen(replace(SNAPSHOT, incomplete=True, notices=("claude is missing", "other")))
    top = "\n".join(lines[: lines.index("")])
    assert "incomplete" in top and "claude is missing" in top and "other" in top


def test_waiting_row_quotes_the_ask_and_the_newest_words() -> None:
    head, asked, newest = section(screen(), "NEEDS YOU")[:3]
    assert asked == "  ? Can you approve it by Friday so we keep the press slot?"
    assert newest == "  › One more thing: the press opens at eight."
    assert "decide    2h" in head  # the ask's age, not the 20m of the newest message


def test_preview_is_authored_words_only() -> None:
    original = message("Nadia Osei", "Hi", "Please confirm. Old quoted text", H)
    quoted = replace(original, authored=(Span(0, 15),))
    text = "\n".join(only(entry("a", "reply", "question", quoted, "Please")))
    assert "› Please confirm." in text and "Old quoted" not in text


def test_shown_by_user_without_an_ask_has_no_request_line() -> None:
    note = message("Ravi Menon", "Closed", "We are closed.", 6 * H)
    baseline = entry("d", "fyi", "informational", note, "We are closed.").decision
    shown = entry(
        "d", "reply", "user_show", note, "We are closed.", actor="user", baseline=baseline
    )
    lines = section(only(shown), "NEEDS YOU")
    assert not any(line.startswith("  ?") for line in lines) and "6h" in lines[0]


@pytest.mark.parametrize("width", [48, 80, 100])
def test_flagged_cleared_mail_stays_individually_visible(width: int) -> None:
    rows = [x for x in section(screen(width=width), "CLEARED") if "Receipt for label 4471" in x]
    assert len(rows) == 1 and ("suspicious" in rows[0] or "!" in rows[0])


def test_flagged_rows_keep_the_columns_aligned_when_tiny() -> None:
    heads = [x for x in section(screen(width=48), "NEEDS YOU") if x.startswith("●")]
    assert len({cell_len(head) for head in heads}) == 1 and "!" in heads[3]


def test_cleared_groups_carry_counts_and_who_decided() -> None:
    lines = section(screen(), "CLEARED")
    at = lines.index("bulk mail  ·  2")
    assert [x.split()[0] for x in lines[at + 1 : at + 3]] == ["e", "g"]
    assert all(" rules " in x for x in lines[at + 1 : at + 3])


def test_activity_is_newest_first_whatever_the_stored_order() -> None:
    reverse = replace(SNAPSHOT, activity=SNAPSHOT.activity[::-1])
    assert section(screen(reverse), "ACTIVITY") == section(screen(), "ACTIVITY")
    assert section(screen(), "ACTIVITY")[0].split()[:2] == ["0s", "c"]


def test_empty_sections_say_so() -> None:
    lines = screen(replace(SNAPSHOT, entries=(), activity=()))
    assert section(lines, "NEEDS YOU") == ["no one needs an answer or a decision"]
    assert section(lines, "CLEARED") == ["empty"]
    assert section(lines, "ACTIVITY") == ["no decisions yet"]


HOSTILE = "\x1b[31mred\x1b[0m \x1b]0;title\x07\x9b2J[bold]x[/bold] ‮gpj‬ zero​width \ud800"


def test_hostile_text_is_inert_on_every_path() -> None:
    body = f"Can you {HOSTILE}?"
    mail = replace(message("Nadia Osei", HOSTILE, body, H), from_header=HOSTILE)
    shown = entry("a", "reply", "question", mail, body)
    bad = replace(SNAPSHOT, entries=(shown,), activity=(), notices=(HOSTILE,))
    for lines in (screen(bad, 140), plain(render_explanation(shown, width=140), 140)):
        text = "\n".join(lines)
        assert not any(c in text for c in "\x1b\x07\x9b‮‬​\ud800")
        assert "[bold]x[/bold]" in text and "zerowidth" in text and "title" not in text


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [(59, "59s"), (60, "1m"), (3599, "59m"), (3600, "1h"), (86400, "1d"), (-5, "0s")],
)
def test_ages(seconds: int, shown: str) -> None:
    assert format_age(NOW - timedelta(seconds=seconds), NOW) == shown


def test_unknown_age() -> None:
    assert format_age(None, NOW) == "?"


def explain(shown: Entry, width: int = 80) -> str:
    return " ".join(" ".join(plain(render_explanation(shown, width=width), width)).split())


def test_explanation_is_prose_then_the_whole_quote_even_when_tiny() -> None:
    text = explain(ENTRIES[0], 30)
    assert text.index("decide, because Nadia Osei asks for a decision") < text.index("EVIDENCE")
    assert "“Can you approve it by Friday so we keep the press slot?”" in text
    assert "[" not in text  # offsets belong to --json


def test_explanation_says_addressed_to_you_only_with_evidence_of_it() -> None:
    plainly = ENTRIES[0]
    direct = Evidence("direct_to", plainly.conversation.messages[0].id, "to_header", 0, 5, "rowan")
    cited = replace(plainly.decision, evidence=(*plainly.decision.evidence, direct))
    assert "in a message addressed to you" not in explain(plainly)
    assert "in a message addressed to you" in explain(replace(plainly, decision=cited))


def test_explanation_names_the_users_call_and_keeps_the_rules_view() -> None:
    asked = ENTRIES[0]
    done = replace(asked.decision, kind="fyi", actor="user", reason="user_done", protected=True)
    text = explain(replace(asked, decision=done))
    assert "fyi, because you marked it done" in text
    assert "The rules say decide, because Nadia Osei asks for a decision" in text
    assert "Protected" in text and "Suspicious" not in text
    assert "Suspicious: it could be posing as something it is not." in explain(ENTRIES[3])


def subject_only(kind: Kind = "decide", reason: str = "approval") -> Entry:
    asked = message("Alice Moreau", "Can you approve the proof?", "Thanks, Alice", 3 * H)
    later = message("Bob Lind", "Re: Can you approve the proof?", "The van is full.", H)
    return entry("a", kind, reason, asked, "", later)


def test_explanation_names_the_person_whose_subject_asks() -> None:
    text = explain(subject_only())
    assert "from Alice Moreau" in text and "decide, because Alice Moreau asks" in text
    assert "Bob" not in text
    assert "Alice Moreau" in section(only(subject_only()), "NEEDS YOU")[0]


def test_explanation_names_who_asked_when_the_answer_is_the_newest_message() -> None:
    text = explain(subject_only("fyi", "answered"))
    assert "from Alice Moreau" in text and "Alice Moreau's request already" in text


def test_the_winning_subject_outranks_another_persons_body_question() -> None:
    shown = subject_only()
    bob = shown.conversation.messages[1]
    asks = Evidence("question", bob.id, "body", 0, 16, bob.body[:16])
    both = replace(shown.decision, evidence=(*shown.decision.evidence, asks))
    asked = replace(shown, decision=both, baseline=both)
    assert "because Alice Moreau asks" in explain(asked)
    head, *under = section(only(asked), "NEEDS YOU")
    assert "Alice Moreau" in head and not any(line.startswith("  ?") for line in under)


@pytest.mark.parametrize("kind", ["decide", "reply", "fyi"])
@pytest.mark.parametrize("reason", ["approval", "answered", "informational"])
def test_claudes_quote_is_not_said_to_be_the_askers(kind: Kind, reason: str) -> None:
    asked = message("Alice Moreau", "Proof", "Sam, see below.", 3 * H)
    owed = message("Sam Reyes", "Re: Proof", "I still owe Alice a decision.", H)
    shown = entry("a", kind, reason, owed, "I still owe Alice a decision.", asked, actor="claude")
    baseline = replace(shown.decision, actor="rules", kind="fyi", reason="informational")
    text = explain(replace(shown, baseline=baseline), 200)
    # The rules' own view comes after who decided.
    head = text.partition("Decided by")[0]
    assert f"{kind}, because Claude judged it so (" in head and "quoting Sam Reyes." in head
    assert "asks" not in head and "request" not in head


def test_explain_says_that_quotes_are_normalized_and_nothing_else_does() -> None:
    said = "line breaks and spacing normalized"
    assert f"EVIDENCE ({said})" in explain(ENTRIES[0], 80)
    assert said not in "\n".join(screen(SNAPSHOT))
    assert said not in "\n".join(list_lines(SNAPSHOT))


# Who a message is from, by the reader's own parser: never a name that stands for another address.

SENT = "x@other.example"


def who_from(header: str, sender: str | None) -> str:
    """What the explanation says before "asks", for a message that asks."""
    asking = replace(
        message("Nadia Osei", "Proof", "Can you approve it?", 2 * H),
        from_header=header,
        sender=sender,
    )
    shown = entry("a", "decide", "approval", asking, "Can you approve it?")
    out = " ".join(" ".join(plain(render_explanation(shown, width=400), 400)).split())
    return out.partition("because ")[2].partition(" asks for")[0]


@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ("Nadia Osei <x@other.example>", "Nadia Osei"),
        ('"Osei, Nadia" <x@other.example>', "Osei, Nadia"),
        (r'"Nadia \"Nan\" Osei" <x@other.example>', 'Nadia "Nan" Osei'),
        ('Dr. Nadia "N." Osei <x@other.example>', "Dr. Nadia N. Osei"),
        ("Nadia (Desk) <x@other.example>", "Nadia"),
        ("x@other.example", SENT),
        ("<x@other.example>", SENT),
        ('"" <x@other.example>', SENT),
        ('"\u200b" <x@other.example>', SENT),
        ("x@other.example (Nadia)", SENT),
        # A name that looks like an address is never shown for the address.
        ("boss@paper.example <x@other.example>", SENT),
        ('"boss@paper.example" <x@other.example>', SENT),
        (r'"boss\@paper.example" <x@other.example>', SENT),
        ('"Boss (boss@paper.example)" <x@other.example>', SENT),
        ("boss\uff20paper.example <x@other.example>", SENT),
    ],
)
def test_who_is_the_name_unless_it_looks_like_an_address(header: str, shown: str) -> None:
    assert who_from(header, SENT) == shown


@pytest.mark.parametrize(
    ("header", "sender"),
    [
        ("Osei, Nadia <x@other.example>", None),
        ("boss@paper.example <x@other.example", None),
        ("Nadia <nadia@fa\u00df.example>", None),
        ("Nadia <x@other.example>, Boss <boss@paper.example>", None),
        # The raw header was understood; what an encoded name decodes to is not, or says otherwise.
        ("Osei, Nadia <x@other.example>", SENT),
        ("Boss <boss@paper.example>", SENT),
        ("Boss <boss@paper.example> <x@other.example>", SENT),
        ("Boss <x@other.example>, <x@other.example>", SENT),
        ("Team: Boss <x@other.example>;", SENT),
        ("Boss " + "(" * 101 + ")" * 101 + " <x@other.example>", SENT),
    ],
)
def test_a_from_that_is_not_one_name_and_address_is_shown_as_it_is(
    header: str, sender: str | None
) -> None:
    assert who_from(header, sender) == header


def test_a_refused_from_is_shown_without_escapes() -> None:
    assert who_from("Osei, \x1b[31mNadia\u202e <x@other.example>", None) == (
        "Osei, Nadia <x@other.example>"
    )
    assert who_from("", None) == "unknown sender"


# --------------------------------------------------------------------------- one cyan for people


def cyan(renderable: RenderableType, width: int) -> tuple[list[str], set[str]]:
    """The runs of text drawn in the names' cyan, and every foreground colour drawn at all."""
    console = Console(
        file=StringIO(), width=width, force_terminal=True, color_system="truecolor", no_color=False
    )
    runs: list[str] = []
    colours: set[str] = set()
    for segment in console.render(renderable):
        color = segment.style.color if segment.style else None
        if color is None or not segment.text.strip():
            continue
        colours.add(color.name)
        if color.name == NAME:
            runs.append(segment.text.strip())
    return runs, colours


NAMES = ["Nadia Osei", "Tomas Lindqvist", "山田 花子", "Paperlane Accounts"]
NAMES += ["Ines Calder", "Ravi Menon", "Pulp Weekly", "Boxmakers Forum", "Courier Desk"]


@pytest.mark.parametrize("width", [40, 60, 100])
def test_every_name_in_the_readout_is_the_one_cyan_and_so_is_its_dot(width: int) -> None:
    for renderable in (
        render_snapshot(SNAPSHOT, width=width),
        render_layout(SNAPSHOT, width=width, height=60, selected="ca"),
    ):
        runs, colours = cyan(renderable, width)
        assert runs.count("●") == 4
        names = [run.removesuffix("…") for run in runs if run != "●"]
        assert len(names) >= 4
        assert all(any(full.startswith(n) or n.startswith(full) for full in NAMES) for n in names)
        # No colour per person: the names' cyan, and the yellows of asks and warnings.
        assert colours <= {NAME, "yellow"}, colours
    if width >= 100:
        runs, _ = cyan(render_snapshot(SNAPSHOT, width=width), width)
        assert {"Ines Calder", "Ravi Menon", "Courier Desk"} <= set(runs)  # cleared rows too


def test_every_name_in_an_explanation_is_cyan() -> None:
    shown = replace(ENTRIES[0], decision=replace(ENTRIES[0].decision, actor="claude"))
    runs, colours = cyan(render_explanation(shown, width=100), 100)
    # The From line, the reason, the rules' reason and the evidence's line.
    assert runs == ["Nadia Osei"] * 4 and colours <= {NAME, "yellow"}


def test_a_name_is_cyan_only_as_a_word() -> None:
    shown = entry("a", "reply", "question", message("re", "Hi", "Can you?", H), "Can you?")
    console = Console(file=StringIO(), width=100, force_terminal=True, color_system="truecolor")
    segments = list(console.render(render_explanation(shown, width=100)))
    after = [
        following.text[:1]
        for segment, following in zip(segments, segments[1:], strict=False)
        if segment.style and segment.style.color and segment.style.color.name == NAME
    ]
    # "re" is the sender, and in "reply" and "addressed" it is only letters.
    assert after and not any(char.isalnum() for char in after), after
    assert "no later reply from you" in explain(shown, 100)


def test_no_color_takes_out_the_cyan_and_keeps_the_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    out = StringIO()
    console = Console(file=out, width=100, force_terminal=True, color_system="truecolor")
    console.print(render_snapshot(SNAPSHOT, width=100))
    console.print(render_explanation(ENTRIES[0], width=100))
    assert "Nadia Osei" in out.getvalue() and "Tomas Lindqvist" in out.getvalue()
    assert not re.search(r"\x1b\[[0-9;]*(?:38|48);", out.getvalue())
