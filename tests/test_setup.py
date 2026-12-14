"""`hugo setup`: the first run, with a fake terminal and `FakeImap`, never a real login."""

import io
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.cli import main
from hugo.config import AppConfig, load_config
from hugo.mail.imap import MailClient, MailError
from hugo.secrets_env import YahooAccount
from hugo.setup import SetupError, run_setup, show_profile
from tests.mail_fakes import FakeImap
from tests.test_cli import CONFIG

# Made up per run, so no fixed value looks like a real credential.
PASSWORD = secrets.token_hex(8)


@dataclass
class FakeTerminal:
    answers: list[str]
    passwords: list[str] = field(default_factory=list)
    interactive: bool = True
    prompts: list[str] = field(default_factory=list)

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def ask_secret(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.passwords:
            raise EOFError
        return self.passwords.pop(0)


@dataclass
class Logins:
    accounts: list[YahooAccount] = field(default_factory=list)
    fail: bool = False


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG)
    return load_config(path)


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch) -> Logins:
    seen = Logins()

    def fake_connect(account: YahooAccount, *, host: str, live: bool, timeout: float) -> MailClient:
        assert not live, "setup only checks the login read-only"
        if seen.fail:
            raise MailError("the server refused the login")
        seen.accounts.append(account)
        imap = FakeImap()
        imap.add("INBOX", b"", sender="a@b.example")
        return MailClient(imap, live=False)

    monkeypatch.setattr("hugo.setup.connect", fake_connect)
    return seen


def setup(config: AppConfig, terminal: FakeTerminal) -> tuple[int, str]:
    out = io.StringIO()
    code = run_setup(config, out, terminal)
    return code, out.getvalue()


def profile(config: AppConfig) -> tuple[str | None, str | None]:
    brain = Brain.open(config.paths.state_db)
    try:
        owner = brain.owner()
    finally:
        brain.close()
    return owner.display_name, owner.mail_address


def test_first_run_saves_the_login_and_the_profile(config: AppConfig, logins: Logins) -> None:
    terminal = FakeTerminal(["Sam", "Sam@Yahoo.example"], [PASSWORD])
    code, out = setup(config, terminal)
    assert code == 0
    env = config.paths.env_file
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert env.read_text() == f"YAHOO_ADDRESS=sam@yahoo.example\nYAHOO_APP_PASSWORD={PASSWORD}\n"
    assert profile(config) == ("Sam", "sam@yahoo.example")
    assert logins.accounts[0].app_password.reveal() == PASSWORD
    assert "owner name    Sam" in out
    assert "mail address  sam@yahoo.example" in out
    assert "login         ok, read-only: inbox INBOX" in out
    assert config.paths.memory_mirror.is_file()
    assert [p for p in config.paths.env_file.parent.iterdir() if ".tmp-" in p.name] == []


def test_the_password_is_never_printed_logged_or_stored_in_the_brain(
    config: AppConfig, logins: Logins
) -> None:
    code, out = setup(config, FakeTerminal(["Sam", "sam@yahoo.example"], [PASSWORD]))
    assert code == 0
    assert PASSWORD not in out
    assert PASSWORD.encode() not in config.paths.state_db.read_bytes()
    assert PASSWORD not in config.paths.memory_mirror.read_text()
    brain = Brain.open(config.paths.state_db)
    try:
        rows = brain.conn.execute("SELECT data FROM raw_log").fetchall()
    finally:
        brain.close()
    logged = " ".join(row["data"] for row in rows)
    assert PASSWORD not in logged
    assert "sam@yahoo.example" not in logged


def test_setup_refuses_to_run_without_a_terminal(config: AppConfig, logins: Logins) -> None:
    with pytest.raises(SetupError, match="only runs in a terminal"):
        setup(config, FakeTerminal(["Sam"], [PASSWORD], interactive=False))
    assert not config.paths.env_file.exists()


def test_a_saved_login_is_kept_unless_the_owner_says_to_replace_it(
    config: AppConfig, logins: Logins
) -> None:
    env = config.paths.env_file
    env.write_text("# my notes\nOTHER=1\nYAHOO_ADDRESS=old@yahoo.example\nYAHOO_APP_PASSWORD=old\n")
    env.chmod(0o600)
    before = env.read_text()
    code, out = setup(config, FakeTerminal(["Sam", "n"]))
    assert code == 0
    assert env.read_text() == before
    assert profile(config) == ("Sam", "old@yahoo.example")
    assert "Keeping the login" in out

    code, _ = setup(
        config,
        FakeTerminal(
            [
                "",
                "yes",
                "",
            ],
            ["new-password"],
        ),
    )
    assert code == 0
    assert env.read_text() == (
        "# my notes\nOTHER=1\nYAHOO_ADDRESS=old@yahoo.example\nYAHOO_APP_PASSWORD=new-password\n"
    )
    assert profile(config) == ("Sam", "old@yahoo.example")  # Enter keeps the name and address
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_hugo_works_with_no_name_and_says_the_owner(config: AppConfig, logins: Logins) -> None:
    code, out = setup(config, FakeTerminal(["", "sam@yahoo.example"], [PASSWORD]))
    assert code == 0
    assert profile(config) == (None, "sam@yahoo.example")
    assert "owner name    not set, so Hugo says 'the owner'" in out


def test_a_bad_answer_is_asked_again(config: AppConfig, logins: Logins) -> None:
    terminal = FakeTerminal(
        ["Sam\N{ZERO WIDTH SPACE}", "", "Sam", "not-an-address", "", "sam@yahoo.example", ""],
        ["", PASSWORD],
    )
    code, _ = setup(config, terminal)
    assert code == 0
    assert profile(config) == ("Sam", "sam@yahoo.example")
    assert any("app password is empty" in prompt for prompt in terminal.prompts)


def test_a_password_that_looks_like_quotes_survives_the_env_format(
    config: AppConfig, logins: Logins
) -> None:
    code, _ = setup(config, FakeTerminal(["Sam", "sam@yahoo.example"], ["'quoted'"]))
    assert code == 0
    assert logins.accounts[0].app_password.reveal() == "'quoted'"


def test_a_failed_login_says_so_and_keeps_what_was_saved(config: AppConfig, logins: Logins) -> None:
    logins.fail = True
    code, out = setup(config, FakeTerminal(["Sam", "sam@yahoo.example"], [PASSWORD]))
    assert code == 1
    assert "login         failed: the server refused the login" in out
    assert profile(config) == ("Sam", "sam@yahoo.example")


def test_stopping_part_way_saves_nothing_more(config: AppConfig, logins: Logins) -> None:
    with pytest.raises(SetupError, match="stopped before it finished"):
        setup(config, FakeTerminal(["Sam", "sam@yahoo.example"]))
    assert not config.paths.env_file.exists()
    assert profile(config) == (None, None)


def test_show_prints_the_profile_and_asks_nothing(config: AppConfig, logins: Logins) -> None:
    out = io.StringIO()
    show_profile(config, out)
    assert "owner name    not set, so Hugo says 'the owner'" in out.getvalue()
    setup(config, FakeTerminal(["Sam", "sam@yahoo.example"], [PASSWORD]))
    out = io.StringIO()
    assert (
        main(
            ["--config", str(config.paths.env_file.parent / "hugo.toml"), "setup", "--show"],
            out=out,
        )
        == 0
    )
    assert "owner name    Sam" in out.getvalue()
    assert PASSWORD not in out.getvalue()


def test_the_cli_refuses_setup_without_a_terminal(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    # Under pytest, stdin is not a terminal, so the real console refuses before asking.
    code = main(["--config", str(config.paths.env_file.parent / "hugo.toml"), "setup"])
    assert code == 1
    assert "only runs in a terminal" in capsys.readouterr().err
