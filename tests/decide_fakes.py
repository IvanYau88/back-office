"""Test doubles for the decision layer: scripted backends that record every call."""

from collections.abc import Sequence

from back_office.decide.backends import BackendRateLimited, DecisionRequest, RawAnswer
from back_office.decide.core import DecisionSetup, LogScope
from back_office.decide.source import Source
from back_office.decide.switch import CloudGate, CloudPermit, SourcePolicy
from back_office.logs import MemoryLogger

OPTIONS = ("urgent", "later", "ignore")
CONTEXT = "CONTEXT-CANARY: the contract is attached"
SCOPE = LogScope(request_id="r1", task_id="t1", agent="lead")
THRESHOLD = 0.8


def answer(option: object = "urgent", confidence: object = 0.9) -> RawAnswer:
    return RawAnswer(option, confidence)


class FakeBackend:
    """A local or subagent backend. Each reply is a RawAnswer or an exception to raise."""

    def __init__(self, model: str, replies: Sequence[RawAnswer | Exception] = ()) -> None:
        self.model = model
        self._replies = list(replies)
        self.requests: list[DecisionRequest] = []

    def answer(self, request: DecisionRequest) -> RawAnswer:
        self.requests.append(request)
        if not self._replies:
            raise AssertionError(f"{self.model} was called more often than the test scripted")
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeCloud:
    """A cloud backend that records every request and the permit it came with."""

    def __init__(self, replies: Sequence[RawAnswer | Exception] = ()) -> None:
        self.model = "fake-cloud"
        self._replies = list(replies)
        self.requests: list[DecisionRequest] = []
        self.permits: list[CloudPermit] = []

    def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
        self.requests.append(request)
        self.permits.append(permit)
        if not self._replies:
            raise AssertionError("the cloud backend was called more often than scripted")
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class RateLimit(BackendRateLimited):
    pass


class World:
    """One setup with fake backends and a memory logger, built the way config builds it."""

    def __init__(
        self,
        *,
        local: Sequence[RawAnswer | Exception] = (),
        subagent: Sequence[RawAnswer | Exception] = (),
        cloud: Sequence[RawAnswer | Exception] | None = None,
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
