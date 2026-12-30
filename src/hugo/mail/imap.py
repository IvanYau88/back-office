"""The only code that talks to the mail server.

`GuardedIMAP` is `imaplib.IMAP4_SSL` with one change: every command passes through
`policy.check_command` before it is sent, at the lowest level `imaplib` has (`_command`). So
even a call such as `expunge()` or `store()` written by mistake anywhere in Hugo is refused
before it reaches the server. It connects only to an allow-listed host, on port 993, with
certificate checks on.

`MailClient` is what the rest of Hugo uses: list folders, open one, find recent messages,
fetch them without marking them read, look up sender history, and, in a live run only, create
`Hugo/` folders and move mail into them.
"""

import contextlib
import imaplib
import re
import ssl
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from hugo.mail.policy import (
    IMAP_PORT,
    MailPolicyError,
    check_command,
    check_host,
    is_hugo_folder,
)
from hugo.secrets_env import YahooAccount

FETCH_BYTES = 65_536  # the first 64 KB of a message is enough for headers and a snippet
_LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)')
_UID = re.compile(rb"UID (\d+)")
# IMAP dates use English month names whatever the machine's language, so strftime is not used.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_INTERNALDATE = re.compile(
    rb'INTERNALDATE "([ \d]\d)-([A-Za-z]{3})-(\d{4}) (\d\d:\d\d:\d\d [+-]\d{4})"'
)
_SAFE_ADDRESS = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+")
# A Message-ID as servers write it, <local@host>, with nothing that could break out of a quoted
# search string.
_SAFE_MESSAGE_ID = re.compile(r"<[A-Za-z0-9!#$%&'*+/=?^_`{|}~.@-]{3,250}>")
_JUNK_NAMES = ("bulk", "bulk mail", "spam", "junk", "junk e-mail", "junk email")
_SENT_NAMES = ("sent", "sent items", "sent mail", "sent messages")
_ARCHIVE_NAMES = ("archive",)


class MailError(Exception):
    """The mail server could not be reached or refused a command. Never holds a credential."""


type Response = tuple[str, list[Any]]
"""What every imaplib command returns: a status word and its data lines."""


class ImapConnection(Protocol):
    capabilities: tuple[str, ...]

    def login(self, user: str, password: str) -> Response: ...

    def list(self, directory: str = ..., pattern: str = ...) -> Response: ...

    def select(self, mailbox: str = ..., readonly: bool = ...) -> Response: ...

    def response(self, code: str) -> Response: ...

    def uid(self, command: str, *args: Any) -> Response: ...

    def create(self, mailbox: str) -> Response: ...

    def logout(self) -> Response: ...


class GuardedIMAP(imaplib.IMAP4_SSL):
    def __init__(self, host: str, *, live: bool, timeout: float) -> None:
        check_host(host, IMAP_PORT)
        self._hugo_live = live  # set first: connecting already sends CAPABILITY
        super().__init__(host, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=timeout)

    def _command(self, name: str, *args: Any) -> Any:
        check_command(name, args, live=self._hugo_live)
        return super()._command(name, *args)  # type: ignore[misc]  # private, not in the stubs


@dataclass(frozen=True)
class Folder:
    name: str
    flags: tuple[str, ...]


@dataclass(frozen=True)
class Mailboxes:
    """The folders triage reads, found with LIST, never assumed."""

    inbox: Folder
    junk: Folder | None
    sent: Folder | None
    junk_found_by: str  # "special-use flag", "name", or "not found"
    archive: Folder | None
    archive_found_by: str  # "special-use flag", "name", or "not found"


@dataclass(frozen=True)
class FetchedMail:
    folder: str
    uidvalidity: int
    uid: int
    size: int
    raw: bytes  # the first FETCH_BYTES of the message, never written anywhere


def connect(account: YahooAccount, *, host: str, live: bool, timeout: float = 30.0) -> MailClient:
    """Log in to `host` and return a client. The password is revealed only for LOGIN."""
    try:
        connection = GuardedIMAP(host, live=live, timeout=timeout)
    except MailPolicyError:
        raise
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailError(f"cannot connect to {host}: {_reason(exc)}") from None
    password = account.app_password.reveal()
    try:
        connection.login(account.address, password)
    except imaplib.IMAP4.error as exc:
        raise MailError(f"{host} refused the login: {_reason(exc, password)}") from None
    finally:
        del password
    return MailClient(connection, live=live)


class MailClient:
    def __init__(self, connection: ImapConnection, *, live: bool) -> None:
        self._conn = connection
        self._live = live
        self._selected: tuple[str, int] | None = None

    @property
    def live(self) -> bool:
        return self._live

    @property
    def can_move(self) -> bool:
        return "MOVE" in {c.upper() for c in self._conn.capabilities}

    def close(self) -> None:
        with contextlib.suppress(OSError, imaplib.IMAP4.error):
            self._conn.logout()

    # --- folders -------------------------------------------------------------------------

    def folders(self) -> list[Folder]:
        typ, data = self._call(self._conn.list, '""', "*")
        if typ != "OK":
            raise MailError("the server did not list its folders")
        found: list[Folder] = []
        for line in data:
            if not isinstance(line, bytes):
                continue
            match = _LIST_LINE.match(line)
            if match is None:
                continue
            flags = tuple(f.decode("ascii", "replace") for f in match.group("flags").split())
            if "\\Noselect" in flags or "\\NonExistent" in flags:
                continue
            found.append(Folder(_folder_name(match.group("name")), flags))
        return found

    def mailboxes(self) -> Mailboxes:
        folders = self.folders()
        inbox = next((f for f in folders if f.name.upper() == "INBOX"), None)
        if inbox is None:
            raise MailError("the server lists no INBOX")
        junk, junk_how = _find(folders, "\\Junk", _JUNK_NAMES)
        sent, _ = _find(folders, "\\Sent", _SENT_NAMES)
        archive, archive_how = _find(folders, "\\Archive", _ARCHIVE_NAMES)
        return Mailboxes(
            inbox=inbox,
            junk=junk,
            sent=sent,
            junk_found_by=junk_how,
            archive=archive,
            archive_found_by=archive_how,
        )

    def open(self, folder: str) -> int:
        """Open `folder`, read-only in a dry run, and return its UIDVALIDITY."""
        typ, _ = self._call(self._conn.select, _quote(folder), not self._live)
        if typ != "OK":
            raise MailError(f"cannot open folder {folder}")
        _, data = self._conn.response("UIDVALIDITY")
        value = data[0] if data else None
        text = value.decode("ascii", "replace") if isinstance(value, bytes) else str(value or "")
        if not text.strip().isdigit():
            raise MailError(f"the server gave no UIDVALIDITY for {folder}")
        uidvalidity = int(text.strip())
        self._selected = (folder, uidvalidity)
        return uidvalidity

    def uidnext(self) -> int:
        """The open folder's UIDNEXT, from the untagged response to its EXAMINE or SELECT.

        Every message that arrives later gets a UID at least this high, so comparing it with
        what triage already saw finds new mail without STATUS, which the allow-list refuses.
        """
        if self._selected is None:
            raise MailError("no folder is open")
        _, data = self._conn.response("UIDNEXT")
        value = data[0] if data else None
        text = value.decode("ascii", "replace") if isinstance(value, bytes) else str(value or "")
        if not text.strip().isdigit():
            raise MailError(f"the server gave no UIDNEXT for {self._selected[0]}")
        return int(text.strip())

    def ensure_folder(self, folder: str, existing: Iterable[Folder]) -> None:
        """Create `folder` under Hugo/ if it is not there yet. Live runs only."""
        if not is_hugo_folder(folder):
            raise MailPolicyError(f"{folder} is not under Hugo/")
        if any(f.name == folder for f in existing):
            return
        typ, _ = self._call(self._conn.create, _quote(folder))
        if typ != "OK":
            raise MailError(f"cannot create folder {folder}")

    # --- messages ------------------------------------------------------------------------

    def recent_uids(
        self, limit: int | None, *, below: int | None = None, above: int | None = None
    ) -> list[int]:
        """The `limit` newest message UIDs in the open folder, newest first, or all of them
        when `limit` is None.

        With `below`, only UIDs lower than it: mail that arrived before that message. With
        `above`, only UIDs higher than it: mail that arrived after that message.
        """
        typ, data = self._call(self._conn.uid, "SEARCH", "ALL")
        if typ != "OK":
            raise MailError("the server refused a search")
        uids = [int(u) for u in b" ".join(d for d in data if isinstance(d, bytes)).split()]
        if below is not None:
            uids = [uid for uid in uids if uid < below]
        if above is not None:
            uids = [uid for uid in uids if uid > above]
        return sorted(uids, reverse=True)[:limit]

    def received_since(self, day: date) -> dict[int, datetime]:
        """When each message in the open folder arrived, by UID, from the day before `day` on:
        the server searches by its own calendar, so the caller compares the exact times."""
        since = day - timedelta(days=1)
        wanted = f"{since.day}-{_MONTHS[since.month - 1]}-{since.year}"
        typ, data = self._call(self._conn.uid, "SEARCH", "SINCE", wanted)
        if typ != "OK":
            raise MailError("the server refused a search")
        uids = b" ".join(d for d in data if isinstance(d, bytes)).split()
        if not uids:
            return {}
        typ, data = self._call(
            self._conn.uid, "FETCH", b",".join(uids).decode("ascii"), "(UID INTERNALDATE)"
        )
        if typ != "OK":
            raise MailError("the server refused a fetch")
        found: dict[int, datetime] = {}
        for line in data:
            if not isinstance(line, bytes):
                continue
            uid, at = _UID.search(line), _INTERNALDATE.search(line)
            if uid is not None and at is not None:
                number, month, year, clock = (g.decode("ascii") for g in at.groups())
                found[int(uid.group(1))] = datetime.strptime(
                    f"{year}-{_MONTHS.index(month.title()) + 1}-{number.strip()} {clock}",
                    "%Y-%m-%d %H:%M:%S %z",
                )
        return found

    def fetch(self, uids: Sequence[int]) -> list[FetchedMail]:
        """The first 64 KB of each message, fetched with BODY.PEEK so nothing is marked read."""
        if self._selected is None:
            raise MailError("no folder is open")
        if not uids:
            return []
        folder, uidvalidity = self._selected
        items = f"(UID RFC822.SIZE BODY.PEEK[]<0.{FETCH_BYTES}>)"
        typ, data = self._call(self._conn.uid, "FETCH", ",".join(map(str, uids)), items)
        if typ != "OK":
            raise MailError("the server refused a fetch")
        found: list[FetchedMail] = []
        for part in data:
            if not isinstance(part, tuple) or len(part) < 2:
                continue
            head, body = part[0], part[1]
            uid = _UID.search(head)
            size = re.search(rb"RFC822\.SIZE (\d+)", head)
            if uid is None:
                continue
            found.append(
                FetchedMail(
                    folder=folder,
                    uidvalidity=uidvalidity,
                    uid=int(uid.group(1)),
                    size=int(size.group(1)) if size else len(body),
                    raw=bytes(body),
                )
            )
        order = {uid: index for index, uid in enumerate(uids)}
        return sorted(found, key=lambda mail: order.get(mail.uid, len(order)))

    def count_each(self, folder: str, key: str, addresses: Sequence[str]) -> dict[str, int | None]:
        """How many messages in `folder` have each address in the FROM or TO header.

        The folder is opened once for all of them. An address that cannot be searched safely,
        a search that fails, or a folder that will not open gives None, so the caller treats
        that history as unknown.
        """
        found = self.search_each(folder, key, addresses)
        return {address: None if uids is None else len(uids) for address, uids in found.items()}

    def search_each(
        self, folder: str, key: str, addresses: Sequence[str]
    ) -> dict[str, list[int] | None]:
        """The UIDs in `folder` with each address in the FROM or TO header, newest first.

        As `count_each`: one open for all of them, and None where the search could not be made.
        """
        found: dict[str, list[int] | None] = dict.fromkeys(addresses)
        if key not in ("FROM", "TO") or not addresses:
            return found
        try:
            if self._selected is None or self._selected[0] != folder:
                self.open(folder)
        except MailError:
            return found
        for address in found:
            if _SAFE_ADDRESS.fullmatch(address) is None:
                continue
            try:
                typ, data = self._call(self._conn.uid, "SEARCH", key, f'"{address}"')
            except MailError:
                continue
            if typ == "OK":
                uids = b" ".join(d for d in data if isinstance(d, bytes)).split()
                found[address] = sorted((int(u) for u in uids), reverse=True)
        return found

    def find_message_ids(
        self, folder: str, message_ids: Sequence[str]
    ) -> dict[str, list[int] | None]:
        """The UIDs in `folder` whose Message-ID header is each of `message_ids`.

        Read-only, one open for all of them. An id that cannot be searched safely, a search
        that fails, or a folder that will not open gives None: unknown, never "not there".
        """
        found: dict[str, list[int] | None] = dict.fromkeys(message_ids)
        if not message_ids:
            return found
        try:
            if self._selected is None or self._selected[0] != folder:
                self.open(folder)
        except MailError:
            return found
        for message_id in found:
            if _SAFE_MESSAGE_ID.fullmatch(message_id) is None:
                continue
            try:
                typ, data = self._call(
                    self._conn.uid, "SEARCH", "HEADER", "Message-ID", f'"{message_id}"'
                )
            except MailError:
                continue
            if typ == "OK":
                uids = b" ".join(d for d in data if isinstance(d, bytes)).split()
                found[message_id] = sorted(int(u) for u in uids)
        return found

    def move(self, uid: int, folder: str) -> None:
        """Move one message into a Hugo/ folder. Live runs only, on a server that offers MOVE."""
        if not self.can_move:
            raise MailPolicyError("the server does not offer MOVE, so Hugo moves nothing")
        typ, _ = self._call(self._conn.uid, "MOVE", str(uid), _quote(folder))
        if typ != "OK":
            raise MailError(f"the server refused to move a message to {folder}")

    def _call(self, method: Any, *args: Any) -> Response:
        try:
            result: Response = method(*args)
        except MailPolicyError:
            raise
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailError(f"the mail server failed: {_reason(exc)}") from None
        return result


def _find(folders: Sequence[Folder], flag: str, names: Sequence[str]) -> tuple[Folder | None, str]:
    for folder in folders:
        if flag in folder.flags:
            return folder, "special-use flag"
    for folder in folders:
        if folder.name.lower() in names:
            return folder, "name"
    return None, "not found"


def _folder_name(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return text


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _reason(exc: BaseException, password: str | None = None) -> str:
    text = str(exc) or type(exc).__name__
    if password:
        text = text.replace(password, "<redacted>")
    return text[:200]
