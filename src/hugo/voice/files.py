"""The speech model files, pinned by checksum and loaded only from this machine.

They are downloaded once, by hand, into the gitignored `data/voice/` folder, as
`docs/voice.md` shows. The voice service checks every file against its pinned SHA-256 before
loading, and nothing in Hugo ever downloads one, so the service opens no connection off this
machine.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WHISPER_DIR = "voice/whisper-small.en"
PIPER_DIR = "voice/piper"
PIPER_VOICE = "en_US-ljspeech-high.onnx"

# faster-whisper small.en (Systran/faster-whisper-small.en, MIT), CTranslate2 format.
WHISPER_FILES = {
    "config.json": "666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae",
    "model.bin": "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a",
    "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
    "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
}
# Piper's en_US ljspeech high voice (rhasspy/piper-voices, trained on public-domain LJ Speech).
PIPER_FILES = {
    PIPER_VOICE: "5d4f08ba6a2a48c44592eed3ce56bf85e9de3dd4e20df90541ae68a8310c029a",
    f"{PIPER_VOICE}.json": "7e1f4634af596d83cca997fb7a931ba80b70f8a316a2655ee69c55365e0ace14",
}


CANDIDATES_DIR = "voice/candidates"
SAMPLES_DIR = "voice/samples"
DEFAULT_VOICE = "ljspeech"
# What every sample says, in the first person: fixed text, so voices compare on the same words.
SAMPLE_TEXT = "Hi, I'm Hugo. I sorted your mail last night, and two emails need you today."


@dataclass(frozen=True)
class Voice:
    """A voice the owner may pick: a Piper voice from rhasspy/piper-voices at `PIPER_REVISION`,
    or a Kokoro voice from onnx-community/Kokoro-82M-v1.0-ONNX at `KOKORO_REVISION`. Only voices
    whose model card gives a licence that allows this use are listed (`docs/voice.md`)."""

    key: str  # the fixed name the board and the service use; never a path
    name: str  # as the owner sees it
    engine: str  # "piper" or "kokoro"
    file: str  # the voice's own file, under `folder`
    folder: str  # under the data folder
    pins: dict[str, str]  # every file the voice needs, under `folder`, to its SHA-256
    accent: str
    licence: str
    size_mb: int

    def sample(self, data_dir: Path) -> Path:
        return data_dir / SAMPLES_DIR / f"{self.key}.wav"


PIPER_REVISION = "614fc090ceb399b07c52e6c9e4c8cc6523a44b9f"


def _candidate(key: str, file: str, onnx: str, config: str, **rest: Any) -> Voice:
    return Voice(
        key=key,
        engine="piper",
        file=f"{file}.onnx",
        folder=f"{CANDIDATES_DIR}/{file}",
        pins={f"{file}.onnx": onnx, f"{file}.onnx.json": config},
        **rest,
    )


# Kokoro-82M v1.0 (hexgrad/Kokoro-82M at `KOKORO_UPSTREAM`, Apache-2.0, weights and voices),
# as ONNX from onnx-community/Kokoro-82M-v1.0-ONNX at `KOKORO_REVISION` (Apache-2.0). One model
# serves every Kokoro voice; each voice is a 510 x 256 table of style vectors (raw float32).
KOKORO_DIR = "voice/kokoro"
KOKORO_REVISION = "1939ad2a8e416c0acfeecc08a694d14ef25f2231"
KOKORO_UPSTREAM = "f3ff3571791e39611d31c381e3a41a3af07b4987"
KOKORO_MODEL = "model.onnx"  # fp32: clarity over speed, measured in docs/voice.md
KOKORO_CONFIG = "config.json"  # hexgrad's, for the phoneme vocabulary
KOKORO_FILES = {
    KOKORO_MODEL: "8fbea51ea711f2af382e88c833d9e288c6dc82ce5e98421ea61c058ce21a34cb",
    KOKORO_CONFIG: "5abb01e2403b072bf03d04fde160443e209d7a0dad49a423be15196b9b43c17f",
}
KOKORO_LICENCE = "Apache-2.0"


def _kokoro(key: str, style: str, digest: str, **rest: Any) -> Voice:
    file = f"voices/{style}.bin"
    return Voice(
        key=key,
        engine="kokoro",
        file=file,
        folder=KOKORO_DIR,
        pins={**KOKORO_FILES, file: digest},
        licence=KOKORO_LICENCE,
        size_mb=326,  # the shared model; each voice adds half a megabyte
        **rest,
    )


VOICES: dict[str, Voice] = {
    v.key: v
    for v in (
        Voice(
            key=DEFAULT_VOICE,
            name="LJ (US, female)",
            engine="piper",
            file=PIPER_VOICE,
            folder=PIPER_DIR,
            pins=PIPER_FILES,
            accent="US English, female",
            licence="Public domain (LJ Speech)",
            size_mb=109,
        ),
        _candidate(
            "kristin",
            "en_US-kristin-medium",
            "5849957f929cbf720c258f8458692d6103fff2f0e3d3b19c8259474bb06a18d4",
            "5681426d4aead22195de70531eeeeddb46493cfaffc5764b2ea3db73428b651c",
            name="Kristin (US, female)",
            accent="US English, female",
            licence="Public domain (LibriVox)",
            size_mb=61,
        ),
        _candidate(
            "joe",
            "en_US-joe-medium",
            "abf4b998e34045cbd00eaf050de2de620f81ded6eb8b85a24b022a1c2b3f08d2",
            "9b91a652090ffa8a49e36569afa9acc8ead2b3a22a950e8e6ca11914f3e85d56",
            name="Joe (US, male)",
            accent="US English, male",
            licence="CC0",
            size_mb=61,
        ),
        _candidate(
            "norman",
            "en_US-norman-medium",
            "b9739443232a80a59c7d18810dd856899bf16a7964725f5ab81ea49b1351cb71",
            "6c2db7f558a4a8deb9fe822583c1c5105f6c4e834dd0f9de8ad17a888ee9fe1d",
            name="Norman (US, male)",
            accent="US English, male",
            licence="Public domain (LibriVox)",
            size_mb=61,
        ),
        _candidate(
            "cori",
            "en_GB-cori-high",
            "470b4dd634c98f8a4850d7626ffc3dfc90774628eeef6605a6dd8f88f30a5903",
            "9e7fb5b5671612c22f3c81cbe46c1ae87b031a4632bcb509e499dad6f1e2adec",
            name="Cori (UK, female)",
            accent="UK English, female",
            licence="Public domain (LibriVox)",
            size_mb=109,
        ),
        _candidate(
            "jenny",
            "en_GB-jenny_dioco-medium",
            "62ba183a504cfcd8816ec1b50ee856ed318ccc9dd22fd0bedd7d839c95dfa20e",
            "2d28804145e37cf6b277d17417769a2c84f6e4157273678dfe495240cc6e00e9",
            # The dataset allows commercial use if the voice is called "Jenny (Dioco)".
            name="Jenny (Dioco), UK, female",
            accent="UK English, female",
            licence="Any use, credited as Jenny (Dioco)",
            size_mb=61,
        ),
        _candidate(
            "northern_english_male",
            "en_GB-northern_english_male-medium",
            "41199d55776c142c151e018cf77bea80ca5f01b7b834f81cd781df5b751bf2fb",
            "0159d481609238e47e31114496d004b86d7b49d1f95a81adfb6e5ff758d99013",
            name="Northern English (UK, male)",
            accent="Northern English, male",
            licence="CC BY-SA 4.0",
            size_mb=61,
        ),
        _kokoro(
            "kokoro_heart",
            "af_heart",
            "d583ccff3cdca2f7fae535cb998ac07e9fcb90f09737b9a41fa2734ec44a8f0b",
            name="Heart (US, female)",
            accent="US English, female",
        ),
        _kokoro(
            "kokoro_bella",
            "af_bella",
            "f69d836209b78eb8c66e75e3cda491e26ea838a3674257e9d4e5703cbaf55c8b",
            name="Bella (US, female)",
            accent="US English, female",
        ),
        _kokoro(
            "kokoro_michael",
            "am_michael",
            "1d1f21dd8da39c30705cd4c75d039d265e9bc4a2a93ed09bc9e1b1225eb95ba1",
            name="Michael (US, male)",
            accent="US English, male",
        ),
        _kokoro(
            "kokoro_fenrir",
            "am_fenrir",
            "c27989f741f7ee34d273a39d8a595cc0837d35f5ced9a29b7cc162614616df43",
            name="Fenrir (US, male)",
            accent="US English, male",
        ),
        _kokoro(
            "kokoro_emma",
            "bf_emma",
            "669fe0647f9dd04fcab92f1439a40eeb4c8b4ab1f82e4996fe3d918ce4a63b73",
            name="Emma (UK, female)",
            accent="UK English, female",
        ),
        _kokoro(
            "kokoro_isabella",
            "bf_isabella",
            "3754352c4aaa46d17f27654ab7518d65b62ad6163a0f55a5f4330c2da2c4e94f",
            name="Isabella (UK, female)",
            accent="UK English, female",
        ),
        _kokoro(
            "kokoro_george",
            "bm_george",
            "c4b235a4c1f2cd3b939fed08b899ce9385638b763f7b73a59616c4fc9bd6c9bc",
            name="George (UK, male)",
            accent="UK English, male",
        ),
        _kokoro(
            "kokoro_fable",
            "bm_fable",
            "f889083196807b4adb15e9204252165f503b8d33d3982e681c52443c49d798f1",
            name="Fable (UK, male)",
            accent="UK English, male",
        ),
    )
}


def installed_voices(data_dir: Path) -> list[Voice]:
    """The listed voices whose files are on this PC; each is checked when it is loaded."""
    return [v for v in VOICES.values() if all((data_dir / v.folder / f).is_file() for f in v.pins)]


def voice_file(data_dir: Path, key: str) -> Path:
    """One listed voice's own file (a Piper .onnx, a Kokoro style table), after every file it
    needs is checked against its pins; `VoiceFilesError` otherwise."""
    voice = VOICES.get(key)
    if voice is None:
        raise VoiceFilesError(f"{key!r} is not a listed voice")
    folder = data_dir / voice.folder
    for name, digest in voice.pins.items():
        _check(folder / name, digest)
    return folder / voice.file


class VoiceFilesError(Exception):
    """A speech model file is missing or is not the pinned file."""


@dataclass(frozen=True)
class VoiceFiles:
    whisper: Path  # the faster-whisper model folder
    piper: Path  # the default Piper voice's .onnx file; its .onnx.json sits beside it
    data_dir: Path  # where the other listed voices are


def voice_files(data_dir: Path) -> VoiceFiles:
    """The pinned files under `data_dir`, each checked against its SHA-256."""
    whisper = data_dir / WHISPER_DIR
    piper = data_dir / PIPER_DIR
    for folder, pins in ((whisper, WHISPER_FILES), (piper, PIPER_FILES)):
        for name, digest in pins.items():
            _check(folder / name, digest)
    return VoiceFiles(whisper=whisper, piper=piper / PIPER_VOICE, data_dir=data_dir)


def _check(path: Path, digest: str) -> None:
    if not path.is_file():
        raise VoiceFilesError(f"{path} is missing: download it as docs/voice.md shows")
    found = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            found.update(chunk)
    if found.hexdigest() != digest:
        raise VoiceFilesError(f"{path} is not the pinned file: download it again")
