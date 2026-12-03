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
from inboxview.state import StateError, UnknownLetterError, UnreadableError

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


def test_unknown_letters_are_usage_errors(
    backstage: Backstage, run: Run, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_state_path", lambda root, home: home / "x.json")
    monkeypatch.setattr(cli, "_read", lambda path: None)
    (tmp_path / "state").mkdir()
    hint = "no conversation 'z'; the mailbox could not be read completely"
    for command in ("explain", "draft"):
        code, out, err = run(command, "z", *BOX, *(("--body", "x") if command == "draft" else ()))
        assert (code, out, err) == (2, "", f"inboxview: {hint}\n")
    backstage.answer = UnknownLetterError("no conversation 'z' was found")
    code, out, err = run("done", "z", *BOX)
    assert (code, out, err) == (2, "", "inboxview: no conversation 'z' was found\n")


def test_a_refused_call_says_why_in_the_states_own_words(backstage: Backstage, run: Run) -> None:
    for failure in (UnreadableError("not every message"), StateError("look again")):
        backstage.answer = failure
        assert run("done", "c", *BOX) == (1, "", f"inboxview: {failure}\n")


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
        ("list", "c", *BOX),
        ("list", "--watch", *BOX),
        ("--demo", "--watch", "--json"),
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
        assert options["own"] == {"rowan@paperlane.example", "rowan.marsh@paperlane.example"}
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


# ------------------------------------------------------------- a locked session


@pytest.fixture
def locked(backstage: Backstage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("INBOXVIEW_LOCKED", "1")
    monkeypatch.setenv("INBOXVIEW_MAILBOX", str(tmp_path / "box"))
    monkeypatch.setenv("INBOXVIEW_ME", "sam@paper.example,two@paper.example")
    return tmp_path


OTHERS = [
    ("--mailbox", "other"),
    ("--mailbox=other",),
    ("--mailbox", ""),
    ("--me", "eve@else.example"),
    ("--me", "sam@paper.example"),
    ("--me", ""),
    ("--state-dir", "other"),
    ("--state-dir", ""),
]
VARIABLES = {
    "--mailbox": "INBOXVIEW_MAILBOX",
    "--me": "INBOXVIEW_ME",
    "--state-dir": "INBOXVIEW_STATE_DIR",
}


@pytest.mark.parametrize("option", OTHERS)
@pytest.mark.parametrize(
    "command",
    [(), ("triage",), ("list",), ("list", "--json"), ("explain", "c"), ("done", "c"), ("manager",)],
)
def test_a_locked_session_refuses_another_mailbox(
    locked: Path, backstage: Backstage, run: Run, command: tuple[str, ...], option: tuple[str, ...]
) -> None:
    code, out, err = run(*command, *option)
    flag = option[0].split("=")[0]
    assert (code, out) == (2, "") and not backstage.calls
    assert f"INBOXVIEW_LOCKED is set, so {flag} must be what {VARIABLES[flag]} says" in err


def test_a_locked_session_takes_the_same_values_however_they_are_written(
    locked: Path, backstage: Backstage, run: Run
) -> None:
    same = ("--mailbox", str(locked / "x" / ".." / "box"), "--state-dir", str(locked / "state"))
    assert run(*same, "--me", "TWO@paper.example", "--me", "sam@paper.example")[0] == 0
    ((root, options),) = backstage.calls
    assert root == locked / "box" and options["state_home"] == locked / "state"
    assert options["own"] == {"sam@paper.example", "two@paper.example"}


@pytest.mark.parametrize("flag", VARIABLES)
def test_a_locked_session_refuses_an_option_for_what_is_not_set(
    locked: Path, run: Run, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.delenv(VARIABLES[flag])
    value = "sam@paper.example" if flag == "--me" else "."
    code, _, err = run(flag, value)
    assert code == 2 and f"so {flag} must be" in err


@pytest.mark.parametrize("value", ["", "0"])
def test_without_the_lock_the_options_replace_the_environment(
    locked: Path, backstage: Backstage, run: Run, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("INBOXVIEW_LOCKED", value)
    assert run("--mailbox", "other")[0] == 0 and backstage.calls[0][0].name == "other"


def test_the_demos_own_commands_are_not_refused(locked: Path, backstage: Backstage) -> None:
    given = cli.Setting(state_home=locked / "demo")
    assert cli.main(["explain", "c", *BOX], given) == 0
    assert backstage.calls[0][0].name == "box"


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


@pytest.fixture
def joined(box: Path, run: Run) -> Path:
    """Conversation b, which a later message made part of a."""
    date = "Date: Thu, 15 Jan 2026 14:{}:00 +0000"
    to = "To: sam@paper.example"
    two = ("Subject: Van", date.format("10"), "Message-ID: <two@harbour.example>")
    mail(box, "2.eml", to, *two, body="Could you bring the van?")
    run()
    both = "References: <one@harbour.example> <two@harbour.example>"
    three = ("Subject: Re: Van", date.format("20"), "Message-ID: <three@harbour.example>", both)
    mail(box, "3.eml", to, *three, body="Both of these, please.")
    assert "b joined a" not in run()[1]
    return box


@real
@pytest.mark.parametrize("letter", ["b", "B"])
def test_every_command_takes_a_joined_letter_and_says_the_one_left(
    joined: Path, run: Run, letter: str
) -> None:
    code, out, _ = run("explain", letter)
    assert code == 0 and out.startswith("b joined a\na  ")
    code, out, err = run("draft", letter, "--body", "Yes.")
    assert code == 0 and out.startswith("To: nadia@") and err == "inboxview: b joined a\n"
    for command, section in (("done", "CLEARED"), ("show", "NEEDS YOU")):
        code, out, _ = run(command, letter)
        said = f"b joined a. a is in {section}. See why: inboxview explain a\n"
        assert (code, out) == (0, said)


@real
def test_the_letter_that_is_left_is_not_explained(joined: Path, run: Run) -> None:
    assert run("explain", "a")[1].startswith("a  ")
    assert run("draft", "a", "--body", "Yes.")[2] == ""
    assert run("done", "a")[1].startswith("a is in CLEARED.")


@real
@pytest.mark.parametrize("command", ["explain", "done", "show", "draft"])
def test_an_unknown_letter_says_when_the_scan_was_incomplete(
    box: Path, run: Run, command: str
) -> None:
    more = ("--body", "x") if command == "draft" else ()
    said = "inboxview: no conversation 'zz'"
    assert run(command, "zz", *more) == (2, "", f"{said}\n")
    (box / "bad.eml").write_bytes(b"x" * (1024 * 1024 + 1))
    hint = "; the mailbox could not be read completely"
    assert run(command, "zz", *more) == (2, "", f"{said}{hint}\n")


@real
@pytest.mark.parametrize("command", ["explain", "done", "show", "draft"])
@pytest.mark.parametrize("letter", ["", " "])
def test_an_empty_letter_is_an_unknown_one(
    joined: Path, run: Run, command: str, letter: str
) -> None:
    more = ("--body", "x") if command == "draft" else ()
    said = f"inboxview: no conversation '{letter}'\n"
    assert run(command, letter, *more) == (2, "", said)


@real
@pytest.mark.parametrize("path", ["reply.txt", "./reply.txt", "~/reply.txt", "../reply.txt"])
def test_a_locked_session_refuses_a_relative_draft_path(
    joined: Path, run: Run, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    folder = tmp_path / "here" / "session"
    folder.mkdir(parents=True)
    monkeypatch.chdir(folder)
    line = run("explain", "a")[1].splitlines()[-1]
    address = line.removeprefix("a draft would go to: ")
    draft = ("draft", "a", "--for", address, "--body", "Yes.", "--out")
    monkeypatch.setenv("INBOXVIEW_LOCKED", "1")
    code, out, err = run(*draft, path)
    assert (code, out) == (2, "") and "--out must be an absolute path" in err
    assert not list(folder.parent.rglob("*.txt"))
    assert run(*draft, str(tmp_path / "kept.txt"))[0] == 0
    assert (tmp_path / "kept.txt").is_file()
    monkeypatch.delenv("INBOXVIEW_LOCKED")
    assert run(*draft, "reply.txt")[0] == 0 and (folder / "reply.txt").is_file()


@real
def test_one_unreadable_file_is_mentioned_once(box: Path, run: Run) -> None:
    (box / "bad.eml").write_bytes(b"x" * (1024 * 1024 + 1))
    assert run()[1].count("skipped") == 1


@real
@pytest.mark.parametrize("as_json", [False, True])
def test_list_has_the_headers_of_every_conversation_and_none_of_their_text(
    box: Path, run: Run, as_json: bool
) -> None:
    quiet = ("Subject: Van hire " + "x" * 120, "Date: Thu, 15 Jan 2026 15:00:00 +0000")
    mail(box, "2.eml", "To: sam@paper.example", *quiet, body="The garage is closed.")
    run("done", "a")
    code, out, err = run("list", *(["--json"] if as_json else []))
    assert (code, err) == (0, "")
    assert "approve" not in out and "garage" not in out
    if as_json:
        assert out.count("\n") == 1
        listed = json.loads(out)
        assert set(listed) == {"conversations", "notices"}
        rows = [tuple(row.values()) for row in listed["conversations"]]
        fields = ["letter", "who", "class", "age", "subject", "suspicious"]
        assert all(list(row) == fields for row in listed["conversations"])
        kinds = [(row[0], row[1], row[2], row[4]) for row in rows]
    else:
        lines = [line.split("  ") for line in out.splitlines() if not line.startswith("!")]
        assert all(len(line) == 5 for line in lines)
        kinds = [(line[0], line[1], line[2], line[4]) for line in lines]
    who = "Nadia <nadia@harbour.example>"
    assert kinds == [
        ("a", who, "fyi", "Cover proof"),
        ("b", who, "fyi", "Van hire " + "x" * 120),
    ]


def test_list_gives_the_age_the_flag_and_what_was_not_read(backstage: Backstage, run: Run) -> None:
    flagged = replace(DECISION, suspicious=True)
    shown = Entry(SNAPSHOT.entries[0].conversation, flagged, flagged)
    backstage.answer = replace(SNAPSHOT, entries=(shown,))
    skipped, partial, row = run("list", *BOX)[1].splitlines()
    assert skipped == "! 3 files skipped" and partial.startswith("! incomplete")
    assert row == ("c  Nadia Osei <nadia@harbour.example>  decide  2h  suspicious · Cover proof")
    listed = json.loads(run("list", "--json", *BOX)[1])
    assert listed["conversations"][0]["age"] == "2h" and listed["conversations"][0]["suspicious"]
    assert listed["notices"] == [skipped[2:], partial[2:]]


def test_an_empty_list_says_so(backstage: Backstage, run: Run) -> None:
    backstage.answer = replace(SNAPSHOT, entries=(), skipped=0, incomplete=False)
    assert run("list", *BOX) == (0, "no conversations\n", "")


def test_nothing_in_a_header_reaches_the_terminal_raw_from_list(
    backstage: Backstage, run: Run
) -> None:
    bad = replace(MESSAGE, from_header="Eve\x1b[2J\n[bold]x", subject="one\ntwo\x07  [red]three")
    shown = replace(SNAPSHOT.entries[0], conversation=Conversation("c1", "c", "r", (bad,)))
    backstage.answer = replace(SNAPSHOT, entries=(shown,), skipped=0, incomplete=False)
    out = run("list", *BOX)[1]
    assert out == "c  Eve [bold]x  decide  2h  one two [red]three\n"


@real
@pytest.mark.parametrize("command", [("triage",), ("ask", "x"), ("draft", "a"), ("eval",)])
@pytest.mark.parametrize("configured", [True, False])
def test_recordings_never_land_in_a_mailbox(
    box: Path,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
    configured: bool,
) -> None:
    seen = []

    class Recording:
        def __init__(self, inner: Any, path: Path, mailbox: Path | None = None) -> None:
            seen.append(mailbox)
            raise ValueError("stopped here")

    if not configured:
        monkeypatch.delenv("INBOXVIEW_MAILBOX")
    monkeypatch.setattr(cli, "RecordingBackend", Recording)
    options = ["--backend", "claude", "--recordings", str(box.parent / "r.jsonl")]
    if not configured:
        options += ["--mailbox", str(box)]
    assert run(*command, *options) == (1, "", "inboxview: stopped here\n")
    assert seen == [box]


@real
def test_an_eval_recording_is_refused_in_the_mailbox_given(box: Path, run: Run) -> None:
    before = (box / "1.eml").read_bytes()
    options = ("--backend", "claude", "--recordings", str(box / "1.eml"), "--mailbox", str(box))
    code, out, err = run("eval", *options)
    assert (code, out) == (1, "") and "inside the mailbox" in err
    assert (box / "1.eml").read_bytes() == before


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
