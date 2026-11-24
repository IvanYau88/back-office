"""The per-source switch: the one place that decides what may be sent to the cloud backend.

Content leaves this machine only when `SourcePolicy.check` says yes for the source bound to it,
and the only way to the cloud backend is `CloudGate.ask`, which runs that check first. What
keeps a caller from skipping it:

- `CloudGate` holds the cloud backend privately. `decide()` is given the gate, never the backend.
- The source is not an argument. It travels inside the request's `Content`, and only the Gmail
  builder (`gmail/content.py`) can attach one, so the switch checks the source of exactly the
  text that would be sent.
- A source is matched on the mailbox's address, which Google's profile endpoint proved when the
  mailbox was opened. The account label is a name the captain picks, so it is never read here.
- `CloudBackend.ask_cloud` takes a `CloudPermit`. A permit is immutable, names the one request
  object it was issued for, and is redeemable only while `CloudGate.ask` is calling the backend
  with it, once. Every real backend must call `redeem_permit` before it sends anything:
  `tests/test_decide_boundary.py` checks every `ask_cloud` in `src/`, and the gate fails a call
  whose backend did not redeem its permit.
- `ask_cloud` has its own name, `DecisionSetup` refuses a local backend that has it, and
  `CloudGate` refuses a cloud backend that has `answer`, so one object cannot fill both roles.

The answer is no unless the source is explicitly switched on. Content with no source, a source
that is not exactly a `MailSource`, a malformed one, or one that is not listed gets no. Mail
with several labels needs every label switched on, unless its whole mailbox is. A no is a
normal result: the decision is made by the local backend instead of failing.

A later rule that some sources may never be sent (such as finance) belongs in
`SourcePolicy.reason_for`, which sees the address and every label id, and a backend can check
the same `MailSource` that `redeem_permit` returns.
"""

import threading
from collections.abc import Callable, Iterable
from dataclasses import InitVar, dataclass
from enum import StrEnum
from typing import Final, Protocol

from back_office.decide.backends import (
    DecisionRequest,
    Problem,
    RawAnswer,
    problem_for,
    read_model,
)
from back_office.decide.source import (
    Content,
    MailSource,
    Source,
    check_address,
    check_entries,
    check_labels,
)


class SendReason(StrEnum):
    """Why content may or may not be sent to the cloud backend."""

    ALLOWED_ACCOUNT = "allowed_account"  # the whole mailbox is switched on
    ALLOWED_FOLDER = "allowed_folder"  # every label of the mail is switched on
    CLOUD_DISABLED = "cloud_disabled"  # the cloud backend is off, or none is set up
    NO_SOURCE = "no_source"  # the content is not mail the Gmail builder fetched
    UNKNOWN_SOURCE = "unknown_source"  # not a well formed MailSource in a real request
    LABEL_NOT_LISTED = "label_not_listed"  # some labels are switched on, but not all of them
    NOT_LISTED = "not_listed"  # a valid source the captain has not switched on


_ALLOWED: Final = frozenset({SendReason.ALLOWED_ACCOUNT, SendReason.ALLOWED_FOLDER})

_MINT: Final = object()


@dataclass(frozen=True, eq=False)
class CloudPermit:
    """Proof that `SourcePolicy.check` said yes for exactly `request`. Built only by that method.

    It is immutable and compares by identity. Holding one is not enough to send: it is
    redeemable only while `CloudGate.ask` is calling the backend with it, and only once.
    """

    request: DecisionRequest
    reason: SendReason
    _mint: InitVar[object] = None

    def __post_init__(self, _mint: object) -> None:
        if _mint is not _MINT:
            raise TypeError("a CloudPermit is only issued by SourcePolicy.check")

    @property
    def source(self) -> MailSource | None:
        """The source the policy said yes for: the one bound to the request's content."""
        return self.request.content.source


class PermitError(Exception):
    """A cloud backend was called without a live permit for exactly this request.

    Nothing was sent. The message never names the request or its content.
    """


# Permits the gate is calling the backend with right now, keyed by identity: False until the
# backend redeems it, then True. The gate adds a permit just before `ask_cloud` and removes it
# when the call ends, and a permit presented with the wrong request is removed at once, so a
# permit that is kept, copied, or passed with another request is refused.
_LIVE: Final[dict[CloudPermit, bool]] = {}
_LIVE_LOCK: Final = threading.Lock()


def redeem_permit(request: object, permit: object) -> MailSource:
    """Every cloud backend calls this first in `ask_cloud`, before anything is sent.

    It returns the source the policy said yes for, and raises `PermitError` unless `permit` is
    a live `CloudPermit` that `CloudGate.ask` issued for exactly this `request` object and that
    has not been redeemed. A permit presented with the wrong request is used up.
    """
    if type(permit) is not CloudPermit:
        raise PermitError("not a CloudPermit")
    with _LIVE_LOCK:
        if _LIVE.get(permit) is not False:
            raise PermitError("the permit is not live: it was not issued for a call in progress")
        if type(request) is not DecisionRequest or permit.request is not request:
            del _LIVE[permit]
            raise PermitError("the permit was issued for another request")
        source = permit.source
        if permit.reason not in _ALLOWED or type(source) is not MailSource:
            del _LIVE[permit]
            raise PermitError("the permit does not allow a send")
        _LIVE[permit] = True
    return source


@dataclass(frozen=True)
class SendVerdict:
    """The policy's answer. `permit` is present exactly when `allowed` is true."""

    reason: SendReason
    permit: CloudPermit | None = None

    @property
    def allowed(self) -> bool:
        return self.permit is not None


class SourcePolicy:
    """Default deny. Says yes only for mail whose source matches explicit config entries.

    An entry names a mailbox by its email address, and matches only mail fetched from the
    mailbox Google proved has that address. The account label is never read. A whole-mailbox
    entry covers all mail fetched from it. A folder entry is a Gmail label id, and mail is
    covered by folder entries only if every one of its labels is listed.
    The cloud backend being switched off, or no entries, means no for every source.
    """

    __slots__ = ("_enabled", "_folders", "_mailboxes")

    def __init__(self, *, enabled: bool, sources: Iterable[Source]) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be true or false")
        entries = check_entries(sources)
        self._enabled = enabled
        self._mailboxes = frozenset(e.address for e in entries if e.folder is None)
        folders: dict[str, set[str]] = {}
        for e in entries:
            if e.folder is not None:
                folders.setdefault(e.address, set()).add(e.folder)
        self._folders = {address: frozenset(labels) for address, labels in folders.items()}

    def reason_for(self, source: object) -> SendReason:
        """May mail from `source` be sent to the cloud backend? Never raises."""
        if not self._enabled:
            return SendReason.CLOUD_DISABLED
        if source is None:
            return SendReason.NO_SOURCE
        checked = _read_source(source)
        if checked is None:
            return SendReason.UNKNOWN_SOURCE
        return self._match(*checked)

    def _match(self, address: str, labels: frozenset[str]) -> SendReason:
        """A whole-mailbox entry covers any labels. Otherwise every label must be listed, and
        mail with no label is not covered by folder entries."""
        if address in self._mailboxes:
            return SendReason.ALLOWED_ACCOUNT
        listed = self._folders.get(address, frozenset())
        if labels and labels <= listed:
            return SendReason.ALLOWED_FOLDER
        return SendReason.LABEL_NOT_LISTED if labels & listed else SendReason.NOT_LISTED

    def check(self, request: object) -> SendVerdict:
        """May `request` be sent to the cloud backend? The source is the one bound to its
        content. A yes carries a permit for exactly this request object. Never raises."""
        if not self._enabled:
            return SendVerdict(SendReason.CLOUD_DISABLED)
        if type(request) is not DecisionRequest or type(request.content) is not Content:
            return SendVerdict(SendReason.UNKNOWN_SOURCE)
        reason = self.reason_for(request.content.source)
        if reason not in _ALLOWED:
            return SendVerdict(reason)
        return SendVerdict(reason, CloudPermit(request, reason, _mint=_MINT))


def _read_source(source: object) -> tuple[str, frozenset[str]] | None:
    """The proven address and labels of an exact, well formed `MailSource`, else None. Never
    raises. The account label is not read: it is a display name and decides nothing.

    A subclass could override `==`, `hash`, or set operations to look like any entry, so only
    an exact MailSource counts, and its fields are read once and checked again.
    """
    try:
        if type(source) is not MailSource:
            return None
        return check_address(source.address), check_labels(source.labels)
    except Exception:
        return None


class CloudBackend(Protocol):
    """The optional cloud backend. It cannot be called without a live `CloudPermit`.

    `ask_cloud` must call `redeem_permit(request, permit)` as its first statement, and send
    nothing if that raises. `model` names the model for the step log. It raises `BackendError`
    on failure and `BackendRateLimited` when rate limited. `ask_cloud` makes exactly one
    request: any retry belongs to code that goes through the gate again, so the log shows
    every send.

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
        *,
        on_verdict: Callable[[SendReason], None] | None = None,
    ) -> CloudRefused | CloudAnswered | CloudFailed:
        """Send `request` to the cloud backend only if the source bound to it is switched on.

        `on_verdict` is told the policy's reason after the check and before anything is sent,
        so the caller knows the send was allowed even if the backend then raises something
        that is not an `Exception`. The permit is live only during this one backend call. A
        backend failure, or a backend that did not redeem its permit, comes back as
        `CloudFailed`, and the caller falls back to local.
        """
        verdict = self._policy.check(request)
        if on_verdict is not None:
            on_verdict(verdict.reason)
        permit = verdict.permit
        if permit is None or verdict.reason not in _ALLOWED or permit.request is not request:
            return CloudRefused(verdict.reason)
        with _LIVE_LOCK:
            _LIVE[permit] = False
        try:
            answer = self._backend.ask_cloud(request, permit)
        except Exception as exc:
            return CloudFailed(verdict.reason, problem_for(exc), type(exc).__name__)
        finally:
            with _LIVE_LOCK:
                redeemed = _LIVE.pop(permit, False)
        if not redeemed:
            # The backend skipped the permit check, so its answer is not trusted.
            return CloudFailed(verdict.reason, Problem.BACKEND_ERROR, "PermitNotRedeemed")
        return CloudAnswered(verdict.reason, answer)
