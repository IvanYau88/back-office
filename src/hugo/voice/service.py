"""The voice service: a small HTTP server on 127.0.0.1 that only the board calls.

- `POST /transcribe`: one utterance's audio in, its text out, as JSON.
- `POST /speak`: text in, a WAV file out, in the voice the `X-Hugo-Voice` header names.
- `GET /health`: whether it is up, and which engines it runs.

Every request needs the board's token from `.env`. Audio and text live only in memory for the
length of one request; the log line is the method, path, and status, never a body.
"""

import hmac
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from hugo.secret import Secret
from hugo.voice.files import DEFAULT_VOICE, VOICES
from hugo.voice.speech import Speech, SpeechError

LISTEN = "127.0.0.1"
MAX_AUDIO = 4_000_000  # bytes: about two minutes of compressed speech, well past one question
MAX_TEXT = 4096  # bytes of text to speak
AUDIO_TYPES = frozenset({"audio/webm", "audio/mp4", "audio/ogg", "audio/wav", "audio/x-wav"})
TOKEN_HEADER = "X-Hugo-Token"
VOICE_HEADER = "X-Hugo-Voice"  # which listed voice reads the text; a fixed key, never a path


def make_handler(speech: Speech, token: Secret) -> type[BaseHTTPRequestHandler]:
    expected = token.reveal().encode()

    class Handler(BaseHTTPRequestHandler):
        server_version = "HugoVoice"
        sys_version = ""
        timeout = 60

        def log_message(self, format: str, *args: Any) -> None:
            print(
                f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}",
                file=sys.stderr,
            )

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: HTTPStatus, value: dict[str, Any]) -> None:
            self._send(status, json.dumps(value).encode(), "application/json")

        def _allowed(self) -> bool:
            offered = (self.headers.get(TOKEN_HEADER) or "").encode()
            if not hmac.compare_digest(offered, expected):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "not the board"})
                return False
            return True

        def _body(self, limit: int) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not 0 < length <= limit:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "bad length"})
                return None
            return self.rfile.read(length)

        def do_GET(self) -> None:
            if not self._allowed():
                return
            if self.path != "/health":
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            self._json(HTTPStatus.OK, {"ok": True, "speech": speech.describe})

        def do_POST(self) -> None:
            if not self._allowed():
                return
            kind = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if self.path == "/transcribe":
                self._transcribe(kind)
            elif self.path == "/speak":
                self._speak(kind)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def _transcribe(self, kind: str) -> None:
            if kind not in AUDIO_TYPES:
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "not audio"})
                return
            audio = self._body(MAX_AUDIO)
            if audio is None:
                return
            try:
                text = speech.transcriber.transcribe(audio)
            except SpeechError as exc:
                self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return
            finally:
                del audio  # nothing of the recording outlives the request
            self._json(HTTPStatus.OK, {"text": text})

        def _speak(self, kind: str) -> None:
            if kind != "text/plain":
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "not text"})
                return
            raw = self._body(MAX_TEXT)
            if raw is None:
                return
            try:
                voice = self.headers.get(VOICE_HEADER) or DEFAULT_VOICE
                if voice not in VOICES:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "not a listed voice"})
                    return
                wav = speech.speaker.speak(raw.decode("utf-8", "replace"), voice)
            except SpeechError as exc:
                self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return
            self._send(HTTPStatus.OK, wav, "audio/wav")

    return Handler


class VoiceServer(ThreadingHTTPServer):
    daemon_threads = True


def serve(speech: Speech, token: Secret, *, port: int) -> VoiceServer:
    """The service, bound to 127.0.0.1 and ready; the caller runs `serve_forever`."""
    return VoiceServer((LISTEN, port), make_handler(speech, token))
