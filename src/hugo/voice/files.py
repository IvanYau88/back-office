"""The speech model files, pinned by checksum and loaded only from this machine.

They are downloaded once, by hand, into the gitignored `data/voice/` folder, as
`docs/voice.md` shows. The voice service checks every file against its pinned SHA-256 before
loading, and nothing in Hugo ever downloads one, so the service opens no connection off this
machine.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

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


class VoiceFilesError(Exception):
    """A speech model file is missing or is not the pinned file."""


@dataclass(frozen=True)
class VoiceFiles:
    whisper: Path  # the faster-whisper model folder
    piper: Path  # the Piper voice's .onnx file; its .onnx.json sits beside it


def voice_files(data_dir: Path) -> VoiceFiles:
    """The pinned files under `data_dir`, each checked against its SHA-256."""
    whisper = data_dir / WHISPER_DIR
    piper = data_dir / PIPER_DIR
    for folder, pins in ((whisper, WHISPER_FILES), (piper, PIPER_FILES)):
        for name, digest in pins.items():
            _check(folder / name, digest)
    return VoiceFiles(whisper=whisper, piper=piper / PIPER_VOICE)


def _check(path: Path, digest: str) -> None:
    if not path.is_file():
        raise VoiceFilesError(f"{path} is missing: download it as docs/voice.md shows")
    found = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            found.update(chunk)
    if found.hexdigest() != digest:
        raise VoiceFilesError(f"{path} is not the pinned file: download it again")
