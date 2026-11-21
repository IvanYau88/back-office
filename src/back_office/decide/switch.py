"""The per-source switch: the one place that decides what may be sent to the cloud backend.

Content leaves this machine only when `SourcePolicy.check` says yes for its source, and the
only way to the cloud backend is `CloudGate.ask`, which runs that check first. Three things
keep a caller from skipping it:

- `CloudGate` holds the cloud backend privately. `decide()` is given the gate, never the backend.
- `CloudBackend.ask_cloud` needs a `CloudPermit`, and only `SourcePolicy.check` can make one.
- `ask_cloud` has its own name, `DecisionSetup` refuses a local backend that has it, and
  `CloudGate` refuses a cloud backend that has `answer`, so one object cannot fill both roles.

The answer is no unless the source is explicitly switched on. A source that is missing, is not
exactly a `Source`, is malformed, or is not listed gets no. A no is a normal result: the
decision is made by the local backend instead of failing.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol

from back_office.decide.backends import (
    DecisionRequest,
    Problem,
    RawAnswer,
    problem_for,
    read_model,
)
from back_office.decide.source import Source, check_entries, check_fields


class SendReason(StrEnum):
    """Why content may or may not be sent to the cloud backend."""

    ALLOWED_ACCOUNT = "allowed_account"  # the whole account is switched on
    ALLOWED_FOLDER = "allowed_folder"  # this folder is switched on
    CLOUD_DISABLED = "cloud_disabled"  # the cloud backend is off, or none is set up
    NO_SOURCE = "no_source"  # the call named no source
    UNKNOWN_SOURCE = "unknown_source"  # not a well formed Source
    NOT_LISTED = "not_listed"  # a valid source the captain has not switched on


_MINT: Final = object()


class CloudPermit:
    """Proof that `SourcePolicy.check` said yes for `source`. Built only by that method."""

    __slots__ = ("source",)

    def __init__(self, source: Source, *, _mint: object = None) -> None:
        if _mint is not _MINT:
            raise TypeError("a CloudPermit is only issued by SourcePolicy.check")
        self.source = source


@dataclass(frozen=True)
class SendVerdict:
    """The policy's answer. `permit` is present exactly when `allowed` is true."""

    reason: SendReason
    permit: CloudPermit | None = None

    @property
    def allowed(self) -> bool:
        return self.permit is not None


_ALLOWED: Final = frozenset({SendReason.ALLOWED_ACCOUNT, SendReason.ALLOWED_FOLDER})


class SourcePolicy:
    """Default deny. Says yes only for a source that matches an explicit config entry.

    A whole-account entry covers every folder of that account. A folder entry covers only that
    folder. The cloud backend being switched off, or no entries, means no for every source.
    """

    __slots__ = ("_accounts", "_enabled", "_folders")

    def __init__(self, *, enabled: bool, sources: Iterable[Source]) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be true or false")
        entries = check_entries(sources)
        self._enabled = enabled
        self._accounts = frozenset(e.account for e in entries if e.folder is None)
        self._folders = frozenset((e.account, e.folder) for e in entries if e.folder is not None)

    def check(self, source: object) -> SendVerdict:
        """May content from `source` be sent to the cloud backend? Never raises."""
        if not self._enabled:
            return SendVerdict(SendReason.CLOUD_DISABLED)
        if source is None:
            return SendVerdict(SendReason.NO_SOURCE)
        try:
            # A subclass could override `==` or `hash` to look like any entry, so only an exact
            # Source counts, and its fields are read once and checked again here.
            if type(source) is not Source:
                raise ValueError("not a Source")
            account, folder = check_fields(source.account, source.folder)
        except Exception:
            return SendVerdict(SendReason.UNKNOWN_SOURCE)
        if account in self._accounts:
            reason = SendReason.ALLOWED_ACCOUNT
        elif folder is not None and (account, folder) in self._folders:
            reason = SendReason.ALLOWED_FOLDER
        else:
            return SendVerdict(SendReason.NOT_LISTED)
        return SendVerdict(reason, CloudPermit(Source(account, folder), _mint=_MINT))


class CloudBackend(Protocol):
    """The optional cloud backend. It cannot be called without a `CloudPermit`.

    `model` names the model for the step log. It raises `BackendError` on failure and
    `BackendRateLimited` when rate limited. `ask_cloud` makes exactly one request: any retry
    belongs to code that goes through the gate again, so the log shows every send.

    A cloud backend must never implement `answer`, the method of a local backend. `CloudGate`
    refuses one that does, and `DecisionSetup` refuses a local backend that has `ask_cloud`.
    """

    @property
    def model(self) -> str: ...

    def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer: ...


def is_cloud_backend(backend: object) -> bool:
    """True for anything that implements `ask_cloud`. `DecisionSetup` refuses such an object
    in a local slot. This keeps the name `ask_cloud` out of every module but this one."""
    return hasattr(backend, "ask_cloud")


@dataclass(frozen=True)
class CloudRefused:
    """The switch said no, so nothing was sent. This is not a failure."""

    reason: SendReason


@dataclass(frozen=True)
class CloudAnswered:
    reason: SendReason
    answer: RawAnswer


@dataclass(frozen=True)
class CloudFailed:
    """The switch said yes and the cloud backend then failed or was rate limited.

    `error` is the exception class name only: its text could quote the request or the key.
    """

    reason: SendReason
    problem: Problem
    error: str


class CloudGate:
    """The only route to the cloud backend. `ask` checks the policy before anything is sent."""

    __slots__ = ("_backend", "_model", "_policy")

    def __init__(self, policy: SourcePolicy, backend: CloudBackend) -> None:
        if type(policy) is not SourcePolicy:
            raise TypeError("a CloudGate needs a SourcePolicy")
        if hasattr(backend, "answer"):
            raise TypeError("a cloud backend must not implement `answer`, which is for local ones")
        self._policy = policy
        self._backend = backend
        self._model = read_model(backend)

    @property
    def model(self) -> str:
        """The cloud backend's model name, read once when the gate was built."""
        return self._model

    def ask(
        self,
        request: DecisionRequest,
        source: object,
        *,
        on_verdict: Callable[[SendReason], None] | None = None,
    ) -> CloudRefused | CloudAnswered | CloudFailed:
        """Send `request` to the cloud backend only if `source` is switched on.

        `on_verdict` is told the policy's reason after the check and before anything is sent,
        so the caller knows the send was allowed even if the backend then raises something
        that is not an `Exception`. A backend failure comes back as `CloudFailed`, and the
        caller falls back to local.
        """
        verdict = self._policy.check(source)
        if on_verdict is not None:
            on_verdict(verdict.reason)
        if verdict.permit is None or verdict.reason not in _ALLOWED:
            return CloudRefused(verdict.reason)
        try:
            answer = self._backend.ask_cloud(request, verdict.permit)
        except Exception as exc:
            return CloudFailed(verdict.reason, problem_for(exc), type(exc).__name__)
        return CloudAnswered(verdict.reason, answer)
