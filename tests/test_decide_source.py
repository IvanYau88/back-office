"""What the cloud switch accepts as a mailbox address and as a display label.

The switch matches a mailbox by its address, in one spelling. The account label is only shown,
and its rule must accept exactly what a Gmail account label accepts.
"""

import pytest

from back_office.decide.source import (
    MailSource,
    Source,
    canonical_address,
    check_account,
    check_address,
)
from back_office.gmail.errors import AccountLabelError
from back_office.gmail.storage import check_label

LABELS = [
    "personal",
    "a",
    "0",
    "work-2",
    "a_b",
    "a" * 32,
    "a" * 33,
    "",
    "-a",
    "_a",
    "A",
    "Personal",
    "a b",
    "a.b",
    "a/b",
    "../x",
    "a\n",
    "é",
    "a\x00",
    " a",
]
ADDRESS = "captain@example.com"


def gmail_accepts(label: str) -> bool:
    try:
        check_label(label)
    except AccountLabelError:
        return False
    return True


def source_accepts(label: str) -> bool:
    try:
        check_account(label)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("label", LABELS)
def test_the_source_label_rule_agrees_with_the_gmail_rule(label: str) -> None:
    assert source_accepts(label) is gmail_accepts(label)


def test_a_mail_source_is_built_for_exactly_the_labels_gmail_accepts() -> None:
    for label in LABELS:
        if gmail_accepts(label):
            assert MailSource(label, ADDRESS).account == label
        else:
            with pytest.raises(ValueError, match="source account"):
                MailSource(label, ADDRESS)


@pytest.mark.parametrize("label", [label for label in LABELS if "@" not in label])
def test_an_account_label_is_never_a_config_entry(label: str) -> None:
    with pytest.raises(ValueError, match="source address"):
        Source(label)


@pytest.mark.parametrize(
    ("written", "address"),
    [
        (ADDRESS, ADDRESS),
        ("Captain@Example.COM", ADDRESS),
        ("first.last+tag@mail.example.org", "first.last+tag@mail.example.org"),
        ("Kate@Example.com", "kate@example.com"),
        # Second Opus review C1: `casefold` turned these into another address's key, so a
        # configured strasse@example.com allowed a proven straße@example.com, and the Kelvin
        # sign K (U+212A) made Kate@example.com match kate@example.com. A non-ASCII address is
        # refused outright, so no two distinct addresses can share a key.
        ("straße@example.com", None),
        ("\u212aate@example.com", None),
    ],
)
def test_an_address_has_one_spelling_and_letter_case_does_not_count(
    written: str, address: str | None
) -> None:
    if address is None:
        for check in (canonical_address, check_address, Source):
            with pytest.raises(ValueError, match="source address"):
                check(written)
        return
    assert canonical_address(written) == address
    assert check_address(address) == address
    assert Source(address).address == address
    assert Source(address).describe() == address
    assert Source(address, "Label_7").describe() == f"{address}/Label_7"


@pytest.mark.parametrize(
    "bad", ["", "personal", f" {ADDRESS}", f"{ADDRESS}\n", "a@b@c", "@b", "a@", None, 3, b"a@b"]
)
def test_what_is_not_an_address_is_refused_not_repaired(bad: object) -> None:
    with pytest.raises(ValueError, match="source address"):
        canonical_address(bad)
    with pytest.raises(ValueError, match="source address"):
        check_address(bad)
