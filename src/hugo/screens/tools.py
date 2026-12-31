"""The tools a screen plan may name: typed, read-only functions over `state.db`.

Each tool takes the checked arguments of one plan step and returns `Data`: every figure,
date, and name in it is read or computed here, and formatted here, so a block only draws it.
The tools reuse the board's and the Money tab's views, so an answer says what the pages say.
`run_tools` runs them with the connection set to `query_only`, so no tool can write, and none
opens a network connection.
"""

import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from hugo.board.views import (
    WAITING_KINDS,
    Hub,
    hub,
    last_triage_run,
    sender_label,
    sender_parts,
)
from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.jobsearch.store import LEAD, OPEN_STAGES, applications
from hugo.money.view import dollars, percent
from hugo.money.view import headlines as stored_headlines
from hugo.notes.store import Line, Note, notes
from hugo.runtime.clock import iso, parse_iso
from hugo.screens.catalog import ARGS, TOOLS, Plan, Shape

LABEL_WORDS = {
    "important": "Important",
    "personal": "Personal",
    "receipts_bills": "Receipts and bills",
    "newsletter": "Newsletters",
    "notification": "Notifications",
    "social": "Social",
    "promo": "Promos",
    "cold_outreach": "Cold outreach",
    "spam": "Spam",
}
STAGE_TITLES = {
    "lead": "Lead",
    "applied": "Applied",
    "screening": "Screening",
    "interviewing": "Interviewing",
    "offer": "Offer",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
    "closed": "Closed",
}
DEFAULT_LIMIT = 8
REPLY_ROWS = 3  # rows of a tool the reply sees; the rest are on screen
NOTE_ROWS = 10  # a note's lines are short, and any one of them may hold the answer
MORE = "These rows are only a few of them. The figures count all of them."
NOTE_TEXT_KEYS = {"email": "Email says", "application": "Role"}
NOTE_SOURCES = {
    "owner": "the owner wrote it",
    "email": "an email",
    "application": "job tracking",
}
WAITING_NAMES = {
    "rescue": "Emails to rescue from spam",
    "label": "Emails to label, I was unsure",
    "stuck": "My stuck jobs",
    "late": "Job applications with an overdue step",
    "move": "Email moves to approve",
    "quiet": "Quiet job applications",
}
EXCERPT_CHARS = 160  # of an email's stored excerpt, for the reply


@dataclass(frozen=True)
class Stat:
    label: str
    text: str
    hint: str = ""


@dataclass(frozen=True)
class Count:
    label: str
    value: float
    text: str


@dataclass(frozen=True)
class Item:
    stamp: str
    title: str
    detail: str = ""
    href: str = ""


@dataclass
class Data:
    """What one tool fetched, already formatted for people. Stored as JSON with the answer."""

    tool: str
    title: str
    empty: str = "Nothing to show yet."
    stats: list[Stat] = field(default_factory=list)
    counts: list[Count] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    numeric: list[int] = field(default_factory=list)  # column indexes aligned right
    rows: list[list[str]] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    series: list[tuple[str, float]] = field(default_factory=list)
    series_text: list[str] = field(default_factory=list)  # each point as people read it
    # What a few rows say, field by field, for the reply: richer than a table cell (an
    # email's excerpt, whether it needs the owner). Written by code like every other value.
    records: list[dict[str, str]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Data:
        return cls(
            tool=str(raw["tool"]),
            title=str(raw["title"]),
            empty=str(raw.get("empty", "")),
            stats=[Stat(**s) for s in raw.get("stats", [])],
            counts=[Count(**c) for c in raw.get("counts", [])],
            columns=[str(c) for c in raw.get("columns", [])],
            numeric=[int(i) for i in raw.get("numeric", [])],
            rows=[[str(cell) for cell in row] for row in raw.get("rows", [])],
            items=[Item(**i) for i in raw.get("items", [])],
            series=[(str(d), float(v)) for d, v in raw.get("series", [])],
            series_text=[str(t) for t in raw.get("series_text", [])],
            records=[{str(k): str(v) for k, v in r.items()} for r in raw.get("records", [])],
        )

    def has(self, shape: Shape) -> bool:
        return bool(
            {
                Shape.STATS: self.stats,
                Shape.COUNTS: self.counts,
                Shape.ROWS: self.rows,
                Shape.SERIES: self.series,
                Shape.ITEMS: self.items,
            }[shape]
        )

    def facts(self) -> dict[str, str]:
        """The labelled figures: each stat and count, by its label."""
        found = {s.label: s.text for s in self.stats}
        found.update({c.label: c.text for c in self.counts})
        return found

    def reply_facts(self) -> dict[str, Any]:
        """What the reply may use from this tool: its title, figures, and its first few rows
        (`records` if the tool wrote them, else the table's or the list's own cells). Every
        value was fetched and formatted by code."""
        out: dict[str, Any] = {"about": self.title}
        figures = self.facts()
        if figures:
            out["figures"] = figures
        rows = self.records[: NOTE_ROWS if self.tool == "notes" else REPLY_ROWS] or [
            dict(zip(self.columns, row, strict=False)) for row in self.rows[:REPLY_ROWS]
        ]
        if not rows and self.items:
            rows = [
                {"when": i.stamp, "what": i.title, **({"detail": i.detail} if i.detail else {})}
                for i in self.items[:REPLY_ROWS]
            ]
        if rows:
            out["rows"] = rows
            if len(self.items or self.rows) > len(rows):
                out["more"] = MORE
        if self.series_text:
            out["first"], out["latest"] = self.series_text[0], self.series_text[-1]
        if len(out) == 1:
            out["nothing"] = self.empty
        return out


@dataclass(frozen=True)
class Where:
    """The owner's clock, for every date a tool writes."""

    zone: ZoneInfo
    now: datetime
    quiet_days: int = 14


def _day(text: str | None, where: Where) -> str:
    if not text:
        return ""
    try:
        when = parse_iso(text) if "T" in text else datetime.fromisoformat(text)
    except ValueError:
        return text[:10]
    if when.tzinfo is not None:
        when = when.astimezone(where.zone)
    return f"{when:%b} {when.day}" + (f", {when.year}" if when.year != where.now.year else "")


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _asked_words(text: str, *also: str) -> list[str]:
    """The words of a text argument that name something, without "my", "the", and `also`."""
    small = {"a", "an", "my", "our", "the", *also}
    return [w for w in re.findall(r"\w+", text.casefold()) if w not in small]


def _limit(args: Mapping[str, Any]) -> int:
    return int(args.get("limit", DEFAULT_LIMIT))


# --- mail ------------------------------------------------------------------------------------


def sort_counts(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    run = last_triage_run(brain)
    data = Data("sort_counts", "Last mail sort", empty="I haven't sorted any mail yet.")
    if run is None:
        return data
    data.title = f"Mail sort of {_day(run.started_at, where)}"
    data.stats = [
        Stat("Emails sorted", str(len(run.rows))),
        Stat("Sent to you", str(run.sent_to_owner), "I was unsure"),
        Stat("Moved", str(run.moved), "a dry run moves nothing" if run.dry_run else ""),
    ]
    labels = run.labels
    data.counts = [
        Count(LABEL_WORDS[label], n, str(n))
        for label, n in sorted(labels.items(), key=lambda kv: -kv[1])
    ]
    if run.sent_to_owner:
        data.counts.append(Count("Unsure, sent to you", run.sent_to_owner, str(run.sent_to_owner)))
    return data


def emails(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    clauses, params = ["account = ?"], [ACCOUNT]
    label = args.get("label")
    title = "Emails"
    if label == "needs_owner":
        clauses.append("status <> 'labelled'")
        title = "Emails I sent to you"
    elif label:
        clauses.append("label = ? AND status = 'labelled'")
        params.append(str(label))
        title = LABEL_WORDS[str(label)]
    sender = args.get("sender")
    if sender:
        clauses.append("(instr(lower(sender), ?) > 0 OR instr(lower(sender_name), ?) > 0)")
        params += [str(sender).lower(), str(sender).lower()]
        title += f" from {sender}"
    days = args.get("days")
    if days:
        clauses.append("updated_at >= ?")
        params.append(iso(where.now - timedelta(days=int(days))))
        title += f", last {_plural(int(days), 'day')}"
    sql = " AND ".join(clauses)
    total = brain.conn.execute(f"SELECT count(*) FROM messages WHERE {sql}", params).fetchone()[0]
    by_label = brain.conn.execute(
        f"SELECT CASE WHEN status = 'labelled' THEN label ELSE 'needs_owner' END AS l, "
        f"count(*) AS n FROM messages WHERE {sql} GROUP BY l ORDER BY n DESC, l",
        params,
    ).fetchall()
    rows = brain.conn.execute(
        f"SELECT * FROM messages WHERE {sql} ORDER BY updated_at DESC, id DESC LIMIT ?",
        [*params, _limit(args)],
    ).fetchall()
    data = Data("emails", title, empty="No emails match.")
    data.stats = [Stat("Emails", str(total))]
    data.counts = [
        Count(_label_word(r["l"]), r["n"], str(r["n"])) for r in by_label if r["l"] is not None
    ]
    data.columns = ["Date", "From", "Subject", "Label"]
    for r in rows:
        who = sender_label(r["sender_name"], r["sender"])
        word = _label_word(r["label"] if r["status"] == "labelled" else "needs_owner")
        data.rows.append([_day(r["updated_at"], where), who, r["subject"] or "(no subject)", word])
        data.items.append(
            Item(
                f"{_day(r['updated_at'], where)} · {word.lower()}",
                f"{who}, {r['subject'] or '(no subject)'}",
                r["excerpt"] or "",
            )
        )
        if len(data.records) < REPLY_ROWS:
            name, address = sender_parts(r["sender_name"] or "", r["sender"] or "")
            # `provenance.CODE_KEYS` says which of these the sender controls
            data.records.append(
                {
                    "Date": _day(r["updated_at"], where),
                    "From": address or "(no sender)",
                    **({"Sender name": name} if name else {}),
                    "Subject": r["subject"] or "(no subject)",
                    "Label": word,
                    "Needs you": "yes" if _needs_owner(r["status"], r["label"]) else "no",
                    "Excerpt": _clip(r["excerpt"] or "", EXCERPT_CHARS),
                }
            )
    return data


def _needs_owner(status: str, label: str | None) -> bool:
    """Mail that waits on the owner: what Hugo could not label, and what it marked important."""
    return status != "labelled" or label == "important"


def _clip(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "\N{HORIZONTAL ELLIPSIS}"


def _label_word(label: str | None) -> str:
    if label == "needs_owner":
        return "Sent to you"
    return LABEL_WORDS.get(label or "", label or "None")


# --- what waits, and Hugo itself ------------------------------------------------------------------


def waiting(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    only = args.get("waiting_for")
    kinds = {"follow_up": ("late", "quiet")}.get(str(only), (only,)) if only else WAITING_KINDS
    title = "job applications to follow up" if len(kinds) > 1 else WAITING_NAMES[kinds[0]]
    found = sorted(  # most pressing first, and newest first within a kind
        (w for w in hub_.waiting if w.kind in kinds), key=lambda w: WAITING_KINDS.index(w.kind)
    )
    data = Data(
        "waiting",
        "Waiting on you" + (f": {title}" if only else ""),
        empty="Nothing like that is waiting on you." if only else "Nothing is waiting on you.",
    )
    data.stats = [Stat("Waiting in all", str(len(found)))]
    for kind in kinds:
        n = sum(1 for w in found if w.kind == kind)
        if n:
            data.counts.append(Count(WAITING_NAMES[kind], n, str(n)))
    data.items = [
        Item(f"{_day(w.at, where)} · {w.area}", w.title, w.detail, w.href)
        for w in found[: _limit(args)]
    ]
    # The reply sees a few rows only, so they are one of each kind before a second of any.
    firsts = {w.kind: w for w in reversed(found)}.values()
    shown = sorted(found, key=lambda w: w not in firsts)[:REPLY_ROWS]
    for w in shown:
        # an email's line holds its sender's name and subject, and a job's its company and role,
        # quoted from mail: the reply sees them apart, so `provenance` knows them as the sender's
        record = {"When": _day(w.at, where), "Area": w.area}
        if w.area == "email":
            record["What"] = w.action
            record["From"] = w.sender or "(no sender)"
            if w.sender_name:
                record["Sender name"] = w.sender_name
            record["Subject"] = w.subject or "(no subject)"
        elif w.area == "jobs":
            record["What"], record["Company"] = w.action, w.company
            if w.role:
                record["Role"] = w.role
        else:
            record["What"], record["Detail"] = w.title, w.detail
        data.records.append(record)
    return data


def notes_tool(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    """Kept lines only: what Hugo proposes is not the owner's note yet."""
    about = str(args.get("note") or "")
    words = _asked_words(about)
    kept = [n for n in notes(brain) if n.kept]

    def fits(note: Note, line: Line) -> bool:
        said = f"{note.title} {line.text} {line.detail}".casefold()
        return all(w in said for w in words)

    named = [n for n in kept if words and all(w in n.title.casefold() for w in words)]
    found = [(n, line) for n in (named or kept) for line in n.kept if named or fits(n, line)]
    found.sort(key=lambda pair: pair[1].said_at, reverse=True)
    data = Data(
        "notes",
        "Your notes" + (f" on {about}" if about else ""),
        empty="Your notes don't say anything about that." if about else "You have no notes yet.",
    )
    data.stats = [Stat("Lines", str(len(found)))]
    for kind, name in (("person", "People"), ("project", "Projects"), ("plan", "Plans")):
        n = len({note.id for note, _ in found if note.kind == kind})
        if n:
            data.counts.append(Count(name, n, str(n)))
    for note, line in found[: _limit(args)]:
        said = ". ".join(p for p in (line.detail, line.text) if p)
        data.items.append(
            Item(f"{_day(line.said_at, where)} · {note.kind}", note.title, said, "/notes")
        )
    for note, line in found[:NOTE_ROWS]:
        record = {
            "Date": _day(line.said_at, where),
            "Kind": note.kind,
            "Title": note.title,
            "Source": NOTE_SOURCES[line.source],
        }
        if line.detail:
            record["Detail"] = line.detail
        if line.text:
            # Only the owner's own words, written or saved by them, are not guarded as a sender's.
            mine = line.source == "owner" or line.edited
            record["Your words" if mine else NOTE_TEXT_KEYS[line.source]] = line.text
        data.records.append(record)
    return data


def runtime_status(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    pending = brain.conn.execute("SELECT count(*) FROM events WHERE status = 'pending'").fetchone()[
        0
    ]
    stuck = sum(1 for d in hub_.decisions if d.kind == "stuck")
    data = Data("runtime_status", "My status")
    data.stats = [
        Stat("Worker", "running" if hub_.worker_alive else "stopped"),
        Stat("Jobs running", str(hub_.running)),
        Stat("Jobs queued", str(int(pending))),
        Stat("Stuck jobs", str(stuck), "jobs that kept failing"),
        Stat("Next sort", _day(hub_.next_triage, where) or "not scheduled"),
        Stat("Unseen notifications", str(hub_.unseen)),
    ]
    return data


# --- jobs ------------------------------------------------------------------------------------


def applications_tool(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    stage = args.get("stage")
    jobs = hub_.jobs
    data = Data(
        "applications",
        "Job applications" + (f": {STAGE_TITLES.get(str(stage), 'ended')}" if stage else ""),
        empty="No applications match.",
    )
    by_stage = dict.fromkeys(("applied", "screening", "interviewing", "offer"), 0)
    for job in jobs.open:
        by_stage[job.stage] += 1
    data.counts = [Count(STAGE_TITLES[s], n, str(n)) for s, n in by_stage.items()]
    data.counts.append(Count("Ended", jobs.ended, str(jobs.ended)))
    data.stats = [
        Stat("Open", str(len(jobs.open))),
        Stat("Next steps overdue", str(len(jobs.overdue))),
        Stat(f"Quiet {jobs.quiet_days}+ days", str(len(jobs.quiet))),
        Stat("Ended", str(jobs.ended)),
    ]
    limit = _limit(args)
    data.columns = ["Company", "Role", "Stage", "Last news", "Next step"]
    if stage == "ended":
        ended = [a for a in applications(brain) if a.stage not in (*OPEN_STAGES, LEAD)][:limit]
        data.rows = [
            [a.company, a.role, STAGE_TITLES[a.stage], _day(a.last_activity, where), ""]
            for a in ended
        ]
        data.items = [
            Item(_day(a.last_activity, where), a.company, f"{a.role}, {a.stage}".strip(", "))
            for a in ended
        ]
        return data
    chosen = [j for j in jobs.open if not stage or j.stage == stage][:limit]
    data.rows = [
        [
            j.company,
            j.role,
            STAGE_TITLES[j.stage],
            _day(j.last_activity, where),
            _next(j.days_to_next, j.next_step_due, where),
        ]
        for j in chosen
    ]
    steps = sorted(
        (j for j in chosen if j.next_step_due),
        key=lambda j: (j.next_step_due or "", j.id),
    )
    data.items = [
        Item(
            f"due {_day(j.next_step_due, where)}",
            f"{j.company}: {_next(j.days_to_next, j.next_step_due, where)}",
            ", ".join(p for p in (j.role, STAGE_TITLES[j.stage].lower()) if p),
            "/jobs",
        )
        for j in steps
    ]
    return data


def _next(days: int | None, due: str | None, where: Where) -> str:
    if days is None or not due:
        return ""
    if days < 0:
        return f"{_plural(-days, 'day')} overdue"
    if days == 0:
        return "due today"
    return f"due {_day(due, where)}"


# --- money -----------------------------------------------------------------------------------


def holdings(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    page = hub_.money
    account = str(args.get("account", ""))
    # The plan copies the question's words, so "brokerage account" must find "Brokerage".
    words = _asked_words(account, "account", "accounts")
    accounts = [a for a in page.accounts if all(w in a.name.casefold() for w in words)]
    if not accounts:  # not by its name: "my brokerage account" may be named after the broker
        accounts = [
            a
            for a in page.accounts
            if all(w in f"{a.name} {a.kind_name}".casefold() for w in words)
        ]
    data = Data(
        "holdings",
        "Holdings and cash" + (f": {account}" if account else ""),
        empty="No account by that name." if account else "No holdings yet.",
    )
    data.columns = ["Account", "Holding", "Shares", "Value"]
    data.numeric = [2, 3]
    invested = cash = 0.0
    for a in accounts:
        for lot in a.lots:
            shares = f"{lot.shares:,.4f}".rstrip("0").rstrip(".")
            worth = dollars(lot.value) if lot.value is not None else "no price"
            data.rows.append([a.name, lot.ticker, shares, worth])
            invested += lot.value or 0.0
        if a.cash is not None:
            data.rows.append([a.name, f"Cash on {_day(a.cash_as_of, where)}", "", dollars(a.cash)])
            cash += a.cash
        if a.value is not None:
            data.counts.append(Count(a.name, a.value, dollars(a.value)))
    if accounts:
        data.stats = [Stat("Investments", dollars(invested)), Stat("Cash", dollars(cash))]
        if invested and cash:
            data.stats.append(Stat("Investments and cash together", dollars(invested + cash)))
        gains = [a.gain for a in accounts if a.gain is not None]
        if gains:
            data.stats.append(Stat("Gain against cost", dollars(sum(gains), sign=True)))
        data.stats.append(Stat("Accounts", str(len(accounts))))
    return data


def value_history(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    series = hub_.money.series
    days = args.get("days")
    if days:
        start = (where.now.astimezone(where.zone).date() - timedelta(days=int(days))).isoformat()
        series = [p for p in series if p[0] >= start]
    data = Data(
        "value_history",
        "Portfolio value" + (f", last {_plural(int(days), 'day')}" if days else ""),
        empty="The value history starts after two closes.",
    )
    data.series = [(d, v) for d, v, _ in series]
    data.series_text = [f"{_day(d, where)}: {dollars(v)}" for d, v, _ in series]
    if len(series) >= 2:
        first, last = series[0], series[-1]
        change = last[1] - first[1]
        data.stats = [
            Stat(f"Value on {_day(first[0], where)}", dollars(first[1])),
            Stat(f"Value on {_day(last[0], where)}", dollars(last[1])),
            Stat("Change", dollars(change, sign=True)),
        ]
        if first[1]:
            data.stats.append(Stat("Change in percent", percent(change / first[1], sign=True)))
    return data


def metrics(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    page = hub_.money
    title = "Portfolio metrics"
    if page.metrics_day:
        title += f" of {_day(page.metrics_day, where)}"
    data = Data("metrics", title, empty="Metrics start after the first daily run.")
    data.stats = [Stat(t.label, t.text, t.hint) for t in page.tiles]
    data.columns = ["Metric", "Value", "What it means"]
    data.numeric = [1]
    data.rows = [[t.label, t.text, t.hint] for t in page.tiles]
    return data


def screen_matches(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    found = hub_.money.matches
    data = Data("screen_matches", "Screen matches", empty="The screen found nothing.")
    by_rule: dict[str, int] = {}
    for m in found:
        by_rule[m.title] = by_rule.get(m.title, 0) + 1
    data.counts = [Count(rule, n, str(n)) for rule, n in by_rule.items()]
    data.columns = ["Ticker", "Name", "Rule", "Facts"]
    for m in found[: _limit(args)]:
        facts = "; ".join(f"{k} {v}" for k, v in m.facts.items())
        data.rows.append([m.ticker, m.name, m.title, facts])
        data.items.append(
            Item(("new · " if m.new else "") + m.title, f"{m.ticker} {m.name}".strip(), facts)
        )
    return data


def headlines(brain: Brain, args: Mapping[str, Any], where: Where, hub_: Hub) -> Data:
    ticker = str(args.get("ticker", "")).upper()
    limit = _limit(args)
    found = stored_headlines(brain, limit=200 if ticker else limit)
    if ticker:
        found = [h for h in found if ticker in {(h.about or "").upper(), h.feed.upper()}][:limit]
    data = Data(
        "headlines",
        "Headlines" + (f" about {ticker}" if ticker else ""),
        empty="No headlines match." if ticker else "No headlines yet.",
    )
    data.columns = ["Date", "Headline", "Source"]
    for h in found:
        about = h.about if h.about and h.about not in ("market", "other") else "market"
        data.rows.append([_day(h.published_at, where), h.title, h.source])
        data.items.append(
            Item(f"{_day(h.published_at, where)} · {about}", h.title, h.source, h.link)
        )
    return data


TOOL_FUNCTIONS: dict[str, Callable[[Brain, Mapping[str, Any], Where, Hub], Data]] = {
    "sort_counts": sort_counts,
    "emails": emails,
    "waiting": waiting,
    "notes": notes_tool,
    "runtime_status": runtime_status,
    "applications": applications_tool,
    "holdings": holdings,
    "value_history": value_history,
    "metrics": metrics,
    "screen_matches": screen_matches,
    "headlines": headlines,
}
assert set(TOOL_FUNCTIONS) == set(TOOLS)
assert all(set(t.args) <= set(ARGS) for t in TOOLS.values())


@contextmanager
def read_only(conn: sqlite3.Connection) -> Iterator[None]:
    """No write can pass while the tools run: SQLite refuses it on this connection."""
    conn.execute("PRAGMA query_only = ON")
    try:
        yield
    finally:
        conn.execute("PRAGMA query_only = OFF")


def run_tools(brain: Brain, plan: Plan, where: Where) -> list[Data]:
    """The data of each block of the plan, in order. A tool called twice with the same
    arguments runs once."""
    found: dict[str, Data] = {}
    with read_only(brain.conn):
        board = hub(brain, zone=where.zone, now=where.now, quiet_days=where.quiet_days)
        for step in plan.steps:
            key = f"{step.tool}:{sorted(step.args.items())!r}"
            if key not in found:
                found[key] = TOOL_FUNCTIONS[step.tool](brain, step.args, where, board)
    return [found[f"{s.tool}:{sorted(s.args.items())!r}"] for s in plan.steps]


__all__ = [
    "TOOL_FUNCTIONS",
    "Count",
    "Data",
    "Item",
    "Stat",
    "Where",
    "read_only",
    "run_tools",
]
