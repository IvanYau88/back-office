# ruff: noqa: RUF001 - the Kokoro tests spell phonemes in IPA
"""Voice: a call on Ask Hugo. The speech libraries are faked below Hugo's code
(`tests/voice_fakes.py`); the voice service, its client, and the board run for real on
loopback ports."""

import ast
import http.client
import io
import json
import re
import wave
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest

from hugo.board.server import CSRF_HEADER
from hugo.brain.store import Brain
from hugo.config import AppConfig, ConfigError, RuntimeConfig, VoiceConfig, load_config
from hugo.runtime.store import EventKind
from hugo.runtime.wake import Waker, wake_path
from hugo.runtime.worker import Worker
from hugo.screens.job import AskJob
from hugo.screens.store import (
    ASK_SKILL,
    Answer,
    Block,
    add_question,
    question,
    store_answer,
    store_refusal,
)
from hugo.screens.tools import Count, Data, Item, Stat
from hugo.secret import Secret
from hugo.voice import files as voice_files_module
from hugo.voice.client import HeardError, VoiceClient, VoiceOffError
from hugo.voice.files import (
    DEFAULT_VOICE,
    VOICES,
    VoiceFilesError,
    installed_voices,
    voice_file,
    voice_files,
)
from hugo.voice.reply import PHRASES, spoken_reply
from hugo.voice.speech import (
    CEILING_DB,
    KOKORO_RATE,
    KOKORO_TOKENS,
    LOUDNESS_DB,
    MAX_SPOKEN,
    PROMPT,
    SAMPLE_RATE,
    KokoroVoice,
    SpeechError,
    kokoro_phonemes,
    level,
    pcm_wav,
    true_peak,
)
from tests.board_world import seed_hostile
from tests.test_board import NOW, TOKEN, Board, free_port, make_board
from tests.test_cli import CONFIG
from tests.test_provenance import hostile_words
from tests.test_screens import REPO, block, model_with, plan
from tests.voice_fakes import (
    VOCAB,
    FakeEspeak,
    FakeKokoroModel,
    FakePiper,
    FakeSegment,
    FakeVoice,
    FakeWhisper,
    fake_speech,
    run_voice,
    tone_wav,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "hugo"


# --- speech, below the service ----------------------------------------------------------------


def test_a_recording_is_decoded_in_memory_and_transcribed_with_the_fixed_prompt() -> None:
    whisper = FakeWhisper([FakeSegment(" How did the sort go?"), FakeSegment(" ")])
    speech = fake_speech(whisper, FakePiper())
    assert speech.transcriber.transcribe(tone_wav(1.5)) == "How did the sort go?"
    (call,) = whisper.calls
    assert call["samples"] == pytest.approx(1.5 * SAMPLE_RATE, abs=SAMPLE_RATE // 50)
    assert call["dtype"] == "float32"
    assert call["initial_prompt"] == PROMPT
    assert call["language"] == "en"
    assert call["vad_filter"] is True


def test_what_whisper_thinks_is_silence_is_dropped() -> None:
    whisper = FakeWhisper([FakeSegment(" Thank you.", no_speech_prob=0.9)])
    assert fake_speech(whisper, FakePiper()).transcriber.transcribe(tone_wav(1.0)) == ""


def test_a_click_is_not_sent_to_whisper() -> None:
    whisper = FakeWhisper()
    assert fake_speech(whisper, FakePiper()).transcriber.transcribe(tone_wav(0.1)) == ""
    assert whisper.calls == []


def test_a_long_or_broken_recording_is_refused() -> None:
    speech = fake_speech(FakeWhisper(), FakePiper())
    with pytest.raises(SpeechError, match="one question at a time"):
        speech.transcriber.transcribe(tone_wav(31, rate=8000))
    with pytest.raises(SpeechError, match="couldn't read"):
        speech.transcriber.transcribe(b"this is not audio at all" * 20)


def test_piper_reads_one_line_into_a_wav() -> None:
    piper = FakePiper()
    speaker = fake_speech(FakeWhisper(), piper).speaker
    wav = speaker.speak("  Two   emails\nneed you. ")
    assert wav.startswith(b"RIFF")
    assert speaker.speak("x" * (MAX_SPOKEN + 50))
    assert piper.said == ["Two emails need you.", "x" * MAX_SPOKEN]
    with pytest.raises(SpeechError):
        speaker.speak("   ")


def _wav(data: bytes) -> tuple[int, np.ndarray]:
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth()) == (1, 2)
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2") / 32768.0
        return wav.getframerate(), samples


def test_every_reply_leaves_at_one_level_with_headroom_at_its_own_rate() -> None:
    t = np.arange(22_050) / 22_050
    loud = pcm_wav(np.sin(2 * np.pi * 3_000 * t + 0.4), 22_050)  # full scale, overs between
    quiet = pcm_wav(0.01 * np.sin(2 * np.pi * 200 * t), 22_050)
    for source in (loud, quiet):
        rate, samples = _wav(level(source))
        assert rate == 22_050  # never resampled
        assert 20 * np.log10(true_peak(samples)) <= CEILING_DB + 0.05
    _, quieter = _wav(level(quiet))
    assert 20 * np.log10(np.sqrt(np.mean(quieter**2))) == pytest.approx(LOUDNESS_DB, abs=0.1)
    silent = pcm_wav(np.zeros(100), 24_000)
    assert _wav(level(silent))[1].tolist() == [0.0] * 100
    assert true_peak(np.array([0.5, -0.5] * 8)) > 0.5  # the peak between samples counts


# --- Kokoro, its model and espeak-ng faked ------------------------------------------------------


def test_espeak_ipa_becomes_the_symbols_kokoro_was_trained_on() -> None:
    us = kokoro_phonemes("hˈaɪ, aɪm hjˈuːɡoʊ. ˈiːmeɪlz", british=False)
    assert us == "hˈI, Im hjˈuɡO. ˈimAlz"
    uk = kokoro_phonemes("hˈaɪ, aɪm hjˈuːɡəʊ. tədˈeɪ", british=True)
    assert uk == "hˈI, Im hjˈuːɡQ. tədˈA"
    assert kokoro_phonemes("bˈʌɾɚ dʒˈʌst", british=False) == "bˈʌTəɹ ʤˈʌst"


def _read(voice: KokoroVoice, text: str) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        voice.synthesize_wav(text, wav)
    return out.getvalue()


def test_a_kokoro_voice_reads_each_sentence_with_its_own_style_row() -> None:
    model, espeak = FakeKokoroModel(), FakeEspeak(["hˈaɪ.", "ɡˈʊd nˈaɪt."])
    style = np.arange(KOKORO_TOKENS * 256, dtype=np.float32)
    voice = KokoroVoice(model, style, VOCAB, espeak, british=False)
    rate, samples = _wav(_read(voice, "Hi. Good night."))
    assert rate == KOKORO_RATE
    assert espeak.asked == [("en-us", "Hi. Good night.")]
    first, second = model.calls
    assert first["input_ids"].tolist() == [[0, VOCAB["h"], VOCAB["ˈ"], VOCAB["I"], VOCAB["."], 0]]
    assert first["style"].tolist() == style.reshape(-1, 1, 256)[3].tolist()  # 4 ids: row 3
    assert len(second["input_ids"][0]) == 2 + len("ɡˈʊd nˈIt.")
    assert samples.size == sum(c["input_ids"].size * 100 for c in model.calls)
    assert np.max(np.abs(samples)) == pytest.approx(1.0, abs=1e-3)
    _read(KokoroVoice(model, style, VOCAB, espeak, british=True), "Hi.")
    assert espeak.asked[-1][0] == "en"  # British voices read British phonemes


def test_a_long_kokoro_sentence_is_cut_at_a_space_under_the_model_limit() -> None:
    model = FakeKokoroModel()
    long = " ".join(["hˈaɪ"] * 200) + "."
    voice = KokoroVoice(
        model, np.zeros(KOKORO_TOKENS * 256), VOCAB, FakeEspeak([long]), british=False
    )
    _read(voice, "x")
    assert len(model.calls) == 2
    assert all(c["input_ids"].shape[1] <= KOKORO_TOKENS for c in model.calls)
    assert model.calls[0]["input_ids"][0][-2] == VOCAB["I"]  # cut between words


def test_kokoro_voices_share_the_pinned_model_and_are_apache_licensed() -> None:
    kokoro = [v for v in VOICES.values() if v.engine == "kokoro"]
    assert len(kokoro) == 8
    assert {v.accent for v in kokoro} == {
        "US English, female",
        "US English, male",
        "UK English, female",
        "UK English, male",
    }
    for voice in kokoro:
        assert voice.licence == "Apache-2.0"
        assert {"model.onnx", "config.json", voice.file} == set(voice.pins)
        assert re.fullmatch(r"voices/[ab][fm]_[a-z]+\.bin", voice.file)
    assert DEFAULT_VOICE == "ljspeech"
    assert VOICES[DEFAULT_VOICE].engine == "piper"


def test_a_kokoro_voice_is_installed_only_with_the_shared_model(tmp_path: Path) -> None:
    emma = VOICES["kokoro_emma"]
    (tmp_path / emma.folder / "voices").mkdir(parents=True)
    (tmp_path / emma.folder / emma.file).write_bytes(b"x")
    assert installed_voices(tmp_path) == []
    for name in emma.pins:
        (tmp_path / emma.folder / name).write_bytes(b"x")
    assert [v.key for v in installed_voices(tmp_path)] == ["kokoro_emma"]
    with pytest.raises(VoiceFilesError, match="not the pinned file"):
        voice_file(tmp_path, "kokoro_emma")


def test_model_files_are_checked_against_their_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(VoiceFilesError, match="missing"):
        voice_files(tmp_path)
    whisper = tmp_path / "voice" / "whisper-small.en"
    piper = tmp_path / "voice" / "piper"
    whisper.mkdir(parents=True)
    piper.mkdir(parents=True)
    (whisper / "model.bin").write_bytes(b"weights")
    (piper / "v.onnx").write_bytes(b"voice")
    sha = "e8d2ec3e4b2a5fe20d1b3a1e8c3d19d1b3c86e0d33e4c66c1e5a8b4fc5a1e0d0"
    monkeypatch.setattr(voice_files_module, "WHISPER_FILES", {"model.bin": sha})
    monkeypatch.setattr(voice_files_module, "PIPER_FILES", {})
    monkeypatch.setattr(voice_files_module, "PIPER_VOICE", "v.onnx")
    with pytest.raises(VoiceFilesError, match="not the pinned file"):
        voice_files(tmp_path)
    import hashlib  # noqa: PLC0415

    good = hashlib.sha256(b"weights").hexdigest()
    monkeypatch.setattr(voice_files_module, "WHISPER_FILES", {"model.bin": good})
    found = voice_files(tmp_path)
    assert (found.whisper, found.piper) == (whisper, piper / "v.onnx")


# --- the service and its client -----------------------------------------------------------------


@pytest.fixture
def voice() -> Iterator[FakeVoice]:
    yield from run_voice(TOKEN, free_port())


def test_the_client_transcribes_and_speaks_through_the_service(voice: FakeVoice) -> None:
    client = VoiceClient(voice.port, Secret(TOKEN))
    assert client.transcribe(tone_wav(1.0), "audio/wav") == "Hello"
    assert client.speak("Hello there.").startswith(b"RIFF")
    assert voice.piper.said == ["Hello there."]
    with pytest.raises(HeardError, match="couldn't read"):
        client.transcribe(b"garbage" * 50, "audio/webm")


def test_the_service_needs_the_board_token_and_known_types(voice: FakeVoice) -> None:
    with pytest.raises(VoiceOffError, match="401"):
        VoiceClient(voice.port, Secret("not-the-token-" * 3)).transcribe(tone_wav(1), "audio/wav")
    with pytest.raises(VoiceOffError, match="415"):
        VoiceClient(voice.port, Secret(TOKEN)).transcribe(tone_wav(1), "video/mp4")
    assert voice.whisper.calls == []


def test_a_stopped_service_reads_as_voice_off() -> None:
    with pytest.raises(VoiceOffError, match="not running"):
        VoiceClient(free_port(), Secret(TOKEN)).speak("Hello.")


# --- what Hugo says ------------------------------------------------------------------------------


def _answered(brain: Brain, data: list[Data], summary: str | None = None) -> int:
    with brain.run(ASK_SKILL, dry_run=False) as run:
        asked = add_question(brain, run, "What needs me?", now=NOW)
        answer = Answer("stack", [Block("stat_tiles", d) for d in data])
        store_answer(brain, run, asked, plan={}, answer=answer, summary=summary, now=NOW)
    return asked


def test_the_reply_is_the_checked_reply_or_figures_code_wrote(tmp_path: Path) -> None:
    brain = Brain.open(tmp_path / "state.db")
    tiles = Data(
        "waiting",
        "Waiting on you",
        stats=[Stat(f"Kind {n}", str(n)) for n in range(1, 7)],
    )
    counts = Data("sort_counts", "Last night", counts=[Count("Important", 2, "2")])
    mail = Data(
        "emails",
        "Emails",
        items=[Item("Dec 1", "Your secret subject", detail="sender@example.com")],
    )
    said = spoken_reply(question(brain, _answered(brain, [tiles])))  # type: ignore[arg-type]
    assert said == (
        "Here's what I found. "
        "Waiting on you: Kind 1, 1; Kind 2, 2; Kind 3, 3; Kind 4, 4; and 2 more."
    )
    said = spoken_reply(question(brain, _answered(brain, [counts, mail])))  # type: ignore[arg-type]
    assert said == "Here's what I found. Last night: Important, 2. The rest is on screen."
    said = spoken_reply(question(brain, _answered(brain, [mail])))  # type: ignore[arg-type]
    # code's own line never reads out a subject or a sender; only a checked reply may
    assert said == "Here's what I found. Emails: 1 entry, on screen."
    summed = _answered(brain, [tiles], summary="Two emails need you.")
    assert spoken_reply(question(brain, summed)) == "Two emails need you."  # type: ignore[arg-type]
    with brain.run(ASK_SKILL, dry_run=False) as run:
        refused = add_question(brain, run, "Approve them all", now=NOW)
        store_refusal(brain, run, refused, refusal="action", plan=None, now=NOW)
    said = spoken_reply(question(brain, refused))  # type: ignore[arg-type]
    assert said.startswith("I can't answer that yet. I can only look things up")
    brain.close()


# --- the board's side ----------------------------------------------------------------------------


@dataclass
class Call:
    board: Board
    voice: FakeVoice

    def send(
        self,
        audio: bytes,
        *,
        kind: str = "audio/webm;codecs=opus",
        csrf: str | None = None,
        origin: str | None = None,
        path: str = "/ask/voice",
    ) -> tuple[int, dict[str, object]]:
        board = self.board
        connection = http.client.HTTPConnection("127.0.0.1", board.port, timeout=5)
        headers = {
            "Host": f"127.0.0.1:{board.port}",
            "Cookie": board.cookie,
            "Content-Type": kind,
            "Origin": origin or f"http://127.0.0.1:{board.port}",
            CSRF_HEADER: board.csrf if csrf is None else csrf,
        }
        try:
            connection.request("POST", path, body=audio, headers=headers)
            response = connection.getresponse()
            body = response.read()
        finally:
            connection.close()
        return response.status, json.loads(body) if body.startswith(b"{") else {}

    def get(self, path: str) -> tuple[int, str, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.board.port, timeout=5)
        try:
            connection.request(
                "GET",
                path,
                headers={"Host": f"127.0.0.1:{self.board.port}", "Cookie": self.board.cookie},
            )
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type") or "", response.read()
        finally:
            connection.close()


@pytest.fixture
def call(config: AppConfig, tmp_path: Path) -> Iterator[Call]:
    port = free_port()
    whisper = FakeWhisper([FakeSegment(" What needs me today?")])
    for voice in run_voice(TOKEN, port, whisper=whisper):
        voiced = replace(config, voice=VoiceConfig(port=port))
        for board in make_board(voiced, tmp_path, allow_moves=False):
            board.sign_in()
            yield Call(board, voice)


def test_a_spoken_question_becomes_an_ordinary_question(call: Call) -> None:
    status, said = call.send(tone_wav(1.2))
    assert status == 200
    asked = int(said["id"])  # type: ignore[call-overload]
    rows = call.board.query("SELECT text, status FROM questions WHERE id = ?", asked)
    assert [tuple(r) for r in rows] == [("What needs me today?", "pending")]
    events = call.board.query(
        "SELECT kind, payload FROM events WHERE source_id = ?", f"question:{asked}"
    )
    assert [(e[0], json.loads(e[1])) for e in events] == [("ask_question", {"question": asked})]
    logged = " ".join(r[0] for r in call.board.query("SELECT data FROM raw_log"))
    assert "needs me" not in logged  # raw_log carries the id, never the words
    assert call.get(f"/ask/voice/status?id={asked}")[2] == (
        b'{"status": "pending", "found": false}'
    )
    assert call.get(f"/ask/voice/reply?id={asked}")[0] == 404  # nothing to say yet


def test_a_spoken_question_wakes_the_worker(call: Call) -> None:
    waker = Waker(wake_path(call.board.db))
    assert waker.open()
    status, said = call.send(tone_wav(1.2))
    assert (status, "id" in said) == (200, True)
    assert waker.wait(0)  # already nudged: the worker starts on it at once
    waker.close()


def test_the_reply_is_read_aloud_once_the_worker_answers(call: Call) -> None:
    _, said = call.send(tone_wav(1.2))
    asked = int(said["id"])  # type: ignore[call-overload]
    brain = Brain.open(call.board.db)
    with brain.run(ASK_SKILL, dry_run=False) as run:
        answer = Answer("stack", [Block("summary", Data("waiting", "Waiting"))])
        store_answer(brain, run, asked, plan={}, answer=answer, summary="Nine things.", now=NOW)
    brain.close()
    assert call.get(f"/ask/voice/status?id={asked}")[2] == b'{"status": "answered"}'
    status, kind, wav = call.get(f"/ask/voice/reply?id={asked}")
    assert (status, kind, wav[:4]) == (200, "audio/wav", b"RIFF")
    assert call.voice.piper.said == ["Nine things."]


def test_silence_and_unusable_questions_get_a_fixed_line(call: Call) -> None:
    call.voice.whisper.segments = []
    assert call.send(tone_wav(1.0)) == (200, {"say": "missed", "error": "I didn't catch that."})
    call.voice.whisper.segments = [FakeSegment(" " + "word " * 200)]
    status, said = call.send(tone_wav(1.0))
    assert (status, said["say"]) == (200, "unusable")
    assert call.board.query("SELECT count(*) FROM questions")[0][0] == 0
    status, _, wav = call.get("/ask/voice/reply?say=missed")
    assert (status, wav[:4]) == (200, b"RIFF")
    assert call.voice.piper.said == [PHRASES["missed"]]
    assert call.get("/ask/voice/reply?say=anything+else")[0] == 404


def test_a_recording_needs_the_session_csrf_origin_and_a_known_type(call: Call) -> None:
    clip = tone_wav(1.0)
    assert call.send(clip, csrf="wrong")[0] == 403
    assert call.send(clip, origin="https://evil.example")[0] == 403
    assert call.send(clip, kind="text/plain")[0] == 415
    assert call.send(b"")[0] == 413
    call.board.cookie = ""
    assert call.send(clip)[0] == 401
    assert call.get("/ask/voice/status?id=1")[0] == 401
    assert call.get("/ask/voice/hush")[0] == 401
    assert call.voice.whisper.calls == []


def test_voice_off_says_how_to_start_it(config: AppConfig, tmp_path: Path) -> None:
    voiced = replace(config, voice=VoiceConfig(port=free_port()))
    for board in make_board(voiced, tmp_path, allow_moves=False):
        board.sign_in()
        status, said = Call(board, None).send(tone_wav(1.0))  # type: ignore[arg-type]
        assert status == 503
        assert "hugo voice serve" in str(said["error"])
        hush = Call(board, None).get("/ask/voice/hush")  # type: ignore[arg-type]
        assert (hush[0], hush[2][:4]) == (200, b"RIFF")  # code-written silence, no service


def test_the_ask_page_has_the_call_button_and_bar(call: Call) -> None:
    _, headers, page = call.board.request("GET", "/ask")
    assert 'id="call"' in page
    assert re.search(r'<div class="callbar" id="callbar" data-state="idle" hidden>', page)
    # Mute lets go of the microphone; its icons are sprite symbols, never named like a part.
    assert '<button type="button" class="mute" id="call-mute" aria-pressed="false"' in page
    assert '<symbol id="mic-off"' in page
    assert "connect-src 'self'; media-src 'self'" in headers["Content-Security-Policy"]


# --- voice only asks ---------------------------------------------------------------------------


FORBIDDEN = ("hugo.runtime.actions", "hugo.mail", "hugo.model", "hugo.triage", "hugo.learn")


def _imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_voice_can_only_ask() -> None:
    for path in [*(SRC / "voice").glob("*.py"), SRC / "board" / "voice.py"]:
        for module in _imports(path):
            assert not module.startswith(FORBIDDEN), (path.name, module)


SPEECH_LIBRARIES = ("faster_whisper", "piper", "av", "ctranslate2", "onnxruntime")


def test_only_the_voice_service_loads_the_speech_libraries() -> None:
    for path in SRC.rglob("*.py"):
        if path == SRC / "voice" / "speech.py":
            continue
        for module in _imports(path):
            assert not module.startswith(SPEECH_LIBRARIES), (
                path,
                module,
            )
    for name in ("server.py", "voice.py", "page.py"):
        assert "hugo.voice.speech" not in _imports(SRC / "board" / name)


def test_the_voice_port_is_configurable(tmp_path: Path) -> None:
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG + "\n[voice]\nport = 9100\n")
    assert load_config(path).voice.port == 9100
    path.write_text(CONFIG + "\n[voice]\nport = 80\n")
    with pytest.raises(ConfigError, match=r"\[voice\] port"):
        load_config(path)


# --- the voice picker ----------------------------------------------------------------------------


def test_every_listed_voice_has_a_fixed_key_pins_and_a_licence() -> None:
    assert DEFAULT_VOICE in VOICES
    for key, voice in VOICES.items():
        assert key == voice.key
        assert re.fullmatch(r"[a-z][a-z_]{0,39}", key)
        assert all(re.fullmatch(r"[0-9a-f]{64}", d) for d in voice.pins.values())
        assert voice.licence
        assert "non-commercial" not in voice.licence.lower()
        assert voice.sample(Path("/d")) == Path(f"/d/voice/samples/{key}.wav")
    assert "Jenny (Dioco)" in VOICES["jenny"].name  # the dataset's one condition


def test_a_voice_is_loaded_from_its_checked_files_only(tmp_path: Path) -> None:
    with pytest.raises(VoiceFilesError, match="not a listed voice"):
        voice_file(tmp_path, "../piper")
    with pytest.raises(VoiceFilesError, match="missing"):
        voice_file(tmp_path, "joe")
    joe = VOICES["joe"]
    folder = tmp_path / joe.folder
    folder.mkdir(parents=True)
    for name in joe.pins:
        (folder / name).write_bytes(b"not the pinned file")
    assert [v.key for v in installed_voices(tmp_path)] == ["joe"]
    with pytest.raises(VoiceFilesError, match="not the pinned file"):
        voice_file(tmp_path, "joe")


def test_the_speaker_loads_another_voice_once_and_refuses_one_not_listed() -> None:
    piper = FakePiper()
    speaker = fake_speech(FakeWhisper(), piper).speaker
    assert speaker.speak("Hello.").startswith(b"RIFF")
    assert piper.loaded == []
    speaker.speak("Hello.", "kristin")
    speaker.speak("Again.", "kristin")
    assert piper.loaded == ["kristin"]
    with pytest.raises(SpeechError, match="not a voice"):
        speaker.speak("Hello.", "../../etc/passwd")


def test_the_service_refuses_a_voice_not_listed() -> None:
    port = free_port()
    for voice in run_voice(TOKEN, port):
        client = VoiceClient(port, Secret(TOKEN))
        assert client.speak("Hi.", "joe").startswith(b"RIFF")
        assert voice.piper.loaded == ["joe"]
        with pytest.raises(VoiceOffError, match="400"):
            client.speak("Hi.", "nobody")


def _install(data_dir: Path, key: str, *, sample: bytes | None = b"RIFF sample") -> None:
    voice = VOICES[key]
    for name in voice.pins:
        (data_dir / voice.folder / name).parent.mkdir(parents=True, exist_ok=True)
        (data_dir / voice.folder / name).write_bytes(b"x")
    if sample is not None:
        voice.sample(data_dir).parent.mkdir(parents=True, exist_ok=True)
        voice.sample(data_dir).write_bytes(sample)


def test_settings_lists_installed_voices_and_serves_samples_by_fixed_name(call: Call) -> None:
    data_dir = call.board.config.paths.data_dir
    _install(data_dir, "ljspeech")
    _install(data_dir, "joe", sample=None)
    _, _, page = call.board.request("GET", "/settings")
    assert 'value="ljspeech" checked' in page
    assert 'src="/settings/voice/sample?v=ljspeech"' in page
    assert "no sample yet" in page  # joe has none
    assert 'value="kristin"' not in page  # not installed
    status, kind, body = call.get("/settings/voice/sample?v=ljspeech")
    assert (status, kind, body) == (200, "audio/wav", b"RIFF sample")
    for bad in ("../voice/samples/ljspeech", "joe", "nobody", "ljspeech.wav"):
        assert call.get(f"/settings/voice/sample?v={bad}")[0] == 404
    call.board.cookie = ""
    assert call.get("/settings/voice/sample?v=ljspeech")[0] == 401


def test_picking_a_voice_saves_it_and_the_call_speaks_in_it(call: Call) -> None:
    data_dir = call.board.config.paths.data_dir
    _install(data_dir, "ljspeech")
    _install(data_dir, "joe")
    status, _, _ = call.board.request("POST", "/settings/voice", {"voice": "joe"})
    assert status == 403  # no CSRF token
    status, _, _ = call.board.post("/settings/voice", voice="kristin")  # not installed
    assert status == 303
    assert call.board.query("SELECT count(*) FROM owner WHERE voice IS NOT NULL")[0][0] == 0
    status, _, _ = call.board.post("/settings/voice", voice="joe")
    assert status == 303
    assert [tuple(r) for r in call.board.query("SELECT voice FROM owner")] == [("joe",)]
    _, _, page = call.board.request("GET", "/settings")
    assert 'value="joe" checked' in page
    status, kind, _ = call.get("/ask/voice/reply?say=missed")
    assert (status, kind) == (200, "audio/wav")
    assert call.voice.piper.loaded == ["joe"]


def test_a_spoken_question_joins_the_conversation_on_screen(call: Call) -> None:
    call.board.post("/ask", text="Typed first")
    [(first,)] = call.board.query("SELECT conversation_id FROM questions")
    call.board.post("/ask/new")
    _, said = call.send(tone_wav(1.2), path=f"/ask/voice?c={first}")
    rows = call.board.query("SELECT conversation_id FROM questions WHERE id = ?", said["id"])
    assert rows[0][0] == first
    _, said = call.send(tone_wav(1.2), path="/ask/voice?c=nope")  # not an id: the current one
    rows = call.board.query("SELECT conversation_id FROM questions WHERE id = ?", said["id"])
    assert rows[0][0] != first


def test_a_hostile_subject_never_reaches_speak(
    call: Call, config: AppConfig, tmp_path: Path
) -> None:
    """End to end: the model keeps quoting a hostile subject, so the reply is dropped after its
    retries, and the call reads code's line, which names the sender by address alone."""
    brain = Brain.open(call.board.db)
    seed_hostile(brain, now=NOW)
    _, said = call.send(tone_wav(1.2))
    asked = int(said["id"])  # type: ignore[call-overload]
    bad = json.dumps({"reply": "Their account is locked and they must call 555-0199 today."})
    answers: list[str | dict[str, object]] = [
        plan(block("item_list", "emails", label="spam")),
        bad,
        bad,
        bad,
    ]
    model, _ollama = model_with(tmp_path, brain, answers)
    asking = replace(
        config,
        paths=replace(config.paths, skills_dir=REPO / "skills"),
        runtime=RuntimeConfig(time_zone="America/Chicago"),
    )
    job = AskJob(asking, open_model=lambda b: model, clock=lambda: NOW)
    worker = Worker(
        brain, asking, {EventKind.ASK_QUESTION: job}, clock=lambda: NOW, holder="test", pid=1
    )
    worker.start()
    assert worker.run_once() is not None
    brain.close()
    status, _, wav = call.get(f"/ask/voice/reply?id={asked}")
    assert (status, wav[:4]) == (200, b"RIFF")
    [spoken] = call.voice.piper.said
    assert spoken.startswith("I found 2 emails. The latest is from alerts@quickpay-secure.example")
    assert hostile_words(spoken) == []
    assert "555" not in spoken
