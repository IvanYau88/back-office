"""The board's only connection to the voice service, on 127.0.0.1 at `[voice] port`.

It uses the standard library's HTTP client, which follows no redirect and reads no proxy
setting, and connects to the fixed loopback address only. The recording goes in the request
body and is never kept; errors name no audio and no text.
"""

import http.client
import json
from dataclasses import dataclass

from hugo.secret import Secret
from hugo.voice.files import DEFAULT_VOICE
from hugo.voice.service import LISTEN, TOKEN_HEADER, VOICE_HEADER

TIMEOUT_S = 60.0


class VoiceOffError(Exception):
    """The voice service is not running, or did not answer."""


class HeardError(Exception):
    """The service read the recording but could not use it; the message is for the owner."""


@dataclass(frozen=True)
class VoiceClient:
    port: int
    token: Secret

    def transcribe(self, audio: bytes, content_type: str) -> str:
        status, body = self._post("/transcribe", audio, content_type)
        if status == http.client.UNPROCESSABLE_ENTITY:
            raise HeardError(_error(body))
        if status != http.client.OK:
            raise VoiceOffError(f"the voice service answered {status}")
        text = _json(body).get("text")
        if not isinstance(text, str):
            raise VoiceOffError("the voice service sent no text")
        return text

    def speak(self, text: str, voice: str = DEFAULT_VOICE) -> bytes:
        status, body = self._post(
            "/speak", text.encode("utf-8"), "text/plain; charset=utf-8", {VOICE_HEADER: voice}
        )
        if status != http.client.OK or not body.startswith(b"RIFF"):
            raise VoiceOffError(f"the voice service answered {status}")
        return body

    def _post(
        self, path: str, body: bytes, content_type: str, extra: dict[str, str] | None = None
    ) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection(LISTEN, self.port, timeout=TIMEOUT_S)
        try:
            conn.request(
                "POST",
                path,
                body=body,
                headers={
                    "Content-Type": content_type,
                    TOKEN_HEADER: self.token.reveal(),
                    **(extra or {}),
                },
            )
            reply = conn.getresponse()
            return reply.status, reply.read()
        except OSError as exc:
            raise VoiceOffError("the voice service is not running") from exc
        finally:
            conn.close()


def _json(body: bytes) -> dict[str, object]:
    try:
        value = json.loads(body)
    except ValueError as exc:
        raise VoiceOffError("the voice service sent no JSON") from exc
    if not isinstance(value, dict):
        raise VoiceOffError("the voice service sent no JSON object")
    return value


def _error(body: bytes) -> str:
    error = _json(body).get("error")
    return error if isinstance(error, str) else "I couldn't use that recording"
