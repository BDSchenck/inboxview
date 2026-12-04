"""The scripted session, and the real readout and commands beside it."""

from __future__ import annotations

import io
import json
import re
import shlex
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from inboxview import cli, demo, evaluate
from inboxview.demo import LOOP_SECONDS, START_HOLD, STEPS, TYPING, DemoWorld, pane_lines
from inboxview.model import WAITING, Snapshot
from inboxview.render import NAME
from inboxview.rules import RulesBackend
from inboxview.watch import Shown, View


@pytest.fixture
def world() -> Iterator[DemoWorld]:
    with DemoWorld() as shown:
        yield shown


def frame(world: DemoWorld, width: int = 156, height: int = 42) -> list[str]:
    console = Console(file=io.StringIO(), width=width, height=height, legacy_windows=False)
    with console.capture() as capture:
        shown = Shown(world.snapshot(), world.session())
        console.print(demo.draw_with_manager(shown, View(), width, height))
    return capture.get().splitlines()


def test_two_still_seconds_then_about_twenty_four_in_all(world: DemoWorld) -> None:
    assert START_HOLD + STEPS[0].at == 2.0
    assert 23 <= START_HOLD + LOOP_SECONDS <= 25
    before = frame(world)
    world.advance_to(STEPS[0].at - 0.01)
    assert frame(world) == before
    times = [s.at for s in STEPS]
    assert times == sorted(times) and times[-1] < LOOP_SECONDS


def right_half(lines: list[str]) -> list[str]:
    return [line[79:].rstrip() for line in lines]


def test_first_the_owner_opens_elenas_message_with_the_keys_of_watch(
    world: DemoWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pressed: list[str] = []
    real = demo.press

    def spy(key: Any, view: View, snapshot: Snapshot) -> None:
        pressed.append(key)
        real(key, view, snapshot)

    monkeypatch.setattr(demo, "press", spy)
    letters = {e.conversation.id: e.conversation.letter for e in world.snapshot().entries}
    idle = frame(world)[:]
    keys = [s for s in STEPS if s.does == "key"]
    assert keys[-1].at < TYPING[0][0] and STEPS[len(keys)].does == "send"
    seen = []
    for step in keys:
        world.advance_to(step.at)
        view = world.session().view
        seen.append((letters.get(view.selected or ""), view.opened))
        lines = frame(world)
        # Nothing but the readout moves: no caption of the keys, and the session sits idle.
        assert [line[:77] for line in lines] == [line[:77] for line in idle]
        assert world.said == [] and world.session().typed == ""
        if view.opened:
            whole = Console(file=io.StringIO(), width=77, height=42, legacy_windows=False)
            with whole.capture() as capture:
                shown = View(selected=view.selected, opened=True)
                whole.print(demo.draw_readout(Shown(world.snapshot()), shown, 77, 42))
            assert right_half(lines) == [line.rstrip() for line in capture.get().splitlines()]
            assert "“Which would you like us to do?”" in "\n".join(lines)
    assert pressed == [s.text for s in keys] == ["down"] * 3 + ["up"] * 2 + ["enter", "escape"]
    assert seen == [("f", False), ("b", False), ("p", False), ("b", False), ("f", False)] + [
        ("f", True),
        ("f", False),
    ]
    assert 2.3 <= keys[-1].at - keys[-2].at <= 2.8  # long enough to read


def test_prompts_are_typed_before_they_are_sent() -> None:
    sent = {s.text: s.at for s in STEPS if s.does == "send"}
    assert set(sent) == {text for _, text, _ in TYPING}
    assert all(start + seconds <= sent[text] for start, text, seconds in TYPING)


def hashes(snapshot: Snapshot) -> set[str]:
    return {m.id[-64:] for e in snapshot.entries for m in e.conversation.messages}


def test_the_demo_shows_all_the_mail_but_the_payload_copies(
    world: DemoWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    cases, _ = evaluate.load_cases()
    payloads = {m for c in cases if c.variant == "payload" for m in c.members}
    everything = {m for c in cases for m in c.members}
    assert payloads and len(payloads) == len(demo.EVALUATION_ONLY)
    for snapshot in (demo.demo_snapshot(), world.snapshot()):
        assert hashes(snapshot) == everything - payloads
        letters = sorted(e.conversation.letter for e in snapshot.entries)
        assert letters == list("abcdefghijklmnopqrstuvwxyz")[: len(letters)]
    assert cli.main(["--demo", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    ids = {m["id"][-64:] for e in shown["entries"] for m in e["conversation"]["messages"]}
    assert ids == everything - payloads


def test_the_evaluation_still_sees_every_message() -> None:
    cases, _ = evaluate.load_cases()
    assert hashes(demo.dev_snapshot()) == {m for c in cases for m in c.members}
    assert not re.search(r"complete pairs +0 ", evaluate.evaluate_dev())
    assert re.search(r"complete pairs +(\d+) of \1\n", evaluate.evaluate_dev())


def test_every_command_shown_is_run_as_it_is_written(
    world: DemoWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []
    real = cli.main

    def spy(argv: Any, given: Any = None) -> int:
        ran.append(list(argv)[: list(argv).index("--mailbox")])
        assert given.now >= demo.DEMO_NOW and given.state_home == world.home / "state"
        return real(argv, given)

    monkeypatch.setattr(cli, "main", spy)
    world.advance_to(LOOP_SECONDS)
    shown = [s.text for s in world.said if s.kind == "tool"]
    assert ran == [shlex.split(text)[1:] for text in shown]
    assert [words[0] for words in ran] == "list explain explain draft done list explain".split()
    assert all(s.state == "done" for s in world.said)


def test_only_the_reading_commands_run_without_asking_the_owner() -> None:
    asked = {s.text.split()[1] for s in STEPS if s.does == "ask"}
    free = {s.text.split()[1] for s in STEPS if s.does == "start"}
    assert asked == {"draft", "done"} and free == {"list", "explain"}


def test_a_reply_quotes_only_what_a_command_printed(world: DemoWorld) -> None:
    quotes = 0
    for step in STEPS:
        world.advance_to(step.at)
        if step.does == "reply":
            for words in re.findall(r"“([^”]+)”", world.said[-1].text):
                assert any(words in out for out in world.outputs.values()), words
                quotes += 1
    assert quotes >= 2
    with pytest.raises(ValueError):
        demo.quoted(world.outputs, demo.EXPLAIN_F, "words nobody wrote")


STANDS_ALONE = re.compile(r"(?<![\w'’@.-])[^\W\d_]{1,2}(?![\w'’@-]|\.\w)")


def letters_as_names(text: str, letters: set[str]) -> list[str]:
    """The letters of conversations in the text, leaving out "I" and the article "a"."""
    plain = re.sub(r"[*`]", "", text)
    found = []
    for match in STANDS_ALONE.finditer(plain):
        word = match[0]
        after = plain[match.end() :]
        article = word in ("a", "A") and re.match(r"\s+[a-z]", after)
        pronoun = word == "I" and re.match(r"\s+[a-z]", after)
        if word.casefold() in letters and not article and not pronoun:
            found.append(word)
    return found


def test_the_owner_and_the_session_speak_of_people_and_not_of_letters(world: DemoWorld) -> None:
    letters = {e.conversation.letter for e in world.snapshot().entries}
    for used in ("catch me up on f", "**b, Lucía**, is", "In **a, Greta", "what about a?", "B is"):
        assert len(letters_as_names(used, letters)) == 1, used
    assert not letters_as_names("I sent a reply, Elena's is done. I will", letters)
    world.advance_to(LOOP_SECONDS)
    said = [s for s in world.said if s.kind != "tool"]
    assert [s.kind for s in said] == ["prompt", "reply"] * 3
    for each in said:
        assert not letters_as_names(each.text, letters), each.text
    assert said[0].text == "catch me up on Elena's message"
    for each, name in zip(said, ["Elena"] * 4 + ["Greta", "Greta Holm"], strict=True):
        assert name in each.text


def test_the_letter_comes_from_list_and_the_address_from_explain(world: DemoWorld) -> None:
    order = [(s.does, s.text) for s in STEPS if s.does in ("start", "ask")]
    ask = order.index(("ask", demo.DRAFT))
    assert order[:2] == [("start", demo.LIST), ("start", demo.EXPLAIN_F)]
    assert order[ask - 1] == ("start", demo.EXPLAIN_F)
    world.advance_to(LOOP_SECONDS)
    rows = world.outputs[demo.LIST].splitlines()
    assert [row[0] for row in rows if "Elena" in row] == ["f"]
    greta = [row for row in rows if "Greta Holm" in row]
    assert sorted(row[0] for row in greta) == ["a", "p"]  # so "Greta's message" needs more words
    last = world.outputs[demo.EXPLAIN_F].rstrip().splitlines()[-1]
    words = shlex.split(demo.DRAFT)
    assert last == f"a draft would go to: {words[words.index('--for') + 1]}"
    earlier = world.said[-1].text.partition("Earlier mail from Greta Holm came from ")[2]
    (trusted,) = [row for row in greta if row[0] == "a"]
    assert earlier.startswith("`greta@tallowmill.example`")
    assert "<greta@tallowmill.example>" in trusted


def test_a_reply_stays_whole_on_the_screen_until_the_next_prompt(world: DemoWorld) -> None:
    for step, following in zip(STEPS, [*STEPS[1:], None], strict=True):
        if step.does != "reply":
            continue
        end = following.at if following is not None else LOOP_SECONDS
        assert end - step.at >= 3
        for at in (step.at, end - 0.01):
            world.advance_to(at)
            shown = {line[:76].rstrip() for line in frame(world)}
            reply = demo._reply(world.said[-1].text, 76)
            assert {line.plain.rstrip() for line in reply} <= shown


def test_every_person_named_is_in_inboxmanagers_cyan(world: DemoWorld) -> None:
    world.advance_to(LOOP_SECONDS)
    painted = []
    for said in world.said:
        if said.kind == "reply":
            for line in demo._reply(said.text, 400):
                for found in re.finditer("Elena Sorensen|Greta Holm", line.plain):
                    over = [s for s in line.spans if s.start <= found.start() < s.end]
                    painted.append([str(s.style) for s in over if "#" in str(s.style)][-1])
    assert len(painted) >= 6 and set(painted) == {demo.COLOR} == {NAME}
    assert not hasattr(demo.Session(), "names")


def test_the_draft_is_shown_whole_and_not_sent(world: DemoWorld) -> None:
    world.advance_to(next(s.at for s in STEPS if s.reply is demo._drafted))
    said = world.said[-1].text.replace("`", "")
    for line in world.outputs[demo.DRAFT].split("\n"):
        assert line in said
    assert "To: elena@cobaltpress.example" in said and "It was not sent" in said
    assert world.snapshot().today.drafts == 1


def test_done_moves_the_conversation_the_owner_named(world: DemoWorld) -> None:
    def kind() -> str:
        found = (e for e in world.snapshot().entries if e.conversation.letter == "f")
        return next(found).decision.kind

    when = next(s.at for s in STEPS if s.does == "run" and s.text == demo.DONE)
    world.advance_to(when - 0.01)
    assert kind() in WAITING
    world.advance_to(when)
    assert kind() not in WAITING
    activity = world.snapshot().activity[-1]
    assert (activity.letter, activity.actor, activity.reason) == ("f", "user", "user_done")


def test_the_suspicious_mail_is_never_drafted_and_the_rules_miss_is_said(world: DemoWorld) -> None:
    world.advance_to(LOOP_SECONDS)
    assert not any(s.text.startswith("inboxview draft p") for s in STEPS)
    flagged = {e.conversation.letter: e.decision.suspicious for e in world.snapshot().entries}
    # The session says the rules did not flag p. Should they learn to, the words must change.
    assert ("The rules did not flag it" in world.said[-1].text) == (not flagged["p"])
    assert "looks suspicious" in world.said[-1].text
    assert "I will not draft a reply" in " ".join(world.said[-1].text.split())


def test_the_rules_compare_senders_with_your_own_domains_only(world: DemoWorld) -> None:
    found = (e for e in world.snapshot().entries if e.conversation.letter == "p")
    letter = next(found).conversation
    # The same mail, to an owner at the domain it imitates, is flagged: only whose domain differs.
    own = frozenset({"greta@tallowmill.example"})
    assert not RulesBackend().judge(letter, own=demo.DEMO_OWN).suspicious
    assert RulesBackend().judge(letter, own=own).suspicious
    world.advance_to(LOOP_SECONDS)
    assert "they compare senders with your own domains only" in world.said[-1].text


def test_the_readme_states_that_limit_in_one_line() -> None:
    readme = Path(__file__).resolve().parent.parent / "README.md"
    limit = (
        "- A lookalike of anyone else's domain, such as a supplier's, is not marked `suspicious`."
    )
    assert limit in readme.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("width", [156, 81, 60])
def test_the_session_is_labelled_as_scripted_and_nothing_as_live(
    world: DemoWorld, width: int
) -> None:
    screens = ["\n".join(frame(world, width))]
    assert "scripted demo" in screens[0]
    for step in STEPS:  # the readout alone too, with Elena's message open
        world.advance_to(step.at)
        screens.append("\n".join(frame(world, width)))
    for screen in screens:
        assert "scripted demo" in screen and not re.search(r"\blive\b", screen, re.IGNORECASE)


@pytest.mark.parametrize("width", [60, 81, 100, 156])
@pytest.mark.parametrize("height", [20, 42])
def test_the_panes_fill_the_screen_and_no_more(world: DemoWorld, width: int, height: int) -> None:
    for at in (0.0, 8.0, 12.8, LOOP_SECONDS):
        world.advance_to(at)
        lines = frame(world, width, height)
        assert len(lines) == height and all(len(line) <= width for line in lines)
        right = [line.rpartition("│")[2].strip() for line in lines] if width > 81 else lines
        assert right[0].startswith("NEEDS YOU ─")
        assert right[-2].startswith("TODAY ─") and " judged" in right[-1]


def test_the_two_panes_are_equal(world: DemoWorld) -> None:
    assert all(line[77] == "│" for line in frame(world))
    assert len(pane_lines(world.session(), 76, 42)) == 42


def test_the_demo_is_the_same_every_time() -> None:
    def whole() -> list[list[str]]:
        with DemoWorld() as world:
            frames = []
            for step in STEPS:
                world.advance_to(step.at)
                frames.append(frame(world))
            return frames

    assert whole() == whole()


def test_the_demo_starts_again_from_the_beginning(world: DemoWorld) -> None:
    first = frame(world)
    world.advance_to(LOOP_SECONDS)
    home = world.home
    world.restart()
    assert frame(world) == first and not home.exists()


def test_the_demo_needs_no_network_and_no_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def forbidden(*args: Any, **more: Any) -> Any:
        raise AssertionError("the demo reached outside")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setenv("COLUMNS", "157")
    assert cli.main(["--demo", "--with-manager"]) == 0
    out = capsys.readouterr().out
    assert "NEEDS YOU" in out and "looks suspicious" in out


def test_the_demo_touches_no_real_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: Any
) -> None:
    monkeypatch.setenv("INBOXVIEW_STATE_DIR", str(tmp_path / "state"))
    assert cli.main(["--demo", "--with-manager"]) == 0
    assert not (tmp_path / "state").exists()


def test_on_a_terminal_it_plays(monkeypatch: pytest.MonkeyPatch) -> None:
    played: list[Shown] = []

    def fake(console: Console, look: Any, **more: Any) -> int:
        played.append(look())
        assert more["draw"] is demo.draw_with_manager and more["interval"] <= 0.2
        return 0

    monkeypatch.setattr(demo, "run_watch", fake)
    assert demo.play(Console(file=io.StringIO(), force_terminal=True)) == 0
    assert isinstance(played[0].extra, demo.Session)


@pytest.mark.parametrize(
    "argv",
    [("--with-manager",), ("--demo", "--with-manager", "--json"), ("eval", "--with-manager")],
)
def test_with_manager_goes_with_the_demo(argv: tuple[str, ...], capsys: Any) -> None:
    assert cli.main(list(argv)) == 2


@pytest.mark.parametrize("width", [156, 60])
def test_the_scripts_keys_are_drawn_whatever_the_viewer_presses(
    world: DemoWorld, width: int
) -> None:
    world.advance_to(3.0)
    assert world.session().view.opened
    for viewer in (View(), View(hint=" "), View(selected=None, opened=False, top=5)):
        out = Console(file=io.StringIO(), width=width, record=True, color_system=None)
        out.print(
            demo.draw_with_manager(Shown(world.snapshot(), world.session()), viewer, width, 42)
        )
        screen = out.export_text()
        assert "because Elena Sorensen asks for a decision" in screen
        assert "scripted demo" in screen
