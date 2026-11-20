"""The [gmail] config section and the gmail-login and gmail-status CLI commands."""

from pathlib import Path

import pytest

from back_office.cli import EXIT_USAGE, main
from back_office.config import ConfigError, GmailAppMode, load_config, parse_config
from back_office.gmail.commands import EXIT_FAILED
from tests.test_config import REPO_ROOT, raw_config


def test_repo_config_keeps_gmail_secrets_in_the_gitignored_dir() -> None:
    gmail = load_config(REPO_ROOT / "back-office.toml").gmail
    assert gmail.secrets_dir == REPO_ROOT / "secrets"
    assert gmail.client_file == REPO_ROOT / "secrets" / "gmail-client.json"
    assert gmail.app_mode is GmailAppMode.TESTING
    assert "secrets/" in (REPO_ROOT / ".gitignore").read_text().splitlines()


def test_gmail_paths_resolve_against_the_base_dir(tmp_path: Path) -> None:
    gmail = parse_config(raw_config(), base_dir=tmp_path).gmail
    assert gmail.client_file == tmp_path / "secrets" / "client.json"
    assert gmail.login_timeout_s == 300.0


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("client_file", "../client.json", "file name inside secrets_dir"),
        ("client_file", "sub/client.json", "file name inside secrets_dir"),
        ("client_file", "..", "file name inside secrets_dir"),
        ("client_file", "gmail-token-x.json", "file name inside secrets_dir"),
        ("token_file", "token.json", "unknown keys"),
        ("app_mode", "beta", "app_mode must be one of"),
        ("login_timeout_s", 0, "out of range"),
        ("refresh_token", "x", "unknown keys"),
    ],
)
def test_bad_gmail_values_are_rejected(tmp_path: Path, key: str, value: object, match: str) -> None:
    raw = raw_config()
    raw["gmail"][key] = value
    with pytest.raises(ConfigError, match=match):
        parse_config(raw, base_dir=tmp_path)


def write_config(tmp_path: Path) -> Path:
    text = (REPO_ROOT / "back-office.toml").read_text()
    path = tmp_path / "back-office.toml"
    path.write_text(text.replace('log_path = "logs/steps.jsonl"', 'log_path = "out/steps.jsonl"'))
    return path


def test_cli_gmail_status_without_a_sign_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path)
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    (secrets / "gmail-client.json").write_text('{"installed": {}}')
    (secrets / "gmail-client.json").chmod(0o600)

    assert main(["gmail-status", "--config", str(config_path)]) == EXIT_FAILED

    captured = capsys.readouterr()
    assert captured.out == "Gmail: no accounts signed in.\n"
    assert "Run `back-office gmail-login --account <label>` to sign in" in captured.err
    assert (tmp_path / "out" / "steps.jsonl").read_text().count("\n") == 1


def test_cli_gmail_login_without_a_client_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = str(write_config(tmp_path))
    assert main(["gmail-login", "--account", "personal", "--config", config]) == EXIT_FAILED
    assert "No OAuth client file" in capsys.readouterr().err
    assert (tmp_path / "secrets").is_dir()


def test_cli_gmail_login_requires_an_account(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["gmail-login"])
    assert exit_info.value.code == EXIT_USAGE
    assert "--account" in capsys.readouterr().err


def test_cli_gmail_with_a_bad_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["gmail-status", "--config", str(tmp_path / "nope.toml")]) == EXIT_USAGE
    assert "error: cannot read config" in capsys.readouterr().err
