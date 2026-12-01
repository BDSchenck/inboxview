"""Reading real bytes from a folder or a Maildir."""

from __future__ import annotations

import base64
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from inboxview import mail
from inboxview.mail import normalize_address, read_mailbox
from inboxview.model import Message, normalize_text

HEADERS = (
    "From: Nadia Orr <nadia@client.example>\n"
    "To: Sam Vale <sam@paper.example>\n"
    "Subject: Proof\n"
    "Date: Thu, 15 Jan 2026 10:00:00 +0200\n"
)


def eml(body: str = "Can you approve the proof?", extra: str = "", headers: str = HEADERS) -> bytes:
    return (headers + extra + "\n" + body).encode()


def read_one(tmp_path: Path, raw: bytes) -> Message:
    (tmp_path / "one.eml").write_bytes(raw)
    result = read_mailbox(tmp_path)
    assert (len(result.messages), result.skipped) == (1, 0), result.notices
    return result.messages[0]


def assert_skipped(tmp_path: Path, raw: bytes) -> None:
    (tmp_path / "bad.eml").write_bytes(raw)
    (tmp_path / "good.eml").write_bytes(eml("The good one."))
    result = read_mailbox(tmp_path)
    assert [m.body for m in result.messages] == ["The good one."]
    assert result.skipped == 1
    assert not result.incomplete
    assert any(n.startswith("files skipped: 1 ") for n in result.notices)


def authored(message: Message) -> list[str]:
    return [message.body[s.start : s.end] for s in message.authored]


def test_folder_reads_only_immediate_eml_files(tmp_path: Path) -> None:
    (tmp_path / "a.EML").write_bytes(eml("one"))
    (tmp_path / "notes.txt").write_bytes(eml("two"))
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.eml").write_bytes(eml("three"))
    result = read_mailbox(tmp_path)
    assert [m.body for m in result.messages] == ["one"]
    assert result.skipped == 0


def test_maildir_reads_cur_and_new_but_not_tmp(tmp_path: Path) -> None:
    for folder in ("cur", "new", "tmp"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "1768471200.M1P2.host").write_bytes(eml(folder))
    assert {m.body for m in read_mailbox(tmp_path).messages} == {"cur", "new"}


def test_reading_changes_nothing_in_the_mailbox(tmp_path: Path) -> None:
    (tmp_path / "a.eml").write_bytes(eml())

    def state() -> list[tuple[str, bytes, int]]:
        files = sorted(tmp_path.iterdir())
        return [(f.name, f.read_bytes(), f.stat().st_mtime_ns) for f in files]

    before = state()
    read_mailbox(tmp_path)
    assert state() == before


def test_missing_mailbox_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        read_mailbox(tmp_path / "absent")


def test_fields_are_decoded(tmp_path: Path) -> None:
    message = read_one(
        tmp_path,
        eml(
            headers="From: =?utf-8?q?Zo=C3=AB_Orr?= <Zoe.Orr@Client.EXAMPLE>\n"
            "To: sam@paper.example,\n ivo@paper.example\n"
            "Cc: Team: kim@paper.example;\n"
            "Reply-To: desk@other.example\n"
            "Subject: =?utf-8?b?4pyT?=  two\n words\n"
            "Date: Thu, 15 Jan 2026 10:00:00 +0200\n"
            "List-ID: <news.client.example>\nPrecedence: bulk\nAuto-Submitted: auto-generated\n"
        ),
    )
    assert message.sender == "Zoe.Orr@client.example"
    assert message.from_header == "Zoë Orr <Zoe.Orr@Client.EXAMPLE>"
    assert message.to == ("sam@paper.example", "ivo@paper.example")
    assert message.to_header == "sam@paper.example, ivo@paper.example"
    assert message.cc == ("kim@paper.example",)
    assert message.reply_to == ("desk@other.example",)
    assert message.subject == "✓ two words"
    assert message.sent_at == datetime(2026, 1, 15, 8, tzinfo=timezone.utc)
    assert message.list_id == "<news.client.example>"
    assert (message.precedence, message.auto_submitted) == ("bulk", "auto-generated")


@pytest.mark.parametrize(
    "date",
    [
        "",
        "soon",
        "Thu, 15 Jan 2026 10:00:00",
        "Thu, 15 Jan 2026 10:00:00 -0000",
        "1 Jan 9999999 1:00 +0000",
    ],
)
def test_dates_without_a_usable_offset_are_unknown(tmp_path: Path, date: str) -> None:
    headers = f"From: nadia@client.example\nDate: {date}\n"
    assert read_one(tmp_path, eml(headers=headers)).sent_at is None


@pytest.mark.parametrize(
    ("header", "sender"),
    [
        ("boss@paper.example <x@other.example>", "x@other.example"),
        ("=?utf-8?q?boss=40paper.example=2C_?= <x@other.example>", "x@other.example"),
        ("Orr, Nadia <nadia@client.example>", None),  # "Orr" is not an address
        ("boss@paper.example x <x@other.example>", "x@other.example"),
        ('"boss <boss@paper.example>" <x@other.example>', "x@other.example"),
        ('"a \\" b, <boss@paper.example>" <x@other.example>', "x@other.example"),
        ("(boss@paper.example) x@other.example (Nadia (N.) Orr)", "x@other.example"),
        ("J. R. Doe <x@other.example>", "x@other.example"),
        ("=?utf-8?q?Orr=2C_N=2E?= <x@other.example>", "x@other.example"),
        ("=?utf-8?q?boss=40paper=2Eexample_=3Cboss=40paper=2Eexample=3E?= <x@other.example>",
         "x@other.example"),
        ("Desk: x@other.example;", "x@other.example"),
        ("x@other.example,", "x@other.example"),
        ("\u0416\u0430\u043d\u043d\u0430 <x@other.example>", "x@other.example"),
        *((refused, None) for refused in (
            "=?utf-8?q?boss=40paper=2Eexample?=",
            "=?utf-8?q?boss?=@paper.example",
            "<boss@paper.example> <x@other.example>",
            "<boss@paper.example> x@other.example",
            "<x@other.example> boss",
            "boss@paper.example x@other.example",
            "boss(c)@paper.example",
            "<@paper.example:x@other.example>",
            "boss@paper.example@other.example",
            '"boss"@paper.example',
            '"boss <x@other.example>',
            "boss (<x@other.example>",
            "boss) <x@other.example>",
            "<x@other.example",
            "x@other.example>",
            "<<x@other.example>>",
            "a\\b <x@other.example>",
            "[Ext] Nadia <x@other.example>",
            "boss\x00 <x@other.example>",
            "x@[192.0.2.1]",
            "x..y@other.example",
            "b\u00f6ss@paper.example",
            "Desk: x@other.example",
            "Desk: a@b.example; x@other.example",
            "Desk: Inner: x@other.example;;",
            ": x@other.example;",
            "x@other.example;",
            "Desk; <x@other.example>",
            "mailto:x@other.example",
            "Desk: Inner: x@other.example;",
            "Desk:; x@other.example",
            "[a <x@other.example>",
            "a] <x@other.example>",
            "a> <x@other.example>",
        )),
        ('"Orr, Nadia" <nadia@client.example>', "nadia@client.example"),
        ("a@client.example, b@client.example", None),
        ("nobody", None),
    ],
)  # fmt: skip
def test_sender_is_the_address_mail_would_go_to(
    tmp_path: Path, header: str, sender: str | None
) -> None:
    assert read_one(tmp_path, eml(headers=f"From: {header}\n")).sender == sender


def test_reply_to_cannot_hide_behind_an_own_address(tmp_path: Path) -> None:
    extra = "Reply-To: sam@paper.example <x@other.example>\n"
    assert read_one(tmp_path, eml(extra=extra)).reply_to == ("x@other.example",)


@pytest.mark.parametrize("name", ["Reply-To", "To", "Cc"])
def test_one_thing_not_understood_refuses_the_whole_header_and_is_counted(
    tmp_path: Path, name: str
) -> None:
    headers = f"From: nadia@client.example\n{name}: sam@paper.example, jo at paper\n"
    message = read_one(tmp_path, eml(headers=headers))
    assert (message.reply_to, message.to, message.cc) == ((), (), ())
    notices = read_mailbox(tmp_path).notices
    assert notices == ("messages with an address header not used, it is not well formed: 1",)


def test_lists_and_groups_keep_their_order(tmp_path: Path) -> None:
    to = 'b@x.example, "Orr, N" <a@x.example> , Team: c@x.example, D <d@x.example>;, e@x.example'
    message = read_one(tmp_path, eml(headers=f"From: n@x.example\nTo: {to}\nCc: None:;\n"))
    assert message.to == tuple(f"{local}@x.example" for local in "bacde")
    assert message.cc == ()
    assert read_mailbox(tmp_path).notices == ()


def test_the_stdlib_has_no_say_in_who_an_address_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unstructured:
        def __init__(self) -> None:
            self.real = mail._REGISTRY

        def __call__(self, name: str, value: str) -> Any:
            assert name == "subject"
            return self.real(name, value)

    monkeypatch.setattr(mail, "_REGISTRY", Unstructured())
    message = read_one(tmp_path, eml())
    assert (message.sender, message.to) == ("nadia@client.example", ("sam@paper.example",))


def test_identity_survives_a_rename_and_copies_count_once(tmp_path: Path) -> None:
    first = read_one(tmp_path, eml())
    (tmp_path / "one.eml").rename(tmp_path / "z.eml")
    (tmp_path / "copy.eml").write_bytes(eml())
    result = read_mailbox(tmp_path)
    assert result.messages == (first,)
    assert result.skipped == 0


def test_changed_bytes_with_the_same_message_id_stay_distinct(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / f"{name}.eml").write_bytes(eml(name, "Message-ID: <x@client.example>\n"))
    result = read_mailbox(tmp_path)
    assert len({m.id for m in result.messages}) == 2
    assert len({m.mid for m in result.messages}) == 1
    assert "Message-IDs used by different messages, not linked: 1" in result.notices


def test_link_tokens_are_opaque_ordered_and_case_sensitive(tmp_path: Path) -> None:
    def ids(name: str, headers: str) -> Message:
        folder = tmp_path / name
        folder.mkdir()
        return read_one(folder, eml(extra=headers))

    lower = ids("a", "Message-ID: <x@client.example>\n")
    upper = ids("b", "Message-ID: <X@client.example>\n")
    child = ids(
        "c",
        "References: <X@client.example>\n <x@client.example>\nIn-Reply-To: <x@client.example>\n",
    )
    assert child.references == (upper.mid, lower.mid)
    assert child.in_reply_to == (lower.mid,)
    assert "client" not in str(lower.mid)


def test_an_address_in_in_reply_to_is_not_a_message(tmp_path: Path) -> None:
    extra = "In-Reply-To: Your message of Monday from <nadia@client.example>\n"
    assert read_one(tmp_path, eml(extra=extra)).in_reply_to == ()


@pytest.mark.parametrize(
    "extra",
    ["From: other@client.example\n", "Message-ID: <a@x.example>\nMessage-ID: <b@x.example>\n"],
)
def test_conflicting_identity_headers_are_skipped(tmp_path: Path, extra: str) -> None:
    assert_skipped(tmp_path, eml(extra=extra))


@pytest.mark.parametrize(
    "raw",
    [b"", b"\0" * 100, b"just some prose\nwith no headers\n", b"From: " + b"(" * 9000 + b"\n\nhi"],
)
def test_unusable_files_are_skipped_and_counted(tmp_path: Path, raw: bytes) -> None:
    assert_skipped(tmp_path, raw)


def nested(levels: int) -> str:
    opening = "".join(
        f"Content-Type: multipart/mixed; boundary=b{i}\n\n--b{i}\n" for i in range(levels)
    )
    return opening + "Content-Type: text/plain\n\nDeep.\n"


def parts(count: int) -> str:
    return "Content-Type: multipart/mixed; boundary=b\n\n" + "--b\n\nText.\n" * count + "--b--\n"


def test_depth_and_part_caps_are_exact(tmp_path: Path) -> None:
    assert read_one(tmp_path, (HEADERS + nested(11)).encode()).body == "Deep."
    assert read_one(tmp_path, (HEADERS + parts(63)).encode()).body == " ".join(["Text."] * 63)


@pytest.mark.parametrize(
    "raw",
    [
        (HEADERS + nested(12)).encode(),
        (HEADERS + parts(64)).encode(),
        (HEADERS + parts(2000)).encode(),
        (HEADERS + nested(200)).encode(),
        (HEADERS + nested(60) + "x\n" * 300_000).encode(),
        (HEADERS + "X: y\n" * 197 + "\nhi").encode(),
        (HEADERS + "X: " + "y" * 65_536 + "\n\nhi").encode(),
        (HEADERS + "Cc: " + "," * 17_000 + "\n\nhi").encode(),
        (HEADERS + "Content-Type: multipart/mixed; boundary=b\n\n--b\nContent-Type: text/plain; "
         + "a=b;" * 5000 + "\n\nhi\n--b--\n").encode(),
        eml("x" * (1024 * 1024)),
    ],
    ids=["depth", "parts", "dashes", "containers", "lines", "fields", "block", "value", "part-value", "file"],
)  # fmt: skip
def test_files_over_a_limit_are_skipped(tmp_path: Path, raw: bytes) -> None:
    assert_skipped(tmp_path, raw)


def test_parser_is_never_run_on_explosive_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def parse(*_: Any, **__: Any) -> Any:
        raise AssertionError("parsed")

    monkeypatch.setattr(mail, "message_from_bytes", parse)
    (tmp_path / "a.eml").write_bytes((HEADERS + parts(2000)).encode())
    assert "files skipped: 1 over limits" in read_mailbox(tmp_path).notices


def test_too_many_files_is_incomplete_not_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mail, "MAX_FILES", 2)
    for name in ("c", "a", "b"):
        (tmp_path / f"{name}.eml").write_bytes(eml(name))
    result = read_mailbox(tmp_path)
    assert {m.body for m in result.messages} == {"a", "b"}
    assert (result.incomplete, result.skipped) == (True, 0)
    assert result.notices == ("files not examined, mailbox over the file or size limit: 1",)


def test_total_size_budget_stops_before_a_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.eml").write_bytes(eml(name))
    monkeypatch.setattr(mail, "MAX_TOTAL_BYTES", 2 * len(eml("a")) + 5)
    result = read_mailbox(tmp_path)
    assert {m.body for m in result.messages} == {"a", "b"}
    assert (result.incomplete, result.skipped) == (True, 0)


def test_too_many_entries_reads_no_arbitrary_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mail, "MAX_ENTRIES", 2)
    for name in ("a.eml", "b.eml", "c.txt"):
        (tmp_path / name).write_bytes(eml(name))
    result = read_mailbox(tmp_path)
    assert (result.messages, result.incomplete) == ((), True)
    assert result.notices


def test_directory_named_like_a_message_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "bad.eml").mkdir()
    (tmp_path / "good.eml").write_bytes(eml())
    result = read_mailbox(tmp_path)
    assert (len(result.messages), result.skipped) == (1, 1)
    assert "files skipped: 1 not a regular file" in result.notices


def test_symlinked_file_is_skipped(tmp_path: Path) -> None:
    box = tmp_path / "box"
    box.mkdir()
    (tmp_path / "outside").write_bytes(eml())
    try:
        (box / "a.eml").symlink_to(tmp_path / "outside")
    except OSError:
        pytest.skip("symlinks need a privilege here")
    result = read_mailbox(box)
    assert (result.messages, result.skipped) == ((), 1)


def test_reparse_point_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.eml").write_bytes(eml())
    real = os.lstat

    class Reparse:
        def __init__(self, info: os.stat_result) -> None:
            self.st_mode, self.st_ino, self.st_dev = info.st_mode, info.st_ino, info.st_dev
            self.st_file_attributes = 0x400

    def lstat(path: Any) -> Any:
        info = real(path)
        return Reparse(info) if str(path).endswith(".eml") else info

    monkeypatch.setattr(os, "lstat", lstat)
    result = read_mailbox(tmp_path)
    assert (result.messages, result.skipped) == ((), 1)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs here")
def test_fifo_is_skipped_without_blocking(tmp_path: Path) -> None:
    getattr(os, "mkfifo")(tmp_path / "a.eml")  # noqa: B009
    assert read_mailbox(tmp_path).skipped == 1


@pytest.mark.parametrize("linked", ["box", "cur"])
def test_redirected_mailbox_is_an_error(tmp_path: Path, linked: str) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.eml").write_bytes(eml())
    box = tmp_path / "box"
    if linked == "cur":
        (box / "new").mkdir(parents=True)
    link = box if linked == "box" else box / "cur"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(real), str(link))
    else:
        link.symlink_to(real)
    with pytest.raises(OSError, match="link"):
        read_mailbox(box)


@pytest.mark.parametrize("event", ["replaced", "removed"])
def test_file_that_changes_under_the_reader_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    target = tmp_path / "a.eml"
    target.write_bytes(eml("Original."))
    other = tmp_path / "other"
    other.write_bytes(eml("Swapped in."))
    real = os.lstat

    def lstat(path: Any) -> os.stat_result:
        info = real(path)
        if Path(path) == target:
            if event == "replaced":
                os.replace(other, target)
            else:
                target.unlink()
        return info

    monkeypatch.setattr(os, "lstat", lstat)
    result = read_mailbox(tmp_path)
    assert (result.messages, result.skipped) == ((), 1)


def multipart(*sections: str) -> bytes:
    body = "".join(f"--b\n{section}\n" for section in sections)
    return (HEADERS + "Content-Type: multipart/mixed; boundary=b\n\n" + body + "--b--\n").encode()


def test_inline_plain_parts_are_joined_in_order(tmp_path: Path) -> None:
    message = read_one(
        tmp_path,
        multipart(
            "Content-Type: text/plain\nContent-Disposition: attachment\n\nAttached.",
            "Content-Type: text/plain; name=notes.txt\n\nNamed.",
            "Content-Type: message/rfc822\n\nFrom: x@other.example\n\nInside a forward.",
            "Content-Type: text/html\n\n<p>Html.</p>",
            "Content-Type: text/plain\n\n  ",
            "Content-Type: text/plain\n\nThe body.",
            "Content-Type: text/plain\n\nLater.",
        ),
    )
    assert message.body == "The body. Later."
    assert authored(message) == ["The body. Later."]
    notices = read_mailbox(tmp_path).notices  # the named part, the forward and the HTML
    assert notices == ("messages with inline text that could not be read: 1",)


def test_text_after_an_inline_image_is_read(tmp_path: Path) -> None:
    image = "Content-Type: image/png\nContent-Disposition: inline\n\nx"
    plain = "Content-Type: text/plain\n\n"
    raw = multipart(plain + "Here is the proof.", image, plain + "The rush price is 42.")
    assert read_one(tmp_path, raw).body == "Here is the proof. The rush price is 42."
    assert read_mailbox(tmp_path).notices == ()


def test_joined_parts_share_the_body_cap(tmp_path: Path) -> None:
    plain = "Content-Type: text/plain\n\n"
    (tmp_path / "a.eml").write_bytes(multipart(*[plain + "Some words. " * 2000] * 2))
    result = read_mailbox(tmp_path)
    assert 32_700 < len(result.messages[0].body) <= 32_768
    assert result.notices == ("long messages cut short: 1",)


def test_the_html_form_of_text_that_was_read_is_not_missing(tmp_path: Path) -> None:
    plain, html = "Content-Type: text/plain\n\n", "Content-Type: text/html\n\n<p>Hi</p>"

    def notices(first: str) -> tuple[str, ...]:
        inner = f"--c\n{first}\n--c\n{html}\n--c--\n"
        section = f"Content-Type: multipart/alternative; boundary=c\n\n{inner}"
        (tmp_path / "a.eml").write_bytes(multipart(plain + "Top.", section))
        return read_mailbox(tmp_path).notices

    assert notices(plain + "Hi") == ()
    assert notices(plain + " ") == ("messages with inline text that could not be read: 1",)


@pytest.mark.parametrize("charset", ["no-such-charset", "utf-8"])
def test_a_part_that_does_not_decode_is_counted(tmp_path: Path, charset: str) -> None:
    extra = f"Content-Type: text/plain; charset={charset}\n"
    raw = eml("", extra) + (b"caf\xe9" if charset == "utf-8" else b"cafe")
    read_one(tmp_path, raw)
    counted = "messages with inline text that could not be read: 1"
    assert counted in read_mailbox(tmp_path).notices


def test_html_only_message_is_kept_and_reported(tmp_path: Path) -> None:
    (tmp_path / "a.eml").write_bytes(eml("<p>Hi</p>", "Content-Type: text/html\n"))
    result = read_mailbox(tmp_path)
    assert [(m.body, m.authored, m.subject) for m in result.messages] == [("", (), "Proof")]
    assert "messages without readable plain text: 1" in result.notices


@pytest.mark.parametrize(
    ("extra", "payload", "body"),
    [
        ("Content-Type: text/plain; charset=iso-8859-1\n", b"caf\xe9", "café"),
        ("Content-Type: text/plain; charset=no-such-charset\n", "café".encode(), "café"),
        ("Content-Type: text/plain; charset=utf-8\n", b"caf\xe9 ok", "caf� ok"),
        ("Content-Transfer-Encoding: base64\n", base64.b64encode("naïve ✓".encode()), "naïve ✓"),
        ("Content-Type: text/plain; charset=utf-7\n", b"a +2AA- b", "a � b"),
        ("", b"red \x1b[31m \xe2\x80\xae end", "red \x1b[31m ‮ end"),
    ],
)
def test_body_decoding(tmp_path: Path, extra: str, payload: bytes, body: str) -> None:
    assert read_one(tmp_path, eml("", extra) + payload).body == body


def test_raw_utf8_header_is_decoded(tmp_path: Path) -> None:
    headers = "From: nadia@client.example\nSubject: Café\n"
    assert read_one(tmp_path, eml(headers=headers)).subject == "Café"


def test_body_is_normalized_text_and_spans_index_it(tmp_path: Path) -> None:
    text = "Hi  Sam,\n\n\tCan you   check \U0001f4c4? Thanks\n> old\n\nBye"
    message = read_one(tmp_path, eml(text))
    assert message.body == normalize_text(text)
    assert authored(message) == ["Hi Sam, Can you check \U0001f4c4? Thanks", "Bye"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Yes.\n> Can you?\nAlso this.", ["Yes.", "Also this."]),
        ("No.\n\nOn Thu, Nadia wrote:\n> Can you?\n\nInline.", ["No.", "Inline."]),
        ("No.\n\nOn Thu, Nadia wrote:\n\nCan you approve?", ["No."]),
        (
            "No.\nOn Thu, 15 Jan 2026 at 10:00 Nadia Orr\n<nadia@client.example> wrote:\n> Can you?",
            ["No."],
        ),
        ("FYI\n\n-----Original Message-----\nCan you approve?", ["FYI"]),
        ("FYI\n---------- Forwarded message ---------\nCan you?", ["FYI"]),
        ("FYI\nBegin forwarded message:\n\nCan you?", ["FYI"]),
        ("FYI\n\nFrom: Nadia\nSent: Thursday\n\nCan you?", ["FYI"]),
        ("Thanks\n-- \nNadia\nNeed paper?", ["Thanks"]),
        ("Thanks\n-- \nNadia\n\n> Can you?\nYes I can.", ["Thanks", "Yes I can."]),
        ("> Can you?", []),
    ],
)
def test_quotes_forwards_and_signatures_are_not_authored(
    tmp_path: Path, text: str, expected: list[str]
) -> None:
    message = read_one(tmp_path, eml(text))
    assert authored(message) == expected
    assert message.body == normalize_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "On reflection, can you approve this?\nHere is what legal wrote:\nFine.",
        "From: here on, can you use the new form?",
        "Two options -- can you pick?",
    ],
)
def test_prose_that_resembles_a_marker_stays_authored(tmp_path: Path, text: str) -> None:
    assert authored(read_one(tmp_path, eml(text))) == [normalize_text(text)]


def test_long_body_is_cut_with_a_notice_and_no_half_sentence(tmp_path: Path) -> None:
    (tmp_path / "a.eml").write_bytes(eml("First. " + "word " * 10_000 + "please do not."))
    result = read_mailbox(tmp_path)
    (message,) = result.messages
    assert 32_700 < len(message.body) <= 32_768
    assert authored(message) == ["First."]
    assert "long messages cut short: 1" in result.notices


def test_no_span_is_empty_or_beyond_a_cut_body(tmp_path: Path) -> None:
    text = "Yes.\n> old\n" + "word " * 10_000 + "\n> old\nCan you approve?"
    message = read_one(tmp_path, eml(text))
    assert authored(message) == ["Yes."]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("sam@paper.example", "sam@paper.example"),
        (" Sam Vale <Sam.Vale@Paper.EXAMPLE> ", "Sam.Vale@paper.example"),
        ("sam@bücher.example", "sam@xn--bcher-kva.example"),
    ],
)
def test_normalize_address(value: str, expected: str) -> None:
    assert normalize_address(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "", "sam", "@paper.example", "sam@", "sam@-x..example", "sam@[192.0.2.1]",
        "a@paper.example, b@paper.example", "boss@paper.example <x@other.example>",
        "sam@paper.example\nBcc: x@other.example", '"a b"@paper.example',
    ],
)  # fmt: skip
def test_normalize_address_rejects_anything_ambiguous(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_address(value)


@pytest.mark.parametrize("value", ["," * 20_000, "(" * 9000])
def test_normalize_address_rejects_what_breaks_the_parser(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_address(value)


REFUSED = {
    "sharp s": "fa\u00df.example",
    "final sigma": "\u03c3\u03bf\u03c2.example",
    "full width": "\uff46ass.example",
    "kelvin sign": "\u212aey.example",
    "ideographic stop": "fass\u3002example",
    "zero width joiner": "fa\u200dss.example",
    "decomposed": "bu\u0308cher.example",
    "capital sharp s": "FA\u1e9e.example",
    "dotted capital i": "\u0130x.example",
    "newer than the codec": "\u2c65ss.example",
    "homograph": "p\u0430per.example",
    "homograph in a subdomain": "mail.p\u0430per.example",
}


@pytest.mark.parametrize("domain", REFUSED.values(), ids=REFUSED.keys())
def test_a_domain_that_conversion_would_change_or_confuse_is_refused(
    tmp_path: Path, domain: str
) -> None:
    with pytest.raises(ValueError, match="domain .* (changes|cannot be|mixes)") as refused:
        normalize_address(f"desk@{domain}")
    assert str(refused.value).isascii()  # a lookalike must not be shown as what it looks like
    headers = (
        f"From: Desk <desk@{domain}>\nReply-To: <desk@{domain}>, <else@other.example>\n"
        f"To: sam@paper.example, <desk@{domain}>\nCc: desk@{domain}, jo@paper.example\n"
    )
    message = read_one(tmp_path, eml(headers=headers))
    assert message.sender is None
    assert message.reply_to == ()  # never the rest of a list the sender gave as a whole
    assert message.to == ("sam@paper.example",)
    assert message.cc == ("jo@paper.example",)
    notices = read_mailbox(tmp_path).notices
    assert "messages with an address not used, its domain does not convert exactly: 1" in notices


def test_a_refused_sender_does_not_give_way_to_another_in_the_header(tmp_path: Path) -> None:
    headers = "From: desk@fa\u00df.example, jo@paper.example\nTo: sam@paper.example\n"
    assert read_one(tmp_path, eml(headers=headers)).sender is None


def test_an_own_address_cannot_stand_in_for_a_refused_one(tmp_path: Path) -> None:
    headers = "From: sam@paper.example <x@fa\u00df.example>\nTo: jo@paper.example\n"
    assert read_one(tmp_path, eml(headers=headers)).sender is None


@pytest.mark.parametrize(
    ("domain", "expected"),
    [
        ("Paper.EXAMPLE", "paper.example"),
        ("xn--fa-hia.example", "xn--fa-hia.example"),  # the IDNA2008 form of a sharp s
        ("XN--BCHER-KVA.example", "xn--bcher-kva.example"),
        ("xn--pper-6cd.example", "xn--pper-6cd.example"),
        ("b\u00fccher.EXAMPLE", "xn--bcher-kva.example"),
        ("B\u00dcCHER.example", "xn--bcher-kva.example"),
        ("\u0441\u043e\u0441\u043e.example", "xn--n1aahb.example"),
        ("\u4f8b\u3048.example", "xn--r8jz45g.example"),
    ],
)
def test_domains_that_convert_exactly_keep_working(
    tmp_path: Path, domain: str, expected: str
) -> None:
    assert normalize_address(f"desk@{domain}") == f"desk@{expected}"
    headers = f"From: desk@{domain}\nReply-To: desk@{domain}\nTo: sam@paper.example\n"
    message = read_one(tmp_path, eml(headers=headers))
    assert (message.sender, message.reply_to) == (f"desk@{expected}", (f"desk@{expected}",))
    assert not any("address" in notice for notice in read_mailbox(tmp_path).notices)
