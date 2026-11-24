"""Test doubles for triage: a scripted local model, and a world with fake Gmail and backends."""

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from back_office.adapter import LocalModel
from back_office.config import ModelConfig
from back_office.logs import JsonlLogger, LogRecord, MemoryLogger
from back_office.summarizer import LocalSummarizer
from back_office.tasks import TaskStore
from back_office.triage.summary import RawSummary
from back_office.triage.workflow import TriageSetup
from tests.admin_world import World as AdminWorld
from tests.admin_world import make_world
from tests.decide_fakes import UNSCRIPTED_CALLS
from tests.decide_fakes import World as DecideWorld
from tests.fakes import OllamaHandler, fake_ollama_port
from tests.gmail_fakes import FakeGoogle, message_resource, open_mailbox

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


MODEL = ModelConfig(
    name="fake-summarizer",
    base_url="http://127.0.0.1:11434",
    num_ctx=4096,
    temperature=0.0,
    think=False,
    connect_timeout_s=1.0,
    request_timeout_s=1.0,
)


def fake_ollama_config(handler: OllamaHandler) -> ModelConfig:
    """A model config whose loopback `base_url` is answered by `handler` (`tests/fakes.py`)."""
    return replace(MODEL, base_url=f"http://127.0.0.1:{fake_ollama_port(handler)}")


class FakeSummarizer:
    """A scripted local model behind a real `LocalSummarizer` (`local`), the only summarizer
    `TriageSetup` takes, over a real `LocalModel` (`connection`). It stands in for Ollama below
    the model, at `http.client`, so the model's own HTTP code runs, and no socket is opened.

    Each scripted reply is a `RawSummary`, which the model writes back as the JSON object the
    summarizer asks for, or an exception the transport raises. It records the email text each
    request carried, read from between the delimiter lines.
    """

    model = MODEL.name

    def __init__(self, replies: Sequence[RawSummary | Exception] = ()) -> None:
        self._replies = list(replies)
        self.texts: list[str] = []
        self.connection = LocalModel(fake_ollama_config(self))
        self.local = LocalSummarizer(self.connection)

    def script(self, *replies: RawSummary | Exception) -> None:
        self._replies.extend(replies)

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        assert (method, path) == ("POST", "/api/chat")
        assert body is not None
        assert "tools" not in body
        email = body["messages"][-1]["content"]
        self.texts.append(email.split("\n", 1)[1].rsplit("\n", 1)[0])
        if not self._replies:
            UNSCRIPTED_CALLS.append(self.model)
            return chat_reply("")
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return chat_reply(json.dumps({"summary": item.text, "quotes": item.quotes}))


def chat_reply(content: str) -> dict[str, Any]:
    """An Ollama /api/chat answer whose message is `content`."""
    return {"message": {"role": "assistant", "content": content}, "done": True}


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
        self.gmail = open_mailbox(self.google)
        self.setup = TriageSetup(
            decisions=replace(
                self.decide.setup,
                logger=TeeLogger(self.decide.logger, JsonlLogger(self.admin.log_path)),
            ),
            summarizer=self.summarizer.local,
            store=TaskStore(self.admin.state_dir),
            max_messages=max_messages,
        )
