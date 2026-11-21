"""What a piece of content came from: a mail account label, and optionally one folder.

A `Source` is the unit the per-source switch (`switch.py`) is keyed on. It is validated when
it is built and again whenever the switch reads it, so a malformed source can never match an
entry in the config.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

# The same rule as a Gmail account label (`back_office.gmail.storage.check_label`), copied here
# because config.py imports this module and the Gmail package imports config.py.
# `tests/test_decide_source.py` fails if the two ever differ.
ACCOUNT_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
MAX_FOLDER_CHARS = 255


@dataclass(frozen=True)
class Source:
    """A mail account label, and a folder inside it, or no folder for the whole account.

    As an entry in the config, no folder means the whole account is switched on, every folder
    in it included. A folder means only that folder. As the source of some content, no folder
    means the content is not tied to one folder, so only a whole-account entry covers it.
    Folder names are compared exactly: no case folding, trimming, or normalisation.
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
    return account, folder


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
