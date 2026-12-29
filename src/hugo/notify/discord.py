"""The only code that talks to Discord: Hugo's bot, over Discord's REST API.

It uses the standard library's HTTPS client, which follows no redirect and reads no proxy
setting, with the default certificate checks. Every request is checked by `policy` first. The
token travels only in the `Authorization` header, so no error, log, or status line holds it.
From a response, only ids are read: a message's own id, and who reacted to it.
"""

import http.client
import json
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hugo.notify.policy import (
    API_HOST,
    HTTPS_PORT,
    REACTIONS,
    USER_AGENT,
    NotifyPolicyError,
    Reaction,
    check_request,
    check_snowflake,
    message_path,
    own_reaction_path,
    owner_reacted,
    payload,
    reaction_list_path,
)
from hugo.secret import Secret

MAX_BODY = 64 * 1024
MAX_WAIT_S = 3.0  # a short 429 on a reaction request is waited out once, a longer one is not


@dataclass(frozen=True)
class SendResult:
    status: int | None  # the HTTP status, or None if no answer came
    retry_after: float | None = None  # seconds, from a 429
    error: str | None = None  # a short reason, never the token
    message_id: str | None = None  # the posted message's id, after a 2xx

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    @property
    def gone(self) -> bool:
        """The token is wrong, or the bot lost the channel: retrying cannot help."""
        return self.status in (401, 403, 404)


@dataclass(frozen=True)
class Seen:
    """Whether the owner has reacted with one emoji, or why it could not be read."""

    result: SendResult
    owner: bool = False


class DiscordBot:
    def __init__(
        self,
        token: Secret,
        *,
        channel: str,
        owner: str,
        timeout: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token
        self.channel = check_snowflake(channel, "DISCORD_CHANNEL_ID")
        self.owner = check_snowflake(owner, "DISCORD_OWNER_ID")
        self._timeout = timeout
        self._sleep = sleep

    def send(self, text: str) -> SendResult:
        """Post one fixed sentence to the channel."""
        result, body = self._request("POST", message_path(self.channel), payload(text))
        if not result.ok:
            return result
        message_id = body.get("id") if isinstance(body, dict) else None
        try:
            return SendResult(result.status, message_id=check_snowflake(str(message_id), "id"))
        except NotifyPolicyError:
            return SendResult(result.status, error="no message id in the answer")

    def react(self, message_id: str) -> SendResult:
        """Add the bot's own ✅ and ⏰ to a message it posted, so the owner can tap them."""
        result = SendResult(None)
        for reaction in REACTIONS:
            path = own_reaction_path(self.channel, message_id, reaction)
            result, _ = self._request("PUT", path, None)
            if result.status == 429 and (result.retry_after or 0) <= MAX_WAIT_S:
                self._sleep(max(result.retry_after or 0.5, 0.25))
                result, _ = self._request("PUT", path, None)
            if not result.ok:
                return result
        return result

    def seen(self, message_id: str, reaction: Reaction) -> Seen:
        """Whether the owner reacted to the bot's message with this emoji."""
        path = reaction_list_path(self.channel, message_id, reaction)
        result, body = self._request("GET", path, None)
        if result.status == 429 and (result.retry_after or 0) <= MAX_WAIT_S:
            self._sleep(max(result.retry_after or 0.5, 0.25))
            result, body = self._request("GET", path, None)
        if not result.ok:
            return Seen(result)
        try:
            return Seen(result, owner=owner_reacted(body, self.owner))
        except NotifyPolicyError as exc:
            return Seen(SendResult(result.status, error=str(exc)))

    def _request(self, method: str, path: str, body: Any) -> tuple[SendResult, Any]:
        check_request(method, path, channel=self.channel)
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bot {self._token.reveal()}",
            "User-Agent": USER_AGENT,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        elif method == "PUT":
            headers["Content-Length"] = "0"
        connection = http.client.HTTPSConnection(
            API_HOST, HTTPS_PORT, timeout=self._timeout, context=ssl.create_default_context()
        )
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_BODY)
        except (OSError, http.client.HTTPException) as exc:
            return SendResult(status=None, error=type(exc).__name__), None
        finally:
            connection.close()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = None
        retry_after = None
        if response.status == 429 and isinstance(parsed, dict):
            try:
                retry_after = float(parsed.get("retry_after", 0))
            except TypeError, ValueError:
                retry_after = None
        error = None if 200 <= response.status < 300 else f"http {response.status}"
        return SendResult(status=response.status, retry_after=retry_after, error=error), parsed
