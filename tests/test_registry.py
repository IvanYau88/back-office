from typing import Any

import pytest

from back_office.tools.registry import (
    Tool,
    ToolOutput,
    ToolRegistrationError,
    ToolRegistry,
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"path": {"type": "string"}, "n": {"type": "integer", "minimum": 1}},
    "required": ["path"],
    "additionalProperties": False,
}


def make_tool(
    name: str = "t", *, read_only: bool = True, schema: dict[str, Any] | None = None
) -> Tool:
    return Tool(
        name=name,
        description="d",
        parameters=schema or SCHEMA,
        read_only=read_only,
        function=lambda args: ToolOutput(content=f"ran {args}", source=name),
    )


def test_register_and_lookup() -> None:
    registry = ToolRegistry([make_tool("a"), make_tool("b")])
    assert registry.names() == ("a", "b")
    assert registry.get("a") is not None
    assert registry.get("zzz") is None
    assert [s.name for s in registry.specs()] == ["a", "b"]


def test_refuses_to_register_a_tool_that_is_not_read_only() -> None:
    registry = ToolRegistry()
    with pytest.raises(ToolRegistrationError, match="only read-only"):
        registry.register(make_tool("write_file", read_only=False))
    assert registry.names() == ()


def test_constructor_also_refuses_write_tools() -> None:
    with pytest.raises(ToolRegistrationError):
        ToolRegistry([make_tool(read_only=False)])


def test_refuses_to_execute_a_tool_that_turned_non_read_only() -> None:
    tool = make_tool("a")
    registry = ToolRegistry([tool])
    object.__setattr__(tool, "read_only", False)  # simulate tampering after registration
    with pytest.raises(ToolRegistrationError, match="not read-only"):
        registry.execute("a", {"path": "x"})


def test_subset_does_not_run_non_read_only_tools_either() -> None:
    tool = make_tool("a")
    registry = ToolRegistry([tool])
    object.__setattr__(tool, "read_only", False)
    with pytest.raises(ToolRegistrationError):
        registry.subset(["a"])


def test_duplicate_name_is_refused() -> None:
    with pytest.raises(ToolRegistrationError, match="already registered"):
        ToolRegistry([make_tool("a"), make_tool("a")])


def test_invalid_schema_is_refused() -> None:
    with pytest.raises(ToolRegistrationError, match="invalid schema"):
        ToolRegistry([make_tool(schema={"type": "object", "properties": {"x": {"type": "nope"}}})])


def test_schema_must_describe_an_object() -> None:
    with pytest.raises(ToolRegistrationError, match="object"):
        ToolRegistry([make_tool(schema={"type": "string"})])


def test_subset_keeps_only_requested_tools() -> None:
    registry = ToolRegistry([make_tool("a"), make_tool("b")])
    subset = registry.subset(["b"])
    assert subset.names() == ("b",)
    assert registry.names() == ("a", "b")


def test_subset_rejects_unknown_tool() -> None:
    with pytest.raises(ToolRegistrationError, match="unknown tools"):
        ToolRegistry([make_tool("a")]).subset(["a", "ghost"])


def test_validate_arguments() -> None:
    registry = ToolRegistry([make_tool("a")])
    assert registry.validate_arguments("a", {"path": "x"}) == []
    assert registry.validate_arguments("a", {"path": "x", "n": 2}) == []
    assert any("required" in e for e in registry.validate_arguments("a", {}))
    assert any("n" in e for e in registry.validate_arguments("a", {"path": "x", "n": 0}))
    assert registry.validate_arguments("a", {"path": 3})
    assert registry.validate_arguments("a", {"path": "x", "extra": 1})
    assert registry.validate_arguments("a", "not an object")
    assert registry.validate_arguments("a", None)


def test_execute_runs_the_function() -> None:
    registry = ToolRegistry([make_tool("a")])
    assert registry.execute("a", {"path": "x"}).content == "ran {'path': 'x'}"
