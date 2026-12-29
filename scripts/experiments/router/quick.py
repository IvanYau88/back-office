# ruff: noqa: E501  prompts, questions and patterns are easier to read unbroken
"""The plain-code part of the router test: sums, dates, and which requests look private.

`answer` gives the exact answer or None, and never guesses: a request it does not read fully goes
on to the next step. `private` is a word list, so it can miss.
"""

import ast
import operator
import re
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from fractions import Fraction

_WORDS = {
    "multiplied by|times|\N{MULTIPLICATION SIGN}": "*",
    "divided by|over|\N{DIVISION SIGN}": "/",
    r"plus|add(?:ed to)?": "+",
    "minus|less|take away|\N{MINUS SIGN}": "-",
    r"squared": "**2",
    r"cubed": "**3",
    r"(?:%|percent|per cent) of": "/100*",
}
_LEAD = re.compile(
    r"^(?:hi|hey|please|can you|could you|what(?:'s| is)|how much is|calculate|compute"
    r"|work out|do|tell me)\s+",
    re.IGNORECASE,
)
_CALC = re.compile(
    r"^(?:open|use|start) (?:the )?calculator (?:and|to) |(?: (?:in|on|with|using) (?:the )?calculator)$",
    re.IGNORECASE,
)
_OPS: dict[type[ast.operator], Callable[[Fraction, Fraction], Fraction]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_MONTHS = "january february march april may june july august september october november december"
_MONTH = {m: n for n, m in enumerate(_MONTHS.split(), 1)}
_NUMBER = dict(
    zip(
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"],
        range(1, 11),
        strict=True,
    )
)
_DATE = (
    rf"(?:(?P<d>\d{{1,2}})(?:st|nd|rd|th)? (?:of )?(?P<m>{'|'.join(_MONTH)})"
    rf"|(?P<m2>{'|'.join(_MONTH)}) (?P<d2>\d{{1,2}})(?:st|nd|rd|th)?)(?:,? (?P<y>\d{{4}}))?"
)
_SPAN = r"(?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten) (?P<unit>day|week)s?"
_ASKS = re.compile(r"\b(?:give|tell|teach|show|remind) me\b|\bcan i\b", re.IGNORECASE)
_PRIVATE = re.compile(
    r"\b(?:i|i'm|i've|my|me|mine|we|us|our|hugo|hugo's)\b"
    r"|\b(?:inbox|spam|e-?mails?|mail|promos?|newsletters?|recruiter|headlines|news about"
    r"|portfolio|holdings|cash|applications?|interviews i|jobs|approve|waiting|worker|the screen"
    r"|last night's|calendar|anything (?:from|new))\b"
    r"|\bthis(?: message)?(?: to my \w+)?:|\bdear \w+",
    re.IGNORECASE,
)
_OPEN = re.compile(r"(?:open|start|launch) (?:the |my )?(?P<name>.+?)(?: app)?", re.IGNORECASE)


def private(text: str) -> bool:
    return _PRIVATE.search(_ASKS.sub("", text)) is not None


def opens(text: str, programs: Sequence[str]) -> str | None:
    """The one program of the Start menu that a request opens, when it asks for nothing else."""
    asked = _OPEN.fullmatch(text.strip().rstrip("."))
    same = [p for p in programs if asked and p.lower() == asked["name"].lower()]
    return same[0] if len(same) == 1 else None


def answer(text: str, today: date) -> str | None:
    asked = " ".join(text.strip().rstrip("?.!").split())
    return _when(asked.lower(), today) or _sum(asked)


def expression(text: str) -> str:
    """The sum in a request, written with + - * /, such as "12*7", or "" when there is none."""
    asked = _CALC.sub("", " ".join(text.strip().rstrip("?.!").split()))
    while (cut := _LEAD.sub("", asked)) != asked:
        asked = cut
    listed = re.fullmatch(r"add ([\d., ]+(?:and [\d.,]+)?)", asked, re.IGNORECASE)
    if listed:  # "add 17, 25 and 58"
        asked = re.sub(r",? and |, ", "+", listed[1])
    for words, sign in _WORDS.items():
        asked = re.sub(rf"(?<![a-z])(?:{words})(?![a-z])", sign, asked, flags=re.IGNORECASE)
    asked = re.sub(r"(?<=\d),(?=\d{3}\b)", "", asked)
    plain = re.fullmatch(r"[\d.+\-*/() ]{3,80}", asked) and re.search(r"\d\s*[+\-*/]", asked)
    return asked.replace(" ", "") if plain else ""


def _sum(text: str) -> str | None:
    asked = expression(text)
    try:
        value = _value(ast.parse(asked, mode="eval").body)
    except SyntaxError, ValueError, ZeroDivisionError:
        return None
    shown = f"{float(value):,.6f}".rstrip("0").rstrip(".")
    return shown if Fraction(shown.replace(",", "")) == value else f"about {shown}"


def _value(node: ast.expr) -> Fraction:
    match node:
        case ast.Constant(value=int() | float() as number):
            return Fraction(str(number))
        case ast.UnaryOp(op=ast.USub(), operand=inner):
            return -_value(inner)
        case ast.BinOp(left=left, op=ast.Pow(), right=ast.Constant(value=2 | 3 as power)):
            base = _value(left)
            return base * base * (base if power == 3 else 1)
        case ast.BinOp(left=left, op=op, right=right) if type(op) in _OPS:
            return _OPS[type(op)](_value(left), _value(right))
    raise ValueError("not a plain sum")


def _when(asked: str, today: date) -> str | None:  # noqa: PLR0911  one return a wording
    if re.fullmatch(
        r"(?:what(?:'s| is) )?(?:what day is it|the date|today's date|what date is it)(?: today)?",
        asked,
    ):
        return _long(today)
    span = re.fullmatch(
        rf"what(?:'s| is)? (?:the )?(?:date|day)(?: is)?(?: it)? (?:in )?{_SPAN}(?: from (?:now|today))?",
        asked,
    )
    if span:
        count = _NUMBER.get(span["n"]) or int(span["n"])
        return _long(today + timedelta(days=count * (7 if span["unit"] == "week" else 1)))
    asked = re.sub(r"christmas(?: day)?", "25 december", asked).replace(" in 20", " 20")
    dates = [_date(m, today) for m in re.finditer(_DATE, asked)]
    if None in dates or not dates:
        return None
    found = [d for d in dates if d is not None]
    rest = " ".join(re.sub(_DATE, "#", asked).split())
    if re.fullmatch(r"(?:how many )?days (?:until|to|till) #", rest):
        return f"{(found[0] - today).days} days"
    if re.fullmatch(r"how many days (?:are there |are )?between # and #", rest):
        return f"{abs((found[1] - found[0]).days)} days"
    if re.fullmatch(
        r"(?:what|which) (?:day|weekday)(?: of the week)? (?:is|does|will) #(?: (?:fall|be))?(?: on)?",
        rest,
    ):
        return found[0].strftime("%A")
    # "what weekday does christmas fall on 2027": the year stands apart from the day
    apart = re.fullmatch(r"(?:what|which) (?:day|weekday) does # fall on (\d{4})", rest)
    return found[0].replace(year=int(apart[1])).strftime("%A") if apart else None


def _date(m: re.Match[str], today: date) -> date | None:
    month, day = _MONTH[m["m"] or m["m2"]], int(m["d"] or m["d2"])
    try:
        if m["y"]:
            return date(int(m["y"]), month, day)
        near = date(today.year, month, day)
        return near if near >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def _long(day: date) -> str:
    return f"{day:%A}, {day.day} {day:%B} {day.year}"


if __name__ == "__main__":  # a self-check: uv run python scripts/experiments/router/quick.py
    day = date(2026, 12, 29)
    for asked, right in {
        "12 * 7": "84",
        "20 percent of 64.50": "12.9",
        "1 / 3": "about 0.333333",
        "5 / 0": None,
        "how many days until March 1?": "62 days",
        "What weekday is 31 February 2027?": None,
        "Why is 7 a lucky number?": None,
    }.items():
        assert answer(asked, day) == right, (asked, answer(asked, day))
