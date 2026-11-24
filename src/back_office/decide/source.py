"""Where content came from, and the carrier that binds content to it.

Two shapes, kept apart on purpose:

- `Source` is one entry the captain writes in the config: the email address of a mailbox, and
  optionally one Gmail label id (`folder`). The per-source switch (`switch.py`) is keyed on these.
- `MailSource` is where one piece of mail came from: the address of the mailbox it was fetched
  from, as Google's profile endpoint proved it when the mailbox was opened, the account label
  the captain gave that sign-in, and every Gmail label id the API returned for the mail.

The switch matches on the proven address only. The account label is a display name: the captain
picks it, so it decides nothing about what may be sent.

`Content` carries the text `decide()` judges together with its `MailSource`. Only the Gmail
builder (`back_office.gmail.content`) attaches a source, from the mailbox it fetched from and
the API's label ids, never from headers or body text. Content built anywhere else has no
source, so it is never sent to the cloud backend. Every field is validated when it is built
and again whenever the switch reads it, so a malformed source can never match an entry.
"""

import re
from collections.abc import Iterable
from dataclasses import InitVar, dataclass, field
from typing import Final

# The same rule as a Gmail account label (`back_office.gmail.storage.check_label`), copied here
# because config.py imports this module and the Gmail package imports config.py.
# `tests/test_decide_source.py` fails if the two ever differ.
ACCOUNT_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
ADDRESS = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")
MAX_FOLDER_CHARS = 255


@dataclass(frozen=True)
class Source:
    """One config entry: a mailbox's email address, and a Gmail label id in it, or no folder.

    The address is the one `back-office gmail-status` shows for the mailbox, in lowercase. No
    folder means the whole mailbox is switched on, every label in it included. A folder is a
    Gmail label id as the API returns it, such as `INBOX` or `Label_12`, and means only mail
    whose labels are all switched on. Label ids are compared exactly: no case folding,
    trimming, or normalisation, and a label's display name never matches.
    """

    address: str
    folder: str | None = None

    def __post_init__(self) -> None:
        check_fields(self.address, self.folder)

    def describe(self) -> str:
        """A short label for messages. It holds only what the captain wrote in the config."""
        return self.address if self.folder is None else f"{self.address}/{self.folder}"


def check_address(address: object) -> str:
    """Return `address` if it is a well formed ASCII mailbox address in lowercase, else raise.

    Addresses are compared exactly, so there is one spelling: the one `canonical_address` gives.
    A non-ASCII address is refused outright: Unicode case folding maps distinct addresses to
    one key (`straße` to `strasse`, the Kelvin sign to `k`), so it could let the switch allow
    a mailbox it does not name.
    """
    if (
        type(address) is not str
        or not address.isascii()
        or not ADDRESS.fullmatch(address)
        or not address.isprintable()
        or address != address.lower()
    ):
        raise ValueError(
            "a source address must be a mailbox's ASCII email address in lowercase, "
            "such as you@example.com"
        )
    return address


def canonical_address(address: object) -> str:
    """The one spelling of an email address the switch compares: ASCII letter case does not
    count, and nothing else is changed. A non-ASCII address is refused, never folded."""
    if type(address) is str and address.isascii():
        return check_address(address.lower())
    return check_address(address)


def same_address(a: object, b: object) -> bool:
    """Whether `a` and `b` are the same mailbox under the switch's rule (`canonical_address`).
    Surrounding whitespace does not count. An address that rule refuses matches nothing."""
    try:
        first = canonical_address(a.strip() if type(a) is str else a)
        second = canonical_address(b.strip() if type(b) is str else b)
    except ValueError:
        return False
    return first == second


def check_account(account: object) -> str:
    """Return `account`, a display label, if it is well formed, else raise ValueError."""
    if type(account) is not str or not ACCOUNT_LABEL.fullmatch(account):
        raise ValueError(
            "a source account must be a label of 1 to 32 lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit"
        )
    return account


def check_fields(address: object, folder: object) -> tuple[str, str | None]:
    """Return (address, folder) if both are well formed, else raise ValueError."""
    checked = check_address(address)
    return checked, None if folder is None else check_folder(folder)


def check_folder(folder: object) -> str:
    """Return `folder`, a Gmail label id, if it is well formed, else raise ValueError."""
    if (
        type(folder) is not str
        or not folder
        or len(folder) > MAX_FOLDER_CHARS
        or not folder.isprintable()
        or folder != folder.strip()
    ):
        raise ValueError(
            f"a source folder must be printable text of 1 to {MAX_FOLDER_CHARS} characters "
            "with no space at either end"
        )
    return folder


def check_labels(labels: object) -> frozenset[str]:
    """Return `labels` if it is exactly a frozenset of well formed label ids, else raise."""
    if type(labels) is not frozenset:
        raise ValueError("mail labels must be a frozenset of Gmail label ids")
    for label in labels:
        check_folder(label)
    return labels


@dataclass(frozen=True)
class MailSource:
    """Where one piece of mail came from: the mailbox it was fetched from, and every Gmail
    label id the API returned for it (for a thread, for any of its messages).

    `address` is the mailbox's address as Google's profile endpoint returned it when `connect`
    opened the mailbox. It is the only field that says whose mail this is, and the only one the
    switch matches. `account` is the captain's label for that sign-in, kept for display and the
    step log, and decides nothing.

    It is a plain value. What makes it trustworthy is that only the Gmail builder can put one
    in a `Content`. The switch allows it only if the whole mailbox is switched on, or every
    one of its labels is (the strictest rule). Mail with no label is covered only by a
    whole-mailbox entry.
    """

    account: str
    address: str
    labels: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        check_account(self.account)
        check_address(self.address)
        check_labels(self.labels)


_CONTENT_MINT: Final = object()


@dataclass(frozen=True)
class Content:
    """The text `decide()` judges, bound to the `MailSource` it came from.

    `Content(text)` has no source: it is decided on this machine and never sent to the cloud
    backend. Only `back_office.gmail.content` builds content with a source, so headers, body
    text, or a caller cannot pick one. `tests/test_decide_boundary.py` checks that no other
    module touches the mint. The text is never printed in a repr.
    """

    text: str = field(repr=False)
    source: MailSource | None = None
    _mint: InitVar[object] = None

    def __post_init__(self, _mint: object) -> None:
        if type(self.text) is not str:
            raise TypeError("content text must be a string")
        if self.source is not None:
            if _mint is not _CONTENT_MINT:
                raise TypeError("only the Gmail builder can give content a source")
            if type(self.source) is not MailSource:
                raise TypeError("a content source must be a MailSource")


def check_entries(entries: Iterable[Source]) -> tuple[Source, ...]:
    """Return the config entries if they are unambiguous, else raise ValueError.

    Refused: a repeated entry, and a folder entry for a mailbox that is already switched on as
    a whole, because it is unclear whether the captain meant the folder alone.
    """
    checked = tuple(entries)
    for entry in checked:
        if type(entry) is not Source:
            raise ValueError("a switched-on source must be a Source")
        check_fields(entry.address, entry.folder)
    if len(set(checked)) != len(checked):
        raise ValueError("a source is listed more than once")
    whole = {entry.address for entry in checked if entry.folder is None}
    for entry in checked:
        if entry.folder is not None and entry.address in whole:
            raise ValueError(
                f"mailbox '{entry.address}' is switched on as a whole, so the folder entry "
                f"'{entry.describe()}' is ambiguous: list the mailbox alone or only its folders"
            )
    return checked
