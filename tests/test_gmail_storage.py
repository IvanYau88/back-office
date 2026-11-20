"""The secrets directory: owner-only, gitignored, untracked, and atomic token writes."""

import os
import stat
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from back_office.config import GmailConfig
from back_office.gmail.errors import (
    AccountLabelError,
    ClientFileError,
    InsecureStorageError,
    ScopeError,
    StorageError,
    TokenCorruptError,
    TokenMissingError,
)
from back_office.gmail.policy import GMAIL_READONLY_SCOPE
from back_office.gmail.secret import Secret
from back_office.gmail.storage import SecretsStore, StoredToken, check_label
from tests.fakes import make_gmail_config
from tests.gmail_fakes import (
    ACCOUNT,
    CLIENT_ID,
    CLIENT_SECRET,
    EMAIL,
    REFRESH_TOKEN,
    token_path,
    write_client,
    write_token,
)

TOKEN = StoredToken(
    ACCOUNT,
    EMAIL,
    Secret(REFRESH_TOKEN),
    frozenset({GMAIL_READONLY_SCOPE}),
    datetime(2026, 11, 20, tzinfo=UTC),
)


def store_for(gmail: GmailConfig) -> SecretsStore:
    return SecretsStore(gmail.secrets_dir)


@pytest.fixture
def gmail(tmp_path: Path) -> GmailConfig:
    return make_gmail_config(tmp_path)


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    return path


def test_check_creates_the_directory_owner_only(gmail: GmailConfig) -> None:
    old = os.umask(0o000)  # even a wide-open umask must not widen it
    try:
        store_for(gmail).check()
    finally:
        os.umask(old)
    assert stat.S_IMODE(gmail.secrets_dir.stat().st_mode) == 0o700


def test_check_refuses_a_directory_others_can_read(gmail: GmailConfig) -> None:
    gmail.secrets_dir.mkdir(mode=0o755)
    gmail.secrets_dir.chmod(0o755)
    with pytest.raises(InsecureStorageError, match="chmod 700"):
        store_for(gmail).check()


def test_check_refuses_a_symlinked_directory(gmail: GmailConfig, tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    gmail.secrets_dir.symlink_to(real)
    with pytest.raises(InsecureStorageError, match="not a link"):
        store_for(gmail).check()


def test_check_refuses_a_directory_git_does_not_ignore(repo: Path) -> None:
    gmail = make_gmail_config(repo)
    with pytest.raises(InsecureStorageError, match="not gitignored"):
        store_for(gmail).check()
    assert not gmail.secrets_dir.exists()  # refused before anything was created


def test_check_refuses_a_directory_git_tracks(repo: Path) -> None:
    gmail = make_gmail_config(repo)
    write_client(gmail)
    git(repo, "add", "secrets")
    (repo / ".gitignore").write_text("secrets/\n")  # ignoring it later does not untrack it
    with pytest.raises(InsecureStorageError, match="tracked by git"):
        store_for(gmail).check()


def test_check_reports_a_git_that_does_not_answer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hang(command: list[str], **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(StorageError, match=r"could not ask git .* \(TimeoutExpired\)"):
        SecretsStore(repo / "secrets").check()


def test_check_accepts_an_ignored_untracked_directory(repo: Path) -> None:
    (repo / ".gitignore").write_text("secrets/\n")
    gmail = make_gmail_config(repo)
    store_for(gmail).check()
    assert gmail.secrets_dir.is_dir()


def test_the_repo_gitignore_covers_the_shipped_secrets_dir() -> None:
    root = Path(__file__).resolve().parent.parent
    for name in ("gmail-client.json", "gmail-token-personal.json", "gmail-token-work.json"):
        result = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", f"secrets/{name}"], check=False
        )
        assert result.returncode == 0, name


def test_save_token_writes_mode_0600_atomically(gmail: GmailConfig) -> None:
    store = store_for(gmail)
    store.check()
    old = os.umask(0o000)
    try:
        store.save_token(TOKEN)
    finally:
        os.umask(old)
    assert stat.S_IMODE(token_path(gmail).stat().st_mode) == 0o600
    assert store.load_token(ACCOUNT) == TOKEN
    assert store.accounts() == [ACCOUNT]
    assert sorted(p.name for p in gmail.secrets_dir.iterdir()) == ["gmail-token-personal.json"]


def test_save_token_replaces_and_leaves_no_temp_file_on_failure(
    gmail: GmailConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_for(gmail)
    store.check()
    store.save_token(TOKEN)
    before = token_path(gmail).read_text()

    def boom(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(StorageError, match="Could not save the sign-in"):
        store.save_token(TOKEN)
    assert token_path(gmail).read_text() == before
    assert sorted(p.name for p in gmail.secrets_dir.iterdir()) == ["gmail-token-personal.json"]


def test_load_token_missing(gmail: GmailConfig) -> None:
    with pytest.raises(TokenMissingError, match="not signed in") as error:
        store_for(gmail).load_token(ACCOUNT)
    assert error.value.account == ACCOUNT
    assert "--account personal` to sign in." in str(error.value)


@pytest.mark.parametrize(
    "issued_at", ["yesterday", "2026-11-20T12:00:00", ""], ids=["text", "naive", "empty"]
)
def test_load_token_with_a_bad_timestamp_is_corrupt(gmail: GmailConfig, issued_at: str) -> None:
    path = write_token(gmail)
    path.write_text(path.read_text().replace("2026-11-20T12:00:00+00:00", issued_at))
    with pytest.raises(TokenCorruptError):
        store_for(gmail).load_token(ACCOUNT)


def test_load_token_too_large_is_corrupt(gmail: GmailConfig) -> None:
    write_token(gmail, refresh_token="x" * 70_000)
    with pytest.raises(TokenCorruptError):
        store_for(gmail).load_token(ACCOUNT)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o666])
def test_load_token_refuses_a_permissive_file(gmail: GmailConfig, mode: int) -> None:
    write_token(gmail).chmod(mode)
    with pytest.raises(InsecureStorageError, match="chmod 600"):
        store_for(gmail).load_token(ACCOUNT)


def test_load_token_refuses_a_symlink(gmail: GmailConfig, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("{}")
    elsewhere.chmod(0o600)
    gmail.secrets_dir.mkdir(mode=0o700)
    token_path(gmail).symlink_to(elsewhere)
    with pytest.raises(InsecureStorageError, match="not a link"):
        store_for(gmail).load_token(ACCOUNT)


def test_load_client_reads_a_desktop_client(gmail: GmailConfig) -> None:
    write_client(gmail)
    client = store_for(gmail).load_client()
    assert client.client_id == CLIENT_ID
    assert client.client_secret.reveal() == CLIENT_SECRET


def test_load_client_refuses_a_permissive_file(gmail: GmailConfig) -> None:
    write_client(gmail).chmod(0o644)
    with pytest.raises(InsecureStorageError, match="chmod 600"):
        store_for(gmail).load_client()


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ("not json", "not valid JSON"),
        ('{"web": {"client_id": "x", "client_secret": "y"}}', "Desktop app"),
        ('{"installed": {"client_secret": "y"}}', "no client_id"),
        ('{"installed": {"client_id": "x"}}', "no client_secret"),
    ],
)
def test_load_client_rejects_bad_files(gmail: GmailConfig, content: str, match: str) -> None:
    write_client(gmail, content)
    with pytest.raises(ClientFileError, match=match):
        store_for(gmail).load_client()


def test_stored_token_requires_the_readonly_scope() -> None:
    with pytest.raises(ScopeError):
        replace(TOKEN, scopes=frozenset({"https://mail.google.com/"}))
    with pytest.raises(ValueError, match="timezone"):
        replace(TOKEN, issued_at=datetime(2026, 11, 20))
    with pytest.raises(AccountLabelError):
        replace(TOKEN, account="../x")
    with pytest.raises(ValueError, match="email"):
        replace(TOKEN, email=" ")


def test_accounts_lists_only_valid_token_files(gmail: GmailConfig) -> None:
    write_token(gmail)
    write_token(gmail, account="work")
    for stray in ("gmail-token-Bad!.json", "gmail-token-.json", ".token-x.tmp", "notes.json"):
        (gmail.secrets_dir / stray).write_text("{}")
    assert store_for(gmail).accounts() == ["personal", "work"]


@pytest.mark.parametrize("label", ["personal", "work", "a", "home-2", "x_y", "a" * 32])
def test_good_labels(label: str) -> None:
    assert check_label(label) == label


@pytest.mark.parametrize(
    "label", ["", "../x", "..", ".", "a/b", "a\\b", "A", "-a", "_a", "a" * 33, "a.b", "a\n", "é"]
)
def test_labels_that_could_escape_or_confuse_are_refused(gmail: GmailConfig, label: str) -> None:
    with pytest.raises(AccountLabelError, match="is not allowed"):
        check_label(label)
    with pytest.raises(AccountLabelError):
        store_for(gmail).token_path(label)
