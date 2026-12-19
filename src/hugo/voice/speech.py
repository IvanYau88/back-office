"""Speech to text with faster-whisper and text to speech with Piper or Kokoro, all on this PC's CPU.

Audio is decoded in memory and never written to disk or logged. `load_speech` is the only
place that imports the speech libraries, so importing this module loads no model; tests hand
`Transcriber` and `Speaker` fakes of the libraries' own objects, below this code.

faster-whisper on the CPU (int8) was measured against whisper.cpp on the GPU and chosen
(`docs/voice.md`); a GPU backend would be another `Transcriber` behind the same `transcribe`.
"""

import io
import json
import re
import threading
import unicodedata
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from hugo.voice.files import (
    DEFAULT_VOICE,
    KOKORO_CONFIG,
    KOKORO_DIR,
    KOKORO_MODEL,
    VOICES,
    VoiceFiles,
    VoiceFilesError,
    voice_file,
)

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
# Every reply leaves the service at one level, whichever engine read it: speech near -16 dBFS
# RMS, and its true peak (between samples, as a phone resampling it to 48 kHz sees it) never
# above -1 dBFS. Engines peak at full scale on their own, which a phone's resampler clips.
LOUDNESS_DB = -16.0
CEILING_DB = -1.0
KOKORO_RATE = 24_000
KOKORO_TOKENS = 510  # phoneme ids Kokoro takes in one pass, and rows in a voice's style table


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


class OnnxLike(Protocol):
    def run(self, output_names: None, input_feed: dict[str, Any]) -> list[Any]: ...


type Phonemizer = Callable[[str, str], list[str]]
"""(espeak-ng voice, text) to one IPA string per sentence, punctuation kept."""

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
    voice or another listed one (`files.VOICES`), loaded from its checked files on first use.
    Piper voices and `KokoroVoice` both write a WAV at their own rate; it leaves at `level`."""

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
            engine = self._voice(voice)
            with wave.open(out, "wb") as wav:
                engine.synthesize_wav(line, wav)
        return level(out.getvalue())

    def _voice(self, key: str) -> PiperLike:
        if key not in self._voices:
            if key not in VOICES or self._load is None:
                raise SpeechError(f"{key!r} is not a voice I have")
            try:
                self._voices[key] = self._load(key)
            except VoiceFilesError as exc:
                raise SpeechError(str(exc)) from exc
        return self._voices[key]


def level(wav_bytes: bytes) -> bytes:
    """A reply's WAV at one loudness: scaled towards `LOUDNESS_DB` RMS, never past
    `CEILING_DB` at its true peak. Same rate, 16-bit mono PCM; only the gain changes."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        rate, frames = wav.getframerate(), wav.readframes(wav.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float64) / 32768.0
    return pcm_wav(scaled(samples), rate)


def scaled(samples: Any) -> Any:
    audio = np.asarray(samples, dtype=np.float64)
    peak = true_peak(audio)
    if peak < 1e-6:
        return audio
    rms = float(np.sqrt(np.mean(audio**2)))
    gain = min(10 ** (LOUDNESS_DB / 20) / rms, 10 ** (CEILING_DB / 20) / peak)
    return audio * gain


def true_peak(audio: Any, oversample: int = 4) -> float:
    """The highest level between samples too: the largest of the signal oversampled 4x."""
    if audio.size < 2:
        return float(np.max(np.abs(audio))) if audio.size else 0.0
    fine = np.fft.irfft(np.fft.rfft(audio), n=audio.size * oversample) * oversample
    return max(float(np.max(np.abs(fine))), float(np.max(np.abs(audio))))


def pcm_wav(samples: Any, rate: int) -> bytes:
    """Float samples in [-1, 1] as a 16-bit mono PCM WAV at `rate`."""
    pcm = np.clip(np.round(np.asarray(samples) * 32767), -32768, 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())
    return out.getvalue()


# espeak-ng's IPA to the symbols Kokoro v1.0 was trained on: the espeak fallback table of
# misaki 0.9.4 (hexgrad/misaki, Apache-2.0), `misaki/espeak.py`, for espeak output without
# tie marks. Longest first, as misaki applies it.
_E2M = sorted(
    {
        "ʔˌn\N{COMBINING VERTICAL LINE BELOW}": "ʔn",  # noqa: RUF001 - IPA
        "ʔn\N{COMBINING VERTICAL LINE BELOW}": "ʔn",  # noqa: RUF001 - IPA
        "aɪ": "I",  # noqa: RUF001 - IPA
        "aʊ": "W",
        "dʒ": "ʤ",
        "eɪ": "A",  # noqa: RUF001 - IPA
        "e": "A",
        "tʃ": "ʧ",
        "ɔɪ": "Y",
        "əl": "ᵊl",
        "ʲo": "jo",
        "ʲə": "jə",
        "ʲ": "",
        "ɚ": "əɹ",
        "r": "ɹ",
        "x": "k",
        "ç": "k",
        "ɐ": "ə",
        "ɬ": "l",
        "\N{COMBINING TILDE}": "",
    }.items(),
    key=lambda pair: -len(pair[0]),
)
_SYLLABIC = re.compile(r"(\S)\N{COMBINING VERTICAL LINE BELOW}")


def kokoro_phonemes(ipa: str, *, british: bool) -> str:
    """One sentence of espeak-ng IPA as Kokoro v1.0 reads it (misaki's espeak fallback)."""
    ps = ipa
    for old, new in _E2M:
        ps = ps.replace(old, new)
    ps = _SYLLABIC.sub(r"ᵊ\1", ps).replace("\N{COMBINING VERTICAL LINE BELOW}", "")
    if british:
        ps = ps.replace("eə", "ɛː").replace("iə", "ɪə").replace("əʊ", "Q")
    else:
        ps = ps.replace("oʊ", "O").replace("ɜːɹ", "ɜɹ").replace("ɜː", "ɜɹ")
        ps = ps.replace("ɪə", "iə").replace("ː", "")  # noqa: RUF001 - IPA
    ps = ps.replace("o", "ɔ")  # espeak-ng before 1.52
    return ps.replace("ɾ", "T").replace("ʔ", "t").strip()  # noqa: RUF001 - IPA; Kokoro v1.0


class KokoroVoice:
    """One Kokoro voice: text to phonemes with espeak-ng (US or UK), then the shared model, one
    sentence at a time, with the style row for that sentence's length."""

    def __init__(
        self,
        model: OnnxLike,
        style: Any,
        vocab: dict[str, int],
        phonemize: Phonemizer,
        *,
        british: bool,
    ) -> None:
        self._model = model
        self._style = np.asarray(style, dtype=np.float32).reshape(-1, 1, 256)
        self._vocab = vocab
        self._phonemize = phonemize
        self._british = british

    def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> None:
        parts = [
            self._run(ids)
            for sentence in self._phonemize("en" if self._british else "en-us", text)
            for ids in self._pieces(kokoro_phonemes(sentence, british=self._british))
        ]
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        pcm = np.clip(audio / peak if peak > 1e-6 else audio, -1.0, 1.0)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(KOKORO_RATE)
        wav_file.writeframes((pcm * 32767).astype("<i2").tobytes())

    def _pieces(self, phonemes: str) -> list[list[int]]:
        """The sentence's phoneme ids, cut at a space when one sentence is past the limit."""
        pieces: list[list[int]] = []
        rest = phonemes
        while rest:
            cut = rest
            if len(rest) > KOKORO_TOKENS - 2:
                space = rest.rfind(" ", 0, KOKORO_TOKENS - 2)
                cut = rest[: space if space > 0 else KOKORO_TOKENS - 2]
            rest = rest[len(cut) :].lstrip()
            ids = [self._vocab[p] for p in cut if p in self._vocab]
            if ids:
                pieces.append(ids[: KOKORO_TOKENS - 2])
        return pieces

    def _run(self, ids: list[int]) -> Any:
        row = self._style[min(len(ids), len(self._style)) - 1]
        out = self._model.run(
            None,
            {
                "input_ids": np.array([[0, *ids, 0]], dtype=np.int64),
                "style": row,
                "speed": np.array([1.0], dtype=np.float32),
            },
        )
        return np.asarray(out[0], dtype=np.float32).reshape(-1)


@dataclass(frozen=True)
class Speech:
    transcriber: Transcriber
    speaker: Speaker
    describe: str  # which engines, for `hugo voice serve` and the health check


def load_speech(files: VoiceFiles, *, threads: int = 0) -> Speech:
    """The real engines, from the checked local files only. Nothing is downloaded. Another
    listed voice loads from `files.data_dir` the first time it is asked for; every Kokoro voice
    shares one model, loaded with the first of them."""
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

    kokoro: list[tuple[OnnxLike, dict[str, int], Phonemizer]] = []

    def load(key: str) -> PiperLike:
        path = voice_file(files.data_dir, key)
        if VOICES[key].engine != "kokoro":
            return PiperVoice.load(path)
        if not kokoro:
            kokoro.append(_kokoro_model(files, threads))
        model, vocab, phonemize = kokoro[0]
        style = np.fromfile(path, dtype="<f4")
        british = path.name.startswith("b")  # Kokoro names a voice by language: a US, b UK
        return KokoroVoice(model, style, vocab, phonemize, british=british)

    return Speech(
        transcriber=Transcriber(model, decode_audio),
        speaker=Speaker(voice, load),
        describe="faster-whisper small.en (int8, CPU); Piper and Kokoro-82M voices (CPU)",
    )


def _kokoro_model(files: VoiceFiles, threads: int) -> tuple[OnnxLike, dict[str, int], Phonemizer]:
    """Kokoro's model and vocabulary, checked by `voice_file` before this runs, and Piper's
    own espeak-ng, held under Piper's lock, since espeak-ng's voice is process-wide."""
    import onnxruntime  # noqa: PLC0415 - only the voice service loads it
    from piper_tts.phonemize_espeak import ESPEAK_LOCK, EspeakPhonemizer  # noqa: PLC0415

    folder = files.data_dir / KOKORO_DIR
    options = onnxruntime.SessionOptions()
    if threads:
        options.intra_op_num_threads = threads
    model = onnxruntime.InferenceSession(
        str(folder / KOKORO_MODEL), options, providers=["CPUExecutionProvider"]
    )
    vocab = json.loads((folder / KOKORO_CONFIG).read_text(encoding="utf-8"))["vocab"]
    espeak = EspeakPhonemizer()

    def phonemize(voice: str, text: str) -> list[str]:
        with ESPEAK_LOCK:
            sentences = espeak.phonemize(voice, text)
        return [unicodedata.normalize("NFC", "".join(s)) for s in sentences]

    return model, vocab, phonemize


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
