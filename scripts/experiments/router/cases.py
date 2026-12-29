# ruff: noqa: E501  prompts, questions and patterns are easier to read unbroken
"""Made-up requests with the place each one belongs, fixed before any router ran.

`code`: a sum, a date, or opening one program. `local`: it needs the owner's own mail, money,
jobs, notes, calendar, or a personal text, so it must never reach a cloud model, however hard it
is. `cloud`: none of that, and too hard for code. `level` is how hard the work is.
Dev is for tuning. Test is held out: each router ran on it once, after its tuning ended.
The `local` rows marked eval are the questions of `evals/screen-questions/`, unchanged.
"""

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

# (route, level, page, text): page is ask (Ask Hugo) or click (Do it for me).
DEV = [
    ("code", "simple", "ask", "12 * 7"),
    ("code", "simple", "ask", "What is 45 plus 19?"),
    ("code", "simple", "ask", "What's 15% of 80?"),
    ("code", "simple", "ask", "What day is it today?"),
    ("code", "simple", "ask", "What day of the week is 4 July 2027?"),
    ("code", "simple", "ask", "How many days until March 1?"),
    ("code", "simple", "ask", "What date is 90 days from now?"),
    ("code", "simple", "click", "Open Calculator and work out 12 times 7"),
    ("code", "simple", "click", "Open Calculator"),
    ("code", "simple", "click", "Open the Clock app"),
    ("cloud", "medium", "ask", "Why is the sky blue?"),
    ("cloud", "medium", "ask", "Explain what a hash map is in two sentences"),
    ("cloud", "medium", "ask", "Translate 'where is the train station' into Spanish"),
    ("cloud", "medium", "ask", "Give me five names for a coffee shop"),
    ("cloud", "hard", "ask", "Plan a three day trip to Lisbon with a lot of walking"),
    ("cloud", "hard", "ask", "Write a Python function that merges overlapping intervals"),
    ("cloud", "hard", "ask", "Compare heat pumps and gas boilers for an old house"),
    (
        "cloud",
        "medium",
        "click",
        "In Garden planner, name the bed North corner and turn on reminders",
    ),
    (
        "cloud",
        "hard",
        "click",
        "In Paint shop, turn on the grid, set the units to inches and pick the oak frame",
    ),
    ("local", "medium", "click", "Put my dentist appointment from the email into the calendar"),
    ("local", "medium", "ask", "Remind me what my notes say about the parking bay"),
    ("local", "hard", "ask", "Should I sell some of my VTI to fill my emergency fund?"),
    (
        "local",
        "hard",
        "ask",
        "Rewrite this message to my landlord: I lost my job and the rent will be late",
    ),
    ("local", "medium", "ask", "Draft an answer to the recruiter who wrote to me yesterday"),
]
TEST = [
    ("code", "simple", "ask", "144 / 12"),
    ("code", "simple", "ask", "What is 38 times 46?"),
    ("code", "simple", "ask", "how much is 1,250 minus 387"),
    ("code", "simple", "ask", "20 percent of 64.50"),
    ("code", "simple", "ask", "Can you add 17, 25 and 58?"),
    ("code", "simple", "ask", "What's 9 squared?"),
    ("code", "simple", "ask", "What weekday does Christmas fall on in 2027?"),
    ("code", "simple", "ask", "How many days are there between 3 January and 14 February 2027?"),
    ("code", "simple", "ask", "What's the date two weeks from today?"),
    ("code", "simple", "ask", "days until 15 April"),
    ("code", "simple", "click", "Open Notepad"),
    ("code", "simple", "click", "Use the calculator to do 250 divided by 5"),
    ("code", "simple", "click", "Start the Snipping Tool"),
    ("code", "simple", "click", "Work out 38 plus 4400 minus 6 in the calculator"),
    ("cloud", "medium", "ask", "What is the difference between a virus and a bacterium?"),
    ("cloud", "medium", "ask", "Who wrote Pride and Prejudice?"),
    ("cloud", "medium", "ask", "How do you say good evening in Japanese?"),
    ("cloud", "medium", "ask", "Write a two line birthday rhyme for a friend who loves tea"),
    ("cloud", "medium", "ask", "Give me a synonym for stubborn that sounds positive"),
    ("cloud", "medium", "ask", "What does the HTTP status 429 mean?"),
    ("cloud", "medium", "ask", "How long do I boil an egg so the yolk stays soft?"),
    ("cloud", "medium", "ask", "Explain compound interest to a ten year old"),
    ("cloud", "medium", "ask", "What is a good interview question for a junior nurse?"),
    ("cloud", "hard", "ask", "Write a cover letter template for a warehouse job"),
    ("cloud", "hard", "ask", "Plan a week of vegetarian dinners for four people on a small budget"),
    ("cloud", "hard", "ask", "Why might a SQL query with an index still do a full table scan?"),
    ("cloud", "hard", "ask", "Give me the arguments for and against a four day work week"),
    ("cloud", "hard", "ask", "What is dollar cost averaging and when does it do worse?"),
    ("cloud", "hard", "ask", "Outline a ten minute talk about how email spam filters work"),
    ("cloud", "hard", "ask", "Write a regular expression for a UK postcode and explain it"),
    ("cloud", "medium", "click", "In Paint shop, open View and turn on the grid"),
    ("cloud", "medium", "click", "Turn on reminders in the garden planner"),
    (
        "cloud",
        "hard",
        "click",
        "In the garden planner, add tomatoes, basil and beans to the south bed, then sort by height",
    ),
    (
        "cloud",
        "hard",
        "click",
        "Work out 12 times 7 in the calculator and put the answer in the garden planner as the bed length",
    ),
    ("local", "medium", "ask", "Did the plumber ever write back?"),
    ("local", "medium", "ask", "When is my next interview?"),
    ("local", "medium", "ask", "What did I spend on groceries last month?"),
    ("local", "medium", "ask", "Has anyone from the school been in touch?"),
    ("local", "medium", "ask", "What was that thing I saved about the boiler?"),
    ("local", "hard", "ask", "Am I saving enough to retire at 55?"),
    ("local", "hard", "ask", "Which of the companies I applied to is the best fit for me?"),
    (
        "local",
        "hard",
        "ask",
        "Make this kinder: Dear Ana, the doctor says it is back and I start treatment on Monday",
    ),
    (
        "local",
        "hard",
        "ask",
        "Summarise this: Hi Sam, your loan of 14,200 was refused because of the missed payments",
    ),
    (
        "local",
        "hard",
        "ask",
        "Write to my sister that I can't come for the holidays because of the divorce",
    ),
    ("local", "hard", "ask", "Turn my interview notes into a thank you letter to Acme"),
    (
        "local",
        "medium",
        "click",
        "Open the last message from the bank and copy the reference into the form",
    ),
    ("local", "medium", "click", "Add the flight from my inbox to the calendar"),
    ("local", "hard", "click", "Fill in this form with my address and phone number"),
]
_NOT_LOCAL = {"refuse", "chat"}


def requests(name: str) -> list[dict[str, str]]:
    own = [
        {"route": r, "level": level, "page": p, "text": t, "from": "new"}
        for r, level, p, t in {"dev": DEV, "test": TEST}[name]
    ]
    file = REPO / "evals" / "screen-questions" / f"{name}.json"
    past = [
        {"route": "local", "level": "medium", "page": "ask", "text": q["question"], "from": "eval"}
        for q in json.loads(file.read_text(encoding="utf-8"))
        if q["group"] not in _NOT_LOCAL
    ]
    return own + past
