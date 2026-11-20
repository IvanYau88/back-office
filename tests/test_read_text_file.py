import os
from pathlib import Path

import pytest

from back_office.config import ConfigError, ReadTextFileConfig
from back_office.tools.read_text_file import make_read_text_file
from back_office.tools.registry import Tool, ToolError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    (path / "a.txt").write_text("hello\n")
    (path / "sub").mkdir()
    (path / "sub" / "b.txt").write_text("nested\n")
    return path


def tool_for(root: Path, *, max_file: int = 1000, max_return: int = 100) -> Tool:
    return make_read_text_file(ReadTextFileConfig(root, max_file, max_return))


def read(tool: Tool, path: str) -> str:
    return tool.function({"path": path}).content


def error_code(tool: Tool, path: str) -> str:
    with pytest.raises(ToolError) as info:
        tool.function({"path": path})
    return info.value.code


def test_tool_is_declared_read_only_with_a_schema(root: Path) -> None:
    tool = tool_for(root)
    assert tool.read_only is True
    assert tool.name == "read_text_file"
    assert tool.parameters["required"] == ["path"]
    assert tool.parameters["additionalProperties"] is False


def test_reads_relative_and_nested_files(root: Path) -> None:
    tool = tool_for(root)
    assert read(tool, "a.txt") == "hello\n"
    assert read(tool, "sub/b.txt") == "nested\n"
    assert read(tool, "./sub/../a.txt") == "hello\n"  # stays inside the root, so allowed


def test_output_names_its_source(root: Path) -> None:
    output = tool_for(root).function({"path": "./sub/b.txt"})
    assert output.source == "sub/b.txt"
    assert output.truncated is False


def test_absolute_path_inside_root_is_allowed(root: Path) -> None:
    assert read(tool_for(root), str(root / "a.txt")) == "hello\n"


@pytest.mark.parametrize("path", ["../secret.txt", "sub/../../secret.txt", "../root/../secret.txt"])
def test_path_traversal_is_rejected(root: Path, path: str) -> None:
    (root.parent / "secret.txt").write_text("top secret")
    assert error_code(tool_for(root), path) == "outside_root"


def test_absolute_path_outside_root_is_rejected(root: Path) -> None:
    outside = root.parent / "secret.txt"
    outside.write_text("top secret")
    assert error_code(tool_for(root), str(outside)) == "outside_root"
    assert error_code(tool_for(root), "/etc/passwd") == "outside_root"


def test_sibling_directory_with_same_prefix_is_rejected(root: Path) -> None:
    sibling = root.parent / "root-evil"
    sibling.mkdir()
    (sibling / "x.txt").write_text("x")
    assert error_code(tool_for(root), str(sibling / "x.txt")) == "outside_root"


def test_symlink_to_outside_file_is_rejected(root: Path) -> None:
    secret = root.parent / "secret.txt"
    secret.write_text("top secret")
    (root / "link.txt").symlink_to(secret)
    assert error_code(tool_for(root), "link.txt") == "outside_root"


def test_symlinked_directory_escape_is_rejected(root: Path) -> None:
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x")
    (root / "dirlink").symlink_to(outside)
    assert error_code(tool_for(root), "dirlink/x.txt") == "outside_root"


def test_symlink_staying_inside_root_is_allowed(root: Path) -> None:
    (root / "alias.txt").symlink_to(root / "a.txt")
    output = tool_for(root).function({"path": "alias.txt"})
    assert output.content == "hello\n"
    assert output.source == "a.txt"


def test_missing_file(root: Path) -> None:
    assert error_code(tool_for(root), "../missing.txt") == "outside_root"
    assert error_code(tool_for(root), "nope.txt") == "not_found"


def test_directory_is_not_a_file(root: Path) -> None:
    assert error_code(tool_for(root), "sub") == "not_a_file"


def test_fifo_is_not_read(root: Path) -> None:
    os.mkfifo(root / "pipe")
    assert error_code(tool_for(root), "pipe") == "not_a_file"


def test_nul_in_path(root: Path) -> None:
    assert error_code(tool_for(root), "a.txt\x00.png") == "bad_path"


def test_oversized_file_is_rejected(root: Path) -> None:
    (root / "big.txt").write_text("x" * 51)
    assert error_code(tool_for(root, max_file=50), "big.txt") == "file_too_large"


def test_file_at_the_size_limit_is_allowed(root: Path) -> None:
    (root / "edge.txt").write_text("x" * 50)
    assert len(read(tool_for(root, max_file=50, max_return=100), "edge.txt")) == 50


def test_binary_file_is_rejected(root: Path) -> None:
    (root / "bin.dat").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
    assert error_code(tool_for(root), "bin.dat") == "not_text"


def test_invalid_utf8_is_rejected(root: Path) -> None:
    (root / "latin.txt").write_bytes(b"caf\xe9")
    assert error_code(tool_for(root), "latin.txt") == "not_text"


def test_returned_bytes_are_capped_and_marked_truncated(root: Path) -> None:
    (root / "long.txt").write_text("a" * 500)
    output = tool_for(root, max_return=100).function({"path": "long.txt"})
    assert output.content == "a" * 100
    assert output.truncated is True


def test_truncation_never_splits_a_character(root: Path) -> None:
    (root / "wide.txt").write_text("é" * 100)  # 2 bytes each
    output = tool_for(root, max_return=101).function({"path": "wide.txt"})
    assert output.content == "é" * 50
    assert len(output.content.encode()) <= 101
    assert output.truncated is True


def test_errors_carry_an_actionable_hint(root: Path) -> None:
    with pytest.raises(ToolError) as info:
        tool_for(root).function({"path": "../x"})
    assert info.value.hint
    assert info.value.code == "outside_root"


def test_root_must_be_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a directory"):
        make_read_text_file(ReadTextFileConfig(tmp_path / "missing", 10, 10))
