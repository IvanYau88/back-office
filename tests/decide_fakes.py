"""Test doubles for the decision layer: scripted backends that record every call."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from back_office.adapter import LocalModel
from back_office.decide.backends import BackendRateLimited, DecisionRequest, RawAnswer
from back_office.decide.core import DecisionSetup, LogScope
from back_office.decide.local import LocalDecider
from back_office.decide.source import Content, MailSource, Source
from back_office.decide.switch import CloudGate, CloudPermit, SourcePolicy, redeem_permit
from back_office.gmail.content import message_content
from back_office.logs import MemoryLogger
from tests.fakes import chat_reply, fake_ollama_config
from tests.gmail_fakes import address_of, fetched

OPTIONS = ("urgent", "later", "ignore")
CONTEXT = "CONTEXT-CANARY: the contract is attached"
SCOPE = LogScope(request_id="r1", task_id="t1", agent="lead")
THRESHOLD = 0.8

# Every fake records a call it has no scripted reply for here, instead of raising into code that
# catches exceptions. An autouse fixture in conftest.py fails the test if this is not empty.
UNSCRIPTED_CALLS: list[str] = []


def entry(account: str, folder: str | None = None) -> Source:
    """The config entry that switches on the mailbox tests keep under `account`."""
    return Source(address_of(account), folder)


def mail_source(account: str, *labels: str) -> MailSource:
    """The source of mail fetched from the mailbox tests keep under `account`."""
    return MailSource(account, address_of(account), frozenset(labels))


def mail(account: str, *labels: str, text: str = CONTEXT, email: str | None = None) -> Content:
    """Mail content built the only way it can be: by the Gmail builder, from a message a
    client opened on `account` fetched. `email` opens another mailbox under that label."""
    resource = {"id": "m1", "labelIds": list(labels), "snippet": text}
    return message_content(fetched(account, resource, email=email))


def forced(source: object, text: str = CONTEXT) -> Content:
    """Real mail content whose bound source was then swapped by force, as an attacker might."""
    content = mail("other", text=text)
    object.__setattr__(content, "source", source)
    return content


def local(text: str = CONTEXT) -> Content:
    """Content with no source, which is never sent to the cloud backend."""
    return Content(text)


def answer(option: object = "urgent", confidence: object = 0.9) -> RawAnswer:
    return RawAnswer(option, confidence)


@dataclass(frozen=True)
class Seen:
    """What one request to a fake local model carried, read back from the chat body."""

    question: str
    options: tuple[str, ...]
    text: str  # the text to judge, from between the delimiter lines


_ASKED = re.compile(
    r"The question:\n(?P<question>.*)\n\nThe options, as a JSON list: (?P<options>.*)\n\n",
    re.DOTALL,
)


class FakeBackend:
    """A scripted local model behind a real `LocalDecider` (`decider`) over a real `LocalModel`,
    the only backend `DecisionSetup` takes in its local and escalation slots. It stands in for
    Ollama below the model, at `http.client`, so the model's own HTTP code runs, and no socket
    is opened.

    Each reply is a `RawAnswer`, which the model writes back as the JSON object the decider asks
    for (a value JSON cannot hold is written as its `str`, as a model would write it), a `str`
    the model writes back as it is, or an exception the transport raises. It
    records what each request carried (`Seen`), read back from the chat body.
    """

    def __init__(self, model: str, replies: Sequence[RawAnswer | str | BaseException] = ()) -> None:
        self.model = model
        self._replies = list(replies)
        self.requests: list[Seen] = []
        self.decider = LocalDecider(LocalModel(fake_ollama_config(self, model)))

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        assert (method, path) == ("POST", "/api/chat")
        assert body is not None
        assert "tools" not in body
        assert body["model"] == self.model
        system, user = body["messages"]
        asked = _ASKED.search(system["content"])
        assert asked is not None
        text = user["content"].split("\n", 1)[1].rsplit("\n", 1)[0]
        options = tuple(json.loads(asked["options"]))
        self.requests.append(Seen(asked["question"], options, text))
        if not self._replies:
            UNSCRIPTED_CALLS.append(self.model)
            return chat_reply("")
        item = self._replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return chat_reply(item)
        # A model writes text, so a value JSON cannot hold is written as its text.
        written = {"option": item.option, "confidence": item.confidence}
        return chat_reply(json.dumps(written, default=str))


class FakeCloud:
    """A cloud backend that redeems its permit first, as a real one must, then records the
    request, the permit, and the source the permit allowed. A refused permit records nothing."""

    def __init__(self, replies: Sequence[RawAnswer | BaseException] = ()) -> None:
        self.model = "fake-cloud"
        self._replies = list(replies)
        self.requests: list[DecisionRequest] = []
        self.permits: list[CloudPermit] = []
        self.sources: list[MailSource] = []

    def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
        source = redeem_permit(request, permit)
        self.requests.append(request)
        self.permits.append(permit)
        self.sources.append(source)
        if not self._replies:
            UNSCRIPTED_CALLS.append(self.model)
            return RawAnswer(None, None)
        item = self._replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class RateLimit(BackendRateLimited):
    pass


class DualCloud(FakeCloud):
    """A cloud client that also has the local backends' `answer` method. It must be refused."""

    def answer(self, request: DecisionRequest) -> RawAnswer:
        self.requests.append(request)
        return RawAnswer("urgent", 1.0)


class Abort(BaseException):
    """Not an `Exception`, like KeyboardInterrupt: nothing in the decision code catches it."""


class World:
    """One setup with fake backends and a memory logger, built the way config builds it."""

    def __init__(
        self,
        *,
        local: Sequence[RawAnswer | str | BaseException] = (),
        subagent: Sequence[RawAnswer | str | BaseException] = (),
        cloud: Sequence[RawAnswer | BaseException] | None = None,
        enabled: bool = True,
        sources: Sequence[Source] = (),
        threshold: float = THRESHOLD,
    ) -> None:
        self.local = FakeBackend("fake-local", local)
        self.subagent = FakeBackend("fake-subagent", subagent)
        self.cloud = FakeCloud(cloud or ()) if cloud is not None else None
        self.logger = MemoryLogger()
        gate = None
        if self.cloud is not None:
            gate = CloudGate(SourcePolicy(enabled=enabled, sources=sources), self.cloud)
        self.setup = DecisionSetup(
            threshold=threshold,
            local=self.local.decider,
            escalation=self.subagent.decider,
            logger=self.logger,
            cloud=gate,
        )
