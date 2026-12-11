"""A brief is everything a subagent is told: goal, relevant ids, allowed tools, done criteria."""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_TOOLS_PER_BRIEF = 3


class BriefError(Exception):
    """The brief file is missing, malformed, or asks for more than a subagent may have."""


@dataclass(frozen=True)
class Brief:
    goal: str
    ids: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    done_criteria: str

    def __post_init__(self) -> None:
        if not self.goal.strip():
            raise BriefError("brief goal must not be empty")
        if not self.done_criteria.strip():
            raise BriefError("brief done_criteria must not be empty")
        if not 1 <= len(self.allowed_tools) <= MAX_TOOLS_PER_BRIEF:
            raise BriefError(f"a brief must allow between 1 and {MAX_TOOLS_PER_BRIEF} tools")
        if len(set(self.allowed_tools)) != len(self.allowed_tools):
            raise BriefError("allowed_tools must not repeat a tool")


def load_brief(path: Path) -> Brief:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BriefError(f"cannot read brief {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise BriefError(f"invalid TOML in {path}: {exc}") from exc
    return parse_brief(raw)


def parse_brief(raw: dict[str, Any]) -> Brief:
    unknown = set(raw) - {"goal", "ids", "allowed_tools", "done_criteria"}
    if unknown:
        raise BriefError(f"unknown brief keys: {sorted(unknown)}")
    return Brief(
        goal=_text(raw, "goal"),
        ids=_strings(raw, "ids"),
        allowed_tools=_strings(raw, "allowed_tools"),
        done_criteria=_text(raw, "done_criteria"),
    )


def _text(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str):
        raise BriefError(f"brief {key} must be a string")
    return value.strip()


def _strings(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise BriefError(f"brief {key} must be a list of strings")
    return tuple(value)
