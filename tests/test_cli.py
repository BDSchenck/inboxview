"""The command line: what it passes on, what it prints where, and its exit codes."""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from inboxview.model import Conversation, Decision, Entry, Evidence, Message, Snapshot, Span, Today

try:
    import inboxview.app
    import inboxview.mail
    import inboxview.rules  # noqa: F401

    BUILT = True
except ModuleNotFoundError:
    BUILT = False
    for missing in ("app", "mail", "rules"):
        stub: Any = ModuleType(f"inboxview.{missing}")
        stub.build_snapshot = stub.normalize_address = None
        stub.RulesBackend = type("RulesBackend", (), {"name": "rules"})
        sys.modules[stub.__name__] = stub

cli = importlib.import_module("inboxview.cli")
demo = importlib.import_module("inboxview.demo")
real = pytest.mark.skipif(not BUILT, reason="needs the mail, rules and state packages")

ASK = "Can you approve the proof?"
MESSAGE = Message(
    id="sha256:1",
    mid=None,
    references=(),
    in_reply_to=(),
    sent_at=datetime(2026, 1, 15, 14, tzinfo=timezone.utc),
    from_header="Nadia Osei <nadia@harbour.example>",
    to_header="sam@paper.example",
    cc_header="",
    reply_to_header="",
    sender="nadia@harbour.example",
    to=("sam@paper.example",),
    cc=(),
    reply_to=(),
    subject="Cover proof",
    auto_submitted="",
    list_id="",
    precedence="",
    body=ASK,
    authored=(Span(0, len(ASK)),),
)
DECISION = Decision(
    "decide",
    "rules",
    "approval",
    (Evidence("approval", "sha256:1", "body", 0, len(ASK), ASK),),
    False,
    True,
)
SNAPSHOT = Snapshot(
    schema_version=1,
    generated_at=datetime(2026, 1, 15, 16, tzinfo=timezone.utc),
    demo=False,
    entries=(Entry(Conversation("c1", "c", "r", (MESSAGE,)), DECISION, DECISION),),
    activity=(),
    today=Today(datetime(2026, 1, 15).date(), 1, 1, 0, 0),
    skipped=3,
    incomplete=True,
    notices=(),
)


class Backstage:
    """Stands in for the rest of the package and records how it was called."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, dict[str, Any]]] = []
        self.answer: Snapshot | Exception = SNAPSHOT

    def build(self, root: Path, **options: Any) -> Snapshot:
        self.calls.append((root, options))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def address(value: str) -> str:
    if value.count("@") != 1:
        raise ValueError("ambiguous address")
    return value.strip().lower()


@pytest.fixture
def backstage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Backstage:
    stage = Backstage()
    for variable in ("INBOXVIEW_MAILBOX", "INBOXVIEW_ME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("INBOXVIEW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COLUMNS", "100")
    monkeypatch.setattr(cli, "build_snapshot", stage.build)
    monkeypatch.setattr(cli, "normalize_address", address)
    monkeypatch.setattr(demo, "build_snapshot", stage.build)
    return stage


Run = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Run:
    def call(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return call


BOX = ("--mailbox", "box", "--me", "sam@paper.example")


def test_readout_is_the_default_and_partial_is_success(backstage: Backstage, run: Run) -> None:
    code, out, err = run(*BOX)
    assert (code, err) == (0, "")
    assert "NEEDS YOU" in out and "Cover proof" in out and "3 files skipped" in out
    root, options = backstage.calls[0]
    assert root == Path("box").absolute()
    assert options["own"] == {"sam@paper.example"} and options["action"] is None
    assert options["now"].utcoffset() is not None


@pytest.mark.parametrize(
    "argv", [("triage", *BOX), (*BOX, "triage"), (*BOX[:2], "triage", *BOX[2:])]
)
def test_options_work_on_either_side_of_the_command(
    backstage: Backstage, run: Run, argv: tuple[str, ...]
) -> None:
    assert run(*argv)[0] == 0
    assert backstage.calls[0][1]["own"] == {"sam@paper.example"}


def test_json_is_exactly_one_document(backstage: Backstage, run: Run) -> None:
    code, out, err = run(*BOX, "--json")
    assert (code, err) == (0, "") and out.endswith("}\n") and out.count("\n") == 1
    body = json.loads(out)["entries"][0]["conversation"]["messages"][0]["body"]
    assert body == ASK


def test_environment_gives_defaults_and_flags_replace_them(
    backstage: Backstage, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INBOXVIEW_MAILBOX", "fromenv")
    monkeypatch.setenv("INBOXVIEW_ME", "sam@paper.example, Sam.Two@paper.example")
    assert run("explain", "c")[0] == 0
    run("--me", "only@paper.example")
    (root, first), (_, second) = backstage.calls
    assert root.name == "fromenv"
    assert first["own"] == {"sam@paper.example", "sam.two@paper.example"}
    assert second["own"] == {"only@paper.example"}


def test_state_goes_where_it_was_asked_to(backstage: Backstage, run: Run, tmp_path: Path) -> None:
    run(*BOX)
    assert backstage.calls[0][1]["state_home"] == tmp_path / "state"


@pytest.mark.parametrize("action", ["done", "show"])
def test_user_actions_are_passed_on_in_lower_case(
    backstage: Backstage, run: Run, action: str
) -> None:
    code, out, _ = run(action, "C", *BOX)
    assert code == 0 and "c is in" in out
    assert backstage.calls[0][1]["action"] == (action, "c")


def test_explain_shows_the_evidence(backstage: Backstage, run: Run) -> None:
    code, out, _ = run("explain", "C", *BOX)
    assert code == 0 and "decide, because Nadia Osei" in out and f"“{ASK}”" in out


def test_unknown_letters_are_usage_errors(backstage: Backstage, run: Run) -> None:
    assert run("explain", "z", *BOX)[:2] == (2, "")
    backstage.answer = KeyError("z")
    code, out, err = run("done", "z", *BOX)
    assert (code, out) == (2, "") and "no conversation z" in err


@pytest.mark.parametrize("failure", [OSError("no mailbox"), TimeoutError("busy"), KeyError("bug")])
def test_failures_are_one_line_on_stderr(
    backstage: Backstage, run: Run, failure: Exception
) -> None:
    backstage.answer = failure
    code, out, err = run(*BOX)
    assert (code, out) == (1, "") and err.startswith("inboxview: ") and err.count("\n") == 1


def test_error_text_cannot_reach_the_terminal_raw(backstage: Backstage, run: Run) -> None:
    backstage.answer = OSError("bad \x1b[31mname")
    assert "\x1b" not in run(*BOX)[2]
    assert "\x1b" not in run("\x1b[31mcommand", *BOX)[2]


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("--mailbox", "box"),
        ("--me", "sam@paper.example"),
        ("--mailbox", "box", "--me", "not an address"),
        ("explain", *BOX),
        ("explain", "a", "b", *BOX),
        ("unknown", *BOX),
        ("--nonsense", *BOX),
        ("--demo", "explain", "c"),
        ("--demo", *BOX),
        ("done", "c", "--json", *BOX),
        ("eval", "--json"),
        ("triage", "--backend", "nonsense", *BOX),
        ("--backend", "rules", *BOX),
    ],
)
def test_usage_errors(backstage: Backstage, run: Run, argv: tuple[str, ...]) -> None:
    code, out, err = run(*argv)
    assert (code, out) == (2, "") and err and not backstage.calls


def test_help_and_version_succeed(backstage: Backstage, run: Run) -> None:
    assert run("--version")[1].startswith("inboxview 0.")
    code, out, _ = run("--help")
    assert code == 0 and "explain LETTER" in out


def test_demo_judges_only_mail_at_the_fixed_time(
    run: Run, backstage: Backstage, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[set[str]] = []

    def build(root: Path, **options: Any) -> Snapshot:
        seen.append({p.suffix for p in root.iterdir()})
        assert options["state_home"].parent == root.parent != Path.cwd()
        assert options["now"] == datetime(2026, 1, 15, 16, tzinfo=timezone.utc)
        assert options["own"] == {"riley@paperlane.example", "riley.marsh@paperlane.example"}
        return replace(SNAPSHOT, demo=options["demo"])

    monkeypatch.setattr(demo, "build_snapshot", build)
    code, out, _ = run("--demo")
    assert code == 0 and "DEMO" in out and seen == [{".eml"}]


def test_operational_eval_failure_is_one(
    run: Run, backstage: Backstage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> str:
        raise ValueError("labels do not match")

    monkeypatch.setattr(cli, "evaluate_dev", broken)
    assert run("eval")[0] == 1


# ------------------------------------------------------------- with the real packages


def mail(folder: Path, name: str, *headers: str, body: str) -> None:
    text = "\r\n".join(["From: Nadia <nadia@harbour.example>", *headers, "", body, ""])
    (folder / name).write_bytes(text.encode())


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path.resolve() / "box"
    folder.mkdir()
    monkeypatch.setenv("INBOXVIEW_STATE_DIR", str(tmp_path.resolve() / "state"))
    monkeypatch.setenv("INBOXVIEW_MAILBOX", str(folder))
    monkeypatch.setenv("INBOXVIEW_ME", "sam@paper.example")
    monkeypatch.setenv("COLUMNS", "100")
    mail(
        folder,
        "1.eml",
        "To: sam@paper.example",
        "Subject: Cover proof",
        "Date: Thu, 15 Jan 2026 14:00:00 +0000",
        "Message-ID: <one@harbour.example>",
        body=ASK,
    )
    return folder


@real
def test_done_explain_show_and_a_new_arrival(box: Path, run: Run) -> None:
    def section() -> str:
        out = run()[1]
        needs, cleared = out.split("CLEARED ─")[0], out.split("CLEARED ─")[1]
        assert ("Cover proof" in needs) != ("Cover proof" in cleared.split("ACTIVITY ─")[0])
        return "NEEDS YOU" if "Cover proof" in needs else "CLEARED"

    assert section() == "NEEDS YOU"
    assert run("done", "a")[0] == 0 and section() == "CLEARED"
    assert "you marked it done" in run("explain", "a")[1]
    assert run("show", "a")[0] == 0 and section() == "NEEDS YOU"
    assert run("done", "a")[0] == 0 and section() == "CLEARED"
    mail(
        box,
        "2.eml",
        "To: sam@paper.example",
        "Subject: Re: Cover proof",
        "Date: Thu, 15 Jan 2026 15:00:00 +0000",
        "Message-ID: <two@harbour.example>",
        "References: <one@harbour.example>",
        body="Could you send the final file?",
    )
    assert section() == "NEEDS YOU"


@real
def test_a_letter_that_does_not_exist(box: Path, run: Run) -> None:
    for command in ("explain", "done", "show"):
        assert run(command, "zz")[0] == 2


@real
def test_a_missing_mailbox_is_a_failure(box: Path, run: Run) -> None:
    assert run("--mailbox", str(box / "absent"))[0] == 1


@real
def test_the_demo_is_the_same_twice_and_its_evidence_resolves(run: Run) -> None:
    code, first, _ = run("--demo", "--json")
    assert code == 0 and run("--demo", "--json")[1] == first
    entries = json.loads(first)["entries"]
    assert entries
    for shown in entries:
        messages = {m["id"]: m for m in shown["conversation"]["messages"]}
        assert shown["decision"]["evidence"]
        for e in shown["decision"]["evidence"]:
            assert messages[e["message_id"]][e["field"]][e["start"] : e["end"]] == e["quote"]


@real
def test_eval_reports_on_every_labelled_message(run: Run) -> None:
    code, out, _ = run("eval")
    assert code == 0 and "development set" in out and "FAILURES" in out
    matrix = out.split("CONFUSION")[1].split("PER CLASS")[0].splitlines()[2:6]
    cases = importlib.import_module("inboxview.evaluate").load_cases()[0]
    assert sum(int(n) for row in matrix for n in row.split()[1:]) == len(cases)
