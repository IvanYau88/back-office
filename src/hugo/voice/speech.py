"""Speech to text with faster-whisper and text to speech with Piper, both on this PC's CPU.

Audio is decoded in memory and never written to disk or logged. `load_speech` is the only
place that imports the speech libraries, so importing this module loads no model; tests hand
`Transcriber` and `Speaker` fakes of the libraries' own objects, below this code.

faster-whisper on the CPU (int8) was measured against whisper.cpp on the GPU and chosen
(`docs/voice.md`); a GPU backend would be another `Transcriber` behind the same `transcribe`.
"""

import io
import threading
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from hugo.voice.files import DEFAULT_VOICE, VOICES, VoiceFiles, VoiceFilesError, voice_file

SAMPLE_RATE = 16_000  # what Whisper hears
MIN_SECONDS = 0.3  # shorter than this is a click, not a question
MAX_SECONDS = 30.0  # one utterance; board.js cuts it well before this
MAX_SPOKEN = 600  # characters Piper reads in one reply
BEAM_SIZE = 5
# Words the owner says to Hugo that Whisper would otherwise mishear. Fixed text, never the
# owner's own data, so it carries nothing personal into the model.
PROMPT = (
    "Questions for Hugo about email, the nightly sort, job applications, and money: "
    "stocks, funds, the Sharpe ratio, and the portfolio."
)
NO_SPEECH = 0.6  # a segment Whisper itself thinks is silence is dropped


class SpeechError(Exception):
    """The audio could not be read or is not one utterance; the message is for the owner."""


class _Segment(Protocol):
    @property
    def text(self) -> str: ...
    @property
    def no_speech_prob(self) -> float: ...


class WhisperLike(Protocol):
    def transcribe(self, audio: Any, **options: Any) -> tuple[Iterable[_Segment], Any]: ...


class PiperLike(Protocol):
    def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> object: ...


type Decoder = Callable[[io.BytesIO], Any]
"""One recording, in memory, to mono float samples at `SAMPLE_RATE`; `SpeechError` if it
cannot be read."""


class Transcriber:
    """One utterance's audio to its text. One at a time: the call is half-duplex."""

    def __init__(self, model: WhisperLike, decode: Decoder) -> None:
        self._model = model
        self._decode = decode
        self._lock = threading.Lock()

    def transcribe(self, audio: bytes) -> str:
        samples = np.asarray(self._decode(io.BytesIO(audio)), dtype=np.float32)
        seconds = samples.size / SAMPLE_RATE
        if seconds < MIN_SECONDS:
            return ""
        if seconds > MAX_SECONDS:
            raise SpeechError(f"Ask one question at a time, under {MAX_SECONDS:.0f} seconds")
        with self._lock:
            segments, _ = self._model.transcribe(
                samples,
                language="en",
                beam_size=BEAM_SIZE,
                initial_prompt=PROMPT,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            words = [s.text.strip() for s in segments if s.no_speech_prob < NO_SPEECH]
        return " ".join(w for w in words if w)


class Speaker:
    """Text that code wrote or that passed its checks, read aloud as a WAV file, in the default
    voice or another listed one (`files.VOICES`), loaded from its checked files on first use."""

    def __init__(self, voice: PiperLike, load: Callable[[str], PiperLike] | None = None) -> None:
        self._voices: dict[str, PiperLike] = {DEFAULT_VOICE: voice}
        self._load = load
        self._lock = threading.Lock()

    def speak(self, text: str, voice: str = DEFAULT_VOICE) -> bytes:
        line = " ".join(text.split())[:MAX_SPOKEN]
        if not line:
            raise SpeechError("nothing to say")
        out = io.BytesIO()
        with self._lock:
            piper = self._voice(voice)
            with wave.open(out, "wb") as wav:
                piper.synthesize_wav(line, wav)
        return out.getvalue()

    def _voice(self, key: str) -> PiperLike:
        if key not in self._voices:
            if key not in VOICES or self._load is None:
                raise SpeechError(f"{key!r} is not a voice I have")
            try:
                self._voices[key] = self._load(key)
            except VoiceFilesError as exc:
                raise SpeechError(str(exc)) from exc
        return self._voices[key]


@dataclass(frozen=True)
class Speech:
    transcriber: Transcriber
    speaker: Speaker
    describe: str  # which engines, for `hugo voice serve` and the health check


def load_speech(files: VoiceFiles, *, threads: int = 0) -> Speech:
    """The real engines, from the checked local files only. Nothing is downloaded. Another
    listed voice loads from `files.data_dir` the first time it is asked for."""
    from faster_whisper import WhisperModel  # noqa: PLC0415 - only the voice service loads it
    from piper_tts import PiperVoice  # noqa: PLC0415

    model = WhisperModel(
        str(files.whisper),
        device="cpu",
        compute_type="int8",
        cpu_threads=threads,
        local_files_only=True,
    )
    voice = PiperVoice.load(files.piper)

    def load(key: str) -> PiperLike:
        return PiperVoice.load(voice_file(files.data_dir, key))

    return Speech(
        transcriber=Transcriber(model, decode_audio),
        speaker=Speaker(voice, load),
        describe="faster-whisper small.en (int8, CPU) and Piper en_US ljspeech high",
    )


def decode_audio(stream: io.BytesIO) -> Any:
    """Any recording a browser sends (WebM or Ogg Opus, MP4 AAC, WAV), decoded in memory."""
    import av  # noqa: PLC0415 - only the voice service decodes audio

    chunks: list[Any] = []
    try:
        with av.open(stream, mode="r") as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(audio=0):
                chunks.extend(f.to_ndarray() for f in resampler.resample(frame))
            chunks.extend(f.to_ndarray() for f in resampler.resample(None))
    except (av.FFmpegError, ValueError, IndexError) as exc:
        raise SpeechError("I couldn't read that recording") from exc
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate([c.reshape(-1) for c in chunks]).astype(np.float32) / 32768.0
