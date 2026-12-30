import imaplib
import re
from pathlib import Path
from typing import Any

import pytest

from hugo.mail import imap
from hugo.mail.imap import GuardedIMAP
from hugo.mail.policy import MailPolicyError, check_command, check_host, is_hugo_folder

READS = [
    ("CAPABILITY", ()),
    ("LOGIN", ("owner@yahoo.example", "secret")),
    ("LIST", ('""', "*")),
    ("EXAMINE", ('"INBOX"',)),
    ("NOOP", ()),
    ("LOGOUT", ()),
    ("UID", ("SEARCH", "ALL")),
    ("UID", ("SEARCH", "FROM", '"a@b.example"')),
    ("UID", (b"FETCH", b"5,6", b"(UID RFC822.SIZE BODY.PEEK[]<0.65536>)")),
    ("UID", ("SEARCH", "SINCE", "28-Dec-2026")),
    ("UID", ("FETCH", "5", "(UID INTERNALDATE)")),
    ("UID", ("FETCH", "5", "(BODY.PEEK[HEADER] FLAGS INTERNALDATE ENVELOPE)")),
]


@pytest.mark.parametrize(("name", "args"), READS)
@pytest.mark.parametrize("live", [False, True])
def test_reading_is_always_allowed(name: str, args: tuple[Any, ...], live: bool) -> None:
    check_command(name, args, live=live)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("STORE", ("5", "+FLAGS", "(\\Deleted)")),
        ("EXPUNGE", ()),
        ("CLOSE", ()),
        ("DELETE", ('"INBOX"',)),
        ("RENAME", ('"INBOX"', '"Old"')),
        ("APPEND", ('"INBOX"',)),
        ("COPY", ("5", '"Hugo/Promo"')),
        ("UID", ("STORE", "5", "+FLAGS", "(\\Deleted)")),
        ("UID", ("EXPUNGE", "5")),
        ("UID", ("COPY", "5", '"Hugo/Promo"')),
        ("AUTHENTICATE", ("XOAUTH2",)),
        ("UID", ("FETCH", "5", "(BODY[])")),
        ("UID", ("FETCH", "5", "(RFC822)")),
        ("UID", ("FETCH", "5", "(RFC822.TEXT)")),
        ("UID", ("FETCH", "5", "(BODY[TEXT] FLAGS)")),
        ("UID", ("FETCH", "5", "(UID BODY.PEEK[] BODY[1])")),
    ],
)
@pytest.mark.parametrize("live", [False, True])
def test_anything_that_deletes_copies_or_marks_read_is_refused(
    name: str, args: tuple[Any, ...], live: bool
) -> None:
    with pytest.raises(MailPolicyError):
        check_command(name, args, live=live)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("SELECT", ('"INBOX"',)),
        ("CREATE", ('"Hugo/Promo"',)),
        ("UID", ("MOVE", "5", '"Hugo/Promo"')),
    ],
)
def test_a_dry_run_cannot_open_read_write_create_or_move(name: str, args: tuple[Any, ...]) -> None:
    with pytest.raises(MailPolicyError, match="dry run"):
        check_command(name, args, live=False)
    check_command(name, args, live=True)


@pytest.mark.parametrize(
    "folder", ['"INBOX"', '"Trash"', '"Hugo"', '"Hugo/../Trash"', '"HugoX/Promo"', '"Hugo/a b"']
)
def test_a_live_run_moves_only_into_folders_under_hugo(folder: str) -> None:
    with pytest.raises(MailPolicyError, match="under Hugo/"):
        check_command("UID", ("MOVE", "5", folder), live=True)


def test_a_live_run_creates_only_hugo_folders() -> None:
    check_command("CREATE", ('"Hugo"',), live=True)
    check_command("CREATE", ("Hugo/Rescued",), live=True)
    with pytest.raises(MailPolicyError):
        check_command("CREATE", ('"Archive"',), live=True)


def test_hugo_folder_names() -> None:
    assert is_hugo_folder("Hugo/Receipts")
    assert is_hugo_folder("Hugo")
    assert not is_hugo_folder("hugo/receipts")
    assert not is_hugo_folder("Hugo/Receipts/Old")


@pytest.mark.parametrize(
    ("host", "port"), [("imap.evil.example", 993), ("imap.mail.yahoo.com", 143)]
)
def test_only_the_allowed_host_on_993(host: str, port: int) -> None:
    with pytest.raises(MailPolicyError):
        check_host(host, port)


def test_the_guard_refuses_before_connecting_to_another_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_connect(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(imaplib.IMAP4_SSL, "__init__", no_connect)
    with pytest.raises(MailPolicyError):
        GuardedIMAP("imap.evil.example", live=False, timeout=1)


def test_every_imaplib_command_passes_the_guard_first(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    def parent_command(self: Any, name: str, *args: Any) -> str:
        sent.append(name)
        return "tag"

    monkeypatch.setattr(imaplib.IMAP4, "_command", parent_command)
    guarded = GuardedIMAP.__new__(GuardedIMAP)
    guarded._hugo_live = False
    assert guarded._command("LIST", '""', "*") == "tag"
    for name, args in [("EXPUNGE", ()), ("STORE", ("1", "+FLAGS", "(\\Deleted)"))]:
        with pytest.raises(MailPolicyError):
            guarded._command(name, *args)
    with pytest.raises(MailPolicyError):
        guarded._command("UID", "MOVE", "1", '"Hugo/Promo"')
    assert sent == ["LIST"]


def test_the_mail_client_calls_only_reading_and_moving_methods() -> None:
    text = Path(imap.__file__).read_text(encoding="utf-8")
    called = set(re.findall(r"self\._conn\.(\w+)", text))
    assert called <= {"capabilities", "list", "select", "response", "uid", "create", "logout"}
