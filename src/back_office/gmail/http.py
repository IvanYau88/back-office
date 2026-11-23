"""The only code in `back_office.gmail` that sends requests over the network.

`GoogleHttp` checks every URL against `policy.ALLOWED_HOSTS` before anything is sent, decodes
JSON, and writes one step-log record per request with the method, host, path, and status.
Request and response bodies are never logged, because they carry tokens.
"""

import http.client
import json
import ssl
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from back_office.gmail.errors import GoogleApiError
from back_office.gmail.policy import check_get_url, check_url
from back_office.gmail.secret import Secret
from back_office.logs import StepStatus

MAX_RESPONSE_BYTES = 1_048_576
REQUEST_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes = field(repr=False)  # may hold tokens


class Transport(Protocol):
    """Sends one HTTPS request. Swappable in tests; the URL is already policy-checked."""

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse: ...


def https_transport(timeout_s: float = REQUEST_TIMEOUT_S) -> Transport:
    """A standard-library HTTPS transport that verifies certificates."""
    context = ssl.create_default_context()

    def send(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> HttpResponse:
        parts = urlsplit(_check(method, url))
        host = parts.hostname or ""
        target = f"{parts.path}?{parts.query}" if parts.query else parts.path
        connection = http.client.HTTPSConnection(host, timeout=timeout_s, context=context)
        # The error is raised after the except block, so it carries no __context__: a low-level
        # exception may quote the request, which holds tokens.
        failure = ""
        try:
            connection.request(method, target, body=body, headers=dict(headers))
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE_BYTES + 1)
        except TimeoutError:
            failure = f"timed out talking to {host}"
        except OSError, http.client.HTTPException:
            failure = f"cannot reach {host} ({type(sys.exception()).__name__})"
        finally:
            connection.close()
        if failure:
            raise GoogleApiError(failure)
        if len(data) > MAX_RESPONSE_BYTES:
            raise GoogleApiError(f"{host} sent a response over {MAX_RESPONSE_BYTES} bytes")
        return HttpResponse(response.status, data)

    return send


type StepLog = Callable[[dict[str, Any], dict[str, Any], float, StepStatus], None]
"""Writes one step record: input, output, duration in ms, status."""


@dataclass(frozen=True)
class JsonResponse:
    status: int
    data: dict[str, Any] = field(repr=False)  # may hold tokens

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class GoogleHttp:
    def __init__(self, transport: Transport, log: StepLog) -> None:
        self._transport = transport
        self._log = log

    def post_form(self, url: str, fields: Mapping[str, str | Secret]) -> JsonResponse:
        form = {k: v.reveal() if isinstance(v, Secret) else v for k, v in fields.items()}
        body = urlencode(form).encode("ascii")
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        return self._send("POST", url, headers, body)

    def get_json(
        self,
        url: str,
        access_token: Secret,
        query: Sequence[tuple[str, str]] = (),
    ) -> JsonResponse:
        """GET `url`, with `query` as its query string. The keys must be allow-listed."""
        headers = {"Authorization": f"Bearer {access_token.reveal()}"}
        full = f"{url}?{urlencode(list(query))}" if query else url
        return self._send("GET", full, headers, None)

    def _send(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> JsonResponse:
        parts = urlsplit(_check(method, url))
        request = {"method": method, "host": parts.hostname, "path": parts.path}
        headers = {**headers, "Accept": "application/json"}
        started = time.perf_counter()
        try:
            response = self._transport(method, url, headers, body)
        except GoogleApiError as exc:
            self._log(request, {"error": str(exc)}, _elapsed(started), StepStatus.ERROR)
            raise
        status = StepStatus.OK if 200 <= response.status < 300 else StepStatus.ERROR
        self._log(request, {"http_status": response.status}, _elapsed(started), status)
        data = _decode_json(response.body)
        if data is None:
            raise GoogleApiError(
                f"{parts.hostname} answered HTTP {response.status} with a non-JSON body"
            )
        if not isinstance(data, dict):
            raise GoogleApiError(f"{parts.hostname} answered with an unexpected JSON shape")
        return JsonResponse(response.status, data)


def _check(method: str, url: str) -> str:
    """A GET may carry allow-listed query keys. Any other request may carry none."""
    return check_get_url(url) if method == "GET" else check_url(url)


def _decode_json(body: bytes) -> Any:
    """None for a body that is not JSON. No exception escapes, since its text may hold tokens."""
    try:
        return json.loads(body)
    except UnicodeDecodeError, json.JSONDecodeError:
        return None


def _elapsed(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
