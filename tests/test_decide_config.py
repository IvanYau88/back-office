"""The [decision] config: threshold, the cloud backend switch, and the per-source entries."""

import math
from pathlib import Path
from typing import Any

import pytest

from back_office.config import (
    DEFAULT_DECISION_THRESHOLD,
    CloudConfig,
    ConfigError,
    DecisionConfig,
    load_config,
    parse_config,
)
from back_office.decide.core import BackendSlot, Decided, DecisionSetup, decide
from back_office.decide.source import Source
from back_office.logs import MemoryLogger
from tests.decide_fakes import OPTIONS, SCOPE, FakeBackend, FakeCloud, answer, entry, mail
from tests.gmail_fakes import EMAIL, WORK_EMAIL
from tests.test_config import REPO_ROOT, raw_config


def parsed(tmp_path: Path, decision: Any) -> DecisionConfig:
    raw: dict[str, Any] = raw_config()
    raw["decision"] = decision
    return parse_config(raw, base_dir=tmp_path).decision


def test_repo_config_has_the_threshold_and_the_cloud_backend_off() -> None:
    config = load_config(REPO_ROOT / "back-office.toml")
    assert config.decision == DecisionConfig(
        threshold=0.8, cloud=CloudConfig(enabled=False, sources=())
    )


def test_the_model_setting_is_unchanged() -> None:
    config = load_config(REPO_ROOT / "back-office.toml")
    assert (config.model.name, config.model.num_ctx) == ("gemma4:12b-it-q4_K_M", 8192)


def test_no_decision_section_means_defaults_with_the_cloud_off(tmp_path: Path) -> None:
    config = parse_config(raw_config(), base_dir=tmp_path).decision
    assert config.threshold == DEFAULT_DECISION_THRESHOLD
    assert config.cloud.enabled is False
    assert config.cloud.sources == ()


@pytest.mark.parametrize("decision", [{}, {"cloud": {}}, {"threshold": 0.5, "cloud": {}}])
def test_every_part_of_the_section_is_optional_and_the_cloud_stays_off(
    tmp_path: Path, decision: dict[str, Any]
) -> None:
    config = parsed(tmp_path, decision)
    assert config.cloud == CloudConfig(enabled=False, sources=())
    assert config.threshold == decision.get("threshold", DEFAULT_DECISION_THRESHOLD)


def test_sources_are_read_as_addresses_and_folders(tmp_path: Path) -> None:
    config = parsed(
        tmp_path,
        {
            "threshold": 0.75,
            "cloud": {
                "enabled": True,
                "sources": [
                    {"address": EMAIL},
                    {"address": WORK_EMAIL, "folder": "Receipts"},
                    {"address": WORK_EMAIL.upper(), "folder": "Invoices"},  # case does not count
                ],
            },
        },
    )
    assert config.threshold == 0.75
    assert config.cloud.enabled is True
    assert config.cloud.sources == (
        entry("personal"),
        entry("work", "Receipts"),
        entry("work", "Invoices"),
    )


def test_listing_sources_does_not_turn_the_cloud_on(tmp_path: Path) -> None:
    config = parsed(tmp_path, {"cloud": {"sources": [{"address": EMAIL}]}})
    assert config.cloud.enabled is False


@pytest.mark.parametrize(
    "decision",
    [
        {"threshold": 0},
        {"threshold": 0.0},
        {"threshold": -0.5},
        {"threshold": 1.01},
        {"threshold": math.nan},
        {"threshold": math.inf},
        {"threshold": "0.8"},
        {"threshold": True},
        {"threshold": None},
        {"threshhold": 0.8},
        {"cloud": "on"},
        {"cloud": []},
        {"cloud": {"enabled": "true"}},
        {"cloud": {"enabled": 1}},
        {"cloud": {"enabled": "yes"}},
        {"cloud": {"enable": True}},
        {"cloud": {"api_key": "sk-abc"}},  # a key never belongs in the config
        {"cloud": {"sources": "personal"}},
        {"cloud": {"sources": ["personal"]}},
        {"cloud": {"sources": {"address": EMAIL}}},
        {"cloud": {"sources": [{}]}},
        {"cloud": {"sources": [{"folder": "Receipts"}]}},
        {"cloud": {"sources": [{"account": "personal"}]}},  # a label proves nothing
        {"cloud": {"sources": [{"account": "personal", "address": EMAIL}]}},
        {"cloud": {"sources": [{"address": "personal"}]}},
        {"cloud": {"sources": [{"address": ""}]}},
        {"cloud": {"sources": [{"address": f" {EMAIL}"}]}},
        {"cloud": {"sources": [{"address": "captain@@example.com"}]}},
        {"cloud": {"sources": [{"address": 3}]}},
        {"cloud": {"sources": [{"address": None}]}},
        {"cloud": {"sources": [{"address": [EMAIL]}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folder": ""}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folder": " x"}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folder": 5}]}},
        {"cloud": {"sources": [{"address": EMAIL, "all": True}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folders": ["a"]}]}},
        {"cloud": {"sources": [{"address": EMAIL}, {"address": EMAIL}]}},
        {"cloud": {"sources": [{"address": EMAIL}, {"address": EMAIL.upper()}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folder": "a"}] * 2}},
        {"cloud": {"sources": [{"address": EMAIL}, {"address": EMAIL, "folder": "a"}]}},
        {"cloud": {"sources": [{"address": EMAIL, "folder": "a"}, {"address": EMAIL}]}},
    ],
)
def test_malformed_ambiguous_or_unknown_config_fails_the_load(
    tmp_path: Path, decision: dict[str, Any]
) -> None:
    with pytest.raises(ConfigError):
        parsed(tmp_path, decision)


def test_a_non_table_decision_section_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        parsed(tmp_path, "cloud")


def test_the_toml_shape_in_the_comments_of_the_shipped_config_parses(tmp_path: Path) -> None:
    text = (REPO_ROOT / "back-office.toml").read_text()
    uncommented = "\n".join(
        line.removeprefix("#   ")
        if line.startswith("#   [[")
        or line.startswith("#   address")
        or line.startswith("#   folder")
        else line
        for line in text.splitlines()
    ).replace("enabled = false", "enabled = true")
    path = tmp_path / "back-office.toml"
    path.write_text(uncommented)
    cloud = load_config(path).decision.cloud
    assert cloud.enabled is True
    assert cloud.sources == (Source("you@example.com"), Source("you@work.example", "Label_7"))


# --- config to setup ---------------------------------------------------------------------


def setup_from(
    config: DecisionConfig, cloud: FakeCloud | None
) -> tuple[DecisionSetup, FakeBackend]:
    local = FakeBackend("fake-local", [answer("later", 0.9)] * 3)
    setup = DecisionSetup.from_config(
        config,
        local=local.decider,
        escalation=FakeBackend("fake-subagent").decider,
        logger=MemoryLogger(),
        cloud_backend=cloud,
    )
    return setup, local


def test_the_cloud_is_off_in_the_default_config_even_when_a_backend_is_supplied() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    setup, local = setup_from(DecisionConfig(), cloud)
    assert setup.cloud is None
    result = decide("q?", list(OPTIONS), mail("a"), setup=setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert cloud.requests == []
    assert len(local.requests) == 1


def test_a_listed_source_reaches_the_cloud_only_when_the_config_turns_it_on() -> None:
    sources = (entry("personal"),)
    on = DecisionConfig(cloud=CloudConfig(enabled=True, sources=sources))
    off = DecisionConfig(cloud=CloudConfig(enabled=False, sources=sources))
    for config, reached in ((on, True), (off, False)):
        cloud = FakeCloud([answer("urgent", 0.95)])
        setup, _ = setup_from(config, cloud)
        decide("q?", list(OPTIONS), mail("personal"), setup=setup, scope=SCOPE)
        assert bool(cloud.requests) is reached


def test_an_enabled_cloud_with_no_sources_sends_nothing() -> None:
    cloud = FakeCloud([answer("urgent", 0.95)])
    setup, _ = setup_from(DecisionConfig(cloud=CloudConfig(enabled=True)), cloud)
    decide("q?", list(OPTIONS), mail("personal"), setup=setup, scope=SCOPE)
    assert cloud.requests == []
