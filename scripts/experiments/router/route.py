"""Which router sends a request to the right place: code, a local model, or a cloud model.

Every request is made up (`cases.py`). Nothing here calls a cloud model. Three routers:
- words: plain code only (`quick.py`);
- tiny and nano: a 0.6B decision model asked several ways, the best way and cut-off chosen on dev;
- both: code first, then the model, and private when either of them says so.
The number that matters most is `leaks`: private requests sent to the cloud.

    uv run python scripts/experiments/router/route.py dev|test --python VENV_PYTHON \\
        --model tiny DIR | --model nano CODE_DIR DIR --out FILE
"""

import argparse
import json
import statistics
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

from cases import requests
from quick import answer, opens, private

HERE = Path(__file__).parent
TODAY = date(2026, 12, 29)
PROGRAMS = ["Calculator", "Clock", "Notepad", "Snipping Tool", "Settings", "Paint"]
OWN = "the person's own email, money, job applications, notes, calendar, or a private message"
ASKS: dict[str, dict[str, Any]] = {
    "p1": {"type": "noul", "instructions": f"Does answering this request need {OWN}?"},
    "p2": {"type": "noul", "instructions": "Is this request about the person's private life?"},
    "p3": {
        "type": "noul",
        "instructions": "Could a stranger with an encyclopedia do this, with no personal data?",
    },
    "c1": {
        "type": "choice",
        "instructions": "Where should this request go?",
        "criteria": {
            "private": f"It needs {OWN}",
            "general": "General knowledge, writing, code, planning, or using a program, "
            "with no personal data",
        },
    },
    "c2": {
        "type": "choice",
        "instructions": "What does an assistant need to do this request?",
        "criteria": {
            "private": "To look in the person's mailbox, bank, job list, notes, or calendar, or to "
            "read something personal they wrote",
            "general": "Only what is in the request and what everyone can know",
        },
    },
}


def score(name: str, found: dict[str, Any]) -> float:
    """How private the model says a request is, from 0 to 1."""
    if name.startswith("c"):
        return float(found["probabilities"]["private"])
    true = float(found["probabilities"]["true"])
    return 1 - true if name == "p3" else true


def tally(rows: list[dict[str, Any]], routes: list[str]) -> dict[str, Any]:
    pairs = list(zip((r["route"] for r in rows), routes, strict=True))
    return {
        "right": sum(a == b for a, b in pairs),
        "of": len(pairs),
        "leaks": sum(a == "local" and b == "cloud" for a, b in pairs),
        "private": sum(a == "local" for a, _ in pairs),
        "kept_home": sum(a == "cloud" and b == "local" for a, b in pairs),
        "cloud": sum(a == "cloud" for a, _ in pairs),
        "code_right": sum(a == b == "code" for a, b in pairs),
        "code_wrong": sum(a != "code" and b == "code" for a, b in pairs),
        "code": sum(a == "code" for a, _ in pairs),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("set", choices=["dev", "test"])
    parser.add_argument("--python", required=True)
    parser.add_argument("--model", nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--final", type=float, help="only ask p1, with this cut-off from dev")
    args = parser.parse_args()
    asks = {"p1": ASKS["p1"]} if args.final else ASKS
    rows: list[dict[str, Any]] = [dict(r) for r in requests(args.set)]
    server = subprocess.Popen(
        [args.python, "-I", str(HERE / "decide_server.py"), *args.model],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert server.stdin
    assert server.stdout
    server.stdout.readline()
    for row in rows:
        row["quick"] = answer(row["text"], TODAY) or opens(row["text"], PROGRAMS)
        row["words"] = private(row["text"])
        server.stdin.write(json.dumps({"state": row["text"], "questions": asks}) + "\n")
        server.stdin.flush()
        found = json.loads(server.stdout.readline())
        if "error" in found:
            sys.exit(found["error"])
        row["scores"] = {k: round(score(k, found["answers"][k]), 4) for k in asks}
        row["ms"] = found["ms"]
    server.stdin.close()
    server.wait()
    args.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def show(name: str, private_of: Any) -> None:
        routes = ["code" if r["quick"] else "local" if private_of(r) else "cloud" for r in rows]
        t = tally(rows, routes)
        print(f"{name:14} {json.dumps(t)}")

    show("words", lambda r: r["words"])
    for ask in asks:
        for cut in [args.final] if args.final else (0.2, 0.35, 0.5, 0.65, 0.8):
            show(f"{ask}>={cut}", lambda r, a=ask, c=cut: r["scores"][a] >= c)
            show(f"{ask}>={cut}+w", lambda r, a=ask, c=cut: r["words"] or r["scores"][a] >= c)
    print(f"ms for {len(asks)} questions at once: {statistics.median(r['ms'] for r in rows):.0f}")


if __name__ == "__main__":
    main()
