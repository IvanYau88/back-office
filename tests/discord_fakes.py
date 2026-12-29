"""A fake of the few Discord REST calls Hugo's bot makes, at `http.client.HTTPSConnection`, so
the bot's own HTTP code runs in tests and nothing reaches Discord.

It keeps the bot's messages and who reacted to each, answers like Discord (a posted message
gets an id; a reaction list holds user objects, with `bot: true` for bots), and records every
request, headers included, so tests can check what would have left the machine.
"""

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from hugo.notify.policy import ACK, SNOOZE
from hugo.secret import Secret

BOT_TOKEN = "MTA1MjQ4NTk2MzQ1.GhIjKl.abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH"
CHANNEL = "111111111111111111"
OWNER = "222222222222222222"
BOT = "333333333333333333"
STRANGER = "444444444444444444"
PREFIX = f"/api/v10/channels/{CHANNEL}/messages"


class Killed(BaseException):
    """Stands in for kill -9 right after a POST went out."""


@dataclass
class FakeDiscord:
    post_statuses: list[int] = field(default_factory=list)  # scripted, then 200
    get_status: int = 200
    retry_after: float = 2.5
    kill_after_post: bool = False
    requests: list[dict[str, Any]] = field(default_factory=list)
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    next_id: int = 900000000000000001
    # Discord's limit on listing reactions, as a bucket: `get_bucket` GETs per `get_window`
    # seconds of `seconds`, the fake's clock, which only the bot's sleep moves. None: no limit.
    get_bucket: int | None = None
    get_window: float = 1.0
    seconds: float = 0.0
    bucket_used: int = 0
    bucket_reset: float = 0.0

    # --- what tests do, as the owner in the Discord app ---------------------------------

    def react(self, message_id: str, emoji: str, user: str = OWNER, *, bot: bool = False) -> None:
        users = self.messages[message_id]["reactions"].setdefault(emoji, [])
        users.append({"id": user, "username": "Sam <script>", "bot": bot})

    def unreact(self, message_id: str, emoji: str, user: str = OWNER) -> None:
        reactions = self.messages[message_id]["reactions"]
        reactions[emoji] = [u for u in reactions.get(emoji, []) if u["id"] != user]

    @property
    def contents(self) -> list[str]:
        return [r["body"]["content"] for r in self.requests if r["method"] == "POST"]

    @property
    def last_message(self) -> str:
        return list(self.messages)[-1]

    # --- the server side ----------------------------------------------------------------

    def connection(self, host: str, port: int, **kwargs: Any) -> Any:
        fake = self

        class Connection:
            answer: tuple[int, bytes] = (500, b"")

            def request(
                self, method: str, path: str, body: bytes | None = None, headers: Any = None
            ) -> None:
                fake.requests.append(
                    {
                        "host": host,
                        "port": port,
                        "method": method,
                        "path": path,
                        "headers": dict(headers or {}),
                        "body": json.loads(body) if body else None,
                        "tls": kwargs.get("context") is not None,
                    }
                )
                self.answer = fake.answer(method, path, body)
                if method == "POST" and fake.kill_after_post:
                    raise Killed

            def getresponse(self) -> Any:
                status, raw = self.answer

                class Response:
                    def __init__(self) -> None:
                        self.status = status

                    def read(self, amount: int | None = None) -> bytes:
                        return raw

                return Response()

            def close(self) -> None:
                pass

        return Connection()

    def answer(self, method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
        if method == "POST" and path == PREFIX:
            return self._post(body)
        return self._reaction(method, path)

    def _post(self, body: bytes | None) -> tuple[int, bytes]:
        status = self.post_statuses.pop(0) if self.post_statuses else 200
        if status == 429:
            return status, json.dumps({"retry_after": self.retry_after}).encode()
        if status != 200:
            return status, b'{"message": "no"}'
        message_id = str(self.next_id)
        self.next_id += 1
        content = json.loads(body or b"{}")["content"]
        self.messages[message_id] = {"content": content, "reactions": {}}
        return 200, json.dumps(
            {"id": message_id, "content": content, "author": {"id": BOT, "bot": True}}
        ).encode()

    def _limited(self) -> tuple[int, bytes] | None:
        """A 429 with Discord's retry_after when the GET bucket is spent, else None."""
        if self.get_bucket is None:
            return None
        if self.seconds >= self.bucket_reset:
            self.bucket_used, self.bucket_reset = 0, self.seconds + self.get_window
        if self.bucket_used >= self.get_bucket:
            wait = round(self.bucket_reset - self.seconds, 3)
            return 429, json.dumps({"retry_after": wait, "global": False}).encode()
        self.bucket_used += 1
        return None

    def _listed(self, message_id: str, emoji: str) -> tuple[int, bytes]:
        if self.get_status != 200:
            return self.get_status, json.dumps({"retry_after": 1.0}).encode()
        users = self.messages[message_id]["reactions"].get(emoji, [])
        return 200, json.dumps(users).encode()

    def _reaction(self, method: str, path: str) -> tuple[int, bytes]:
        rest = path.removeprefix(PREFIX + "/")
        message_id, _, tail = rest.partition("/reactions/")
        if message_id not in self.messages:
            return 404, b'{"message": "Unknown Message"}'
        emoji, _, own = tail.partition("/")
        emoji = unquote(emoji.partition("?")[0])
        if emoji not in (ACK, SNOOZE):
            return 400, b""
        if method == "PUT" and own == "@me":
            self.react(message_id, emoji, BOT, bot=True)
            return 204, b""
        if method == "GET":
            return self._limited() or self._listed(message_id, emoji)
        return 405, b""


def bot_env() -> str:
    return (
        f"DISCORD_BOT_TOKEN={BOT_TOKEN}\nDISCORD_OWNER_ID={OWNER}\nDISCORD_CHANNEL_ID={CHANNEL}\n"
    )


def token() -> Secret:
    return Secret(BOT_TOKEN)
