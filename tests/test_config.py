from pathlib import Path

import pytest

from hugo.config import ConfigError, load_config, parse_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def raw_config() -> dict[str, dict]:  # type: ignore[type-arg]
    return {
        "model": {
            "backend": "ollama",
            "name": "m",
            "base_url": "http://127.0.0.1:11434",
            "num_ctx": 4096,
            "temperature": 0.0,
            "connect_timeout_s": 1,
            "request_timeout_s": 2.5,
        },
        "limits": {"max_retries": 2},
        "paths": {"data_dir": "data", "skills_dir": "skills", "env_file": ".env"},
        "mail": {"host": "imap.mail.yahoo.com", "timeout_s": 30},
        "triage": {"inbox_limit": 50, "spam_limit": 20, "history_days": 7, "allow_moves": False},
    }


def test_repo_config_loads_and_defaults_to_gemma4() -> None:
    config = load_config(REPO_ROOT / "hugo.toml")
    assert config.model.name == "gemma4:12b-it-q4_K_M"
    assert config.limits.max_retries == 2
    assert config.paths.data_dir == REPO_ROOT / "data"
    assert config.paths.skills_dir == REPO_ROOT / "skills"
    assert config.paths.state_db == REPO_ROOT / "data" / "state.db"
    assert config.paths.memory_mirror == REPO_ROOT / "data" / "MEMORY.md"


def test_relative_paths_resolve_against_the_base_dir(tmp_path: Path) -> None:
    config = parse_config(raw_config(), base_dir=tmp_path)
    assert config.paths.data_dir == tmp_path / "data"
    assert config.paths.skills_dir == tmp_path / "skills"


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.toml")


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("[model\n")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path)


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:11434",
        "http://example.com:11434",
        "http://192.168.1.5:11434",
        "http://127.0.0.1.evil.com:11434",
        "127.0.0.1:11434",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:99999",
        "http://[::1:11434",
    ],
)
def test_model_url_must_be_loopback_http(tmp_path: Path, url: str) -> None:
    raw = raw_config()
    raw["model"]["base_url"] = url
    with pytest.raises(ConfigError, match="loopback"):
        parse_config(raw, base_dir=tmp_path)


@pytest.mark.parametrize("url", ["http://localhost:11434", "http://[::1]:11434/"])
def test_other_loopback_urls_are_accepted(tmp_path: Path, url: str) -> None:
    raw = raw_config()
    raw["model"]["base_url"] = url
    assert parse_config(raw, base_dir=tmp_path).model.base_url == url.rstrip("/")


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    raw = raw_config()
    raw["limits"]["max_retry"] = 3  # typo
    with pytest.raises(ConfigError, match="unknown keys"):
        parse_config(raw, base_dir=tmp_path)


def test_unknown_section_is_rejected(tmp_path: Path) -> None:
    raw = raw_config()
    raw["extra"] = {}
    with pytest.raises(ConfigError, match="unknown top-level"):
        parse_config(raw, base_dir=tmp_path)


def test_missing_section(tmp_path: Path) -> None:
    raw = raw_config()
    del raw["limits"]
    with pytest.raises(ConfigError, match="missing section"):
        parse_config(raw, base_dir=tmp_path)


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("limits", "max_retries", True),
        ("limits", "max_retries", "two"),
        ("paths", "data_dir", ""),
        ("limits", "max_retries", -1),
        ("model", "name", ""),
        ("model", "backend", "openai"),
        ("model", "backend", ""),
        ("model", "request_timeout_s", 0),
        ("model", "temperature", -0.1),
        ("model", "keep_loaded_minutes", 0),
        ("model", "keep_loaded_minutes", -2),
        ("model", "keep_loaded_minutes", "always"),
    ],
)
def test_bad_values_are_rejected(tmp_path: Path, section: str, key: str, value: object) -> None:
    raw = raw_config()
    raw[section][key] = value
    with pytest.raises(ConfigError):
        parse_config(raw, base_dir=tmp_path)


def test_zero_retries_is_allowed(tmp_path: Path) -> None:
    raw = raw_config()
    raw["limits"]["max_retries"] = 0
    assert parse_config(raw, base_dir=tmp_path).limits.max_retries == 0


@pytest.mark.parametrize("minutes", [-1, 30])
def test_the_model_can_stay_loaded(tmp_path: Path, minutes: int) -> None:
    raw = raw_config()
    assert parse_config(raw, base_dir=tmp_path).model.keep_loaded_minutes == 5
    raw["model"]["keep_loaded_minutes"] = minutes
    assert parse_config(raw, base_dir=tmp_path).model.keep_loaded_minutes == minutes


def test_thinking_control_defaults_to_enable_thinking(tmp_path: Path) -> None:
    model = parse_config(raw_config(), base_dir=tmp_path).model
    assert model.thinking_control == "enable_thinking"
    assert (model.reasoning_effort_off, model.reasoning_effort_on) == ("none", "high")


def test_reasoning_effort_control_for_llama_server(tmp_path: Path) -> None:
    raw = raw_config()
    raw["model"].update(
        backend="llama-server",
        thinking_control="reasoning_effort",
        reasoning_effort_off=0.0,
        reasoning_effort_on="medium",
    )
    model = parse_config(raw, base_dir=tmp_path).model
    assert model.thinking_control == "reasoning_effort"
    assert (model.reasoning_effort_off, model.reasoning_effort_on) == (0.0, "medium")


@pytest.mark.parametrize(
    "change",
    [
        {"thinking_control": "reasoning_effort"},  # Ollama has no reasoning_effort switch
        {"backend": "llama-server", "thinking_control": "budget"},
        {"backend": "llama-server", "reasoning_effort_off": 1.5},
        {"backend": "llama-server", "reasoning_effort_on": ""},
        {"backend": "llama-server", "reasoning_effort_on": True},
    ],
)
def test_bad_thinking_settings_are_refused(tmp_path: Path, change: dict[str, object]) -> None:
    raw = raw_config()
    raw["model"].update(change)
    with pytest.raises(ConfigError):
        parse_config(raw, base_dir=tmp_path)
