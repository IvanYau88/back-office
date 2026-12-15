"""The only code that sends anything off this machine besides mail: one Discord webhook POST.

It uses the standard library's HTTPS client, which follows no redirect and reads no proxy
setting, with the default certificate checks. The URL's path holds the webhook token, so no
error, log, or status line ever quotes it.
"""

import http.client
import json
import ssl
from dataclasses import dataclass

from hugo.notify.policy import HTTPS_PORT, Webhook, payload


@dataclass(frozen=True)
class SendResult:
    status: int | None  # the HTTP status, or None if no answer came
    retry_after: float | None = None  # seconds, from a 429
    error: str | None = None  # a short reason, never the URL

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    @property
    def gone(self) -> bool:
        """The webhook was deleted or its token is wrong: retrying cannot help."""
        return self.status in (401, 403, 404)


class DiscordSender:
    def __init__(self, webhook: Webhook, *, timeout: float) -> None:
        self._webhook = webhook
        self._timeout = timeout

    def send(self, text: str) -> SendResult:
        body = json.dumps(payload(text)).encode("utf-8")
        connection = http.client.HTTPSConnection(
            self._webhook.host,
            HTTPS_PORT,
            timeout=self._timeout,
            context=ssl.create_default_context(),
        )
        try:
            connection.request(
                "POST",
                self._webhook.path.reveal(),
                body=body,
                headers={"Content-Type": "application/json", "User-Agent": "Hugo (local agent)"},
            )
            response = connection.getresponse()
            raw = response.read(4096)
        except (OSError, http.client.HTTPException) as exc:
            return SendResult(status=None, error=type(exc).__name__)
        finally:
            connection.close()
        retry_after = None
        if response.status == 429:
            try:
                retry_after = float(json.loads(raw or b"{}").get("retry_after", 0))
            except ValueError, AttributeError:
                retry_after = None
        error = None if 200 <= response.status < 300 else f"http {response.status}"
        return SendResult(status=response.status, retry_after=retry_after, error=error)
