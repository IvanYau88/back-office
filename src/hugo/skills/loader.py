"""Skill files: one markdown file per job, loaded only when that job runs.

A skill file is `skills/<name>.md`:

    +++
    name = "yahoo-triage"
    description = "One line on the job."
    version = 1
    thinking = false
    memory = ["sender", "domain", "skill"]
    +++

    # Any title

    ## Steps
    1. A numbered step.

    ## Output schema
    ```json
    {"type": "object", ...}
    ```

    ## NEVER
    - A rule the job must never break.

    ## Examples
    ### Any example title
    Input:
    ```json
    {...}
    ```
    Output:
    ```json
    {...}
    ```

The block between the `+++` lines is TOML. `memory` lists the scope kinds the retrieval gate
may look up for this job (`brain.scopes.SCOPE_KINDS`); an empty list means the job never
uses memory. Every example's output must match the output schema, and a file with fewer than
3 or more than 5 examples is refused.

The description, steps, and NEVER rules may say `{owner}`, which is filled in as the skill
loads: with the owner's name when the caller gives one, else "the owner". So the prompt, and
the prompt hash an eval records, are the filled text. Put `{owner}` mid-sentence, because it
may read "the owner". Nothing else in the file is filled, and it is a plain replace, never
`str.format`, so JSON braces are safe.
"""

import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from hugo.brain.scopes import SCOPE_KINDS
from hugo.brain.store import OWNER_FALLBACK, check_owner_name

MIN_EXAMPLES = 3
MAX_EXAMPLES = 5
MAX_SKILL_BYTES = 64_000
OWNER_PLACEHOLDER = "{owner}"

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_FRONTMATTER = re.compile(r"\A\+\+\+\n(?P<meta>.*?)\n\+\+\+\n(?P<body>.*)\Z", re.S)
_SECTION = re.compile(r"^## (?P<title>.+?)\s*$", re.M)
_EXAMPLE = re.compile(r"^### (?P<title>.+?)\s*$", re.M)
_JSON_BLOCK = re.compile(r"```json\n(?P<json>.*?)\n```", re.S)
_REQUIRED_SECTIONS = ("Steps", "Output schema", "NEVER", "Examples")
_META_KEYS = {"name", "description", "version", "thinking", "memory"}
_OPTIONAL_META_KEYS = {"code_last"}


class SkillError(Exception):
    """A skill file is missing, unreadable, or breaks the format."""


@dataclass(frozen=True)
class Example:
    title: str
    input: Any
    output: Any


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    version: int
    thinking: bool
    memory: tuple[str, ...]
    steps: tuple[str, ...]
    output_schema: Mapping[str, Any]
    never: tuple[str, ...]
    examples: tuple[Example, ...]
    path: Path
    # Announce the data's boundary code in the last message, not the system message, so the
    # server can keep the instructions it has read between calls (`model/prompt.py`).
    code_last: bool = False

    def check_output(self, value: Any) -> list[str]:
        """Every way `value` breaks the output schema, as short messages. Empty means valid."""
        validator = Draft202012Validator(self.output_schema)
        return [_describe(error) for error in validator.iter_errors(value)]


def skill_names(skills_dir: Path) -> list[str]:
    """The skills in `skills_dir`, by file name only. Nothing is read or parsed."""
    if not skills_dir.is_dir():
        return []
    return sorted(
        path.stem for path in skills_dir.glob("*.md") if _NAME.fullmatch(path.stem) is not None
    )


def load_skill(skills_dir: Path, name: str, *, owner: str | None = None) -> Skill:
    """Read and check exactly `skills_dir/<name>.md`, and no other file. `owner` is the owner's
    display name for `{owner}`, or None for "the owner"."""
    if _NAME.fullmatch(name) is None:
        raise SkillError(f"{name!r} is not a skill name: lowercase letters, digits, and dashes")
    path = skills_dir / f"{name}.md"
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SkillError(f"cannot read skill {name}: {exc.strerror or exc}") from exc
    if len(raw) > MAX_SKILL_BYTES:
        raise SkillError(f"skill {name} is over {MAX_SKILL_BYTES} bytes")
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise SkillError(f"skill {name} is not UTF-8") from exc
    return parse_skill(text, path=path, expected_name=name, owner=owner)


def parse_skill(text: str, *, path: Path, expected_name: str, owner: str | None = None) -> Skill:
    where = f"skill {expected_name}"
    match = _FRONTMATTER.match(text)
    if match is None:
        raise SkillError(f"{where}: it must start with a +++ block and end it with +++")
    meta = _meta(match.group("meta"), where)
    if meta["name"] != expected_name:
        raise SkillError(f"{where}: its name is {meta['name']!r} but the file is {path.name}")
    sections = _sections(match.group("body"), where)
    schema = _schema(sections["Output schema"], where)
    who = OWNER_FALLBACK if owner is None else check_owner_name(owner)

    def fill(text: str) -> str:
        return text.replace(OWNER_PLACEHOLDER, who)

    skill = Skill(
        name=meta["name"],
        description=fill(meta["description"]),
        version=meta["version"],
        thinking=meta["thinking"],
        memory=meta["memory"],
        steps=tuple(fill(step) for step in _numbered(sections["Steps"], where)),
        output_schema=schema,
        never=tuple(fill(rule) for rule in _bullets(sections["NEVER"], where)),
        examples=(),
        path=path,
        code_last=meta["code_last"],
    )
    examples = _examples(sections["Examples"], where)
    for example in examples:
        problems = skill.check_output(example.output)
        if problems:
            raise SkillError(
                f"{where}: example {example.title!r} does not match the output schema: "
                + "; ".join(problems)
            )
    return Skill(**{**skill.__dict__, "examples": examples})


def _meta(block: str, where: str) -> dict[str, Any]:
    try:
        meta = tomllib.loads(block)
    except tomllib.TOMLDecodeError as exc:
        raise SkillError(f"{where}: the +++ block is not valid TOML: {exc}") from exc
    unknown = set(meta) - _META_KEYS - _OPTIONAL_META_KEYS
    missing = _META_KEYS - set(meta)
    if unknown or missing:
        raise SkillError(
            f"{where}: the +++ block needs exactly {sorted(_META_KEYS)}"
            + (f", unknown: {sorted(unknown)}" if unknown else "")
            + (f", missing: {sorted(missing)}" if missing else "")
        )
    if not isinstance(meta["name"], str) or _NAME.fullmatch(meta["name"]) is None:
        raise SkillError(f"{where}: name must be lowercase letters, digits, and dashes")
    if not isinstance(meta["description"], str) or not meta["description"].strip():
        raise SkillError(f"{where}: description must be a non-empty string")
    version = meta["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise SkillError(f"{where}: version must be a whole number from 1")
    if not isinstance(meta["thinking"], bool):
        raise SkillError(f"{where}: thinking must be true or false")
    if not isinstance(meta.setdefault("code_last", False), bool):
        raise SkillError(f"{where}: code_last must be true or false")
    memory = meta["memory"]
    if not isinstance(memory, list) or any(kind not in SCOPE_KINDS for kind in memory):
        raise SkillError(f"{where}: memory must be a list drawn from {list(SCOPE_KINDS)}")
    meta["memory"] = tuple(dict.fromkeys(memory))
    meta["description"] = meta["description"].strip()
    return meta


def _sections(body: str, where: str) -> dict[str, str]:
    found: dict[str, str] = {}
    matches = list(_SECTION.finditer(body))
    for index, match in enumerate(matches):
        title = match.group("title")
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        if title in found:
            raise SkillError(f"{where}: the section {title!r} appears twice")
        found[title] = body[match.end() : end].strip()
    missing = [title for title in _REQUIRED_SECTIONS if title not in found]
    if missing:
        raise SkillError(f"{where}: missing sections: {missing}")
    return found


def _numbered(text: str, where: str) -> tuple[str, ...]:
    steps = tuple(
        re.sub(r"^\d+\.\s+", "", line.strip())
        for line in text.splitlines()
        if re.match(r"^\d+\.\s+\S", line.strip())
    )
    if not steps:
        raise SkillError(f"{where}: Steps needs at least one numbered step")
    return steps


def _bullets(text: str, where: str) -> tuple[str, ...]:
    rules = tuple(
        line.strip()[2:].strip() for line in text.splitlines() if line.strip().startswith("- ")
    )
    if not rules:
        raise SkillError(f"{where}: NEVER needs at least one bullet")
    return rules


def _schema(text: str, where: str) -> Mapping[str, Any]:
    blocks = _JSON_BLOCK.findall(text)
    if len(blocks) != 1:
        raise SkillError(f"{where}: Output schema needs exactly one ```json block")
    schema = _json(blocks[0], f"{where}: Output schema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise SkillError(f"{where}: the output schema must describe a JSON object")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise SkillError(f"{where}: the output schema is not valid: {exc.message}") from exc
    return schema


def _examples(text: str, where: str) -> tuple[Example, ...]:
    matches = list(_EXAMPLE.finditer(text))
    if not MIN_EXAMPLES <= len(matches) <= MAX_EXAMPLES:
        raise SkillError(
            f"{where}: Examples needs {MIN_EXAMPLES} to {MAX_EXAMPLES} examples, "
            f"found {len(matches)}"
        )
    examples: list[Example] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chunk = text[match.end() : end]
        title = match.group("title")
        parts = re.split(r"^Output:\s*$", chunk, maxsplit=1, flags=re.M)
        if len(parts) != 2 or not re.search(r"^Input:\s*$", parts[0], re.M):
            raise SkillError(f"{where}: example {title!r} needs an Input: and an Output: block")
        examples.append(
            Example(
                title=title,
                input=_one_json(parts[0], f"{where}: example {title!r} input"),
                output=_one_json(parts[1], f"{where}: example {title!r} output"),
            )
        )
    return tuple(examples)


def _one_json(text: str, where: str) -> Any:
    blocks = _JSON_BLOCK.findall(text)
    if len(blocks) != 1:
        raise SkillError(f"{where} needs exactly one ```json block")
    return _json(blocks[0], where)


def _json(text: str, where: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SkillError(f"{where} is not valid JSON: {exc.msg} at line {exc.lineno}") from exc


def _describe(error: Any) -> str:
    location = "/".join(str(part) for part in error.absolute_path) or "(root)"
    return f"{location}: {error.message}"
