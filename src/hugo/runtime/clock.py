"""Time for the runtime: an injectable clock, and schedules in the owner's time zone.

Times are stored as UTC ISO strings ("2026-12-15T08:30:00Z"), which sort as they compare.
A daily schedule is a local wall-clock time. On the night a clock springs forward, a time that
does not exist runs at the same offset as before the change, which is an hour later on the
wall clock (02:30 runs at 03:30). On the night it falls back, a time that happens twice runs
once, at its first occurrence.
"""

from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

type Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("a runtime time must carry its time zone")
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def next_daily(hour: int, minute: int, zone: ZoneInfo, after: datetime) -> datetime:
    """The first time strictly after `after` that the owner's clock in `zone` reads
    `hour:minute`, in UTC."""
    local_day = after.astimezone(zone).date()
    for offset in range(-1, 3):
        wall = datetime.combine(local_day + timedelta(days=offset), time(hour, minute), zone)
        due = wall.astimezone(UTC)  # fold=0: the first occurrence, or before a gap's offset
        if due > after:
            return due
    raise AssertionError("a daily time always occurs within three days")


def next_every(minutes: int, after: datetime) -> datetime:
    return after + timedelta(minutes=minutes)
