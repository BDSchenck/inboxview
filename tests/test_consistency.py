"""User calls against real mail that is partly unreadable, stale, or edited by a mail client."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from inboxview import mail, state
from inboxview.app import build_snapshot
from inboxview.draft import DraftRefused, recipients
from inboxview.model import (
    Action,
    Backend,
    BackendName,
    Conversation,
    Decision,
    Evidence,
    Snapshot,
)
from inboxview.rules import RulesBackend
from inboxview.state import StateError

ME = "sam@paper.example"
NOW = datetime(2026, 1, 15, 16, tzinfo=timezone.utc)


def eml(number: int, body: str, extra: str = "") -> bytes:
    link = "References: <1@client.example>\n" if number > 1 else ""
    return (
        f"From: Nadia Orr <nadia@client.example>\nTo: {ME}\nSubject: Proof\n"
        f"Date: Thu, 15 Jan 2026 1{number}:00:00 +0000\n"
        f"Message-ID: <{number}@client.example>\n{link}{extra}\n{body}\n"
    ).encode()


class Box:
    def __init__(self, tmp_path: Path) -> None:
        self.root, self.home = tmp_path / "mail", tmp_path / "state"
        self.root.mkdir()

    def put(self, number: int, body: str, extra: str = "") -> Path:
        path = self.root / f"{number}.eml"
        path.write_bytes(eml(number, body, extra))
        return path

    def look(
        self, action: tuple[Action, str] | None = None, backend: Backend | None = None
    ) -> Snapshot:
        return build_snapshot(
            self.root,
            state_home=self.home,
            own=frozenset({ME}),
            backend=backend or RulesBackend(),
            now=NOW,
            action=action,
        )

    def calls(self) -> list[tuple[str, str, str]]:
        entries = self.look().entries
        return [(e.conversation.letter, e.decision.actor, e.decision.kind) for e in entries]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


# Partial reads


@pytest.mark.parametrize("call", ["done", "show"])
def test_a_call_is_refused_while_one_of_the_messages_cannot_be_read(
    box: Box, monkeypatch: pytest.MonkeyPatch, call: Action
) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    assert box.calls() == [("a", "rules", "decide")]
    real = mail._read_file

    def locked(path: Path, limit: int) -> bytes:
        if path == second:
            raise PermissionError("in use")
        return real(path, limit)

    with monkeypatch.context() as patch:
        patch.setattr(mail, "_read_file", locked)
        with pytest.raises(StateError, match="not every message of 'a' could be read") as refused:
            box.look((call, "a"))
    assert isinstance(refused.value, ValueError)  # what the command line expects of a refusal
    assert box.calls() == [("a", "rules", "decide")]


class Judge:
    name: BackendName = "claude"

    def judge(self, conversation: Conversation, *, own: frozenset[str]) -> Decision:
        m = conversation.messages[0]
        quote = Evidence("claude", m.id, "body", 0, len(m.body), m.body)
        return Decision("decide", "claude", "judged", (quote,), False, False)


def test_a_partial_read_is_shown_with_its_notice_and_replaces_nothing(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Thanks for the boxes.")
    complete = box.look(backend=Judge()).entries
    real = mail._read_file

    def locked(path: Path, limit: int) -> bytes:
        if path == second:
            raise PermissionError("in use")
        return real(path, limit)

    with monkeypatch.context() as patch:
        patch.setattr(mail, "_read_file", locked)
        partial = box.look()
    assert partial.notices[0] == "files skipped: 1 unreadable"
    assert len(partial.entries[0].conversation.messages) == 1
    assert partial.entries[0].decision.actor == "rules"
    assert box.look().entries == complete and complete[0].decision.actor == "claude"


def test_mail_moved_from_new_to_cur_between_the_listings_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box(tmp_path)
    for folder in ("cur", "new"):
        (box.root / folder).mkdir()
    (box.root / "cur" / "1").write_bytes(eml(1, "The boxes arrived."))
    second = box.root / "new" / "2"
    second.write_bytes(eml(2, "Can you approve the proof?"))
    box.look()
    real, listed = os.scandir, []

    def scandir(path: Path) -> object:
        if listed:
            second.rename(box.root / "cur" / "2")
        listed.append(path)
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(mail.os, "scandir", scandir)
        snapshot = box.look()
    assert len(snapshot.entries[0].conversation.messages) == 2


def test_an_unrelated_skipped_file_does_not_stop_a_call(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    (box.root / "bad.eml").write_bytes(b"not a message")
    box.look()
    assert box.look(("done", "a")).entries[0].decision.actor == "user"


# Stale calls

CHILD = """
import sys
from datetime import datetime, timezone
from pathlib import Path
from inboxview import app
from inboxview.rules import RulesBackend
real = app.read_mailbox
def read_then_wait(root):
    read = real(root)
    print("read", flush=True)
    sys.stdin.readline()
    return read
app.read_mailbox = read_then_wait
app.build_snapshot(Path(sys.argv[1]), state_home=Path(sys.argv[2]),
                   own=frozenset({"sam@paper.example"}), backend=RulesBackend(),
                   now=datetime(2026, 1, 15, 16, tzinfo=timezone.utc), action=("done", "a"))
"""


def start_done(box: Box) -> subprocess.Popen[str]:
    """A second process that has read the mail for `done a` and not yet taken the lock."""
    process = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(box.root), str(box.home)],
        env={**os.environ, "PYTHONPATH": str(Path(state.__file__).parents[1])},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None and process.stdout.readline() == "read\n"
    return process


def finish(process: subprocess.Popen[str]) -> tuple[int, str]:
    _, err = process.communicate("go\n", timeout=60)
    return process.returncode, err


def test_a_call_made_on_mail_read_before_another_commit_changes_nothing(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    assert box.calls() == [("a", "rules", "fyi")]
    process = start_done(box)
    box.put(2, "Can you approve the proof?")
    assert box.calls() == [("a", "rules", "decide")]  # what the watching process commits
    code, err = finish(process)
    assert code != 0 and "the mailbox changed meanwhile, so nothing was changed" in err
    assert box.calls() == [("a", "rules", "decide")]


def test_a_call_goes_through_when_the_other_process_finds_nothing_new(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    box.look()
    process = start_done(box)
    box.look()
    assert finish(process) == (0, "")
    assert box.calls() == [("a", "user", "fyi")]


def test_a_message_the_call_never_saw_ends_it(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    box.look()
    process = start_done(box)
    box.put(2, "Can you approve the proof?")  # arrives, but nothing commits it before the call
    assert finish(process) == (0, "")
    assert box.calls() == [("a", "rules", "decide")]


# Edits by a mail client


@pytest.mark.parametrize(
    "extra", ["Status: RO\n", "X-Mozilla-Status: 0001\n", "X-Keywords: $Forwarded\n"]
)
def test_a_call_and_its_letter_survive_a_rewritten_status_header(box: Box, extra: str) -> None:
    box.put(1, "Can you approve the proof?")
    before = box.look(("done", "a"))
    box.put(1, "Can you approve the proof?", extra)
    assert box.calls() == [("a", "user", "fyi")]
    # Again, so that what the first edit left behind is enough to recognise the second.
    box.put(1, "Can you approve the proof?", extra + "X-Again: 1\n")
    assert box.calls() == [("a", "user", "fyi")]
    ids = [s.entries[0].conversation.messages[0].id for s in (before, box.look())]
    assert ids[0] != ids[1]  # the id stays a digest of the whole file


def test_a_message_id_is_the_digest_of_the_file(box: Box) -> None:
    path = box.put(1, "Can you approve the proof?", "Status: RO\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert box.look().entries[0].conversation.messages[0].id == f"sha256:{digest}"


def test_a_call_survives_a_maildir_flag(tmp_path: Path) -> None:
    box = Box(tmp_path)
    for folder in ("cur", "new", "tmp"):
        (box.root / folder).mkdir()
    new = box.root / "new" / "1768471200.M1P2.host"
    new.write_bytes(eml(1, "Can you approve the proof?"))
    box.look(("done", "a"))
    new.unlink()
    flagged = box.root / "cur" / "1768471200.M1P2.host_2,RS"
    flagged.write_bytes(eml(1, "Can you approve the proof?", "Status: RO\n"))
    assert box.calls() == [("a", "user", "fyi")]


def test_recipients_are_not_part_of_what_a_message_is(box: Box) -> None:
    path = box.put(1, "Can you approve the proof?")
    box.look(("done", "a"))
    path.write_bytes(path.read_bytes().replace(b"To: ", b"Cc: team@client.example\nTo: "))
    assert box.calls() == [("a", "user", "fyi")]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"<1@client.example>", b"<9@client.example>"),
        (b"Nadia Orr <nadia@", b"Ivo Orr <ivo@"),
        (b"11:00:00", b"11:00:01"),
        (b"Subject: Proof", b"Subject: Proof, again"),
        (b"approve the proof", b"approve the invoice"),
    ],
)
def test_a_message_that_differs_in_anything_it_covers_is_another(
    box: Box, old: bytes, new: bytes
) -> None:
    path = box.put(1, "Can you approve the proof?")
    box.look(("done", "a"))
    raw = path.read_bytes()
    assert raw.count(old) == 1
    path.write_bytes(raw.replace(old, new))
    assert box.calls() == [("b", "rules", "decide")]


def test_an_edit_does_not_hide_an_unreadable_message(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    box.put(2, "Thanks.")
    box.look()
    box.put(1, "The boxes arrived.", "Status: RO\n")
    (box.root / "2.eml").write_bytes(b"")  # skipped as malformed
    with pytest.raises(StateError, match="not every message"):
        box.look(("done", "a"))
    box.put(2, "Thanks.", "Status: RO\n")
    assert box.look(("done", "a")).entries[0].decision.actor == "user"


def test_a_copy_that_differs_elsewhere_is_a_message_of_its_own_and_stays_one(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    box.look(("done", "a"))
    copy = box.root / "0-copy.eml"
    copy.write_bytes(eml(1, "Can you approve the proof?", "X-Copy: 1\n"))
    assert sorted(box.calls()) == [("a", "user", "fyi"), ("b", "rules", "decide")]
    (box.root / "1.eml").unlink()
    assert box.calls() == [("b", "rules", "decide")]
    box.put(1, "Can you approve the proof?")
    assert sorted(box.calls()) == [("a", "user", "fyi"), ("b", "rules", "decide")]


def test_a_copy_does_not_cost_the_message_its_content_identity(box: Box) -> None:
    one, two = eml(1, "Can you approve?", "X-A: 1\n"), eml(1, "Can you approve?", "X-A: 2\n")
    # The copy's id sorts first, so that it is the first to be looked at once both are known.
    copy, original = sorted((one, two), key=lambda raw: hashlib.sha256(raw).hexdigest())
    (box.root / "1.eml").write_bytes(original)
    box.look(("done", "a"))
    (box.root / "copy.eml").write_bytes(copy)
    for _ in range(3):
        assert sorted(box.calls()) == [("a", "user", "fyi"), ("b", "rules", "decide")]
    box.put(1, "Can you approve?", "X-A: 3\n")
    assert sorted(box.calls()) == [("a", "user", "fyi"), ("b", "rules", "decide")]


def test_two_new_copies_at_once_leave_a_state_that_can_be_read(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    (box.root / "copy.eml").write_bytes(eml(1, "Can you approve the proof?", "X-Copy: 1\n"))
    assert len(box.calls()) == 2
    assert len(box.calls()) == 2


def test_state_from_before_content_identities_keeps_its_calls(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    box.look(("done", "a"))
    (path,) = box.home.glob("*.json")
    tree = json.loads(path.read_bytes())
    thread = tree["threads"]["c1"]
    thread["seen"] = [entry.split(" ")[0] for entry in thread["seen"]]
    path.write_text(json.dumps(tree))
    assert box.calls() == [("a", "user", "fyi")]
    box.put(1, "Can you approve the proof?", "Status: RO\n")
    assert box.calls() == [("a", "user", "fyi")]


# What a call covers


def rewrite_state(box: Box, change: Callable[[dict[str, Any]], None]) -> None:
    (path,) = box.home.glob("*.json")
    tree = json.loads(path.read_bytes())
    change(tree)
    path.write_text(json.dumps(tree))


def missing(path: Path, box: Box, do: tuple[Action, str] | None = None) -> Snapshot:
    """A look during which the file is not in the listing."""
    away = path.rename(box.root.parent / path.name)
    try:
        return box.look(do)
    finally:
        away.rename(path)


@pytest.mark.parametrize("call", ["done", "show"])
def test_a_message_missing_from_the_listing_is_not_covered_when_it_returns(
    box: Box, call: Action
) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look()
    shown = missing(second, box, (call, "a"))
    assert [e.decision.actor for e in shown.entries] == ["user"]
    assert box.calls() == [("a", "rules", "decide")]


def test_a_message_edited_while_it_was_missing_is_not_covered_either(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look()
    missing(second, box, ("done", "a"))
    box.put(2, "Can you approve the proof?", "Status: RO\n")
    assert box.calls() == [("a", "rules", "decide")]


def test_a_message_the_call_covered_may_go_and_come_back(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look(("done", "a"))
    assert missing(second, box).entries[0].decision.actor == "user"
    assert box.calls() == [("a", "user", "fyi")]


def test_a_deleted_message_blocks_nothing_even_beside_a_bad_file(box: Box) -> None:
    box.put(1, "Can you approve the proof?")
    box.put(2, "Thanks.")
    (box.root / "bad.eml").write_bytes(b"not a message")
    box.look()
    (box.root / "2.eml").unlink()
    assert box.look(("done", "a")).entries[0].decision.actor == "user"
    (box.root / "worse.eml").write_bytes(b"not a message either")
    assert box.look(("show", "a")).entries[0].decision.reason == "user_show"
    box.put(1, "Can you approve the proof?", "Status: RO\n")
    assert box.look().entries[0].decision.reason == "user_show"


def test_an_unreadable_message_still_refuses_a_call_at_the_second_look(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look()
    second.write_bytes(b"")
    box.look()
    with pytest.raises(StateError, match="not every message"):
        box.look(("done", "a"))
    second.unlink()
    assert box.look(("done", "a")).entries[0].decision.actor == "user"


def test_an_unreadable_message_refuses_a_call_beside_a_file_that_always_was(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    (box.root / "bad.eml").write_bytes(b"not a message")
    box.look()
    second.write_bytes(b"")
    with pytest.raises(StateError, match="not every message"):
        box.look(("done", "a"))


def as_before(tree: dict[str, Any]) -> None:
    """The state as it was written before calls recorded what they cover."""
    tree.pop("gaps", None)
    for thread in tree["threads"].values():
        thread.pop("absent", None)
        if thread["override"]:
            thread["override"].pop("covered", None)


def test_a_call_in_an_old_state_covers_what_is_there_when_it_is_first_read(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look(("done", "a"))
    rewrite_state(box, as_before)
    assert box.calls() == [("a", "user", "fyi")]
    assert missing(second, box).entries[0].decision.actor == "user"
    assert box.calls() == [("a", "user", "fyi")]


def test_a_call_in_an_old_state_does_not_cover_what_is_missing_then(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    second = box.put(2, "Can you approve the proof?")
    box.look(("done", "a"))
    rewrite_state(box, as_before)
    assert missing(second, box).entries[0].decision.actor == "user"
    assert box.calls() == [("a", "rules", "decide")]


# Files with the same content


def twins(box: Box) -> tuple[list[Path], dict[Path, str]]:
    """Two files, separately tracked, that differ only in a header, and the letter each has."""
    paths = [box.root / "x.eml", box.root / "y.eml"]
    for name, path in zip("xy", paths, strict=True):
        path.write_bytes(eml(1, "Can you approve?", f"X-Copy: {name}\n"))
    ids = {f"sha256:{hashlib.sha256(p.read_bytes()).hexdigest()}": p for p in paths}
    entries = box.look().entries
    letters = {ids[e.conversation.messages[0].id]: e.conversation.letter for e in entries}
    assert sorted(letters.values()) == ["a", "b"]
    return paths, letters


def touch(path: Path) -> None:
    path.write_bytes(b"Status: RO\n" + path.read_bytes())


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("other", ["stays", "deleted"])
def test_either_of_two_alike_keeps_its_call_and_letter(box: Box, which: int, other: str) -> None:
    paths, letters = twins(box)
    mine, its = paths[which], paths[1 - which]
    box.look(("done", letters[mine]))
    expected = [(letters[mine], "user", "fyi")]
    if other == "deleted":
        its.unlink()
        box.look()
    else:
        expected.append((letters[its], "rules", "decide"))
    for _ in range(2):
        touch(mine)
        assert sorted(box.calls()) == sorted(expected)


@pytest.mark.parametrize("which", [0, 1])
def test_an_edit_of_one_while_the_other_goes_cannot_be_decided(box: Box, which: int) -> None:
    paths, letters = twins(box)
    box.look(("done", letters[paths[which]]))
    paths[1 - which].unlink()
    touch(paths[which])
    assert [call[1:] for call in box.calls()] == [("rules", "decide")]
    # Nor may the call come to rest on the other, should that be back with another header.
    paths[1 - which].write_bytes(eml(1, "Can you approve?", "X-Copy: other\n"))
    assert {call[1:] for call in box.calls()} == {("rules", "decide")}


@pytest.mark.parametrize("which", [0, 1])
def test_an_edit_of_both_at_once_shows_both(box: Box, which: int) -> None:
    paths, letters = twins(box)
    box.look(("done", letters[paths[which]]))
    for path in paths:
        touch(path)
    assert sorted(box.calls()) == [("a", "rules", "decide"), ("b", "rules", "decide")]


def test_an_edit_with_a_new_copy_at_once_shows_both(box: Box) -> None:
    path = box.put(1, "Can you approve?")
    box.look(("done", "a"))
    touch(path)
    (box.root / "copy.eml").write_bytes(eml(1, "Can you approve?", "X-Copy: 1\n"))
    assert sorted(box.calls()) == [("a", "rules", "decide"), ("b", "rules", "decide")]


def test_two_alike_in_one_conversation_keep_the_call_when_both_are_edited(box: Box) -> None:
    box.put(1, "The boxes arrived.")
    copies = [box.root / "x.eml", box.root / "y.eml"]
    for path in copies:
        path.write_bytes(eml(2, "Can you approve?", f"X-Copy: {path.name}\n"))
    assert box.calls() == [("a", "rules", "decide")]
    box.look(("done", "a"))
    for path in copies:
        touch(path)
    assert box.calls() == [("a", "user", "fyi")]


def test_alike_files_edited_together_stay_in_their_own_conversations(box: Box) -> None:
    paths = []
    for name in "xy":
        root = eml(1, f"Boxes {name} arrived.").replace(b"<1@client", f"<{name}@client".encode())
        (box.root / f"{name}.eml").write_bytes(root.replace(b"Proof", f"Proof {name}".encode()))
        paths.append(box.root / f"{name}2.eml")
        reply = eml(2, "Can you approve?").replace(b"<1@client", f"<{name}@client".encode())
        paths[-1].write_bytes(reply)
    before = {e.conversation.letter: e.conversation.messages for e in box.look().entries}
    assert {len(messages) for messages in before.values()} == {2}
    done = next(k for k, ms in before.items() if any("Boxes x" in m.body for m in ms))
    box.look(("done", done))
    for path in paths:
        touch(path)
    entries = box.look().entries
    after = {e.conversation.letter: e for e in entries}
    assert after.keys() == before.keys()
    assert after[done].decision.actor == "user"
    for letter, messages in before.items():
        bodies = sorted(m.body for m in messages)
        assert sorted(m.body for m in after[letter].conversation.messages) == bodies


def test_a_copy_tracked_without_its_content_is_not_mistaken_for_the_other(box: Box) -> None:
    paths, letters = twins(box)
    box.look(("done", letters[paths[0]]))

    def strip(tree: dict[str, Any]) -> None:
        # What the version before wrote for the second of two files with the same content.
        as_before(tree)
        (thread,) = [t for t in tree["threads"].values() if t["letter"] == letters[paths[1]]]
        thread["seen"] = [entry.split(" ")[0] for entry in thread["seen"]]

    rewrite_state(box, strip)
    paths[0].unlink()
    touch(paths[1])
    assert "fyi" not in [kind for _, _, kind in box.calls()]


# Addresses


@pytest.mark.parametrize(
    "header", ["Reply-To: Desk <desk@faß.example>", "Reply-To: desk@раper.example"]
)
def test_no_reply_is_drafted_to_a_domain_the_message_did_not_name(box: Box, header: str) -> None:
    box.put(1, "Can you approve the proof?", header + "\n")
    (entry,) = box.look().entries
    with pytest.raises(DraftRefused, match="no clear address"):
        recipients(entry.conversation.messages, frozenset({ME}))


def drafted(box: Box, raw: bytes) -> tuple[str, ...]:
    (box.root / "1.eml").write_bytes(raw)
    (entry,) = box.look().entries
    return recipients(entry.conversation.messages, frozenset({ME}))[1]


FROM = b"From: Nadia Orr <nadia@client.example>\n"


@pytest.mark.parametrize(
    "header",
    [
        "Reply-To:",
        "Reply-To:   ",
        "Reply-To:\n ",
        "Reply-To: =?utf-8?q??=",
        "Reply-To: <>",
        "Reply-To: the desk",
        "Reply-To: desk@",
        "Reply-To: undisclosed:;",
        "Reply-To: ,",
    ],
)
def test_a_reply_to_that_names_nobody_is_not_one_that_is_absent(box: Box, header: str) -> None:
    with pytest.raises(DraftRefused, match="no clear address"):
        drafted(box, eml(1, "Can you approve?", header + "\n"))


@pytest.mark.parametrize(
    "header",
    [
        b"",
        b"From:\n",
        b"From: <>\n",
        b"From: Nadia Orr\n",
        b"From: undisclosed:;\n",
        b"From: nadia@\n",
        b"From: =?utf-8?q??=\n",
    ],
)
@pytest.mark.parametrize("reply_to", [b"", b"Reply-To: desk@other.example\n"])
def test_no_reply_is_drafted_to_a_message_without_a_sender(
    box: Box, header: bytes, reply_to: bytes
) -> None:
    raw = eml(1, "Can you approve?")
    assert raw.startswith(FROM)
    with pytest.raises(DraftRefused, match="no clear address"):
        drafted(box, raw.replace(FROM, header + reply_to))


def test_an_ordinary_reply_to_and_an_absent_one_still_say_where_a_reply_goes(box: Box) -> None:
    assert drafted(box, eml(1, "Can you approve?")) == ("nadia@client.example",)
    desk = eml(1, "Can you approve?", "Reply-To: desk@client.example\n")
    assert drafted(box, desk) == ("desk@client.example",)
