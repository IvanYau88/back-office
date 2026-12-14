from pathlib import Path

import pytest

from hugo.secrets_env import SecretsError, read_env, yahoo_account

PASSWORD = "abcd efgh ijkl mnop"


def env_file(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / ".env"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_the_yahoo_account_is_read_and_the_password_stays_secret(tmp_path: Path) -> None:
    path = env_file(
        tmp_path,
        f"# comment\n\nYAHOO_ADDRESS= Owner@Yahoo.example \nYAHOO_APP_PASSWORD='{PASSWORD}'\n",
    )
    account = yahoo_account(path)
    assert account.address == "owner@yahoo.example"
    assert account.app_password.reveal() == PASSWORD
    assert PASSWORD not in repr(account)
    assert PASSWORD not in str(account)


def test_a_file_others_can_read_is_refused(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"YAHOO_APP_PASSWORD={PASSWORD}\n", mode=0o644)
    with pytest.raises(SecretsError, match="chmod 600") as caught:
        read_env(path)
    assert PASSWORD not in str(caught.value)


def test_missing_values_are_named_without_any_value(tmp_path: Path) -> None:
    path = env_file(tmp_path, "YAHOO_ADDRESS=owner@yahoo.example\nYAHOO_APP_PASSWORD=\n")
    with pytest.raises(SecretsError, match="missing YAHOO_APP_PASSWORD"):
        yahoo_account(path)


def test_a_malformed_line_is_refused_without_quoting_it(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"YAHOO_ADDRESS=owner@yahoo.example\n{PASSWORD}\n")
    with pytest.raises(SecretsError, match="line 2 is not KEY=value") as caught:
        read_env(path)
    assert PASSWORD not in str(caught.value)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match="cannot read"):
        read_env(tmp_path / ".env")


def test_an_address_must_look_like_one(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"YAHOO_ADDRESS=owner\nYAHOO_APP_PASSWORD={PASSWORD}\n")
    with pytest.raises(SecretsError, match="not an email address"):
        yahoo_account(path)
