"""A fake IMAP server behind `MailClient`, and builders for raw test emails.

`FakeImap` answers the same calls `imaplib.IMAP4` makes for `MailClient`, and runs every one
through `policy.check_command` exactly as `GuardedIMAP._command` does, so a test that tries a
forbidden command fails the same way the real client would. It records every command it
accepted. All addresses use the reserved `.example` domain.
"""

import builtins
import email
import re
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from typing import Any

from hugo.mail.imap import Response
from hugo.mail.policy import check_command

USER = "owner@yahoo.example"


def raw_email(
    *,
    sender: str = "Northside Power <billing@power.example>",
    subject: str = "Your statement is ready",
    body: str = "Amount due 84.10 by January 5.",
    html: str | None = None,
    headers: dict[str, str] | None = None,
    to: str = USER,
    message_id: str = "<m1@power.example>",
) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = "Fri, 11 Dec 2026 09:30:00 +0000"
    message["Message-ID"] = message_id
    for name, value in (headers or {}).items():
        message[name] = value
    message.set_content(body)
    if html is not None:
        message.add_alternative(html, subtype="html")
    return message.as_bytes()


@dataclass
class StoredMail:
    uid: int
    raw: bytes
    sender: str
    to: str
    received: str = "11-Dec-2026 09:30:00 +0000"


@dataclass
class FakeImap:
    live: bool = False
    capabilities: tuple[str, ...] = ("IMAP4REV1", "MOVE", "SPECIAL-USE")
    folders: dict[str, list[StoredMail]] = field(default_factory=dict)
    flags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    uidvalidity: int = 1717
    commands: list[str] = field(default_factory=list)
    selected: str | None = None
    fail_searches: bool = False
    last_uid: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("INBOX", "Bulk", "Sent", "Draft", "Archive"):
            self.folders.setdefault(name, [])
        self.flags.setdefault("INBOX", ("\\HasNoChildren",))
        self.flags.setdefault("Bulk", ("\\HasNoChildren", "\\Junk"))
        self.flags.setdefault("Sent", ("\\HasNoChildren", "\\Sent"))
        self.flags.setdefault("Draft", ("\\HasNoChildren", "\\Drafts"))
        self.flags.setdefault("Archive", ("\\HasNoChildren", "\\Archive"))

    def add(self, folder: str, raw: bytes, *, sender: str = "", to: str = USER) -> int:
        mails = self.folders.setdefault(folder, [])
        # Like a real server, a folder never gives a UID twice, even after mail leaves it.
        uid = max([m.uid for m in mails] + [self.last_uid.get(folder, 100)]) + 1
        self.last_uid[folder] = uid
        mails.append(StoredMail(uid, raw, sender.lower(), to.lower()))
        return uid

    def _accept(self, name: str, *args: Any) -> None:
        check_command(name, args, live=self.live)
        self.commands.append(" ".join([name, *(str(a) for a in args if name != "LOGIN")]))

    def login(self, user: str, password: str) -> Response:
        self._accept("LOGIN", user, password)
        return "OK", [b"LOGIN completed"]

    def list(self, directory: str = '""', pattern: str = "*") -> Response:
        self._accept("LIST", directory, pattern)
        lines = [
            f'({" ".join(self.flags.get(name, ()))}) "/" "{name}"'.encode() for name in self.folders
        ]
        return "OK", lines

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> Response:
        self._accept("EXAMINE" if readonly else "SELECT", mailbox)
        name = mailbox.strip('"')
        if name not in self.folders:
            return "NO", [b"no such folder"]
        self.selected = name
        return "OK", [str(len(self.folders[name])).encode()]

    def response(self, code: str) -> Response:
        if code == "UIDVALIDITY":
            return code, [str(self.uidvalidity).encode()]
        if code == "UIDNEXT" and self.selected is not None:
            mails = self.folders[self.selected]
            last = max([m.uid for m in mails] + [self.last_uid.get(self.selected, 100)])
            return code, [str(last + 1).encode()]
        return code, [None]

    def create(self, mailbox: str) -> Response:
        self._accept("CREATE", mailbox)
        name = mailbox.strip('"')
        self.folders.setdefault(name, [])
        self.flags.setdefault(name, ("\\HasNoChildren",))
        return "OK", [b"CREATE completed"]

    def uid(self, command: str, *args: Any) -> Response:
        self._accept("UID", command, *args)
        assert self.selected is not None, "a UID command needs an open folder"
        mails = self.folders[self.selected]
        if command == "SEARCH":
            if self.fail_searches and args[0] != "ALL":
                return "NO", [b"search failed"]
            if args[0] == "ALL":
                found = [m.uid for m in mails]
            elif args[0] == "SINCE":
                since = datetime.strptime(args[1], "%d-%b-%Y").date()
                found = [
                    m.uid
                    for m in mails
                    if datetime.strptime(m.received, "%d-%b-%Y %H:%M:%S %z").date() >= since
                ]
            elif args[0] == "HEADER":
                wanted_id = args[2].strip('"')
                found = [m.uid for m in mails if _message_id(m.raw) == wanted_id]
            else:
                key, value = args[0], args[1].strip('"').lower()
                found = [m.uid for m in mails if value in (m.sender if key == "FROM" else m.to)]
            return "OK", [" ".join(map(str, found)).encode()]
        if command == "FETCH":
            wanted = {int(u) for u in str(args[0]).split(",")}
            data: builtins.list[Any] = []
            if args[1] == "(UID INTERNALDATE)":
                return "OK", [
                    f'{n} (UID {m.uid} INTERNALDATE "{m.received}")'.encode()
                    for n, m in enumerate(mails, 1)
                    if m.uid in wanted
                ]
            for index, mail in enumerate(mails, 1):
                if mail.uid in wanted:
                    head = f"{index} (UID {mail.uid} RFC822.SIZE {len(mail.raw)} BODY[]<0> "
                    data.append((f"{head}{{{len(mail.raw)}}}".encode(), mail.raw))
                    data.append(b")")
            return "OK", data
        if command == "MOVE":
            uid, target = int(args[0]), args[1].strip('"')
            moving = next(m for m in mails if m.uid == uid)
            mails.remove(moving)
            self.folders.setdefault(target, []).append(moving)
            return "OK", [b"MOVE completed"]
        raise AssertionError(f"unexpected UID {command}")

    def owner_moves(self, source: str, uid: int, target: str) -> int:
        """The owner moves a message in their mail app: it gets a new UID in `target`."""
        mails = self.folders[source]
        moving = next(m for m in mails if m.uid == uid)
        mails.remove(moving)
        return self.add(target, moving.raw, sender=moving.sender, to=moving.to)

    def logout(self) -> Response:
        self._accept("LOGOUT")
        return "BYE", [b"logging out"]

    def changes(self) -> builtins.list[str]:
        """Accepted commands that could change the mailbox."""
        return [c for c in self.commands if re.match(r"(SELECT|CREATE|UID MOVE)\b", c)]


def _message_id(raw: bytes) -> str:
    return str(email.message_from_bytes(raw).get("Message-ID", "")).strip()
