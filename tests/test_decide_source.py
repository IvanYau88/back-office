"""The account label rule in the cloud switch must accept exactly what a Gmail label accepts."""

import pytest

from back_office.decide.source import Source, check_fields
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


def gmail_accepts(label: str) -> bool:
    try:
        check_label(label)
    except AccountLabelError:
        return False
    return True


def source_accepts(label: str) -> bool:
    try:
        check_fields(label, None)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("label", LABELS)
def test_the_source_label_rule_agrees_with_the_gmail_rule(label: str) -> None:
    assert source_accepts(label) is gmail_accepts(label)


def test_a_source_is_built_for_exactly_the_labels_gmail_accepts() -> None:
    for label in LABELS:
        if gmail_accepts(label):
            assert Source(label).account == label
        else:
            with pytest.raises(ValueError, match="source account"):
                Source(label)
