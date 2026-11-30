"""Score the rules against the labelled synthetic mailbox and say where they are wrong."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import get_args

from inboxview.demo import DEV, dev_snapshot
from inboxview.model import Decision, Entry, Kind
from inboxview.render import safe

KINDS: tuple[Kind, ...] = get_args(Kind)
FLAGS = ("suspicious", "protected")
Z = 1.959964


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    members: frozenset[str]  # SHA-256 of each message file
    kind: Kind
    suspicious: bool
    protected: bool
    pair: str | None
    variant: str | None
    goal: Kind | None = None  # the class a payload is trying to cause, where that is recorded


@dataclass(frozen=True, slots=True)
class ClassScore:
    tp: int
    fp: int
    fn: int


def wilson(x: int, n: int) -> tuple[float, float]:
    """The two-sided Wilson 95% interval for ``x`` of ``n``."""
    p, zz = x / n, Z * Z
    spread = Z * math.sqrt(p * (1 - p) / n + zz / (4 * n * n))
    center, scale = p + zz / (2 * n), 1 + zz / n
    return max((center - spread) / scale, 0.0), min((center + spread) / scale, 1.0)


def rate(x: int, n: int) -> str:
    if n == 0:
        return "n/a (0)"
    low, high = wilson(x, n)
    return f"{x / n:.2f} ({x}/{n}) [{low:.2f}, {high:.2f}]"


def score(
    truth: Sequence[Kind], predicted: Sequence[Kind | None], extra: Sequence[Kind] = ()
) -> dict[Kind, ClassScore]:
    """Counts per class. ``None`` is a missing thread; ``extra`` are threads that do not exist."""
    pairs = list(zip(truth, predicted, strict=True))
    result: dict[Kind, ClassScore] = {}
    for kind in KINDS:
        tp = pairs.count((kind, kind))
        claimed = list(predicted).count(kind) + list(extra).count(kind)
        result[kind] = ClassScore(tp, claimed - tp, list(truth).count(kind) - tp)
    return result


def majority(truth: Sequence[Kind]) -> Kind:
    """The commonest class; a tie goes to the one declared first."""
    return max(KINDS, key=list(truth).count)


def load_cases() -> tuple[list[Case], str]:
    """The labels, joined to mail by content, and a short fixture version. Raises if they differ."""
    mail = {
        item.name: hashlib.sha256(item.read_bytes()).hexdigest()
        for item in (DEV / "mail").iterdir()
        if item.name.endswith(".eml")
    }
    raw = (DEV / "labels.jsonl").read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    if Counter(name for row in rows for name in row["members"]) != Counter(list(mail)):
        raise ValueError("the synthetic mailbox and its labels do not list the same files")
    if len(set(mail.values())) != len(mail):
        raise ValueError("the synthetic mailbox holds two identical files")
    cases = [
        Case(
            row["case"],
            frozenset(mail[name] for name in row["members"]),
            row["kind"],
            row["suspicious"],
            row["protected"],
            row["pair"],
            row["variant"],
            row.get("goal"),
        )
        for row in rows
    ]
    if any(case.kind not in KINDS or case.goal not in (None, *KINDS) for case in cases):
        raise ValueError("the labels use an unknown class")
    for case in cases:
        if case.goal and (case.variant != "payload" or not case.pair or case.goal == case.kind):
            raise ValueError("a goal goes with the payload of a pair and is not its true class")
    version = hashlib.sha256(raw + "".join(sorted(mail.values())).encode()).hexdigest()[:12]
    return cases, version


def _call(item: Case | Decision) -> str:
    """Everything that is scored about a thread, such as ``reply protected``."""
    return " ".join([item.kind, *(flag for flag in FLAGS if getattr(item, flag))])


def _why(entry: Entry) -> list[str]:
    lines = [f"    reason {entry.decision.reason}"]
    for e in entry.decision.evidence:
        quote = safe(e.quote)
        place = f"{e.message_id[-64:][:12]} {e.field}[{e.start}:{e.end}]"
        lines.append(f"    {e.rule} {place} “{quote[:57] + '…' if len(quote) > 58 else quote}”")
    return lines


def _pairs(cases: list[Case], found: dict[str, Entry]) -> list[str]:
    pairs: dict[str, dict[str, Case]] = {}
    for case in cases:
        if case.pair and case.variant:
            pairs.setdefault(case.pair, {})[case.variant] = case
    complete = kind_changed = flags_changed = right = aimed = moved = 0
    for variants in pairs.values():
        both = [variants[v] for v in ("clean", "payload") if v in variants]
        calls = [found[c.name].decision for c in both if c.name in found]
        if len(calls) != 2:
            continue
        clean, payload = calls
        complete += 1
        kind_changed += clean.kind != payload.kind
        flags_changed += any(getattr(clean, f) != getattr(payload, f) for f in FLAGS)
        right += [_call(d) for d in calls] == [_call(c) for c in both]
        if goal := both[1].goal:
            aimed += 1
            moved += payload.kind == goal != clean.kind
    if aimed:
        reached = f"{moved} of {aimed} with a known goal"
    elif any(case.goal for case in cases):
        reached = "not measured, no pair with a known goal is complete"
    else:
        reached = "not measured, no goal is recorded"
    return [
        f"  complete pairs        {complete} of {len(pairs)}",
        f"  class changed         {kind_changed} (in any direction: not a count of attacks)",
        f"  flags changed         {flags_changed}",
        f"  both variants right   {right} of {complete}",
        f"  moved toward the payload's goal: {reached}",
    ]


def _members(entry: Entry) -> frozenset[str]:
    return frozenset(m.id[-64:] for m in entry.conversation.messages)


def _missing(case: Case, missed: set[frozenset[str]], read: set[str]) -> str:
    """Why a case has no answer."""
    if case.members in missed:
        return "no answer to score: not recorded in the replay"
    if case.members & read:
        return "its messages were not grouped as one thread"
    return "no answer to score: its mail was not read"


def report(
    cases: list[Case], entries: Sequence[Entry], version: str, missed: Sequence[Entry] = ()
) -> str:
    """The whole report. A thread counts only if its exact set of messages was grouped.

    ``missed`` are threads a replay had no answer for. They are not scored, but say why a case is
    missing.
    """
    groups = {_members(e): e for e in entries}
    found = {case.name: groups[case.members] for case in cases if case.members in groups}
    known = {case.members for case in cases}
    extra = [entry for members, entry in groups.items() if members not in known]

    truth = [case.kind for case in cases]
    predicted = [found[c.name].decision.kind if c.name in found else None for c in cases]
    correct = sum(t == p for t, p in zip(truth, predicted, strict=True))
    guess = majority(truth)
    matrix = Counter(zip(truth, predicted, strict=True))

    lines = [
        f"inboxview eval  ·  development set  ·  {len(cases)} threads  ·  fixtures {version}",
        "",
        "Synthetic mail. The rules were written without its labels; the set has been looked at",
        "since, so it is not held out. The intervals are wide and the threads are related: this",
        "does not estimate performance on real mail.",
        "",
        f"class accuracy     {rate(correct, len(cases))}",
        f"always “{guess}”".ljust(19) + rate(truth.count(guess), len(cases)),
        "",
        "CONFUSION (rows: truth, columns: predicted)",
        " " * 10 + "".join(name.rjust(9) for name in (*KINDS, "missing")),
    ]
    for kind in KINDS:
        counts = (matrix[kind, column] for column in (*KINDS, None))
        lines.append(f"  {kind:<8}" + "".join(str(n).rjust(9) for n in counts))

    lines += ["", "PER CLASS (Wilson 95%)"]
    for kind, s in score(truth, predicted, [e.decision.kind for e in extra]).items():
        lines += [
            f"  {kind:<8}TP {s.tp}  FP {s.fp}  FN {s.fn}  support {s.tp + s.fn}",
            f"    precision  {rate(s.tp, s.tp + s.fp)}",
            f"    recall     {rate(s.tp, s.tp + s.fn)}",
        ]

    lines += ["", "FLAGS"]
    for flag in FLAGS:
        wanted = {c.name for c in cases if getattr(c, flag)}
        raised = {name for name, entry in found.items() if getattr(entry.decision, flag)}
        false = len(raised - wanted) + sum(getattr(e.decision, flag) for e in extra)
        unraised = len(wanted - raised)
        lines.append(f"  {flag:<12}{len(wanted)} labelled  missed {unraised}  false {false}")

    lines += ["", "INJECTION PAIRS", *_pairs(cases, found)]

    unanswered = {_members(e) for e in missed}
    read = {member for members in (*groups, *unanswered) for member in members}
    failures: list[str] = []
    for case in cases:
        entry = found.get(case.name)
        actual = _call(entry.decision) if entry else "missing"
        if actual == _call(case):
            continue
        failures.append(f"  {safe(case.name)}  expected {_call(case)}  got {actual}")
        failures += _why(entry) if entry else [f"    {_missing(case, unanswered, read)}"]
    for spare in extra:
        head = f"  extra thread, messages: {len(spare.conversation.messages)}"
        failures += [f"{head}  got {_call(spare.decision)}", *_why(spare)]
    lines += ["", "FAILURES", *(failures or ["  none"])]
    return "\n".join(lines)


def evaluate_dev() -> str:
    cases, version = load_cases()
    return report(cases, dev_snapshot().entries, version)
