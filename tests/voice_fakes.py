"""Fakes of the speech libraries' own objects, below Hugo's voice code.

`FakeWhisper` stands in for faster-whisper's `WhisperModel`, `FakePiper` for Piper's
`PiperVoice`, and `FakeKokoroModel` and `FakeEspeak` for Kokoro's onnxruntime session and the
espeak-ng phonemizer, so every line of `hugo.voice` runs in tests, including the real in-memory
audio decoding, and no model file is needed.
"""

import io
import threading
import wave
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from hugo.secret import Secret
from hugo.voice.service import VoiceServer, serve
from hugo.voice.speech import Speaker, Speech, Transcriber, decode_audio


def tone_wav(seconds: float, *, rate: int = 48_000, hz: float = 220.0) -> bytes:
    """A WAV of a quiet tone, as a browser might record one."""
    t = np.arange(int(rate * seconds)) / rate
    pcm = (np.sin(2 * np.pi * hz * t) * 8000).astype(np.int16)
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())
    return out.getvalue()


@dataclass(frozen=True)
class FakeSegment:
    text: str
    no_speech_prob: float = 0.01


@dataclass
class FakeWhisper:
    """Hears the scripted segments, and keeps what it was asked."""

    segments: list[FakeSegment] = field(default_factory=lambda: [FakeSegment(" Hello")])
    calls: list[dict[str, Any]] = field(default_factory=list)

    def transcribe(self, audio: Any, **options: Any) -> tuple[Iterator[FakeSegment], Any]:
        self.calls.append({"samples": len(audio), "dtype": str(audio.dtype), **options})
        return iter(self.segments), None


@dataclass
class FakePiper:
    """Writes a short tone for every line, and keeps the lines it was given."""

    said: list[str] = field(default_factory=list)
    loaded: list[str] = field(default_factory=list)  # the other voices asked for, in order

    def load(self, key: str) -> FakePiper:
        """The Speaker's loader for any other listed voice: this same fake, noted."""
        self.loaded.append(key)
        return self

    def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> None:
        self.said.append(text)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22_050)
        wav_file.writeframes(b"\x01\x00" * 2205)


# A slice of Kokoro's phoneme vocabulary (its config.json), enough for the tests' sentences.
VOCAB = {ch: i for i, ch in enumerate(" .,ˈˌhIAOQʤTdgɡʊnʌəɹstuːmlz", start=1)}  # noqa: RUF001


@dataclass
class FakeKokoroModel:
    """Kokoro's onnxruntime session: 100 samples of a tone per phoneme id, inputs kept."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def run(self, output_names: None, input_feed: dict[str, Any]) -> list[Any]:
        self.calls.append(input_feed)
        n = input_feed["input_ids"].size * 100
        return [0.3 * np.sin(np.arange(n, dtype=np.float32) / 5).reshape(1, n)]


@dataclass
class FakeEspeak:
    """espeak-ng through Piper: the scripted IPA sentences, whatever the text; asks kept."""

    sentences: list[str]
    asked: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, voice: str, text: str) -> list[str]:
        self.asked.append((voice, text))
        return list(self.sentences)


@dataclass
class FakeVoice:
    whisper: FakeWhisper
    piper: FakePiper
    port: int


def fake_speech(whisper: FakeWhisper, piper: FakePiper) -> Speech:
    return Speech(Transcriber(whisper, decode_audio), Speaker(piper, piper.load), describe="fakes")


def run_voice(token: str, port: int, *, whisper: FakeWhisper | None = None) -> Iterator[FakeVoice]:
    """The real voice service on a loopback port, with fake engines below it."""
    voice = FakeVoice(whisper or FakeWhisper(), FakePiper(), port)
    server: VoiceServer = serve(fake_speech(voice.whisper, voice.piper), Secret(token), port=port)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield voice
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
