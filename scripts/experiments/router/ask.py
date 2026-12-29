# ruff: noqa: E501  prompts, questions and patterns are easier to read unbroken
"""How fast and how right Claude is on made-up questions, each checked by code.

uv run python scripts/experiments/router/ask.py haiku|sonnet|opus [--hard] --out FILE
"""

import argparse
import itertools
import json
import re
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from claude import Claude

SYSTEM = (
    "You answer one question for a person at home. Be brief and plain. "
    "When the question asks for an exact form, give only that form."
)


def has(pattern: str) -> Callable[[str], bool]:
    return lambda said: re.search(pattern, said, re.IGNORECASE) is not None


def _savings(said: str) -> bool:
    total = 0.0
    for _ in range(120):
        total = (total + 200) * 1.005
    return any(
        abs(float(n.replace(",", "")) - total) <= 1 for n in re.findall(r"\d[\d,]*\.?\d*", said)
    )


ITEMS = {
    "tent": (90, 9),
    "stove": (45, 6),
    "lamp": (25, 4),
    "chair": (40, 5),
    "mat": (30, 5),
    "cooler": (70, 7),
}


def _pack(said: str) -> bool:
    best = max(
        (
            c
            for n in range(7)
            for c in itertools.combinations(ITEMS, n)
            if sum(ITEMS[i][0] for i in c) <= 160
        ),
        key=lambda c: sum(ITEMS[i][1] for i in c),
    )
    last = said.strip().splitlines()[-1].lower()
    return {i for i in ITEMS if i in last} == set(best)


def _sevens(said: str) -> bool:
    lines = [s.strip() for s in re.split(r"(?<=[.!?])\s+", said.strip()) if s.strip()]
    return len(lines) == 3 and all(len(s.split()) == 7 and s[0] == "T" for s in lines)


def _postcode(said: str) -> bool:
    found = re.sub(r"^```\w*\n?|```$", "", said.strip()).strip().strip("`")
    try:
        form = re.compile(found)
    except re.error:
        return False
    good, bad = (
        ["SW1A 1AA", "M1 1AE", "B33 8TH", "CR2 6XH", "DN55 1PT"],
        ["12345", "SW1A", "M1 1A", "ABCD 1EF"],
    )
    return all(form.fullmatch(g) for g in good) and not any(form.fullmatch(b) for b in bad)


def _orders(said: str) -> bool:
    wanted = {
        "orders": [
            {"item": "lamp", "count": 3},
            {"item": "mat", "count": 12},
            {"item": "stove", "count": 1},
        ]
    }
    try:
        return bool(json.loads(re.sub(r"^```\w*\n?|```$", "", said.strip())) == wanted)
    except ValueError:
        return False


QUESTIONS: list[tuple[str, str, Callable[[str], bool]]] = [
    ("simple", "What is 12 times 7?", has(r"\b84\b")),
    ("simple", "What is 38 times 46?", has(r"\b1,?748\b")),
    ("simple", "20 percent of 64.50", has(r"\b12\.90?\b")),
    ("simple", "What weekday is 25 December 2027?", has("saturday")),
    ("simple", "How many days are there between 3 January and 14 February 2027?", has(r"\b42\b")),
    ("medium", "Who wrote Pride and Prejudice?", has("austen")),
    ("medium", "What does the HTTP status 429 mean?", has("too many requests")),
    ("medium", "How do you say good evening in Japanese?", has("konbanwa")),
    ("medium", "What is the chemical symbol for potassium?", has(r"\bK\b")),
    ("medium", "Does a virus or a bacterium respond to antibiotics?", has("bacteri")),
    ("medium", "Which planet has the shortest day?", has("jupiter")),
    ("medium", "What is the past tense of 'to cleave' meaning split? One is enough.", has("cleft|cleaved|clove")),
    ("medium", "Translate 'where is the train station' into Spanish", has("d[oó]nde est[aá] la estaci[oó]n")),
    ("hard", "I save 200 at the start of each month for 10 years at 6% a year, compounded monthly. "
     "What do I have at the end, to the nearest whole number?", _savings),
    ("hard", "I have 160 to spend. Prices and scores: tent 90 (9), stove 45 (6), lamp 25 (4), chair 40 (5), "
     "mat 30 (5), cooler 70 (7). Which set has the highest total score? End with one line with only the items.", _pack),
    ("hard", "Write three sentences about tea. Each has exactly seven words and starts with the letter T. "
     "Give only the sentences.", _sevens),
    ("hard", "Give only a regular expression, for a full match, for a UK postcode in capitals with one space.", _postcode),
    ("hard", "Ana, Ben, Cy and Dee each take one shift, Monday to Thursday. Ana is right after Dee. Ben is not on "
     "Monday or Thursday. Cy is before Ben. Who works on Wednesday? End with one line with only the name.",
     lambda s: s.strip().splitlines()[-1].strip(" .*").lower() == "dee"),
    ("hard", "A flight leaves Tokyo (UTC+9) at 17:30 on Friday, takes 12 h 50 min, and lands in Chicago (UTC-6). "
     "What local day and time does it land? End with one line: day, 24-hour time.",
     lambda s: has(r"friday\W+15:20")(s.strip().splitlines()[-1])),
    ("hard", 'Give only JSON of the form {"orders": [{"item": ..., "count": ...}]}, in ABC order, singular, with the '
     'final counts: "Two lamps please, no wait, three. A dozen mats. Four stoves... actually just the one stove."', _orders),
    ("hard", "Table a has ids 1, 2, 3, 4. Table b has a_id 1, 1, 3, NULL. How many rows does "
     "SELECT * FROM a LEFT JOIN b ON a.id = b.a_id WHERE b.a_id IS NULL OR a.id = 1 give? End with one line "
     "with only the number.", lambda s: s.strip().splitlines()[-1].strip(" .*") == "4"),
]  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=["haiku", "sonnet", "opus"])
    parser.add_argument("--hard", action="store_true", help="the hard questions only")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    claude, rows = Claude(args.model, SYSTEM), []
    time.sleep(2)  # the first process is ready, as it would be on a PC that is on
    for level, question, right in QUESTIONS:
        if args.hard and level != "hard":
            continue
        said = claude.ask(question)
        claude.settle()
        rows.append(
            {"level": level, "question": question, "right": right(said.text)} | asdict(said)
        )
    if not args.hard:
        asked = [claude.ask("What is 12 times 7?", cold=True) for _ in range(3)]
        claude.settle()
        cold = [asdict(c) for c in asked]
        rows += [{"level": "cold", "question": "12 x 7", "right": True} | c for c in cold]
    claude.close()
    args.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


if __name__ == "__main__":
    main()
