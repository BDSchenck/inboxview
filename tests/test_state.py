"""Letters, user calls, cached judgements and the file that keeps them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from inboxview import state
from inboxview.claude import Judged
from inboxview.model import (
    Action,
    Activity,
    BackendName,
    Conversation,
    Decision,
    Entry,
    Evidence,
    Message,
    Span,
    Today,
)
from inboxview.rules import RulesBackend
from inboxview.state import StateError, UnknownLetterError, transact

ME = "sam@paperworks.example"
OWN = frozenset({ME})
NOW = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)
ASK = "When is it due?"
TELL = "The boxes arrived."
APPROVE = "Please approve the proof."

Group = tuple[Message, ...]
Result = tuple[tuple[Entry, ...], tuple[Activity, ...], Today, tuple[str, ...]]


def msg(id: str, body: str = ASK, sender: str = "nadia@reedprint.example") -> Message:
    return Message(
        id=id,
        mid=f"h-{id}",
        references=(),
        in_reply_to=(),
        sent_at=NOW - timedelta(hours=1),
        from_header=sender,
        to_header=ME,
        cc_header="",
        reply_to_header="",
        sender=sender,
        to=(ME,),
        cc=(),
        reply_to=(),
        subject="Re: Catalogue",
        auto_submitted="",
        list_id="",
        precedence="",
        body=body,
        authored=(Span(0, len(body)),),
    )


class Box:
    """One mailbox directory and its state, run as the app would run it."""

    def __init__(self, tmp_path: Path, name: str = "mail") -> None:
        self.root = tmp_path / name
        self.root.mkdir()
        self.home = tmp_path / "state"

    def run(
        self,
        *groups: Group,
        action: tuple[Action, str] | None = None,
        now: datetime = NOW,
        own: frozenset[str] = OWN,
        backend: Any = None,
        incomplete: bool = False,
    ) -> Result:
        return transact(
            self.root,
            self.home,
            groups,
            own=own,
            backend=backend or RulesBackend(),
            now=now,
            action=action,
            incomplete=incomplete,
        )

    @property
    def file(self) -> Path:
        (path,) = self.home.glob("*.json")
        return path


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def letters(result: Result) -> dict[str, str]:
    return {m.id: e.conversation.letter for e in result[0] for m in e.conversation.messages}


def decided(result: Result, index: int = 0) -> tuple[str, str, str]:
    decision = result[0][index].decision
    return decision.kind, decision.actor, decision.reason


# Letters


def test_letters_run_a_to_z_then_aa(box: Box) -> None:
    result = box.run(*[(msg(f"m{i}"),) for i in range(28)])
    assert [e.conversation.letter for e in result[0]][24:] == ["y", "z", "aa", "ab"]


def test_a_letter_survives_reordering_and_is_never_reused(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    assert letters(box.run((msg("m2"),), (msg("m1"),))) == {"m1": "a", "m2": "b"}
    assert letters(box.run((msg("m2"),))) == {"m2": "b"}
    assert letters(box.run((msg("m3"),), (msg("m1"),))) == {"m3": "c", "m1": "a"}


def test_two_mailboxes_have_their_own_letters_and_calls(box: Box, tmp_path: Path) -> None:
    other = Box(tmp_path, "other")
    box.run((msg("m1"),), action=("done", "a"))
    assert decided(other.run((msg("m1"),)))[0] == "reply"
    assert decided(box.run((msg("m1"),)))[0] == "fyi"


def test_a_late_bridge_keeps_the_oldest_letter_and_the_other_still_works(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    merged = box.run((msg("m2"), msg("m3"), msg("m1")))
    assert set(letters(merged).values()) == {"a"}
    result = box.run((msg("m1"), msg("m2"), msg("m3")), action=("done", "b"))
    assert decided(result) == ("fyi", "user", "user_done")


def test_a_split_conversation_keeps_one_letter_and_one_row(box: Box) -> None:
    box.run((msg("m1"), msg("m2"), msg("m3")))
    result = box.run((msg("m1"),), (msg("m3"),))
    assert len(result[0]) == 1 and letters(result) == {"m1": "a", "m3": "a"}


def test_merging_keeps_a_call_both_halves_agree_with(box: Box) -> None:
    box.run((msg("m1", TELL),), (msg("m2"),))
    box.run((msg("m1", TELL),), (msg("m2"),), action=("done", "b"))
    result = box.run((msg("m1", TELL), msg("m2")))
    assert decided(result) == ("fyi", "user", "user_done") and result[3] == ()


def test_merging_drops_a_call_the_other_half_disagrees_with(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    box.run((msg("m1"),), (msg("m2"),), action=("done", "b"))
    result = box.run((msg("m1"), msg("m2")))
    assert decided(result)[:2] == ("reply", "rules")
    assert "b joined a" in result[3][0]


def test_a_call_on_one_part_never_clears_a_question_in_another(box: Box) -> None:
    parts = (msg("m1", TELL), msg("m2"), msg("m3", TELL))
    box.run(*[(m,) for m in parts], action=("done", "c"))
    result = box.run(parts)
    assert decided(result)[:2] == ("reply", "rules") and len(result[3]) == 1


def copy(id: str, body: str = ASK) -> Message:
    """One of several files with the same content."""
    return replace(msg(id, body), mid="h-copy")


def test_a_call_does_not_come_to_cover_by_joining_what_was_missing(box: Box) -> None:
    box.run((msg("m1", TELL), msg("m2", TELL)), (msg("m3", TELL),))
    box.run((msg("m1", TELL),), (msg("m3", TELL),), action=("done", "b"))
    joined = box.run((msg("m1", TELL), msg("m2", TELL), msg("m3", TELL)))
    assert len(joined[0]) == 1 and decided(joined)[1] == "rules"


def test_an_undecided_copy_takes_no_call_along_when_its_conversation_is_joined(box: Box) -> None:
    box.run((msg("m1", TELL),), (msg("m2", TELL), copy("x1", TELL)), (copy("y1", TELL),))
    done = box.run((msg("m1", TELL),), (msg("m2", TELL), copy("x1", TELL)), action=("done", "b"))
    assert decided(done, 1)[1] == "user"
    box.run((msg("m1", TELL),), (msg("m2", TELL), copy("x1", TELL)), (copy("y1", TELL),))
    joined = box.run((msg("m1", TELL), msg("m2", TELL)), (copy("x2", TELL),))
    assert [e.decision.actor for e in joined[0]] == ["rules"]


def test_undecided_copies_join_no_conversations(box: Box) -> None:
    groups = [(msg("m1", TELL),), (msg("m2"),), (copy("x1"),), (copy("y1"),)]
    box.run(*groups)
    groups = [(msg("m1", TELL), copy("z1")), (msg("m2"), copy("z2"))]
    assert letters(box.run(*groups)) == {"m1": "a", "z1": "a", "m2": "b", "z2": "b"}
    for letter in "cd":
        with pytest.raises(UnknownLetterError):
            box.run(*groups, action=("done", letter))


# done and show


def test_done_and_show_move_it_and_keep_the_judgement(box: Box) -> None:
    done = box.run((msg("m1"),), action=("done", "a"))
    assert decided(done) == ("fyi", "user", "user_done")
    entry = done[0][0]
    assert entry.baseline.kind == "reply" and entry.decision.protected
    assert entry.decision.evidence == entry.baseline.evidence
    assert decided(box.run((msg("m1"),), action=("show", "a"))) == ("reply", "user", "user_show")


def test_done_keeps_a_cleared_class_and_show_turns_it_to_reply(box: Box) -> None:
    noise = replace(msg("m1", TELL), list_id="<n.example>")
    assert decided(box.run((noise,), action=("done", "a")))[0] == "noise"
    assert decided(box.run((noise,), action=("show", "a")))[0] == "reply"


def test_a_call_keeps_the_suspicious_flag(box: Box) -> None:
    entry = box.run((msg("m1", ASK, "o@paperwoks.example"),), action=("done", "a"))[0][0]
    assert entry.decision.kind == "fyi" and entry.decision.suspicious


def test_a_new_message_ends_the_call_even_when_backdated(box: Box) -> None:
    box.run((msg("m1"),), action=("done", "a"))
    old = replace(msg("m0", TELL), sent_at=NOW - timedelta(days=90))
    assert decided(box.run((old, msg("m1"))))[:2] == ("reply", "rules")


def test_removal_and_reappearance_do_not_end_the_call(box: Box) -> None:
    both = (msg("m1"), msg("m2"))
    box.run(both, action=("done", "a"))
    assert decided(box.run((msg("m1"),)))[1] == "user"
    box.run()
    assert decided(box.run(both)) == ("fyi", "user", "user_done")


def test_repeating_a_call_changes_nothing(box: Box) -> None:
    first = box.run((msg("m1"),), action=("done", "a"))
    saved = box.file.read_bytes()
    again = box.run((msg("m1"),), action=("done", "a"), now=NOW + timedelta(minutes=5))
    assert again == first and box.file.read_bytes() == saved


def test_unknown_and_absent_letters_are_errors(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    for letter in ("z", "b", ""):
        with pytest.raises(UnknownLetterError):
            box.run((msg("m1"),), action=("done", letter))


def test_a_partial_scan_refuses_a_call_on_a_partly_seen_conversation(box: Box) -> None:
    box.run((msg("m1"), msg("m2")), (msg("m3"),))
    with pytest.raises(StateError, match="not every message"):
        box.run((msg("m1"),), (msg("m3"),), action=("done", "a"), incomplete=True)
    result = box.run((msg("m1"),), (msg("m3"),), action=("done", "b"), incomplete=True)
    assert [e.decision.actor for e in result[0]] == ["rules", "user"]


# Judging once


def test_the_same_mail_is_judged_once(box: Box) -> None:
    first = box.run((msg("m1"),), (msg("m2", TELL),))
    saved = box.file.read_bytes()
    assert (first[2].judged, first[2].cleared, len(first[1])) == (2, 1, 2)
    assert box.run((msg("m1"),), (msg("m2", TELL),)) == first
    assert box.file.read_bytes() == saved


def test_a_new_message_is_judged_again_and_recorded(box: Box) -> None:
    box.run((msg("m1", TELL),))
    result = box.run((msg("m1", TELL), msg("m2")))
    assert (result[2].judged, result[2].cleared) == (2, 1)
    assert [a.kind for a in result[1]] == ["fyi", "reply"]


def test_changing_own_addresses_judges_again_and_keeps_the_call(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    box.run((msg("m1"),), (msg("m2"),), action=("done", "a"))
    result = box.run((msg("m1"),), (msg("m2"),), own=frozenset({"else@x.example"}))
    assert decided(result, 0) == ("fyi", "user", "user_done")
    assert decided(result, 1) == ("fyi", "rules", "informational")
    assert letters(result) == {"m1": "a", "m2": "b"}


def test_a_new_rules_version_judges_again(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    box.run((msg("m1"),))
    monkeypatch.setattr(state, "RULES_VERSION", "next")
    result = box.run((msg("m1"),))
    assert result[2].judged == 2 and len(result[1]) == 1


def test_a_cached_quote_that_no_longer_matches_is_judged_again(box: Box) -> None:
    box.run((msg("m1"),))
    saved = box.file.read_text()
    assert ASK in saved
    box.file.write_text(saved.replace(ASK, "Wire it to me?"))
    assert box.run((msg("m1"),))[0][0].decision.evidence[0].quote == ASK


def test_counters_start_again_each_day_and_follow_the_clocks_own_zone(box: Box) -> None:
    box.run((msg("m1", TELL),))
    tomorrow = box.run((msg("m1", TELL),), now=NOW + timedelta(days=1))[2]
    assert (tomorrow.messages, tomorrow.judged, tomorrow.cleared) == (0, 0, 0)
    east = NOW.astimezone(timezone(timedelta(hours=9)))
    assert east.day == 16
    today = box.run((msg("m1", TELL),), now=east)[2]
    assert (today.day.day, today.messages) == (16, 1)


def test_activity_keeps_the_latest_while_counters_keep_all(box: Box) -> None:
    result = box.run(*[(msg(f"m{i:02}", TELL),) for i in range(40)])
    assert (len(result[1]), result[1][-1].letter, result[2].cleared) == (32, "an", 40)
    assert len(box.run(*[(msg(f"m{i:02}", TELL),) for i in range(40)])[1]) == 32


# Another backend


class Proposer:
    name: BackendName = "claude"

    def __init__(self, kind: Any = "fyi", quote: str = TELL, reason: str = "judged") -> None:
        self.kind, self.quote, self.reason = kind, quote, reason
        self.error: Exception | None = None
        self.calls = 0

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision:
        self.calls += 1
        if self.error is not None:
            raise self.error
        evidence = Evidence(
            "claude", conversation.messages[0].id, "body", 0, len(self.quote), self.quote
        )
        return Decision(self.kind, "user", self.reason, (evidence,), False, False)


def test_a_grounded_proposal_is_taken_under_claudes_name(box: Box) -> None:
    result = box.run((msg("m1", TELL),), backend=Proposer("decide"))
    assert decided(result) == ("decide", "claude", "judged")
    assert result[0][0].baseline.kind == "fyi" and result[3] == ()


def test_an_accepted_proposal_is_kept_and_not_asked_for_again(box: Box) -> None:
    backend = Proposer("decide")
    first = box.run((msg("m1", TELL),), backend=backend)
    assert box.run((msg("m1", TELL),), backend=backend) == first
    assert backend.calls == 1


def test_a_proposal_cannot_lift_suspicion(box: Box) -> None:
    group = (msg("m1", TELL, "o@paperwoks.example"),)
    decision = box.run(group, backend=Proposer("decide"))[0][0].decision
    assert decision.suspicious
    assert [e.rule for e in decision.evidence] == ["claude", "lookalike_domain"]


def test_a_direct_question_may_change_class_but_not_be_cleared(box: Box, tmp_path: Path) -> None:
    cleared = box.run((msg("m1"),), backend=Proposer("fyi", ASK))
    assert decided(cleared) == ("reply", "rules", "question")
    assert "may not clear" in cleared[3][0]
    moved = Box(tmp_path, "b").run((msg("m1"),), backend=Proposer("decide", ASK))
    assert decided(moved)[0] == "decide" and moved[0][0].decision.protected


@pytest.mark.parametrize(
    "backend",
    [
        Proposer(quote="The boxes exploded."),
        Proposer(quote=""),
        Proposer(kind="urgent"),
        Proposer(reason=""),
        Proposer(reason="x" * 201),
    ],
)
def test_an_invalid_proposal_leaves_the_rules_answer(box: Box, backend: Proposer) -> None:
    result = box.run((msg("m1", TELL),), backend=backend)
    assert decided(result) == ("fyi", "rules", "informational")
    assert "kept the rules' answer" in result[3][0] and result[2].judged == 0


@pytest.mark.parametrize(
    "error", [TimeoutError(), state.BackendError("over its limit"), KeyError()]
)
def test_a_failed_backend_leaves_the_rules_answer_and_is_tried_again(
    box: Box, error: Exception
) -> None:
    backend = Proposer("decide")
    backend.error = error
    failed = box.run((msg("m1", TELL),), backend=backend)
    assert decided(failed)[1] == "rules" and len(failed[3]) == 1
    again = box.run((msg("m1", TELL),), backend=backend)
    assert again[1] == failed[1] and backend.calls == 2
    backend.error = None
    assert decided(box.run((msg("m1", TELL),), backend=backend))[:2] == ("decide", "claude")


class Whole(Proposer):
    """One that says it saw everything."""

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision:
        d = super().judge(conversation, own=own)
        return Judged(d.kind, d.actor, d.reason, d.evidence, False, False, ())


def test_only_one_that_says_it_saw_everything_may_clear(box: Box, tmp_path: Path) -> None:
    group = (msg("m1", APPROVE),)
    silent = box.run(group, backend=Proposer("fyi", APPROVE))
    assert decided(silent)[:2] == ("decide", "rules") and state.PARTLY_SEEN in silent[3][0]
    whole = Box(tmp_path, "b").run(group, backend=Whole("fyi", APPROVE))
    assert decided(whole)[:2] == ("fyi", "claude") and whole[3] == ()


def test_an_old_clearing_on_part_does_not_agree_to_a_call_when_joined(box: Box) -> None:
    apart = ((msg("m1", APPROVE),), (msg("m2", APPROVE),))
    cleared = box.run(*apart, backend=Whole("fyi", APPROVE))
    assert [e.decision.actor for e in cleared[0]] == ["claude", "claude"]
    box.run(*apart, action=("done", "b"))
    saved = json.loads(box.file.read_bytes())
    del saved["threads"]["c1"]["cache"]["whole"]
    box.file.write_text(json.dumps(saved))
    joined = box.run((msg("m1", APPROVE), msg("m2", APPROVE)))
    assert decided(joined)[:2] == ("decide", "rules")
    assert "b joined a" in joined[3][0]


# Judgements while part of a conversation is away

BOTH = (msg("m1", TELL), msg("m2", TELL))
ONE = BOTH[:1]


def test_a_judgement_returns_with_the_message_that_could_not_be_read(box: Box) -> None:
    complete = box.run(BOTH, backend=Proposer("decide"))
    partial = box.run(ONE, incomplete=True)
    assert decided(partial) == ("fyi", "rules", "informational")
    box.run(ONE, incomplete=True)
    back = box.run(BOTH)
    assert back[0] == complete[0] and decided(back)[1] == "claude"
    assert [(a.actor, a.kind) for a in back[1]] == [
        ("claude", "decide"),
        ("rules", "fyi"),
        ("claude", "decide"),
    ]
    assert back[2].judged == partial[2].judged


def test_a_judgement_returns_with_a_message_missing_from_the_listing(box: Box) -> None:
    complete = box.run(BOTH, backend=Proposer("decide"))
    box.run(ONE)
    assert box.run(BOTH)[0] == complete[0]


def test_an_answer_about_the_part_does_not_replace_the_one_about_the_whole(box: Box) -> None:
    complete = box.run(BOTH, backend=Proposer("decide"))
    part = box.run(ONE, backend=Proposer("reply"), incomplete=True)
    assert decided(part)[0] == "reply"
    assert box.run(BOTH)[0] == complete[0]
    again = box.run(ONE, incomplete=True)
    assert decided(again)[1] == "rules"  # every message was there, so only its answer was left


def test_a_judgement_after_a_deletion_is_kept_through_a_partial_read_too(box: Box) -> None:
    box.run((*BOTH, msg("m3", TELL)), backend=Proposer("decide"))
    rest = box.run(BOTH, backend=Proposer("reply"))
    box.run(ONE, incomplete=True)
    assert box.run(BOTH)[0] == rest[0]


def test_a_kept_judgement_is_not_used_for_other_addresses_or_rules(box: Box) -> None:
    box.run(BOTH, backend=Proposer("decide"))
    box.run(ONE, incomplete=True)
    other = box.run(BOTH, own=frozenset({"else@x.example"}))
    assert decided(other)[1] == "rules"


def test_kept_judgements_are_few(box: Box) -> None:
    group = tuple(msg(f"m{i}", TELL) for i in range(8))
    for size in range(8, 0, -1):
        box.run(group[:size], backend=Proposer("decide"), incomplete=True)
    (thread,) = json.loads(box.file.read_bytes())["threads"].values()
    assert len(thread["kept"]) == state.MAX_KEPT


PARTS = tuple(msg(f"m{i}", TELL) for i in range(8))


@pytest.mark.parametrize("incomplete", [True, False])
def test_answers_on_parts_do_not_push_out_the_one_on_the_whole(box: Box, incomplete: bool) -> None:
    complete = box.run(PARTS, backend=Proposer("decide"))
    for size in range(7, 0, -1):
        box.run(PARTS[:size], backend=Proposer("reply"), incomplete=incomplete)
    (thread,) = json.loads(box.file.read_bytes())["threads"].values()
    assert len(thread["kept"]) == state.MAX_KEPT
    back = box.run(PARTS)
    assert back[0] == complete[0] and decided(back)[:2] == ("decide", "claude")


def test_after_a_deletion_the_whole_is_what_is_left(box: Box) -> None:
    box.run((*PARTS, msg("m9", TELL)), backend=Proposer("reply"))
    rest = box.run(PARTS, backend=Proposer("decide"))
    for size in range(7, 0, -1):
        box.run(PARTS[:size], backend=Proposer("reply"), incomplete=True)
    assert box.run(PARTS)[0] == rest[0]


def test_the_whole_is_the_latest_one_after_a_new_message(box: Box) -> None:
    box.run(PARTS[:7], backend=Proposer("reply"))
    complete = box.run(PARTS, backend=Proposer("decide"))
    # The old whole is only a part now, and looking at it again does not make it the whole.
    for size in (7, 6, 5, 4, 3, 2, 1):
        box.run(PARTS[:size], backend=Proposer("reply"), incomplete=True)
    assert box.run(PARTS)[0] == complete[0]


def crowd(box: Box) -> None:
    """More answers on parts than are kept, the newest on the smallest part."""
    for size in range(6, 0, -1):
        box.run(PARTS[:size], backend=Proposer("reply"), incomplete=True)


def test_the_whole_is_the_latest_one_after_several_deletions(box: Box) -> None:
    group = (*PARTS, msg("m9", TELL), msg("ma", TELL))
    for size in (10, 9, 8):
        box.run(group[:size], backend=Proposer("reply"))
    rest = box.run(PARTS[:7], backend=Proposer("decide"))
    crowd(box)
    assert box.run(PARTS[:7])[0] == rest[0]


def test_a_whole_that_has_become_a_part_gives_way_to_the_later_whole(box: Box) -> None:
    box.run((*PARTS[:7], msg("m9", TELL)), backend=Proposer("reply"))
    box.run(PARTS[:7], backend=Proposer("reply"))
    complete = box.run(PARTS, backend=Proposer("decide"))
    box.run(PARTS[:7], incomplete=True)  # m9 is deleted, and the eighth cannot be read
    crowd(box)
    assert box.run(PARTS)[0] == complete[0]


def test_an_answer_on_a_part_from_an_older_file_is_not_taken_for_the_whole(box: Box) -> None:
    complete = box.run(PARTS, backend=Proposer("decide"))
    box.run(PARTS[:7], backend=Proposer("reply"), incomplete=True)
    saved = json.loads(box.file.read_bytes())
    del saved["threads"]["c1"]["cache"]["away"]
    box.file.write_text(json.dumps(saved))
    crowd(box)
    assert box.run(PARTS)[0] == complete[0]


# The file


def test_state_inside_the_mailbox_is_refused_before_anything_is_made(box: Box) -> None:
    for home in (box.root, box.root / "state", box.root / "sub" / ".." / "deep"):
        box.home = home
        with pytest.raises(StateError, match="inside the mailbox"):
            box.run((msg("m1"),))
    assert list(box.root.iterdir()) == []


def test_state_reached_through_a_link_into_the_mailbox_is_refused(box: Box, tmp_path: Path) -> None:
    link = tmp_path / "link"
    if sys.platform == "win32":
        # Unlike a symlink, a junction needs no privilege.
        import _winapi

        _winapi.CreateJunction(str(box.root), str(link))
    else:
        link.symlink_to(box.root, target_is_directory=True)
    box.home = link / "state"
    with pytest.raises(StateError, match="inside the mailbox"):
        box.run((msg("m1"),))
    assert list(box.root.iterdir()) == []


def damage(tree: dict[str, Any], path: str, value: Any) -> None:
    *parents, last = path.split("/")
    for part in parents:
        tree = tree[part]
    tree[last] = value


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("version", 2),
        ("version", True),
        ("extra", 1),
        ("next_index", 2),
        ("judged", -1),
        ("day", "someday"),
        ("threads/c1/letter", "c"),
        ("threads/c1/letter", "A"),
        ("threads/c1/aliases", ["b"]),
        ("threads/c1/aliases", ["z"]),
        ("threads/c1/seen", []),
        ("threads/c1/seen", ["m2"]),
        ("threads/c1/seen", "m1"),
        ("threads/c1/override", {"action": "send", "at": "2026-01-15T16:00:00.000Z"}),
        ("threads/c1/override", {"action": "done", "at": "2026-01-15T16:00:00.000"}),
        ("threads/c1/cache/baseline/kind", "urgent"),
        ("threads/c1/cache/baseline/protected", 1),
        ("threads/c1/absent", {"m9": "no"}),
        ("threads/c1/kept", [1]),
        ("gaps", -1),
    ],
)
def test_inconsistent_state_is_refused_and_left_as_it_was(box: Box, path: str, value: Any) -> None:
    box.run((msg("m1"),), (msg("m2"),))
    tree = json.loads(box.file.read_bytes())
    damage(tree, path, value)
    box.file.write_text(json.dumps(tree))
    bad = box.file.read_bytes()
    with pytest.raises(StateError, match="move it to a backup") as error:
        box.run((msg("m1"),), (msg("m2"),))
    assert str(box.file) in str(error.value)
    assert box.file.read_bytes() == bad


@pytest.mark.parametrize(
    "bad",
    [b"", b"{", b"null", b"\xff", b"[" * 200_000, b" " * (state.MAX_STATE_BYTES + 1)],
    ids=["empty", "cut", "null", "not text", "deep", "too large"],
)
def test_unreadable_state_is_refused_and_left_as_it_was(box: Box, bad: bytes) -> None:
    box.run((msg("m1"),))
    box.file.write_bytes(bad)
    with pytest.raises(StateError, match="move it to a backup"):
        box.run((msg("m1"),))
    assert box.file.read_bytes() == bad


def test_moving_a_broken_file_away_starts_afresh(box: Box) -> None:
    box.run((msg("m1"),), (msg("m2"),), action=("done", "b"))
    box.file.write_bytes(b"{")
    box.file.rename(box.home / "backup")
    assert decided(box.run((msg("m2"),))) == ("reply", "rules", "question")


def test_state_that_would_grow_past_its_limit_is_not_saved(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    box.run((msg("m1"),))
    saved = box.file.read_bytes()
    monkeypatch.setattr(state, "MAX_STATE_BYTES", len(saved) + 10)
    with pytest.raises(StateError, match="limit"):
        box.run((msg("m1"),), (msg("m2"),))
    assert box.file.read_bytes() == saved


def test_a_failed_replace_leaves_the_last_state_and_no_litter(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    box.run((msg("m1"),))
    saved, names = box.file.read_bytes(), sorted(box.home.iterdir())

    def fail(*_: object) -> None:
        raise PermissionError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(StateError, match="could not save"):
            box.run((msg("m1"),), action=("done", "a"))
    assert box.file.read_bytes() == saved and sorted(box.home.iterdir()) == names
    assert decided(box.run((msg("m1"),)))[0] == "reply"


CHILD = """
import sys, time
from pathlib import Path
from inboxview import state
from inboxview.model import Message, Span
from inboxview.rules import RulesBackend
from datetime import datetime, timezone
root, home, job = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
if job == "hold":
    with state._lock(state._state_path(root, home).with_suffix(".lock")):
        print("held", flush=True)
        sys.stdin.read()
else:
    now = datetime(2026, 1, 15, 16, tzinfo=timezone.utc)
    for i in range(8):
        m = Message(f"{job}-{i}", f"h-{job}-{i}", (), (), None, "n@x.example", "", "", "", "n@x.example",
                    (), (), (), "Boxes", "", "", "", "Boxes arrived.", (Span(0, 14),))
        state.transact(root, home, ((m,),), own=frozenset(), backend=RulesBackend(), now=now,
                       action=None, incomplete=False)
"""


def child(box: Box, job: str) -> subprocess.Popen[str]:
    source = str(Path(state.__file__).parents[1])
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(box.root), str(box.home), job],
        env={**os.environ, "PYTHONPATH": source},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


def test_concurrent_writers_lose_nothing(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    writers = [child(box, f"w{i}") for i in range(3)]
    for writer in writers:
        writer.communicate(timeout=60)
    assert [w.returncode for w in writers] == [0, 0, 0]
    tree = json.loads(box.file.read_bytes())
    seen = [e.split()[0] for t in tree["threads"].values() for e in t["seen"]]
    assert sorted(seen) == sorted(f"w{w}-{i}" for w in range(3) for i in range(8))
    assert tree["next_index"] == 25


def test_a_held_lock_times_out_and_a_dead_holder_releases_it(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "LOCK_TIMEOUT", 0.2)
    holder = child(box, "hold")
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        started = time.monotonic()
        with pytest.raises(StateError, match="try again"):
            box.run((msg("m1"),))
        assert time.monotonic() - started < 2
    finally:
        holder.kill()
        holder.communicate(timeout=10)
    monkeypatch.setattr(state, "LOCK_TIMEOUT", 2.0)
    assert letters(box.run((msg("m1"),))) == {"m1": "a"}
