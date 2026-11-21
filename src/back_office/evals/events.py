"""Known disturbances during an eval run, such as the machine sleeping or a browser running.

An events file is a TOML list of [[event]] tables with a kind, a label, and a start and end in
ISO 8601 with a UTC offset. The report lists the events and flags every attempt whose time span
overlaps one, so latency skew can be checked.
"""

import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from back_office.evals.results import AttemptRecord


class EventsError(Exception):
    """The events file is missing, malformed, or inconsistent."""


@dataclass(frozen=True)
class Event:
    kind: str  # for example sleep or browser
    label: str
    start: datetime  # timezone-aware
    end: datetime

    def overlaps(self, attempt: AttemptRecord) -> bool:
        started, finished = attempt_span(attempt)
        return started < self.end and finished > self.start


def attempt_span(attempt: AttemptRecord) -> tuple[datetime, datetime]:
    """When an attempt ran: its record is written at the end, and latency covers all of it."""
    finished = datetime.fromisoformat(attempt.timestamp)
    return finished - timedelta(milliseconds=attempt.latency_ms), finished


def load_events(path: Path) -> tuple[Event, ...]:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EventsError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise EventsError(f"invalid TOML in {path}: {exc}") from exc
    if set(raw) - {"event"}:
        raise EventsError(f"{path}: unknown keys {sorted(set(raw) - {'event'})}")
    items = raw.get("event")
    if not isinstance(items, list) or not items:
        raise EventsError(f"{path}: no [[event]] entries")
    return tuple(
        sorted(
            (_event(item, f"{path}: event {i}") for i, item in enumerate(items)),
            key=lambda e: e.start,
        )
    )


def _event(item: Any, where: str) -> Event:
    if not isinstance(item, dict) or set(item) != {"kind", "label", "start", "end"}:
        raise EventsError(f"{where} must set exactly kind, label, start, and end")
    for key in ("kind", "label"):
        if not isinstance(item[key], str) or not item[key].strip():
            raise EventsError(f"{where}: {key} must be a non-empty string")
    start, end = (_moment(item[key], f"{where} {key}") for key in ("start", "end"))
    if end <= start:
        raise EventsError(f"{where}: end must be after start")
    return Event(item["kind"].strip(), item["label"].strip(), start, end)


def _moment(value: Any, where: str) -> datetime:
    # TOML offset date-times load as aware datetimes; accept them or ISO strings with an offset.
    moment = value if isinstance(value, datetime) else None
    if moment is None and isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            moment = None
    if moment is None or moment.tzinfo is None:
        raise EventsError(f"{where} must be a date-time with a UTC offset")
    return moment.astimezone(UTC)
