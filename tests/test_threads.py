"""Grouping messages into conversations."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone

import pytest

from inboxview.model import Message
from inboxview.threads import group_messages

START = datetime(2026, 1, 1, 9, tzinfo=timezone.utc)
ME = "sam@paper.example"
NADIA = "nadia@client.example"
IVO = "ivo@client.example"


def msg(
    name: str,
    day: float | None = 0,
    *,
    mid: str | None = "",
    refs: str = "",
    irt: str = "",
    subject: str = "Proof",
    sender: str = NADIA,
    to: tuple[str, ...] = (ME,),
) -> Message:
    """A message whose Message-ID is its name unless mid says otherwise."""
    return Message(
        id=name,
        mid=name.upper() if mid == "" else mid,
        references=tuple(refs.split()),
        in_reply_to=tuple(irt.split()),
        sent_at=None if day is None else START + timedelta(days=day),
        from_header=sender,
        to_header=", ".join(to),
        cc_header="",
        reply_to_header="",
        sender=sender,
        to=to,
        cc=(),
        reply_to=(),
        subject=subject,
        auto_submitted="",
        list_id="",
        precedence="",
        body="",
        authored=(),
    )


def names(*messages: Message) -> list[str]:
    """Groups as "a b", checked to be the same for every input order."""
    results = {
        tuple(" ".join(m.id for m in group) for group in group_messages(order))
        for order in itertools.permutations(messages)
    }
    assert len(results) == 1
    return list(results.pop())


def test_nothing_groups_to_nothing() -> None:
    assert group_messages(()) == ()


def test_references_join_and_order_by_ancestry_not_date() -> None:
    assert names(msg("c", 0, refs="A B"), msg("b", 1, refs="A"), msg("a", 2)) == ["a b c"]


def test_unrelated_messages_stay_apart_in_date_order() -> None:
    assert names(msg("a", 2), msg("b", 1), msg("c", None)) == ["b", "a", "c"]


def test_branches_interleave_by_date_below_their_parent() -> None:
    got = names(msg("a", 0), msg("b", 1, refs="A"), msg("c", 3, refs="A B"), msg("d", 2, refs="A"))
    assert got == ["a b d c"]


def test_siblings_at_one_time_order_by_id() -> None:
    assert names(msg("a", 0), msg("c", 1, refs="A"), msg("b", 1, refs="A")) == ["a b c"]


def test_missing_parent_still_joins_its_children() -> None:
    assert names(msg("b", 1, refs="GONE"), msg("c", 2, refs="GONE")) == ["b c"]


def test_parent_is_the_nearest_present_ancestor() -> None:
    got = names(msg("a", 5), msg("b", 6, refs="A"), msg("c", 1, refs="A B GONE"))
    assert got == ["a b c"]


def test_references_take_precedence_over_in_reply_to() -> None:
    assert names(msg("a", 0), msg("b", 1), msg("c", 2, refs="A", irt="B")) == ["a c", "b"]


@pytest.mark.parametrize("refs", ["", "UNKNOWN"])
def test_in_reply_to_is_used_when_references_lead_nowhere(refs: str) -> None:
    assert names(msg("a", 0), msg("b", 1, refs=refs, irt="A")) == ["a b"]


def test_cycle_keeps_every_message_once() -> None:
    got = names(msg("a", 0, refs="C"), msg("b", 1, refs="A"), msg("c", 2, refs="B"))
    assert len(got) == 1
    assert sorted(got[0].split()) == ["a", "b", "c"]


def test_self_reference_is_harmless() -> None:
    assert names(msg("a", 0, refs="A"), msg("b", 1, refs="A")) == ["a b"]


def test_same_message_twice_counts_once() -> None:
    assert names(msg("a"), msg("a")) == ["a"]


def test_ambiguous_message_id_joins_nothing() -> None:
    got = names(
        msg("a", 0, mid="X", subject="One"),
        msg("b", 1, mid="X", subject="Two"),
        msg("c", 2, refs="X", subject="Three"),
        msg("d", 3, irt="X", subject="Four"),
    )
    assert got == ["a", "b", "c", "d"]


def test_ambiguous_message_id_does_not_stop_other_links() -> None:
    got = names(
        msg("r", 0, subject="Root"),
        msg("a", 1, mid="X", refs="R", subject="One"),
        msg("b", 2, mid="X", subject="Two"),
    )
    assert got == ["r a", "b"]


def test_long_thread_does_not_recurse() -> None:
    chain = [msg("m0", 0)]
    chain += [msg(f"m{i}", i / 100, refs=f"M{i - 1}") for i in range(1, 2000)]
    assert group_messages(tuple(reversed(chain))) == (tuple(chain),)


def reply(name: str = "z", day: float | None = 2, **kw: object) -> Message:
    fields: dict[str, object] = {"subject": "Re: Proof", "sender": ME, "to": (NADIA,), "mid": None}
    return msg(name, day, **{**fields, **kw})  # type: ignore[arg-type]


@pytest.mark.parametrize("subject", ["Re: Proof", "RE:  re[2]: proof", "AW: Proof"])
def test_isolated_reply_joins_by_subject(subject: str) -> None:
    assert names(msg("a"), reply(subject=subject)) == ["a z"]


@pytest.mark.parametrize(
    "stray",
    [
        reply(subject="Proof"),
        reply(subject="Re: Proofs"),
        reply(subject="Fwd: Proof"),
        reply(to=(IVO,)),
        reply(sender=IVO, to=("kim@client.example",)),
        reply(day=14.01),
        reply(day=-1),
        reply(day=None),
    ],
    ids=["no-prefix", "subject", "forward", "only-me", "nobody", "late", "before", "undated"],
)
def test_subject_alone_is_not_enough(stray: Message) -> None:
    assert len(names(msg("a"), stray)) == 2


def test_fourteen_days_is_inside_the_window() -> None:
    assert names(msg("a"), reply(day=14)) == ["a z"]


def test_empty_base_subject_never_joins() -> None:
    assert len(names(msg("a", subject=""), reply(subject="Re: "))) == 2


def test_two_candidate_threads_mean_no_join() -> None:
    assert names(msg("a", 0), msg("b", 1), reply()) == ["a", "b", "z"]


def test_several_replies_join_the_same_thread() -> None:
    assert names(msg("a", 0), reply("y", 1), reply("z", 2)) == ["a y z"]


def test_linked_components_never_merge_by_subject() -> None:
    got = names(
        msg("a", 0),
        msg("b", 1, refs="A", subject="Re: Proof"),
        reply("c", 2, mid="C"),
        reply("d", 3, refs="C"),
    )
    assert got == ["a b", "c d"]


def test_subject_reply_follows_the_message_it_answers() -> None:
    got = names(msg("a", 5), msg("b", 1, refs="A"), reply(day=2))
    assert got == ["a b z"]
