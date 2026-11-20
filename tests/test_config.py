from pathlib import Path

import pytest

from back_office.config import ConfigError, load_config, parse_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def raw_config() -> dict[str, dict]:  # type: ignore[type-arg]
    return {
        "model": {
            "name": "m",
            "base_url": "http://127.0.0.1:11434",
            "num_ctx": 4096,
            "temperature": 0.0,
            "think": False,
            "connect_timeout_s": 1,
            "request_timeout_s": 2.5,
        },
        "limits": {
            "max_steps": 3,
            "token_budget": 100,
            "max_retries": 2,
            "max_repeated_calls": 1,
        },
        "paths": {"state_dir": "state", "log_path": "logs/steps.jsonl"},
        "tools": {
            "read_text_file": {"root": "docs", "max_file_bytes": 100, "max_return_bytes": 50}
        },
        "gmail": {
            "secrets_dir": "secrets",
            "client_file": "client.json",
            "app_mode": "testing",
            "login_timeout_s": 300,
            "request_timeout_s": 30,
        },
    }


def test_repo_config_loads_and_defaults_to_qwen3() -> None:
    config = load_config(REPO_ROOT / "back-office.toml")
    assert config.model.name == "qwen3:14b"
    assert config.limits.max_retries == 2
    assert config.read_text_file.root == (REPO_ROOT / "examples" / "docs")


def test_repo_config_names_the_lead_hugo() -> None:
    assert load_config(REPO_ROOT / "back-office.toml").lead.display_name == "Hugo"


def test_lead_table_is_optional_and_defaults_to_a_plain_name(tmp_path: Path) -> None:
    assert parse_config(raw_config(), base_dir=tmp_path).lead.display_name == "Lead"


def test_lead_display_name_is_read_and_trimmed(tmp_path: Path) -> None:
    raw = {**raw_config(), "lead": {"display_name": "  Hugo "}}
    assert parse_config(raw, base_dir=tmp_path).lead.display_name == "Hugo"


@pytest.mark.parametrize(
    "lead",
    [
        {},
        {"display_name": ""},
        {"display_name": "   "},
        {"display_name": 7},
        {"display_name": "a" * 41},
        {"display_name": "Hu\ngo"},
        {"display_name": "Hugo", "role": "boss"},
    ],
)
def test_bad_lead_table_is_refused(tmp_path: Path, lead: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match="lead"):
        parse_config({**raw_config(), "lead": lead}, base_dir=tmp_path)


def test_relative_paths_resolve_against_the_base_dir(tmp_path: Path) -> None:
    config = parse_config(raw_config(), base_dir=tmp_path)
    assert config.paths.state_dir == tmp_path / "state"
    assert config.read_text_file.root == tmp_path / "docs"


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
    raw["limits"]["max_step"] = 3  # typo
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
        ("limits", "max_steps", 0),
        ("limits", "max_steps", True),
        ("limits", "token_budget", "lots"),
        ("limits", "max_retries", -1),
        ("model", "name", ""),
        ("model", "think", "yes"),
        ("model", "request_timeout_s", 0),
        ("model", "temperature", -0.1),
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
