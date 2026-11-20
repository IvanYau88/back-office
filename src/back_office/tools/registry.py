"""Tool registry. Only read-only tools can be registered or executed."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from back_office.adapter import ToolSpec


class ToolRegistrationError(Exception):
    """A tool was rejected at registration time."""


class ToolError(Exception):
    """A tool failed in a way the model can act on.

    `code` is stable and machine readable, `message` says what went wrong,
    and `hint` says what to try next.
    """

    def __init__(self, code: str, message: str, hint: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class ToolOutput:
    """What a tool returns.

    `content` is untrusted data.
    `source` names where it came from, so evidence can be checked against it.
    """

    content: str
    source: str
    truncated: bool = False


type ToolFunction = Callable[[dict[str, Any]], ToolOutput]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: Mapping[str, Any]  # JSON schema for the arguments object
    read_only: bool
    function: ToolFunction

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if not tool.read_only:
            raise ToolRegistrationError(
                f"refusing to register {tool.name!r}: only read-only tools are allowed"
            )
        if tool.name in self._tools:
            raise ToolRegistrationError(f"tool {tool.name!r} is already registered")
        try:
            Draft202012Validator.check_schema(dict(tool.parameters))
        except SchemaError as exc:
            raise ToolRegistrationError(f"invalid schema for {tool.name!r}: {exc.message}") from exc
        if tool.parameters.get("type") != "object":
            raise ToolRegistrationError(f"schema for {tool.name!r} must describe an object")
        self._tools[tool.name] = tool
        self._validators[tool.name] = Draft202012Validator(dict(tool.parameters))

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def subset(self, names: Iterable[str]) -> ToolRegistry:
        """A new registry holding only `names`. Unknown names are an error."""
        wanted = list(names)
        missing = [n for n in wanted if n not in self._tools]
        if missing:
            raise ToolRegistrationError(f"unknown tools: {missing}")
        return ToolRegistry(self._tools[n] for n in wanted)

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(t.spec() for t in self._tools.values())

    def validate_arguments(self, name: str, arguments: Any) -> list[str]:
        """Return human readable schema violations; empty means valid."""
        validator = self._validators[name]
        errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.absolute_path))
        return [_describe(e.absolute_path, e.message) for e in errors]

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutput:
        """Run a tool. Arguments must already be validated."""
        tool = self._tools[name]
        if not tool.read_only:  # defense in depth; register() already refuses these
            raise ToolRegistrationError(f"refusing to execute {name!r}: not read-only")
        return tool.function(arguments)


def _describe(path: Iterable[Any], message: str) -> str:
    where = ".".join(str(p) for p in path)
    return f"{where}: {message}" if where else message
