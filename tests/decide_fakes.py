"""Test doubles for the decision layer: scripted backends that record every call."""

from collections.abc import Sequence

from back_office.decide.backends import BackendRateLimited, DecisionRequest, RawAnswer
from back_office.decide.core import DecisionSetup, LogScope
from back_office.decide.source import Content, MailSource, Source
from back_office.decide.switch import CloudGate, CloudPermit, SourcePolicy, redeem_permit
from back_office.gmail.content import message_content
from back_office.logs import MemoryLogger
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


class FakeBackend:
    """A local or subagent backend. Each reply is a RawAnswer or an exception to raise."""

    def __init__(self, model: str, replies: Sequence[RawAnswer | BaseException] = ()) -> None:
        self.model = model
        self._replies = list(replies)
        self.requests: list[DecisionRequest] = []

    def answer(self, request: DecisionRequest) -> RawAnswer:
        self.requests.append(request)
        if not self._replies:
            UNSCRIPTED_CALLS.append(self.model)
            return RawAnswer(None, None)
        item = self._replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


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
        local: Sequence[RawAnswer | BaseException] = (),
        subagent: Sequence[RawAnswer | BaseException] = (),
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
            local=self.local,
            escalation=self.subagent,
            logger=self.logger,
            cloud=gate,
        )
