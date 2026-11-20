"""The admin page must have no import path to the Ollama adapter, so it can never call a model."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

import back_office.admin as admin_package

ADMIN_DIR = Path(admin_package.__file__).parent
FORBIDDEN = {
    "back_office.adapter",
    "back_office.minion",
    "back_office.runner",
    "back_office.cli",
    "back_office.tools",
}
ADMIN_MODULES = sorted(p.stem for p in ADMIN_DIR.glob("*.py") if p.stem != "__init__")


def loaded_after_importing(*modules: str) -> set[str]:
    """Modules loaded in a fresh interpreter after importing `modules`."""
    code = (
        "import sys\n"
        f"for name in {list(modules)!r}:\n"
        "    __import__(name)\n"
        "print('\\n'.join(sorted(sys.modules)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    )
    return set(done.stdout.split())


def test_the_check_can_see_the_adapter_when_it_is_imported() -> None:
    """A control: the same probe does report the adapter when something imports it."""
    assert "back_office.adapter" in loaded_after_importing("back_office.runner")


@pytest.mark.parametrize("module", ADMIN_MODULES)
def test_importing_an_admin_module_never_loads_the_adapter(module: str) -> None:
    loaded = loaded_after_importing(f"back_office.admin.{module}")
    assert not loaded & FORBIDDEN, sorted(loaded & FORBIDDEN)
    assert "ollama" not in loaded


def test_the_launch_command_module_loads_no_model_code() -> None:
    loaded = loaded_after_importing("back_office.admin.launch")
    assert not {m for m in loaded if m.startswith(tuple(FORBIDDEN))}


@pytest.mark.parametrize("module", ADMIN_MODULES)
def test_no_admin_source_file_names_the_adapter(module: str) -> None:
    tree = ast.parse((ADMIN_DIR / f"{module}.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            imported.add(base)
            imported.update(f"{base}.{alias.name}" for alias in node.names)
    assert not {name for name in imported if name.startswith(tuple(FORBIDDEN))}
    assert not {name for name in imported if name.split(".")[0] in {"ollama", "httpx", "requests"}}
