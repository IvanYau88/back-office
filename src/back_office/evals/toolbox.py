"""The tools a tool-calling case may offer, as the model sees them.

Eval tools are schemas only: the eval never runs them. Tool results in a case come from the
case file. `read_text_file` is the real stage 1 tool, so its schema and description are shared.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from back_office.adapter import ToolSpec
from back_office.tools import read_text_file
from back_office.tools.registry import Tool, ToolOutput, ToolRegistry

_DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$", "description": "YYYY-MM-DD"}

TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(read_text_file.NAME, read_text_file.DESCRIPTION, read_text_file.PARAMETERS),
        ToolSpec(
            "search_email",
            "Search the mailbox. Returns message ids, senders, subjects, and dates, newest "
            "first. The query takes plain words plus from:, subject:, after:YYYY-MM-DD, and "
            "before:YYYY-MM-DD.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
                    "unread_only": {"type": "boolean"},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            "read_email",
            "Read one email by its message id, as returned by search_email.",
            {
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "pattern": "^msg-[0-9a-f]{8}$",
                        "description": "For example msg-0a1b2c3d.",
                    }
                },
                "required": ["message_id"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            "list_calendar_events",
            "List calendar events between two dates, both inclusive.",
            {
                "type": "object",
                "properties": {
                    "start_date": _DATE,
                    "end_date": _DATE,
                    "calendar": {"type": "string", "enum": ["personal", "work", "family"]},
                },
                "required": ["start_date", "end_date"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            "lookup_contact",
            "Look up a person in the address book by name. Returns email and phone.",
            {
                "type": "object",
                "properties": {"name": {"type": "string", "minLength": 2}},
                "required": ["name"],
                "additionalProperties": False,
            },
        ),
    )
}


def _never_run(arguments: dict[str, Any]) -> ToolOutput:
    raise AssertionError("eval tools are schemas only and are never run")


# Registering checks every schema, and validation uses the same wording the subagent loop uses.
_REGISTRY = ToolRegistry(
    Tool(s.name, s.description, s.parameters, read_only=True, function=_never_run)
    for s in TOOLS.values()
)


def specs(names: Iterable[str]) -> tuple[ToolSpec, ...]:
    """The specs for `names`, in order. Unknown names raise KeyError."""
    return tuple(TOOLS[name] for name in names)


def schema_errors(name: str, arguments: Any) -> list[str]:
    """Schema violations for a call to a known tool; empty means valid."""
    return _REGISTRY.validate_arguments(name, arguments)


def parameters(name: str) -> Mapping[str, Any]:
    return TOOLS[name].parameters
