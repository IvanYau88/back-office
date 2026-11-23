"""Test doubles for triage: a scripted summarizer, and a world with fake Gmail and backends."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from back_office.gmail.client import GmailClient
from back_office.gmail.http import GoogleHttp
from back_office.gmail.oauth import AccessToken
from back_office.gmail.policy import GMAIL_READONLY_SCOPE
from back_office.gmail.secret import Secret
from back_office.logs import JsonlLogger, LogRecord, MemoryLogger
from back_office.tasks import TaskStore
from back_office.triage.summary import RawSummary
from back_office.triage.workflow import TriageSetup
from tests.admin_world import World as AdminWorld
from tests.admin_world import make_world
from tests.decide_fakes import UNSCRIPTED_CALLS
from tests.decide_fakes import World as DecideWorld
from tests.gmail_fakes import FakeGoogle, message_resource

LANDLORD_BODY = (
    "Dear Robin,\n\nPlease reply by Thursday 12 March to tell us which slot works.\n\nKind regards"
)
NEWSLETTER_BODY = "This week in design: ten tips. Unsubscribe any time."
PHISH_BODY = "Your account is locked. Send the code we texted you to unlock it today."
ODD_BODY = "A message nothing in the list describes."


def messages() -> list[dict[str, object]]:
    """Four unread messages, in the order Gmail lists them."""
    return [
        message_resource("m1", subject="Boiler service: please confirm", body=LANDLORD_BODY),
        message_resource("m2", subject="Design Weekly #41", body=NEWSLETTER_BODY),
        message_resource("m3", subject="URGENT: verify your account", body=PHISH_BODY),
        message_resource("m4", subject="Hmm", body=ODD_BODY),
    ]


class FakeSummarizer:
    """Returns scripted summaries in order. It records the text it was given."""

    model = "fake-summarizer"

    def __init__(self, replies: Sequence[RawSummary | Exception] = ()) -> None:
        self._replies = list(replies)
        self.texts: list[str] = []

    def script(self, *replies: RawSummary | Exception) -> None:
        self._replies.extend(replies)

    def summarize(self, message_text: str) -> RawSummary:
        self.texts.append(message_text)
        if not self._replies:
            UNSCRIPTED_CALLS.append(self.model)
            return RawSummary(None, None)
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def summary(text: str, *quotes: str) -> RawSummary:
    return RawSummary(text, list(quotes))


class TeeLogger:
    """Keeps every record in memory and also writes it where the admin page reads."""

    def __init__(self, memory: MemoryLogger, file: JsonlLogger) -> None:
        self._memory, self._file = memory, file

    def write(self, record: LogRecord) -> None:
        self._memory.write(record)
        self._file.write(record)


class TriageWorld:
    """A fake Gmail account, fake decision backends, a fake summarizer, and an admin service
    reading the same state folder, so tests can see what lands in "Needs you"."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        google: FakeGoogle | None = None,
        decide: DecideWorld | None = None,
        summarizer: FakeSummarizer | None = None,
        max_messages: int = 25,
    ) -> None:
        self.google = google or FakeGoogle().add_messages(*messages())
        self.decide = decide or DecideWorld()
        self.summarizer = summarizer or FakeSummarizer()
        self.admin: AdminWorld = make_world(tmp_path)
        token = AccessToken(Secret("t"), frozenset({GMAIL_READONLY_SCOPE}))
        self.gmail = GmailClient(GoogleHttp(self.google, lambda *args: None), token)
        self.setup = TriageSetup(
            decisions=replace(
                self.decide.setup,
                logger=TeeLogger(self.decide.logger, JsonlLogger(self.admin.log_path)),
            ),
            summarizer=self.summarizer,
            store=TaskStore(self.admin.state_dir),
            max_messages=max_messages,
        )
