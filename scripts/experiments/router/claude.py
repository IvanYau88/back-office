"""Claude through the signed-in Claude Code program, for the router test only.

This is not part of Hugo, and Hugo never imports it: Hugo makes no cloud model call. Send it
made-up text only. It runs in an empty folder in safe mode, with no tools, so no project file,
memory, or hook reaches the model. Use counts toward the plan of the account that is signed in.

A process is started before it is needed and waits for its one question, which hides the start-up
time. `cold` times a question with the start-up in it.
"""

import json
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}


@dataclass
class Said:
    """An answer. The use of the plan comes a second or two after the last word: see `close`."""

    text: str
    first_s: float  # until the first word
    all_s: float  # until the last word
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0  # what the same use costs at list price; a plan is not billed this
    plan: dict[str, float] = field(
        default_factory=dict
    )  # share of each plan window used, as Claude Code reports it


class Claude:
    def __init__(self, model: str, system: str) -> None:
        self._command = [
            "claude", "-p", "--model", MODELS[model], "--system-prompt", system,
            "--safe-mode", "--tools", "", "--strict-mcp-config", "--no-session-persistence",
            "--effort", "low", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
        ]  # fmt: skip
        self._folder = tempfile.mkdtemp(prefix="claude-empty-")
        self._next = self._start()
        self.calls: list[Said] = []
        self._counting: list[threading.Thread] = []

    def _start(self) -> subprocess.Popen[str]:
        return subprocess.Popen(
            self._command,
            cwd=self._folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

    def ask(self, text: str, *, cold: bool = False) -> Said:
        if cold:
            self._next.kill()
        began = time.monotonic()
        process = self._start() if cold else self._next
        assert process.stdin
        assert process.stdout
        message = {"type": "user", "message": {"role": "user", "content": text}}
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.close()
        first, words = 0.0, ""
        for line in process.stdout:
            event = json.loads(line)
            inner = event["event"] if event["type"] == "stream_event" else {}
            if inner.get("type") == "content_block_delta" and inner["delta"].get("text"):
                first = first or time.monotonic() - began
                words += inner["delta"]["text"]
            elif inner.get("type") == "message_stop":
                break
        if not words:
            raise RuntimeError("Claude gave no answer")
        said = Said(words, first, time.monotonic() - began)
        self.calls.append(said)
        self._counting.append(threading.Thread(target=_count, args=(process, said)))
        self._counting[-1].start()
        self._next = self._start()
        return said

    def settle(self) -> None:
        """Wait until every answer has its use of the plan."""
        for thread in self._counting:
            thread.join()

    def close(self) -> None:
        self.settle()
        self._next.kill()


def _count(process: subprocess.Popen[str], said: Said) -> None:
    assert process.stdout
    for line in process.stdout:
        event = json.loads(line)
        if event["type"] == "rate_limit_event":
            windows = event["rate_limit_info"].get("unifiedWindows", {})
            said.plan = {k: v["utilization"] for k, v in windows.items()}
        elif event["type"] == "result":
            use = event["usage"]
            sent = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            said.tokens_in, said.tokens_out = sum(use[k] for k in sent), use["output_tokens"]
            said.usd = event["total_cost_usd"]
            break
    process.kill()


def json_in(text: str) -> Any:
    """The JSON object in an answer, or None."""
    start, end = text.find("{"), text.rfind("}")
    try:
        return json.loads(text[start : end + 1])
    except ValueError:
        return None
