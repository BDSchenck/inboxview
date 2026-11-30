"""User calls against real mail that is partly unreadable, stale, or edited by a mail client."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from inboxview import mail, state
from inboxview.app import build_snapshot
from inboxview.draft import DraftRefused, recipients
from inboxview.model import Action, Snapshot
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

    def look(self, action: tuple[Action, str] | None = None) -> Snapshot:
        return build_snapshot(
            self.root,
            state_home=self.home,
            own=frozenset({ME}),
            backend=RulesBackend(),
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


# Addresses


@pytest.mark.parametrize(
    "header", ["Reply-To: Desk <desk@faß.example>", "Reply-To: desk@раper.example"]
)
def test_no_reply_is_drafted_to_a_domain_the_message_did_not_name(box: Box, header: str) -> None:
    box.put(1, "Can you approve the proof?", header + "\n")
    (entry,) = box.look().entries
    with pytest.raises(DraftRefused, match="no clear address"):
        recipients(entry.conversation.messages, frozenset({ME}))
