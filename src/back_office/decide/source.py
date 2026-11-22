"""Where content came from, and the carrier that binds content to it.

Two shapes, kept apart on purpose:

- `Source` is one entry the captain writes in the config: a mail account label, and optionally
  one Gmail label id (`folder`). The per-source switch (`switch.py`) is keyed on these.
- `MailSource` is where one piece of mail came from: the account label the mail was fetched
  with, and every Gmail label id the API returned for it.

`Content` carries the text `decide()` judges together with its `MailSource`. Only the Gmail
builder (`back_office.gmail.content`) attaches a source, from the account it fetched with and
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
MAX_FOLDER_CHARS = 255


@dataclass(frozen=True)
class Source:
    """One config entry: a mail account label, and a Gmail label id in it, or no folder.

    No folder means the whole account is switched on, every label in it included. A folder is
    a Gmail label id as the API returns it, such as `INBOX` or `Label_12`, and means only mail
    whose labels are all switched on. Label ids are compared exactly: no case folding,
    trimming, or normalisation, and a label's display name never matches.
    """

    account: str
    folder: str | None = None

    def __post_init__(self) -> None:
        check_fields(self.account, self.folder)

    def describe(self) -> str:
        """A short label for messages. It holds only what the captain wrote in the config."""
        return self.account if self.folder is None else f"{self.account}/{self.folder}"


def check_fields(account: object, folder: object) -> tuple[str, str | None]:
    """Return (account, folder) if both are well formed, else raise ValueError."""
    if type(account) is not str or not ACCOUNT_LABEL.fullmatch(account):
        raise ValueError(
            "a source account must be a label of 1 to 32 lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit"
        )
    if folder is None:
        return account, None
    return account, check_folder(folder)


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
    """Where one piece of mail came from: the account label it was fetched with, and every
    Gmail label id the API returned for it (for a thread, for any of its messages).

    It is a plain value. What makes it trustworthy is that only the Gmail builder can put one
    in a `Content`. The switch allows it only if the whole account is switched on, or every
    one of its labels is (the strictest rule). Mail with no label is covered only by a
    whole-account entry.
    """

    account: str
    labels: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        check_fields(self.account, None)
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

    Refused: a repeated entry, and a folder entry for an account that is already switched on as
    a whole, because it is unclear whether the captain meant the folder alone.
    """
    checked = tuple(entries)
    for entry in checked:
        if type(entry) is not Source:
            raise ValueError("a switched-on source must be a Source")
        check_fields(entry.account, entry.folder)
    if len(set(checked)) != len(checked):
        raise ValueError("a source is listed more than once")
    whole = {entry.account for entry in checked if entry.folder is None}
    for entry in checked:
        if entry.folder is not None and entry.account in whole:
            raise ValueError(
                f"account '{entry.account}' is switched on as a whole, so the folder entry "
                f"'{entry.describe()}' is ambiguous: list the account alone or only its folders"
            )
    return checked
