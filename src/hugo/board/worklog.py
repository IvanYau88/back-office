"""What Hugo did at each desk, read from records that exist: triage runs and their raw_log
entries, moves the owner approved, job links, and price fetches. Every sentence is code's own
words with code's own counts, in the first person, as Hugo speaks elsewhere; nothing here
reads model text or repeats what a sender wrote. A company name, which was quoted from an
email, travels in `Done.about`, which the page shows escaped in its own column, never inside
the sentence (`screens/provenance.py`).

Only Hugo's own work counts: runs of its jobs, with actor `hugo` or `code`. Whatever the owner
did (setup, money records, corrections) and test or demo runs never show.
"""

import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from hugo.runtime.clock import parse_iso

DESKS = ("email", "jobs", "money")
TRIAGE_SKILL = "yahoo-triage"
STAGE_WORDS = {  # an application's stage, in Hugo's own lower-case words
    "applied": "applied",
    "screening": "screening",
    "interviewing": "interviewing",
    "offer": "offer",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
}
PER_DESK = 6  # entries each desk keeps


@dataclass(frozen=True)
class Done:
    """One line of "What I did": when, at which desk, code's sentence, and where to look.
    `about` is a stored name the sentence is about (a company), shown apart from it."""

    at: str
    desk: str
    text: str
    href: str
    about: str = ""


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _triage(conn: sqlite3.Connection) -> list[Done]:
    """Each finished triage run: how many emails it decided, and that nothing moved, because a
    run only proposes; a move happens only once the owner approves it."""
    found = []
    for run in conn.execute(
        "SELECT r.id, r.dry_run, r.status, coalesce(r.finished_at, r.started_at) AS at, "
        "count(DISTINCT l.item_ref) AS emails, "
        "count(DISTINCT CASE WHEN json_extract(l.data, '$.planned_folder') IS NOT NULL "
        "THEN l.item_ref END) AS planned "
        "FROM runs r JOIN raw_log l ON l.run_id = r.id AND l.kind = 'action' "
        "AND l.actor = 'code' WHERE r.skill = ? AND r.status != 'running' "
        "GROUP BY r.id ORDER BY at DESC LIMIT ?",
        (TRIAGE_SKILL, PER_DESK),
    ):
        emails = _plural(run["emails"], "email")
        if run["status"] == "failed":
            text = f"I sorted {emails} before the run failed"
        elif run["dry_run"]:
            text = f"I sorted {emails}, nothing moved (dry run)"
        elif run["planned"]:
            text = f"I sorted {emails} and proposed {_plural(run['planned'], 'move')}"
        else:
            text = f"I sorted {emails}, nothing to move"
        found.append(Done(run["at"], "email", text, "/email"))
    return found


def _approved_moves(conn: sqlite3.Connection) -> list[Done]:
    """Moves the owner approved that Hugo carried out, a line per minute they finished in."""
    found = []
    for row in conn.execute(
        "SELECT max(done_at) AS at, count(*) AS n FROM pending_actions "
        "WHERE status = 'done' AND decided_by IS 'owner' AND done_at IS NOT NULL "
        "GROUP BY substr(done_at, 1, 16) ORDER BY at DESC LIMIT ?",
        (PER_DESK,),
    ):
        text = f"I moved {_plural(row['n'], 'email')} you approved"
        found.append(Done(row["at"], "email", text, "/email"))
    return found


def _jobs(conn: sqlite3.Connection) -> list[Done]:
    """Per run: applications Hugo added, emails it linked, and stages it changed. The owner's
    own links and stage changes are the owner's work, not Hugo's."""
    found = []
    added = Counter(
        row["run_id"]
        for row in conn.execute(
            "SELECT run_id FROM raw_log WHERE kind = 'memory_change' AND actor = 'hugo' "
            "AND json_extract(data, '$.change') = 'application_added'"
        )
    )
    links: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT e.run_id, e.linked_at, e.stage_after, e.stage_by, e.application_id, "
        "a.company FROM application_emails e JOIN applications a ON a.id = e.application_id "
        "WHERE e.linked_by != 'owner' ORDER BY e.linked_at"
    ):
        links.setdefault(row["run_id"], []).append(row)
    for run_id, rows in links.items():
        at = rows[-1]["linked_at"]
        apps = {row["application_id"] for row in rows}
        new = added.get(run_id, 0)
        if new:
            found.append(
                Done(
                    at,
                    "jobs",
                    f"I added {_plural(new, 'application')} from recruiting mail",
                    "/jobs",
                )
            )
        about = rows[0]["company"] if len(apps) == 1 else ""
        whom = "an application" if len(apps) == 1 else f"{len(apps)} applications"
        found.append(
            Done(at, "jobs", f"I linked {_plural(len(rows), 'email')} to {whom}", "/jobs", about)
        )
        moved = Counter(
            row["stage_after"] for row in rows if row["stage_by"] == "model" and row["stage_after"]
        )
        for stage, n in sorted(moved.items()):
            words = STAGE_WORDS.get(stage)
            if words:
                found.append(
                    Done(at, "jobs", f"I moved {_plural(n, 'application')} to {words}", "/jobs")
                )
    return found


def _money(conn: sqlite3.Connection) -> list[Done]:
    """Each price fetch, and headline look-ups that asked about any holding."""
    found = []
    for row in conn.execute(
        "SELECT f.what, f.status, f.tickers, f.last_day, f.at FROM money_fetches f "
        "JOIN runs r ON r.id = f.run_id WHERE f.what IN ('prices', 'news') "
        "ORDER BY f.at DESC, f.id DESC LIMIT ?",
        (PER_DESK * 2,),
    ):
        if row["what"] == "prices":
            if row["status"] != "ok":
                text = "I couldn't update prices: the fetch failed"
            elif row["last_day"]:
                close = datetime.fromisoformat(row["last_day"])
                text = f"I updated prices at the {close:%b %-d} close"
            else:
                text = "I updated prices"
        elif row["status"] == "ok" and row["tickers"]:
            text = f"I looked for headlines on {_plural(row['tickers'], 'holding')}"
        else:
            continue
        found.append(Done(row["at"], "money", text, "/money"))
    return found


def _when(entry: Done) -> datetime:
    try:
        return parse_iso(entry.at)
    except ValueError:
        return datetime.min.replace(tzinfo=parse_iso("2000-01-01T00:00:00Z").tzinfo)


def work_log(conn: sqlite3.Connection) -> list[Done]:
    """Hugo's recent work at every desk, newest first, at most `PER_DESK` lines a desk."""
    entries = _triage(conn) + _approved_moves(conn) + _jobs(conn) + _money(conn)
    entries.sort(key=_when, reverse=True)
    kept: Counter[str] = Counter()
    out = []
    for entry in entries:
        if kept[entry.desk] < PER_DESK:
            kept[entry.desk] += 1
            out.append(entry)
    return out


__all__ = ["DESKS", "Done", "work_log"]
