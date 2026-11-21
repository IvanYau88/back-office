"""Structural guards for what may leave this machine, in the style of the Gmail network guard.

The decision layer has no real backend yet, so these tests check the shape the later backend
must fit into: the cloud method is called from exactly one place, the decision package opens no
connection of its own, and `decide()` can only be handed the gate.
"""

import ast
import inspect
from pathlib import Path

import back_office
from back_office.decide import core, switch
from back_office.decide.core import DecisionSetup
from back_office.decide.source import ACCOUNT_LABEL
from back_office.decide.switch import CloudGate
from back_office.gmail.storage import _LABEL

SRC = Path(back_office.__file__).parent
DECIDE = SRC / "decide"
NETWORK_MODULES = {
    "http",
    "urllib",
    "socket",
    "ftplib",
    "smtplib",
    "ssl",
    "asyncio",
    "httpx",
    "requests",
    "aiohttp",
    "ollama",
    "google",
}


def calls_of(method: str) -> list[tuple[str, int]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == method
            ):
                found.append((str(path.relative_to(SRC)), node.lineno))
    return found


def test_the_cloud_method_is_called_from_exactly_one_place_and_it_is_behind_the_check() -> None:
    calls = calls_of("ask_cloud")
    assert [path for path, _ in calls] == ["decide/switch.py"]
    source = inspect.getsource(switch.CloudGate.ask)
    assert source.index("self._policy.check(") < source.index(".ask_cloud(")


def test_only_the_policy_makes_permits() -> None:
    constructions = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "CloudPermit"
            ):
                constructions.append(str(path.relative_to(SRC)))
    assert constructions == ["decide/switch.py"]


def test_the_production_code_builds_the_gate_in_one_place_from_the_config() -> None:
    builders = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "CloudGate"
            ):
                builders.append(str(path.relative_to(SRC)))
    assert builders == ["decide/core.py"]


def test_decide_is_handed_the_gate_and_never_the_cloud_backend() -> None:
    hints = inspect.get_annotations(DecisionSetup)
    assert hints["cloud"] == CloudGate | None
    assert "CloudBackend" not in inspect.getsource(core.decide)
    assert "CloudBackend" not in inspect.getsource(core._Machine)


def test_the_decision_package_opens_no_connection_of_its_own() -> None:
    imported = set()
    for path in sorted(DECIDE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
    assert not imported & NETWORK_MODULES, sorted(imported & NETWORK_MODULES)


def test_the_decision_package_never_imports_the_model_adapter_or_the_gmail_client() -> None:
    imported = set()
    for path in sorted(DECIDE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module)
    forbidden = ("back_office.adapter", "back_office.minion", "back_office.runner")
    assert not {m for m in imported if m.startswith((*forbidden, "back_office.gmail"))}


def test_the_source_label_rule_matches_the_gmail_account_label_rule() -> None:
    assert ACCOUNT_LABEL.pattern == _LABEL.pattern
