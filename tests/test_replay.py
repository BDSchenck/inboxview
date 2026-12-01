"""Recorded answers: what is written down, what is found again, and how a miss is scored."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from inboxview import cli, replay
from inboxview.claude import ModelBackend, UsageLimit
from inboxview.demo import materialize_dev
from inboxview.mail import read_mailbox
from inboxview.model import BackendError
from inboxview.replay import (
    RecordingBackend,
    ReplayBackend,
    ReplayMiss,
    check_recordings,
    recording_key,
)

ANSWER = {"kind": "fyi", "quote": "boxes", "message": "m1"}


class Fake(ModelBackend):
    name = "claude"
    model = "claude-haiku-5-5"

    def __init__(self, answer: Any = None, stop_after: int | None = None) -> None:
        self.answer, self.stop_after, self.calls = answer, stop_after, 0

    def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
        self.calls += 1
        if self.stop_after is not None and self.calls > self.stop_after:
            raise UsageLimit("usage limit reached")
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return dict(self.answer)
        # A quote that is certain to be there: the first words of the first message with any.
        shown = json.loads(prompt)["messages"]
        message = next((m for m in shown if m["wrote"]), shown[0])
        quote = " ".join(message["wrote"].split(" … ")[0].split()[:3])
        return {"kind": "reply", "quote": quote, "message": message["id"]}


def test_a_recorded_answer_is_replayed(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    recording = RecordingBackend(Fake(ANSWER), path)
    assert (recording.name, recording.model) == ("claude", "claude-haiku-5-5")
    assert recording.raw("s", "{}", "prompt") == ANSWER
    played = ReplayBackend(path, "claude-haiku-5-5")
    assert played.name == "replay" and played.raw("s", "{}", "prompt") == ANSWER


def test_the_key_covers_the_model_the_system_prompt_the_schema_and_the_prompt(
    tmp_path: Path,
) -> None:
    path = tmp_path / "r.jsonl"
    RecordingBackend(Fake(ANSWER), path).raw("s", "{}", "p")
    for asked in (("S", "{}", "p"), ("s", "[]", "p"), ("s", "{}", "P")):
        with pytest.raises(ReplayMiss, match="no recorded answer"):
            ReplayBackend(path, "claude-haiku-5-5").raw(*asked)
    with pytest.raises(ReplayMiss):
        ReplayBackend(path, "claude-opus-5-5").raw("s", "{}", "p")
    # Framed, so that text cannot move from one part to the next and keep the key.
    assert recording_key("ab", "c", "", "") != recording_key("a", "bc", "", "")
    assert len(recording_key("m", "s", "{}", "p")) == 64


def test_only_the_key_and_the_answer_are_written(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    RecordingBackend(Fake(ANSWER), path).raw("system words", "schema words", "mail words")
    text = path.read_text(encoding="utf-8")
    assert "words" not in text and text.endswith("\n") and text.count("\n") == 1
    assert set(json.loads(text)) == {"key", "answer"}
    assert json.loads(text)["answer"] == ANSWER


def test_recordings_are_added_to_and_the_latest_wins(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    for kind in ("fyi", "noise"):
        RecordingBackend(Fake({**ANSWER, "kind": kind}), path).raw("s", "{}", "p")
    RecordingBackend(Fake(ANSWER), path).raw("s", "{}", "other")
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3
    assert ReplayBackend(path, "claude-haiku-5-5").raw("s", "{}", "p")["kind"] == "noise"


def test_a_failure_is_passed_on_and_not_recorded(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    for error in (BackendError("no"), UsageLimit("usage limit reached")):
        with pytest.raises(type(error)):
            RecordingBackend(Fake(error), path).raw("s", "{}", "p")
    assert not path.exists()


def test_an_answer_that_cannot_be_written_down_is_a_backend_error(tmp_path: Path) -> None:
    with pytest.raises(BackendError, match="recorded"):
        RecordingBackend(Fake(ANSWER), tmp_path / "absent" / "r.jsonl").raw("s", "{}", "p")


@pytest.mark.parametrize(
    "line",
    ["nonsense", "[]", "3", '{"key": 1, "answer": {}}', '{"key": "k"}', '{"key":"k","answer":[]}'],
)
def test_a_damaged_recording_is_refused_by_line(tmp_path: Path, line: str) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text('{"key": "k", "answer": {}}\n' + line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        ReplayBackend(path, "m")


def test_oversized_recordings_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(replay, "MAX_RECORDINGS", 10)
    path = tmp_path / "r.jsonl"
    path.write_text('{"key": "k", "answer": {}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="too large"):
        ReplayBackend(path, "m")


# What may be recorded to


def recorded(path: Path, *prompts: str) -> bytes:
    for prompt in prompts or ("p",):
        RecordingBackend(Fake(ANSWER), path).raw("s", "{}", prompt)
    return path.read_bytes()


def refused(path: Path, mailbox: Path | None = None) -> None:
    before = path.read_bytes() if path.is_file() else None
    fake = Fake(ANSWER)
    with pytest.raises(ValueError):
        check_recordings(path, mailbox)
    with pytest.raises(ValueError):
        RecordingBackend(fake, path, mailbox)
    assert fake.calls == 0
    assert (path.read_bytes() if path.is_file() else None) == before


HEX = "0" * 64


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "From: a@b.example\r\nSubject: Hi\r\n\r\nHello\r\n",
        "{}\n",
        "{",
        '{"key": "00',
        '{"key": "k", "answer": {}}\n',
        f'{{"key": "{HEX}", "answer": {{}}, "more": 1}}\n',
        f'{{"key": "{HEX}", "answer": 3}}\n',
        f'{{"key": "{HEX}", "answer": {{}}}}\nnot a row\n',
        f'{{"key": "{HEX}", "answer": {{}}}}\nnot a tail',
    ],
)
def test_a_file_that_is_not_a_recording_is_refused_untouched(tmp_path: Path, text: str) -> None:
    path = tmp_path / "other.txt"
    path.write_bytes(text.encode())
    refused(path)


ROW = f'{{"key": "{HEX}", "answer": {json.dumps(ANSWER)}}}'
EXPORT = ROW[:-1] + ', "model": "claude-haiku-5-5"}'


@pytest.mark.parametrize("earlier", ["", ROW + "\n"])
@pytest.mark.parametrize("ending", ["", "\n", "\r\n", " ", " \n\n", "\nnote", " note"])
@pytest.mark.parametrize(
    "document",
    [
        EXPORT,
        ROW[:-1] + ', "answer2": {}}',
        f'{{"key": "{HEX}", "answer": {{}}, "model": "m"}}',
        json.dumps(json.loads(EXPORT), indent=2),
        f"[{ROW}]",
        "{}",
        "3",
        '"text"',
    ],
)
def test_a_complete_document_that_is_not_a_row_is_refused_however_it_ends(
    tmp_path: Path, document: str, ending: str, earlier: str
) -> None:
    path = tmp_path / "export.json"
    path.write_bytes((earlier + document + ending).encode())
    refused(path)


@pytest.mark.parametrize("ending", ["", "\n"])
def test_a_document_put_there_after_the_check_is_not_written(tmp_path: Path, ending: str) -> None:
    path = tmp_path / "r.jsonl"
    backend = RecordingBackend(Fake(ANSWER), path)
    path.write_bytes((EXPORT + ending).encode())
    with pytest.raises(BackendError, match="recorded"):
        backend.raw("s", "{}", "p")
    assert path.read_bytes() == (EXPORT + ending).encode()


@pytest.mark.parametrize(
    "tail",
    [
        ROW[:-1] + ", ",
        ROW[:-1] + ', "model": "cl',
        ROW[:-2] + ", }",
        ROW + "x",
        ROW + ROW[:80],
        f'{{"key": "{HEX}", "answer": {{my own notes',
        f'{{"key": "{HEX}", "answer": {{"a":1',
        f'{{"key": "{HEX}", "answer": {{"a": tru3',
        f'{{"key": "{HEX}", "answer": {{"a": 01',
        f'{{"key": "{HEX}", "answer": {{"a": "café',
        f'{{"key": "{HEX}", "answer": {{"a": "\\x',
        f'{{"key": "{HEX}", "answer": {{"a": [1, ]',
        f'{{"key": "{HEX}", "answer": {{"a": [1}}',
    ],
)
@pytest.mark.parametrize("earlier", ["", ROW + "\n"])
def test_a_tail_the_recorder_could_not_have_begun_is_refused(
    tmp_path: Path, tail: str, earlier: str
) -> None:
    path = tmp_path / "other.txt"
    path.write_bytes((earlier + tail).encode())
    refused(path)
    with pytest.raises(ValueError, match="not a recorded answer"):
        ReplayBackend(path, "m")


def test_a_row_cut_anywhere_is_recovered(tmp_path: Path) -> None:
    answer: dict[str, Any] = {
        "": "",
        'q"\\': 'café \U0001f600 "x" \\ \n\t\x7f',
        "n": [0, -1, 10, 1.5, -0.25, 1e-07, 1e22, float("nan"), float("-inf"), float("inf")],
        "b": [True, False, None, [], {}, [[{}], {"k": []}]],
    }
    path = tmp_path / "r.jsonl"
    first = recorded(path, "a")
    RecordingBackend(Fake(answer), path).raw("s", "{}", "b")
    row = path.read_bytes()[len(first) : -1]
    for cut in range(1, len(row)):
        path.write_bytes(first + row[:cut])
        check_recordings(path, None)
        assert len(ReplayBackend(path, "m").answers) == 1
        # Alone in its file, a row is the recorder's only once its answer has begun.
        path.write_bytes(row[:cut])
        if cut >= len(replay._START):
            check_recordings(path, None)
        else:
            refused(path)


def test_a_folder_is_refused_and_a_new_file_or_a_recording_is_not(tmp_path: Path) -> None:
    refused(tmp_path)
    check_recordings(tmp_path / "new.jsonl", None)
    assert not (tmp_path / "new.jsonl").exists()
    recorded(tmp_path / "r.jsonl")
    check_recordings(tmp_path / "r.jsonl", tmp_path / "box")


def test_the_mailbox_is_refused_even_for_a_file_that_is_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = tmp_path / "box"
    (box / "cur").mkdir(parents=True)
    refused(box / "r.jsonl", box)
    refused(box / "cur" / "r.jsonl", box)
    # eval is given no mailbox, but knows the configured one.
    monkeypatch.setenv("INBOXVIEW_MAILBOX", str(box))
    refused(box / "r.jsonl")
    assert not list(box.rglob("*.jsonl"))


@pytest.mark.parametrize("valid", [False, True])
def test_a_hard_link_is_refused(tmp_path: Path, valid: bool) -> None:
    path, box = tmp_path / "r.jsonl", tmp_path / "box"
    box.mkdir()
    if valid:
        recorded(path)
    else:
        path.write_bytes(b"From: a@b.example\r\n\r\nHello\r\n")
    try:
        os.link(path, box / "1.eml")
    except OSError:
        pytest.skip("hard links are not allowed here")
    refused(path, box)


def test_a_file_that_changes_after_the_check_is_not_written(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    backend = RecordingBackend(Fake(ANSWER), path)
    path.write_bytes(b"somebody else's\n")
    with pytest.raises(BackendError, match="recorded"):
        backend.raw("s", "{}", "p")
    assert path.read_bytes() == b"somebody else's\n"


def test_recording_stops_at_the_size_a_reader_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "r.jsonl"
    before = recorded(path, "a", "b")
    monkeypatch.setattr(replay, "MAX_RECORDINGS", len(before) + 5)
    with pytest.raises(BackendError, match="recorded"):
        RecordingBackend(Fake(ANSWER), path).raw("s", "{}", "c")
    assert path.read_bytes() == before
    assert len(ReplayBackend(path, "m").answers) == 2
    monkeypatch.setattr(replay, "MAX_RECORDINGS", 5)
    refused(path)
    with pytest.raises(ValueError, match="too large"):
        check_recordings(path, None)
    with pytest.raises(BackendError, match="recorded"):
        RecordingBackend(Fake(ANSWER), tmp_path / "n.jsonl").raw("s", "{}", "c")
    assert not (tmp_path / "n.jsonl").exists()


def test_a_recording_may_be_exactly_as_long_as_a_reader_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "r.jsonl"
    monkeypatch.setattr(replay, "MAX_RECORDINGS", 2 * len(recorded(path, "a")))
    recorded(path, "b")
    assert len(ReplayBackend(path, "m").answers) == 2


@pytest.mark.parametrize("cut", [1, 5, 60, 100])
def test_a_partial_last_line_costs_only_itself(tmp_path: Path, cut: int) -> None:
    path = tmp_path / "r.jsonl"
    one = recorded(path, "a")
    two = recorded(path, "b")
    path.write_bytes(two[: len(one) + cut])
    assert len(ReplayBackend(path, "m").answers) == 1
    # The next recording takes its place and spoils nothing.
    assert recorded(path, "b") == two
    assert len(ReplayBackend(path, "m").answers) == 2


def test_a_last_line_without_its_newline_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_bytes(recorded(path, "a")[:-1])
    recorded(path, "b")
    assert len(ReplayBackend(path, "m").answers) == 2


def test_a_partial_line_alone_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    whole = recorded(path, "a")
    path.write_bytes(whole[:-5])
    assert recorded(path, "a") == whole


@pytest.mark.parametrize("earlier", [False, True])
def test_a_write_that_fails_half_way_leaves_what_was_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: bool
) -> None:
    path = tmp_path / "r.jsonl"
    before = recorded(path, "a") if earlier else None
    write, calls = os.write, []

    def failing(descriptor: int, data: Any) -> int:
        calls.append(1)
        if len(calls) > 1:
            raise OSError(28, "no space left")
        return write(descriptor, data[:20])

    backend = RecordingBackend(Fake(ANSWER), path)
    monkeypatch.setattr(os, "write", failing)
    with pytest.raises(BackendError, match="recorded"):
        backend.raw("s", "{}", "b")
    monkeypatch.undo()
    assert len(calls) == 2
    assert (path.read_bytes() if path.exists() else None) == before


# The command line, over the packaged development set


@pytest.mark.parametrize("name", ["1.eml", "new.jsonl"])
def test_eval_refuses_to_record_over_mail(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    box, mail = tmp_path / "box", b"From: a@b.example\r\n\r\nHello\r\n"
    box.mkdir()
    (box / "1.eml").write_bytes(mail)
    monkeypatch.setenv("INBOXVIEW_MAILBOX", str(box))
    fake = Fake()
    code, _, err = run(fake, "eval", "--backend", "claude", "--recordings", str(box / name))
    assert code == 1 and "inside the mailbox" in err and fake.calls == 0
    assert [(p.name, p.read_bytes()) for p in box.iterdir()] == [("1.eml", mail)]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    def call(fake: Any, *argv: str) -> tuple[int, str, str]:
        monkeypatch.setattr(cli, "ClaudeBackend", lambda model: fake or Fake(BackendError("no")))
        code = cli.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return call


def threads(tmp_path: Path) -> int:
    from inboxview.threads import group_messages

    materialize_dev(tmp_path / "dev")
    return len(group_messages(read_mailbox(tmp_path / "dev").messages))


def count(out: str, label: str) -> int:
    line = next(x for x in out.splitlines() if x.strip().startswith(label))
    return int(line.split(label)[1].split()[0])


def missing(out: str) -> int:
    matrix = out.split("CONFUSION")[1].split("PER CLASS")[0].splitlines()[2:6]
    return sum(int(row.split()[-1]) for row in matrix)


def test_eval_scores_claude_and_counts_calls_and_fallbacks(run: Any, tmp_path: Path) -> None:
    total = threads(tmp_path)
    code, out, _ = run(Fake(), "eval", "--backend", "claude")
    assert code == 0 and "BACKEND claude claude-haiku-5-5" in out
    assert count(out, "calls") == total and count(out, "replay misses") == 0
    kept = out.count("kept the rules' answer")
    assert count(out, "fallbacks") == kept and "development set" in out


def test_eval_with_a_failing_claude_scores_the_rules_and_says_so(run: Any, tmp_path: Path) -> None:
    total = threads(tmp_path)
    code, out, _ = run(Fake(BackendError("no")), "eval", "--backend", "claude")
    assert code == 0 and count(out, "fallbacks") == total == count(out, "calls")
    rules = run(None, "eval")[1]
    assert out.startswith(rules.rstrip("\n"))


def test_eval_stops_at_a_usage_limit_and_counts_the_rest_as_fallbacks(
    run: Any, tmp_path: Path
) -> None:
    total = threads(tmp_path)
    out = run(Fake(stop_after=3), "eval", "--backend", "claude")[1]
    assert count(out, "calls") == 4 and count(out, "fallbacks") >= total - 3
    assert "stopped: usage limit reached" in out
    top = " ".join(line.removeprefix("! ") for line in out.split("inboxview eval")[0].splitlines())
    assert f"claude stopped early: usage limit reached. The remaining {total - 3} of {total}" in top
    by_rules = count(out, "fallbacks")
    assert "were scored with the rules' answers" in top
    assert f"{total - by_rules} threads by claude, {by_rules} by the rules" in top
    assert f"({total - 3} not answered before the stop, {by_rules - total + 3} refused" in top


def test_a_mixed_result_is_split_by_who_answered(run: Any, tmp_path: Path) -> None:
    total = threads(tmp_path)

    class Mixed(Fake):
        def raw(self, system: str, schema: str, prompt: str) -> dict[str, Any]:
            answer = super().raw(system, schema, prompt)
            return {**answer, "quote": "words nobody wrote"} if self.calls == 2 else answer

    out = run(Mixed(stop_after=3), "eval", "--backend", "claude")[1]
    assert f"! 2 threads by claude, {total - 2} by the rules" in out
    assert f"({total - 3} not answered before the stop, 1 refused or failed)" in out
    assert "stopped early" not in run(Fake(), "eval", "--backend", "claude")[1]


def test_replaying_a_recorded_eval_gives_the_same_report(run: Any, tmp_path: Path) -> None:
    path = str(tmp_path / "r.jsonl")
    code, live, _ = run(Fake(), "eval", "--backend", "claude", "--recordings", path)
    assert code == 0
    code, played, _ = run(None, "eval", "--backend", "replay", "--recordings", path)
    assert code == 0 and count(played, "replay misses") == 0
    assert played.split("BACKEND")[0] == live.split("BACKEND")[0]
    assert count(played, "fallbacks") == count(live, "fallbacks")


def test_a_replay_miss_is_a_failure_and_not_a_fallback(run: Any, tmp_path: Path) -> None:
    total = threads(tmp_path)
    empty = tmp_path / "none.jsonl"
    empty.write_text("", encoding="utf-8")
    code, out, _ = run(None, "eval", "--backend", "replay", "--recordings", str(empty))
    assert code == 0 and count(out, "replay misses") == total and count(out, "fallbacks") == 0
    assert missing(out) == total and "0.00 (0/" in out.split("class accuracy")[1].splitlines()[0]
    assert out.count("got missing") == total
    assert out.count("    no answer to score: not recorded in the replay\n") == total
    assert "not grouped" not in out and "was not read" not in out


def test_one_miss_among_recorded_answers_fails_one_thread(run: Any, tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    run(Fake(), "eval", "--backend", "claude", "--recordings", str(path))
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[1:]), encoding="utf-8")
    out = run(None, "eval", "--backend", "replay", "--recordings", str(path))[1]
    assert (count(out, "replay misses"), missing(out)) == (1, 1)


def test_triage_shows_a_replay_miss_and_keeps_the_rules_answer(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = tmp_path.resolve() / "box"
    box.mkdir()
    (box / "1.eml").write_bytes(
        b"From: n@reed.example\r\nTo: sam@paper.example\r\nSubject: S\r\n\r\nBoxes came.\r\n"
    )
    monkeypatch.setenv("INBOXVIEW_STATE_DIR", str(tmp_path.resolve() / "state"))
    monkeypatch.setenv("INBOXVIEW_MAILBOX", str(box))
    monkeypatch.setenv("INBOXVIEW_ME", "sam@paper.example")
    monkeypatch.setenv("COLUMNS", "160")
    empty = tmp_path / "none.jsonl"
    empty.write_text("", encoding="utf-8")
    argv = ("triage", "--backend", "replay", "--recordings")
    code, out, _ = run(None, *argv, str(empty))
    assert code == 0 and "kept the rules' answer (replay: no recorded answer" in out
    # Recordings are never put among the mail.
    code, out, err = run(Fake(), *argv[:2], "claude", "--recordings", str(box / "r.jsonl"))
    assert code == 1 and "inside the mailbox" in err and not (box / "r.jsonl").exists()
