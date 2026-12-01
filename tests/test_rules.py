"""What the rules decide about mail, and that every decision can show its words."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from inboxview import cli, state
from inboxview.mail import read_mailbox
from inboxview.model import Conversation, Decision, Message, Span, validate_evidence
from inboxview.rules import RulesBackend

ME = "sam@paperworks.example"
ALIAS = "sam.okafor@paperworks.example"
NADIA = "nadia@reedprint.example"
T0 = datetime(2026, 1, 12, 9, 0, tzinfo=timezone.utc)
LONG = "This is a long paragraph about paper weights and finishes that goes on and on, "


def msg(
    id: str,
    body: str = "",
    sender: str = NADIA,
    to: str = ME,
    cc: str = "",
    parent: str = "",
    subject: str = "Re: Spring catalogue",
    reply_to: str = "",
    hours: int = 0,
    quoted: str = "",
    auto: str = "",
    list_id: str = "",
    precedence: str = "",
) -> Message:
    return Message(
        id=id,
        mid=f"h-{id}",
        references=(f"h-{parent}",) if parent else (),
        in_reply_to=(),
        sent_at=T0 + timedelta(hours=hours),
        from_header=f"Someone <{sender}>",
        to_header=to,
        cc_header=cc,
        reply_to_header=reply_to,
        sender=sender,
        to=(to,) if to else (),
        cc=(cc,) if cc else (),
        reply_to=(reply_to,) if reply_to else (),
        subject=subject,
        auto_submitted=auto,
        list_id=list_id,
        precedence=precedence,
        body=f"{body} {quoted}" if quoted else body,
        authored=(Span(0, len(body)),) if body else (),
    )


def judge(*messages: Message, own: frozenset[str] = frozenset({ME, ALIAS})) -> Decision:
    conversation = Conversation("c1", "a", "r", messages)
    decision = RulesBackend().judge(conversation, own=own)
    assert decision.actor == "rules" and decision.evidence
    assert all(validate_evidence(conversation, e) for e in decision.evidence)
    return decision


def cited(decision: Decision) -> dict[str, str]:
    return {e.rule: e.quote for e in decision.evidence}


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("Hi Sam. Can you approve the proof by Friday?", "approval"),
        ("Please sign off on the attached quote.", "approval"),
        ("We need your approval before we print.", "approval"),
        ("Are you happy with the blue cover?", "approval"),
        ("Shall we go ahead?", "approval"),
        ("Which paper would you prefer?", "choice"),
        ("Should we use the matt or the gloss?", "choice"),
        ("Please choose a cover by noon.", "choice"),
        ("It’s your call.", "choice"),
    ],
)
def test_wanting_a_decision(body: str, reason: str) -> None:
    decision = judge(msg("m1", body))
    assert (decision.kind, decision.reason) == ("decide", reason)
    assert cited(decision)["direct_to"] == ME


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("Did Omar approve the proof?", "question"),
        ("What time is the delivery?", "question"),
        ("How are you getting to Leeds?", "question"),
        ("You don't want it?", "question"),
        ("Hi Sam, how are you? Nadia", "question"),
        ("Could you send the file over.", "question"),
        ("Please confirm the delivery address.", "request"),
        ("Let me know when the van leaves.", "request"),
        ("I'm still waiting for your figures.", "request"),
    ],
)
def test_wanting_an_answer(body: str, reason: str) -> None:
    decision = judge(msg("m1", body))
    assert (decision.kind, decision.reason) == ("reply", reason)
    assert decision.protected == (reason == "question")
    assert cited(decision)["direct_to"] == ME


@pytest.mark.parametrize(
    "body",
    [
        "Thanks for approving the proof last week.",
        "Please find attached the March price list.",
        "The van left at nine. Let me know if you have any questions.",
        "Hi Sam, how are you? The boxes arrived safely this morning.",
        "We don't need your approval for this one.",
        "Boxes are in the hall, please check them. No need to reply.",
        "The page is at https://reedprint.example/?page=2 for now.",
    ],
)
def test_not_an_ask(body: str) -> None:
    decision = judge(msg("m1", body))
    assert (decision.kind, decision.reason) == ("fyi", "informational")


def test_saying_no_reply_is_needed_does_not_undo_a_question() -> None:
    assert judge(msg("m1", "Is the van late? No need to reply.")).protected


def test_the_quoted_words_are_the_sentence_that_asks() -> None:
    ask = "Can you approve the proof?"
    decision = judge(msg("m1", f"The blue came out well. {ask} Thanks, Nadia"))
    assert decision.evidence[0].quote == ask


def test_an_overlong_sentence_is_cut_around_its_question() -> None:
    quote = judge(msg("m1", LONG * 8 + "so when is it due?")).evidence[0].quote
    assert quote.endswith("when is it due?")
    assert len(quote) < 300


def test_either_own_address_counts_whatever_its_case() -> None:
    decision = judge(msg("m1", "When is it due?", to=ALIAS.upper()))
    assert (decision.kind, cited(decision)["direct_to"]) == ("reply", ALIAS.upper())


def test_a_copy_or_someone_elses_question_is_not_an_ask() -> None:
    assert judge(msg("m1", "When is it due?", to="omar@x.example", cc=ME)).kind == "fyi"
    assert judge(msg("m1", "When is it due?", sender=ME, to=NADIA)).kind == "fyi"


def test_quoted_words_never_ask() -> None:
    decision = judge(msg("m1", "Passing this along.", quoted="> Can you approve it?"))
    assert (decision.kind, decision.evidence[0].quote) == ("fyi", "Passing this along.")


def test_a_match_never_bridges_two_authored_spans() -> None:
    body = "Could [quoted] you approve it"
    message = replace(msg("m1"), body=body, authored=(Span(0, 5), Span(15, len(body))))
    assert judge(message).kind == "fyi"


def test_a_fresh_subject_can_ask_but_an_inherited_one_cannot() -> None:
    assert judge(msg("m1", subject="Can you approve the proof?")).evidence[0].field == "subject"
    assert judge(msg("m1", subject="Fwd: Can you approve the proof?")).kind == "fyi"


# Answers


def test_the_users_reply_on_the_branch_answers_it() -> None:
    decision = judge(msg("m1", "When is it due?"), msg("m2", "Friday.", ME, NADIA, parent="m1"))
    assert (decision.kind, decision.reason, decision.protected) == ("fyi", "answered", False)
    assert cited(decision) == {"answered_request": "When is it due?", "own_reply": ME}


def test_an_answer_further_down_the_branch_counts() -> None:
    decision = judge(
        msg("m1", "When is it due?"),
        msg("m2", "Adding that it is for Omar.", parent="m1"),
        msg("m3", "Friday.", ME, NADIA, parent="m2"),
    )
    assert decision.reason == "answered"


@pytest.mark.parametrize(
    "later",
    [
        msg("m2", "Friday.", ME, NADIA),
        msg("m2", "What do I tell Nadia?", ME, "omar@paperworks.example", parent="m1"),
        msg("m2", "I am away.", ME, NADIA, parent="m1", auto="auto-replied"),
        msg("m2", "Friday.", ME, NADIA, parent="m1", reply_to="sam@elsewhere.example"),
        msg("m2", "Thanks.", "omar@x.example", NADIA, parent="m1"),
        msg("m2", "The boxes arrived.", parent="m1"),
    ],
    ids=["no branch", "to a colleague", "auto-reply", "spoofed", "another person", "later fyi"],
)
def test_nothing_else_answers_it(later: Message) -> None:
    decision = judge(msg("m1", "When is it due?"), later)
    assert (decision.kind, decision.reason, decision.protected) == ("reply", "question", True)


def test_an_answer_on_one_branch_leaves_its_sibling_waiting() -> None:
    decision = judge(
        msg("m0", "Proofs attached."),
        msg("m1", "When is it due?", parent="m0", hours=1),
        msg("m2", "Where should it go?", parent="m0", hours=2),
        msg("m3", "Friday.", ME, NADIA, parent="m1", hours=3),
    )
    assert (decision.kind, decision.evidence[0].message_id) == ("reply", "m2")


def test_a_question_asked_after_the_answer_waits() -> None:
    decision = judge(
        msg("m1", "When is it due?"),
        msg("m2", "Friday.", ME, NADIA, parent="m1", hours=1),
        msg("m3", "Morning or afternoon?", parent="m2", hours=2),
    )
    assert (decision.kind, decision.evidence[0].message_id) == ("reply", "m3")


def test_an_ambiguous_message_id_is_not_taken_as_answered() -> None:
    twin = replace(msg("m1b", "Proof two."), mid="h-m1")
    reply = msg("m2", "Friday.", ME, NADIA, parent="m1")
    assert judge(msg("m1", "When is it due?"), twin, reply).kind == "reply"


def test_deciding_comes_before_older_replying_and_keeps_the_question_protected() -> None:
    decision = judge(
        msg("m1", "When is it due?", hours=0), msg("m2", "Please approve it.", hours=5)
    )
    assert (decision.kind, decision.reason, decision.protected) == ("decide", "approval", True)
    assert [e.message_id for e in decision.evidence if e.rule != "direct_to"] == ["m2", "m1"]


def test_the_oldest_ask_wins_then_the_message_id_and_unknown_dates_come_last() -> None:
    def winner(*messages: Message) -> str:
        return judge(*messages).evidence[0].message_id

    late, early = msg("m1", "When?", hours=5), msg("m2", "Where?", hours=1)
    assert winner(late, early) == "m2"
    assert winner(replace(early, sent_at=None), late) == "m1"
    assert winner(msg("m4", "When?"), msg("m3", "Where?")) == "m3"


# Cleared


@pytest.mark.parametrize(
    ("message", "reason", "quote"),
    [
        (msg("m1", "Can you approve?", auto="auto-generated"), "automatic", "auto-generated"),
        (msg("m1", "Out of office.", precedence="auto_reply"), "automatic", "auto_reply"),
        (msg("m1", "News.", list_id="<n.example>"), "bulk", "<n.example>"),
        (msg("m1", "News.", precedence="bulk"), "bulk", "bulk"),
        (msg("m1", "Paid.", "noreply@shop.example", subject="Your receipt"), "receipt", "receipt"),
        (
            msg("m1", "Ready to save?", "noreply@shop.example", list_id="<s.example>"),
            "bulk",
            "<s.example>",
        ),
    ],
)
def test_noise(message: Message, reason: str, quote: str) -> None:
    decision = judge(message)
    assert (decision.kind, decision.reason) == ("noise", reason)
    assert decision.evidence[0].quote.lower().endswith(quote)


@pytest.mark.parametrize(
    "message",
    [
        msg("m1", "When is it due?", list_id="<team.example>"),
        msg("m1", "When is it due?", precedence="bulk"),
        msg("m1", "When is it due?", "noreply@reedprint.example"),
        msg("m1", "When is it due?", auto="no"),
    ],
)
def test_one_bulk_signal_never_clears_a_direct_question(message: Message) -> None:
    assert judge(message).kind == "reply"


def test_a_receipt_needs_both_the_subject_and_the_sender() -> None:
    assert judge(msg("m1", "Paid.", subject="Your receipt")).kind == "fyi"
    assert judge(msg("m1", "Paid.", "noreply@shop.example")).kind == "fyi"


def test_bulk_is_judged_on_the_latest_outside_message() -> None:
    decision = judge(
        msg("m1", "News.", list_id="<n.example>"), msg("m2", "Boxes arrived.", parent="m1")
    )
    assert decision.reason == "informational"


def test_mail_with_nothing_to_read_cites_what_there_is() -> None:
    decision = judge(msg("m1", subject="Spring"))
    assert (decision.kind, decision.reason) == ("fyi", "insufficient_context")
    assert decision.evidence[0].quote == "Spring"
    assert judge(msg("m1", subject="")).evidence[0].field == "from_header"


# Suspicion


@pytest.mark.parametrize(
    "domain",
    [
        "paperworxs.example",
        "papreworks.example",
        "paperwworks.example",
        "paperwoks.example",
        "mail.paperwoks.example",
    ],
)
def test_one_slip_from_our_domain_is_suspicious(domain: str) -> None:
    decision = judge(msg("m1", "Boxes arrived.", f"omar@{domain}"))
    assert decision.suspicious
    assert cited(decision)["lookalike_domain"] == f"omar@{domain}"


@pytest.mark.parametrize("theirs", ["rnillpaper.example", "mi11paper.example"])
def test_characters_that_look_alike_are_suspicious(theirs: str) -> None:
    own = frozenset({"sam@millpaper.example"})
    message = msg("m1", "Boxes arrived.", f"omar@{theirs}", to="sam@millpaper.example")
    assert judge(message, own=own).suspicious


@pytest.mark.parametrize(
    "sender",
    ["omar@paperworks.example", "omar@uk.paperworks.example", "omar@paperwalks.example", NADIA],
)
def test_ordinary_senders_are_not_suspicious(sender: str) -> None:
    assert not judge(msg("m1", "Boxes arrived.", sender)).suspicious


def test_an_own_domain_sender_with_replies_going_elsewhere_is_suspicious() -> None:
    omar = "omar@paperworks.example"
    decision = judge(msg("m1", "Boxes arrived.", omar, reply_to="omar@elsewhere.example"))
    assert decision.suspicious
    assert cited(decision)["suspect_reply_to"] == "omar@elsewhere.example"
    assert not judge(msg("m1", "Boxes.", omar, reply_to="desk@paperworks.example")).suspicious
    assert not judge(msg("m1", "Boxes.", NADIA, reply_to="n@elsewhere.example")).suspicious


def test_a_public_mail_domain_is_nobodys_company() -> None:
    own = frozenset({"sam@gmail.com"})
    assert not judge(msg("m1", "Hello there.", "omar@mail.com"), own=own).suspicious
    friend = msg("m1", "Hello there.", "omar@gmail.com", reply_to="omar@x.example")
    assert not judge(friend, own=own).suspicious


def test_suspicion_stays_beside_a_protected_question() -> None:
    decision = judge(msg("m1", "Can you approve this payment?", "omar@paperwoks.example"))
    assert (decision.kind, decision.suspicious, decision.protected) == ("decide", True, True)
    assert list(cited(decision)) == ["approval", "direct_to", "lookalike_domain"]


# Addresses that were refused. A sharp s is not ss, so fa\u00df.example is not fass.example.

SHARP = "fa\u00df.example"
OWN_SHARP = "sam@xn--fa-hia.example"  # the owner of fa\u00df.example
UNSAFE = "address_cannot_be_used_safely"


def eml(folder: Path, to: str, sender: str, body: str) -> Path:
    folder.mkdir()
    head = f"From: {sender}\nTo: {to}\nMessage-ID: <1@x.example>\nSubject: Proof\n"
    (folder / "1.eml").write_bytes(f"{head}\n{body}\n".encode())
    return folder


def read(folder: Path, *own: str) -> Decision:
    return judge(*read_mailbox(folder).messages, own=frozenset(own))


def test_a_question_from_a_refused_address_is_in_needs_you_and_suspicious(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    box = eml(tmp_path / "mail", ME, f"Anna <anna@{SHARP}>", "Can you approve the proof?")
    common = ["--mailbox", str(box), "--me", ME, "--state-dir", str(tmp_path / "state")]
    assert cli.main(common) == 0
    out = capsys.readouterr().out
    needs_you = out.partition("NEEDS YOU")[2].partition("CLEARED")[0]
    for part in ("Anna", "decide", "suspicious", "Can you approve the proof?"):
        assert part in needs_you, part
    assert cli.main(["explain", "a", *common]) == 0
    out = capsys.readouterr().out
    # No name stands for an address that was refused.
    assert f"decide, because Anna <anna@{SHARP}> asks for a decision" in " ".join(out.split())
    assert "Suspicious" in out
    assert "address cannot be used safely  ·  from" in out and f"anna@{SHARP}" in out


HISTORY = {
    "quoted": "On Mon, 5 Jan 2026 Nadia wrote:\n> No reply needed.",
    "unmarked": "On Mon, 5 Jan 2026 Nadia wrote:\nNo reply needed.",
    "header block": "From: Nadia\nSent: Monday\n\nYou don't need to reply.",
    "forwarded": "---------- Forwarded message ----------\nNo action required.",
    "signature": "--\nNadia\nNo reply needed.",
}


@pytest.mark.parametrize("below", HISTORY)
@pytest.mark.parametrize(
    ("ask", "kind"),
    [("Please approve the proof.", "decide"), ("Please send the file.", "reply")],
)
def test_no_reply_needed_below_what_the_sender_wrote_clears_nothing(
    tmp_path: Path, below: str, ask: str, kind: str
) -> None:
    box = eml(tmp_path / "mail", ME, f"Nadia <{NADIA}>", f"{ask}\n\n{HISTORY[below]}")
    decision = read(box, ME)
    assert (decision.kind, decision.evidence[0].quote) == (kind, ask)


def test_no_reply_needed_in_the_senders_own_words_counts_around_a_quote(tmp_path: Path) -> None:
    body = "Please check the boxes.\n\n> When do they come?\n\nNo reply\nneeded."
    assert read(eml(tmp_path / "mail", ME, f"Nadia <{NADIA}>", body), ME).kind == "fyi"


def test_no_reply_wording_never_bridges_two_authored_spans() -> None:
    body = "Please send it. No [quoted] reply needed"
    cut = body.index("[")
    split = replace(msg("m1"), body=body, authored=(Span(0, cut - 1), Span(cut + 9, len(body))))
    assert judge(split).kind == "reply"


def test_a_refused_sender_is_cited_by_the_from_header(tmp_path: Path) -> None:
    box = eml(tmp_path / "mail", ME, f"Anna <anna@{SHARP}>", "When is it due?")
    decision = read(box, ME)
    assert (decision.kind, decision.suspicious, decision.protected) == ("reply", True, True)
    assert cited(decision)[UNSAFE] == f"Anna <anna@{SHARP}>"
    assert [e.field for e in decision.evidence] == ["body", "to_header", "from_header"]


def test_an_unusable_sender_alone_is_neither_an_ask_nor_suspicious() -> None:
    nobody = replace(msg("m1", "When is it due?"), sender=None)
    assert judge(replace(nobody, from_header="")).kind == "fyi"
    for message in (msg("m1", "Boxes arrived."), msg("m1", "Is it due?", to="omar@x.example")):
        decision = judge(replace(message, sender=None))
        assert (decision.kind, decision.suspicious) == ("fyi", False)


@pytest.mark.parametrize(
    ("to", "own", "asks"),
    [
        (f"Sam <sam@{SHARP}>", OWN_SHARP, True),
        ("Sam <SAM@fa\u00df.EXAMPLE>", OWN_SHARP, True),
        (f"Omar <omar@x.example>, sam@{SHARP}", OWN_SHARP, True),
        (f"Sam <sam@{SHARP}>", "sam@fass.example", False),  # what conversion would make of it
        (f"Sam <omar@{SHARP}>", OWN_SHARP, False),  # a colleague
        ("Sam <sam@fass.example>", OWN_SHARP, False),
        ("Sam <sam@FA\u1e9e.example>", OWN_SHARP, False),
        ("Sam <sam@paperwor\u212as.example>", ME, False),  # a Kelvin sign
        (f'"sam@{SHARP}, Ltd" <omar@x.example>', OWN_SHARP, False),  # only a display name
        (f"sam@{SHARP} <omar@x.example>", OWN_SHARP, False),
    ],
)
def test_a_refused_spelling_of_an_own_address_in_to(
    tmp_path: Path, to: str, own: str, asks: bool
) -> None:
    decision = read(eml(tmp_path / "mail", to, NADIA, "When is it due?"), own)
    assert (decision.kind == "reply", decision.suspicious) == (asks, asks)
    if asks:
        assert cited(decision)["direct_to"] == cited(decision)[UNSAFE]
        assert cited(decision)[UNSAFE].lower() == f"sam@{SHARP}"
        assert {e.field for e in decision.evidence if e.rule == UNSAFE} == {"to_header"}


def test_a_usable_own_address_in_to_is_the_one_that_counts(tmp_path: Path) -> None:
    to = f"sam@{SHARP}, {OWN_SHARP}"
    decision = read(eml(tmp_path / "mail", to, NADIA, "When is it due?"), OWN_SHARP)
    assert (decision.kind, decision.suspicious) == ("reply", False)
    assert cited(decision)["direct_to"] == OWN_SHARP


def test_the_unsafe_address_is_kept_when_claude_decides(tmp_path: Path) -> None:
    box = eml(tmp_path / "mail", ME, f"Anna <anna@{SHARP}>", "When is it due?")
    conversation = Conversation("c1", "a", "r", read_mailbox(box).messages)
    baseline = RulesBackend().judge(conversation, own=frozenset({ME}))
    proposal = replace(baseline, actor="claude", evidence=baseline.evidence[:1], suspicious=False)
    decision = state._accept(conversation, baseline, proposal)
    assert decision.suspicious and UNSAFE in cited(decision)


# What the From shows, over the address it is really from.

JO = "jo@paper.example"
OWN_IN_NAME = "own_domain_in_name"


def sent(tmp_path: Path, sender: str, body: str = "Boxes arrived.", *own: str) -> Decision:
    return read(eml(tmp_path / "mail", own[0] if own else JO, sender, body), *(own or (JO,)))


@pytest.mark.parametrize(
    "sender",
    [
        "boss@paper.example <x@other.example>",
        '"boss@paper.example" <x@other.example>',
        '"Boss (BOSS@Paper.Example)" <x@other.example>',
        "\"'boss@paper.example' via Desk\" <x@other.example>",
        '"bo\\ss@pa\\per.example" <x@other.example>',
        "x@other.example (boss@paper.example)",
        "=?utf-8?q?boss=40paper=2Eexample?= <x@other.example>",
        "=?utf-8?b?Ym9zc0BwYXBlci5leGFtcGxl?= <x@other.example>",
        "=?utf-8?q?boss=40pap?= =?utf-8?q?er=2Eexample?= <x@other.example>",
        "boss@pa\u200bper.example <x@other.example>",  # nothing shows between the letters
        "boss\uff20paper.example <x@other.example>",
        "jo@paper.example <x@other.example>",  # the owner's own address
        "boss@mail.paper.example <x@other.example>",
        '"boss@paper.example@y.example" <x@other.example>',
        "boss@paper.example <x@notpaper.example>",
        "boss@paper.example <x@paper.example.other.example>",
    ],
)
@pytest.mark.parametrize("body", ["Boxes arrived.", "Can you approve the payment?"])
def test_a_name_that_shows_our_domain_over_an_outside_address_is_suspicious(
    tmp_path: Path, sender: str, body: str
) -> None:
    decision = sent(tmp_path, sender, body)
    assert decision.suspicious
    (shown,) = (e for e in decision.evidence if e.rule == OWN_IN_NAME)
    assert shown.field == "from_header" and "x@" in shown.quote and "example" in shown.quote


@pytest.mark.parametrize(
    "sender",
    [
        "ann@client.example <x@other.example>",  # an address, but not ours
        "boss@notpaper.example <x@other.example>",
        "boss@paper.example.client.example <x@other.example>",
        '"Paper at paper.example" <x@other.example>',  # no address
        '"Nadia @ Paper" <x@other.example>',
        "boss@paper.example <x@paper.example>",  # the real sender is ours
        "boss@paper.example <x@mail.paper.example>",
        "jo@paper.example <jo@paper.example>",
        "Nadia <nadia@client.example>",
    ],
)
def test_other_names_are_not_suspicious(tmp_path: Path, sender: str) -> None:
    assert not sent(tmp_path, sender).suspicious


def test_a_name_that_shows_our_domain_in_its_own_letters_is_suspicious(tmp_path: Path) -> None:
    shown = f"boss@{SHARP} <x@other.example>"
    assert OWN_IN_NAME in cited(sent(tmp_path, shown, "Boxes arrived.", OWN_SHARP))


@pytest.mark.parametrize(
    ("sender", "flagged"),
    [
        ("sam@gmail.com <x@other.example>", True),  # the owner's own address
        ("omar@gmail.com <x@other.example>", False),  # anyone may have one there
        ("sam@gmail.com <omar@gmail.com>", False),
    ],
)
def test_at_a_public_mail_domain_only_the_own_address_counts(
    tmp_path: Path, sender: str, flagged: bool
) -> None:
    assert sent(tmp_path, sender, "Hello there.", "sam@gmail.com").suspicious == flagged


def test_an_own_domain_in_the_name_is_kept_when_claude_decides(tmp_path: Path) -> None:
    box = eml(tmp_path / "mail", JO, "boss@paper.example <x@other.example>", "Please send it.")
    conversation = Conversation("c1", "a", "r", read_mailbox(box).messages)
    baseline = RulesBackend().judge(conversation, own=frozenset({JO}))
    proposal = replace(baseline, actor="claude", evidence=baseline.evidence[:1], suspicious=False)
    decision = state._accept(conversation, baseline, proposal)
    assert decision.suspicious and OWN_IN_NAME in cited(decision)


@pytest.mark.parametrize(
    "sender",
    [
        "Orr, Nadia <nadia@client.example>",
        "Nadia <nadia@client.example> (desk) x",
        "Nadia [Desk] <nadia@client.example>",
        "Orr, nadia@client.example <nadia@client.example>",  # one domain, twice
        "Nadia <nadia@client.example",
        "=?utf-8?q?Nadia_=3Cnadia=40client=2Eexample=3E?=",
        "Orr, Nadia <nadia@b\u00fccher.example>",
        "Nadia Orr",
    ],
)
def test_a_merely_ill_formed_from_is_not_suspicious_but_has_no_sender(
    tmp_path: Path, sender: str
) -> None:
    decision = sent(tmp_path, sender, "Can you approve the proof?")
    (message,) = read_mailbox(tmp_path / "mail").messages
    assert message.sender is None
    assert (decision.kind, decision.suspicious, decision.protected) == ("decide", False, True)


@pytest.mark.parametrize(
    "sender",
    [
        "Orr, Nadia nadia@client.example <x@other.example>",
        "boss@paper.example <x@other.example",
        "<nadia@client.example> <x@other.example>",
        "nadia@client.example, x@other.example",
        '"nadia@client.example" <x@other.example> x',
        f"Orr, Nadia <nadia@{SHARP}>",  # ill-formed, and a domain that is refused
        f"=?utf-8?q?Orr=2C_Nadia?= <nadia@{SHARP}>",  # only its decoded form is ill-formed
    ],
)
def test_a_from_that_names_two_domains_or_a_refused_one_is_suspicious(
    tmp_path: Path, sender: str
) -> None:
    decision = sent(tmp_path, sender, "Can you approve the proof?")
    (message,) = read_mailbox(tmp_path / "mail").messages
    assert message.sender is None and decision.suspicious
    assert cited(decision)[UNSAFE] == message.from_header
