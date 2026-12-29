"""Who controls each fetched field, and the check that Hugo's own words never carry text an
email's sender (or a feed) wrote.

What a reply sees (`Data.reply_facts`) is code's: titles, figures, and rows. A row's fields
are code- or owner-controlled only if their key is in `CODE_KEYS`: the sender's address, a
label, a date, whether it needs the owner, a job's stage and dates, and the money fields code
computed or the owner typed (holdings, metrics, screen matches). Every other row field is
sender-controlled, so a new tool's free text is guarded by default: an email's subject,
excerpt, and display name, a job's company and role (quoted from an email), a headline, and
an item's text.

`sender_text_problems` refuses a reply that repeats sender-controlled text: any run of
`RUN_WORDS` words from it, compared after case, punctuation, spacing, accents, invisible
characters, and look-alike letters are taken out, and any phone number, link, email address,
or amount that code-controlled text does not hold. Cards may still show such text, escaped,
in its own column; only the reply line, written and spoken, is guarded.
This module never imports the model.
"""

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

RUN_WORDS = 4  # this many words in a row from a sender's text is a quote

# Row keys whose values code computed or the owner typed (case matters: an item's "what" and
# "detail" may carry an email's subject, while the waiting tool's "What" and "Detail" are code's).
CODE_KEYS = frozenset(
    {
        # an email: its address, Hugo's label, and code's date and verdict
        "Date",
        "From",
        "Label",
        "Needs you",
        # what waits on the owner
        "When",
        "Area",
        "What",
        "Detail",
        # the owner's notes: their own words, and code's on where a line is from
        "Your words",
        "Source",
        "Kind",
        # job applications: the company and the role were quoted from an email, so they are
        # the sender's; the stage and the dates are code's
        "Stage",
        "Last news",
        "Next step",
        # money
        "Account",
        "Holding",
        "Shares",
        "Value",
        "Metric",
        "What it means",
        "Ticker",
        "Name",
        "Rule",
        "Facts",
    }
)
# Top-level keys of a reply fact: all written by code.
_TOP_KEYS = frozenset({"about", "figures", "first", "latest", "more", "nothing"})

# What a retry is told, by the field it quoted.
_QUOTED = {
    "Subject": "do not quote the subject; describe it in your own words by its label",
    "Excerpt": "do not quote the excerpt; describe the email in your own words by its label",
    "Sender name": "do not repeat the sender's display name at length; name the sender by its "
    "address",
    "Headline": "do not quote the headline; say what it is about in your own words",
    "Company": "do not repeat a company's name at length; name it in a word or two",
    "Role": "do not quote the role's title; say the company and the stage",
}
_QUOTED_ANY = "do not quote an email's own text; describe it in your own words by its label"
TOKENS = (
    "do not repeat a phone number, link, email address, or amount that only an email's own "
    "text gives; describe the email by its sender and label"
)
INVISIBLE = "write plain text, with no invisible characters"
PROBLEM_PREFIXES = ("do not quote", "do not repeat", INVISIBLE)

# Letters from other scripts that look like Latin ones, after casefolding.
_CONFUSABLES = str.maketrans(
    {
        "\N{CYRILLIC SMALL LETTER A}": "a",
        "\N{CYRILLIC SMALL LETTER IE}": "e",
        "\N{CYRILLIC SMALL LETTER IO}": "e",
        "\N{CYRILLIC SMALL LETTER O}": "o",
        "\N{CYRILLIC SMALL LETTER ER}": "p",
        "\N{CYRILLIC SMALL LETTER ES}": "c",
        "\N{CYRILLIC SMALL LETTER U}": "y",
        "\N{CYRILLIC SMALL LETTER HA}": "x",
        "\N{CYRILLIC SMALL LETTER KA}": "k",
        "\N{CYRILLIC SMALL LETTER EN}": "h",
        "\N{CYRILLIC SMALL LETTER TE}": "t",
        "\N{CYRILLIC SMALL LETTER EM}": "m",
        "\N{CYRILLIC SMALL LETTER VE}": "b",
        "\N{CYRILLIC SMALL LETTER GHE}": "r",
        "\N{CYRILLIC SMALL LETTER BYELORUSSIAN-UKRAINIAN I}": "i",
        "\N{CYRILLIC SMALL LETTER YI}": "i",
        "\N{CYRILLIC SMALL LETTER JE}": "j",
        "\N{CYRILLIC SMALL LETTER DZE}": "s",
        "\N{CYRILLIC SMALL LETTER KOMI DE}": "d",
        "\N{CYRILLIC SMALL LETTER SHHA}": "h",
        "\N{CYRILLIC SMALL LETTER PALOCHKA}": "l",
        "\N{CYRILLIC SMALL LETTER QA}": "q",
        "\N{CYRILLIC SMALL LETTER WE}": "w",
        "\N{GREEK SMALL LETTER ALPHA}": "a",
        "\N{GREEK SMALL LETTER BETA}": "b",
        "\N{GREEK SMALL LETTER EPSILON}": "e",
        "\N{GREEK SMALL LETTER ETA}": "n",
        "\N{GREEK SMALL LETTER IOTA}": "i",
        "\N{GREEK SMALL LETTER KAPPA}": "k",
        "\N{GREEK SMALL LETTER MU}": "u",
        "\N{GREEK SMALL LETTER NU}": "v",
        "\N{GREEK SMALL LETTER OMICRON}": "o",
        "\N{GREEK SMALL LETTER RHO}": "p",
        "\N{GREEK SMALL LETTER TAU}": "t",
        "\N{GREEK SMALL LETTER UPSILON}": "u",
        "\N{GREEK SMALL LETTER CHI}": "x",
        "\N{GREEK SMALL LETTER FINAL SIGMA}": "c",
        "\N{LATIN SMALL LETTER DOTLESS I}": "i",
        "\N{LATIN SMALL LETTER SCRIPT G}": "g",
    }
)
_WORD = re.compile(r"[^\W_]+")
_URL = re.compile(r"(?:[a-z][a-z0-9+.-]*://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/[^\s\"'<>]*)?")
_EMAIL = re.compile(r"[a-z0-9._%+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,}")
_PHONE = re.compile(r"\+?\(?\d[\d\s().-]{5,}\d")
_AMOUNT = re.compile(
    r"[$€£¥₹]\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s?(?:dollars?|usd|euros?|eur|pounds?|gbp|cents?|bucks)\b"
)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def clean(text: str) -> str:
    """Text as the check compares it: compatibility forms folded (fullwidth, math letters),
    invisible format characters (zero-width spaces and joiners, soft hyphens) and accents
    dropped, case folded, and look-alike letters from other scripts read as Latin."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return text.casefold().translate(_CONFUSABLES)


def words(text: str) -> list[str]:
    """The words of `clean(text)`: punctuation and spacing are not part of a word."""
    return _WORD.findall(clean(text))


def _runs(text: str) -> set[tuple[str, ...]]:
    found = words(text)
    return {tuple(found[i : i + RUN_WORDS]) for i in range(len(found) - RUN_WORDS + 1)}


def _values(value: object) -> Iterator[str]:
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from _values(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _values(v)
    else:
        yield str(value)


def split_found(found: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[tuple[str, str]]]:
    """What a reply saw, split by who controls it: code's text, and each sender-controlled
    value with its key. A row field is code's only if its key is in `CODE_KEYS`; anything
    unknown counts as the sender's."""
    code: list[str] = []
    sender: list[tuple[str, str]] = []
    for fact in found:
        for key, value in fact.items():
            if key != "rows":
                if key not in _TOP_KEYS:
                    sender.extend((key, v) for v in _values(value))
                else:
                    code.extend(_values(value))
                continue
            for row in value if isinstance(value, list) else [value]:
                if not isinstance(row, Mapping):
                    sender.extend((key, v) for v in _values(row))
                    continue
                for field, cell in row.items():
                    code.append(str(field))  # a key is code's own word
                    if field in CODE_KEYS:
                        code.extend(_values(cell))
                    else:
                        sender.extend((str(field), v) for v in _values(cell))
    return code, sender


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _amount(number: str) -> str:
    return number.replace(",", "")


def sender_text_problems(text: str, found: Sequence[Mapping[str, Any]]) -> list[str]:
    """Why a reply may not be said in Hugo's voice: it repeats a sender's words, or a phone
    number, link, email address, or amount that only a sender's text gives."""
    problems: list[str] = []
    if any(unicodedata.category(c) in {"Cf", "Cc", "Co"} for c in text):
        problems.append(INVISIBLE)
    code, sender = split_found(found)
    code_runs: set[tuple[str, ...]] = set()
    for value in code:
        code_runs |= _runs(value)
    said = _runs(text)
    quoted: list[str] = []
    for field, value in sender:
        if (said & _runs(value)) - code_runs:
            message = _QUOTED.get(field, _QUOTED_ANY)
            if message not in quoted:
                quoted.append(message)
    problems.extend(quoted)
    if _stray_tokens(clean(text), [clean(v) for v in code]):
        problems.append(TOKENS)
    return problems


def _stray_tokens(said: str, code: Sequence[str]) -> list[str]:
    """Phone numbers, links, email addresses, and amounts in `said` that code's text lacks."""
    code_text = "\n".join(code)
    code_digits = [_digits(c) for c in code]
    code_amounts = {_amount(n) for c in code for n in _NUMBER.findall(c.replace(",", ""))}
    stray: list[str] = []
    addresses = _EMAIL.findall(said)
    stray += [a for a in addresses if a not in code_text]
    rest = _EMAIL.sub(" ", said)
    links = [u.rstrip(".,;:!?)") for u in _URL.findall(rest)]
    stray += [u for u in links if u not in code_text]
    for phone in _PHONE.findall(said):
        digits = _digits(phone)
        if len(digits) >= 7 and not any(digits in d for d in code_digits):
            stray.append(phone)
    for match in _AMOUNT.finditer(said):
        number = _amount(match.group(1) or match.group(2))
        if number not in code_amounts:
            stray.append(match.group(0))
    return stray


def is_sender_problem(problem: str) -> bool:
    """Whether a reply problem came from this check, for the eval's count."""
    return problem.startswith(PROBLEM_PREFIXES)


__all__ = [
    "CODE_KEYS",
    "RUN_WORDS",
    "clean",
    "is_sender_problem",
    "sender_text_problems",
    "split_found",
    "words",
]
