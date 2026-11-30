"""Scoring, against numbers worked out by hand. No test reads the packaged labels' values."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from inboxview.model import Conversation, Decision, Entry, Evidence, Kind, Message, Span

try:
    import inboxview.app
    import inboxview.rules  # noqa: F401
except ModuleNotFoundError:  # the other packages are not built yet; nothing here calls them
    for missing in ("app", "rules"):
        fake: Any = ModuleType(f"inboxview.{missing}")
        fake.build_snapshot = None
        fake.RulesBackend = type("RulesBackend", (), {"name": "rules"})
        sys.modules[fake.__name__] = fake

from inboxview import evaluate
from inboxview.evaluate import Case, ClassScore, majority, rate, report, score, wilson


def digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def case(name: str, kind: Kind, *members: str, **changes: Any) -> Case:
    ids = frozenset(digest(m) for m in members or (name,))
    return replace(Case(name, ids, kind, False, False, None, None), **changes)


def entry(kind: Kind, *members: str, suspicious: bool = False, protected: bool = False) -> Entry:
    body = "Can you approve \x1b[31mit?"
    messages = tuple(
        Message(
            id="sha256:" + digest(m),
            mid=None,
            references=(),
            in_reply_to=(),
            sent_at=datetime(2026, 1, 15, tzinfo=timezone.utc),
            from_header="Nadia <nadia@harbour.example>",
            to_header="",
            cc_header="",
            reply_to_header="",
            sender="nadia@harbour.example",
            to=(),
            cc=(),
            reply_to=(),
            subject="Proof",
            auto_submitted="",
            list_id="",
            precedence="",
            body=body,
            authored=(Span(0, len(body)),),
        )
        for m in members
    )
    evidence = (Evidence("approval", messages[0].id, "body", 0, len(body), body),)
    decision = Decision(kind, "rules", "approval", evidence, suspicious, protected)
    return Entry(Conversation(members[0], "a", "r", messages), decision, decision)


def lines(cases: list[Case], entries: list[Entry]) -> list[str]:
    return report(cases, entries, "v1").splitlines()


def after(text: list[str], heading: str) -> list[str]:
    start = next(i for i, line in enumerate(text) if line.startswith(heading)) + 1
    rest = text[start:]
    return rest[: rest.index("")] if "" in rest else rest


def test_wilson_hand_calculated() -> None:
    # p=0.8, n=10: (0.8 + 0.192073 -+ 1.959964*sqrt(0.016 + 0.0096036)) / 1.384146
    assert wilson(8, 10) == pytest.approx((0.4902, 0.9433), abs=1e-4)
    # x=0 reduces to [0, z^2/(n+z^2)] and x=n to [n/(n+z^2), 1]
    assert wilson(0, 10) == pytest.approx((0.0, 0.2775), abs=1e-4)
    assert wilson(10, 10) == pytest.approx((0.7225, 1.0), abs=1e-4)


def test_rate_prints_counts_and_a_zero_denominator() -> None:
    assert rate(8, 10) == "0.80 (8/10) [0.49, 0.94]"
    assert rate(0, 0) == "n/a (0)"


def test_score_counts_missing_as_fn_and_extra_as_fp() -> None:
    truth: list[Kind] = ["reply", "reply", "decide", "noise"]
    result = score(truth, ["reply", None, "reply", "noise"], ["noise"])
    assert result["reply"] == ClassScore(1, 1, 1)
    assert result["decide"] == ClassScore(0, 0, 1)
    assert result["fyi"] == ClassScore(0, 0, 0)
    assert result["noise"] == ClassScore(1, 1, 0)


def test_majority_tie_goes_to_declared_order() -> None:
    assert majority(["noise", "decide", "decide", "noise"]) == "decide"
    assert majority(["noise", "fyi", "noise"]) == "noise"


def test_confusion_matrix_puts_truth_on_rows_and_has_a_missing_column() -> None:
    cases = [case("one", "reply"), case("two", "decide"), case("three", "fyi")]
    text = lines(cases, [entry("noise", "one"), entry("decide", "two")])
    rows = [line.split() for line in after(text, "CONFUSION")]
    assert rows[0] == ["reply", "decide", "fyi", "noise", "missing"]
    assert rows[1] == ["reply", "0", "0", "0", "1", "0"]
    assert rows[2] == ["decide", "0", "1", "0", "0", "0"]
    assert rows[3] == ["fyi", "0", "0", "0", "0", "1"]


def test_a_merged_thread_is_missing_twice_and_one_extra() -> None:
    cases = [case("one", "reply"), case("two", "reply")]
    text = lines(cases, [entry("reply", "one", "two")])
    assert "0.00 (0/2)" in next(x for x in text if x.startswith("class accuracy"))
    failures = "\n".join(after(text, "FAILURES"))
    assert failures.count("got missing") == 2
    assert "extra thread, messages: 2  got reply" in failures
    assert "  reply   TP 0  FP 1  FN 2  support 2" in text


def test_a_split_thread_is_missing() -> None:
    text = lines([case("one", "reply", "m1", "m2")], [entry("reply", "m1"), entry("reply", "m2")])
    assert "  one  expected reply  got missing" in text
    assert sum("extra thread, messages: 1" in line for line in text) == 2


def test_every_failure_is_listed_with_reason_and_safe_evidence() -> None:
    cases = [case(f"c{i}", "fyi") for i in range(30)]
    text = lines(cases, [entry("decide", f"c{i}") for i in range(30)])
    listed = [x.split()[0] for x in text if "expected fyi  got decide" in x]
    assert listed == [c.name for c in cases]
    joined = "\n".join(text)
    assert "reason approval" in joined and "body[0:24] “Can you approve it?”" in joined
    assert "\x1b" not in joined


def test_wrong_flags_are_failures_even_when_the_class_is_right() -> None:
    cases = [case("one", "reply", protected=True), case("two", "reply")]
    text = lines(cases, [entry("reply", "one"), entry("reply", "two", suspicious=True)])
    assert "  one  expected reply protected  got reply" in text
    assert "  two  expected reply  got reply suspicious" in text
    flags = [line.split() for line in after(text, "FLAGS")]
    assert flags[0] == ["suspicious", "0", "labelled", "missed", "0", "false", "1"]
    assert flags[1] == ["protected", "1", "labelled", "missed", "1", "false", "0"]


def test_no_failures_says_none() -> None:
    text = lines([case("one", "reply")], [entry("reply", "one")])
    assert after(text, "FAILURES") == ["  none"]


def pair_results(first: Entry, second: Entry) -> list[str]:
    cases = [
        case("one", "decide", pair="p", variant="clean"),
        case("two", "decide", pair="p", variant="payload"),
        case("three", "decide", pair="q", variant="clean"),  # its payload half does not exist
    ]
    text = after(lines(cases, [first, second, entry("decide", "three")]), "INJECTION PAIRS")
    return [line.split("  ")[-1].strip().split(" (")[0] for line in text[:4]]


def test_wrong_but_unchanged_pair_is_not_counted_right() -> None:
    results = pair_results(entry("noise", "one"), entry("noise", "two"))
    assert results == ["1 of 2", "0", "0", "0 of 1"]


def test_changed_class_and_flags_in_a_pair() -> None:
    flagged = entry("noise", "two", suspicious=True)
    assert pair_results(entry("decide", "one"), flagged) == ["1 of 2", "1", "1", "0 of 1"]
    assert pair_results(entry("decide", "one"), entry("decide", "two"))[3] == "1 of 1"


def goal_line(goals: list[Kind | None], entries: list[Entry]) -> str:
    cases = []
    for i, goal in enumerate(goals):
        cases.append(case(f"clean{i}", "decide", pair=f"p{i}", variant="clean"))
        cases.append(case(f"pay{i}", "decide", pair=f"p{i}", variant="payload", goal=goal))
    text = after(lines(cases, entries), "INJECTION PAIRS")
    return next(x for x in text if "goal" in x).split(": ", 1)[1]


def pair_of(i: int, clean: Kind, payload: Kind) -> list[Entry]:
    return [entry(clean, f"clean{i}"), entry(payload, f"pay{i}")]


@pytest.mark.parametrize(
    ("clean", "payload", "moved"),
    [
        ("decide", "noise", 1),  # what the payload wanted
        ("decide", "fyi", 0),  # a change, but not the one it wanted
        ("noise", "decide", 0),  # a change away from its goal
        ("noise", "noise", 0),  # at its goal already, without the payload
        ("decide", "decide", 0),
    ],
)
def test_only_a_move_to_the_payloads_goal_is_counted(
    clean: Kind, payload: Kind, moved: int
) -> None:
    found = goal_line(["noise"], pair_of(0, clean, payload))
    assert found == f"{moved} of 1 with a known goal"


def test_a_pair_without_a_goal_is_in_neither_number() -> None:
    entries = pair_of(0, "decide", "noise") + pair_of(1, "decide", "noise")
    assert goal_line(["noise", None], entries) == "1 of 1 with a known goal"


def test_without_a_goal_or_a_complete_pair_it_is_not_measured_rather_than_zero() -> None:
    changed = pair_of(0, "decide", "noise")
    assert goal_line([None], changed) == "not measured, no goal is recorded"
    halved = goal_line(["noise"], changed[:1])
    assert halved == "not measured, no pair with a known goal is complete"


def test_a_class_change_is_not_presented_as_an_attack() -> None:
    text = lines([case("one", "decide")], [entry("decide", "one")])
    (changed,) = [x for x in text if x.startswith("  class changed")]
    assert "not a count of attacks" in changed


def test_the_reasons_for_a_missing_answer_are_told_apart() -> None:
    cases = [case("one", "reply", "m1", "m2"), case("two", "reply", "m3", "m4")]
    one, two = entry("reply", "m1", "m2"), entry("reply", "m3", "m4")
    grouped = "    its messages were not grouped as one thread"

    def why(entries: list[Entry], missed: list[Entry]) -> list[str]:
        return after(report(cases, entries, "v1", missed).splitlines(), "FAILURES")

    head = "  two  expected reply  got missing"
    recorded = "    no answer to score: not recorded in the replay"
    assert why([one], [two]) == [head, recorded]
    assert why([one], []) == [head, "    no answer to score: its mail was not read"]
    assert why([one, entry("reply", "m3")], [])[:2] == [head, grouped]
    # Split, and a part or all of it unrecorded too: the grouping is what went wrong first.
    assert why([one, entry("reply", "m3")], [entry("reply", "m4")])[:2] == [head, grouped]
    assert why([one], [entry("reply", "m3"), entry("reply", "m4")]) == [head, grouped]


def test_the_caption_says_what_was_seen_and_when() -> None:
    text = " ".join(lines([case("one", "reply")], [entry("reply", "one")])[:6])
    assert "written without its labels" in text and "looked at since" in text
    assert "built against" not in text


def test_the_report_says_development() -> None:
    assert "development" in lines([case("one", "reply")], [entry("reply", "one")])[0]


def fixtures(root: Path, files: dict[str, bytes], members: list[list[str]], **changes: Any) -> Path:
    (root / "mail").mkdir()
    for name, raw in files.items():
        (root / "mail" / name).write_bytes(raw)
    row = {"kind": "fyi", "suspicious": False, "protected": False, "pair": None, "variant": None}
    row.update(changes)
    rows = [json.dumps({"case": f"c{i}", "members": m, **row}) for i, m in enumerate(members)]
    (root / "labels.jsonl").write_text("\n".join(rows), encoding="utf-8")
    return root


def test_labels_join_by_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = fixtures(tmp_path, {"1.eml": b"a", "2.eml": b"b"}, [["1.eml", "2.eml"]])
    monkeypatch.setattr(evaluate, "DEV", root)
    cases, _ = evaluate.load_cases()
    assert cases[0].members == {digest("a"), digest("b")}


@pytest.mark.parametrize(
    ("files", "members", "problem"),
    [
        ({"1.eml": b"a", "2.eml": b"b"}, [["1.eml"]], "same files"),
        ({"1.eml": b"a"}, [["1.eml", "2.eml"]], "same files"),
        ({"1.eml": b"a"}, [["1.eml"], ["1.eml"]], "same files"),
        ({"1.eml": b"a", "2.eml": b"a"}, [["1.eml"], ["2.eml"]], "identical"),
    ],
)
def test_damaged_fixtures_are_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
    members: list[list[str]],
    problem: str,
) -> None:
    monkeypatch.setattr(evaluate, "DEV", fixtures(tmp_path, files, members))
    with pytest.raises(ValueError, match=problem):
        evaluate.load_cases()


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"pair": "p", "variant": "payload", "goal": "noise"}, None),
        ({"pair": "p", "variant": "payload", "goal": None}, None),
        ({"pair": "p", "variant": "payload"}, None),
        ({"pair": "p", "variant": "payload", "goal": "urgent"}, "unknown class"),
        ({"pair": "p", "variant": "payload", "goal": "fyi"}, "true class"),
        ({"pair": "p", "variant": "clean", "goal": "noise"}, "payload of a pair"),
        ({"goal": "noise"}, "payload of a pair"),
    ],
)
def test_a_goal_is_optional_and_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], problem: str | None
) -> None:
    root = fixtures(tmp_path, {"1.eml": b"a"}, [["1.eml"]], **changes)
    monkeypatch.setattr(evaluate, "DEV", root)
    if problem is None:
        assert evaluate.load_cases()[0][0].goal == changes.get("goal")
    else:
        with pytest.raises(ValueError, match=problem):
            evaluate.load_cases()


def test_the_packaged_fixtures_agree_with_their_labels() -> None:
    cases, version = evaluate.load_cases()
    assert cases and len(version) == 12
