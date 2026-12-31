"""The only code that reaches CareerOps, the owner's Claude Code chat in the cloud.

It runs the owner's own signed-in `claude` program, in two documented ways:

- `claude -p --cloud <id>` puts one message in the chat and exits.
- `claude -p --teleport <id>` loads a copy of the chat here. A `UserPromptSubmit` hook then stops
  it before any model runs and says where the copy is, so looking costs nothing. The copy is
  deleted as soon as it is read.

It gets no tools, none of the owner's Claude settings, and an environment without Hugo's own.
A look that did cost something means the hook did not hold, so no other look is made.
"""

import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hugo.secrets_env import SecretsError, read_env

SESSION_KEY = "CAREEROPS_SESSION"
TIMEOUT_S = 120
_SESSION = re.compile(r"(?:session|cse)_[A-Za-z0-9]{8,64}")
_HOOK_FILE = "HUGO_HOOK_FILE"
_STOP_HOOK = {"type": "command", "command": f'cat > "${_HOOK_FILE}"; echo read >&2; exit 2'}
_READ_SETTINGS = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [_STOP_HOOK]}]}})


class ChatError(Exception):
    """The chat could not be reached. The message is fixed text, never the program's output."""


class CostError(ChatError):
    """A look at the chat ran a model, which it never should."""


def career_session(env_file: Path) -> str | None:
    """The chat's id from `.env`, or None when CareerOps is not connected."""
    try:
        value = read_env(env_file).get(SESSION_KEY)
    except SecretsError:
        return None
    if value is None or _SESSION.fullmatch(value.reveal()) is None:
        return None
    return value.reveal()


class CareerChat:
    """`checkout` is a clone of the repository the chat was started in, which `--teleport`
    asks for. Nothing in it is run or changed."""

    def __init__(self, session: str, checkout: Path) -> None:
        self.link = f"https://claude.ai/code/{session}"
        self._session = session
        self._checkout = checkout
        self._cost = False

    def send(self, message: str) -> None:
        said = self._claude(["--cloud", self._session], typed=message)
        if said.get("ok") is not True:
            raise ChatError("Claude did not take the message")

    def read(self) -> list[dict[str, Any]]:
        """The chat so far, as Claude Code's transcript entries, oldest first."""
        if self._cost:
            raise CostError("looking at the chat is off, as it ran a model")
        with tempfile.TemporaryDirectory(prefix="hugo-careerops-") as folder:
            told = Path(folder) / "hook.json"
            options = ["--tools", "", "--strict-mcp-config", "--model", "haiku"]
            options += ["--setting-sources", "", "--settings", _READ_SETTINGS]
            said = self._claude(
                ["--teleport", self._session, *options], typed="read", env={_HOOK_FILE: str(told)}
            )
            try:
                copy = Path(json.loads(told.read_text(encoding="utf-8"))["transcript_path"])
            except OSError, ValueError, KeyError, TypeError:
                copy = None
            try:
                if said.get("num_turns") != 0 or said.get("total_cost_usd") != 0:
                    self._cost = True
                    raise CostError("looking at the chat ran a model")
                if copy is None:
                    raise ChatError("the chat could not be read")
                return _entries(copy)
            finally:
                if copy is not None and copy.suffix == ".jsonl":
                    copy.unlink(missing_ok=True)

    def _claude(
        self, args: Sequence[str], *, typed: str, env: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        home = Path.home()
        program = shutil.which("claude") or str(home / ".local/bin/claude")
        try:
            done = _run(
                [program, "-p", *args, "--output-format", "json"],
                typed=typed,
                cwd=self._checkout,
                env={
                    "HOME": str(home),
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    **(env or {}),
                },
            )
            said = json.loads(done)
        except OSError, subprocess.SubprocessError, ValueError:
            raise ChatError("Claude Code on this PC did not answer") from None
        if not isinstance(said, dict):
            raise ChatError("Claude Code on this PC did not answer")
        return said


def _run(command: Sequence[str], *, typed: str, cwd: Path, env: Mapping[str, str]) -> str:
    """The one place a program is started; tests replace it."""
    return subprocess.run(
        command,
        input=typed,
        cwd=cwd,
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_S,
        check=False,
    ).stdout


def _entries(path: Path) -> list[dict[str, Any]]:
    # shortcut: the entry format is Claude Code's own and may change in any release; when it
    # does no answer is found and the owner gets the chat's link, until this is updated.
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        found = [json.loads(line) for line in lines if line.strip()]
    except OSError, ValueError:
        raise ChatError("the chat could not be read") from None
    return [entry for entry in found if isinstance(entry, dict)]


def career_chat(env_file: Path, data_dir: Path) -> CareerChat | None:
    """The chat, once its id and its checkout are both here, or None: not connected."""
    session, checkout = career_session(env_file), data_dir / "careerops" / "repo"
    return CareerChat(session, checkout) if session and (checkout / ".git").is_dir() else None


__all__ = ["SESSION_KEY", "CareerChat", "ChatError", "CostError", "career_chat"]
