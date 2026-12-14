"""`hugo setup`: the first-run setup, in a terminal only.

It asks for the owner's name, then the Yahoo address and app password, and:

1. writes them to `.env`, readable by its owner only, keeping every other line of the file and
   replacing saved values only after asking;
2. creates `data/state.db` and `MEMORY.md`, as `hugo brain init` does, and saves the owner's
   profile there: the name and the address read back from `.env`;
3. logs in read-only, as `hugo mail folders` does, to prove the login works;
4. prints what it saved, never the password.

The password is read with `getpass`, so it is never echoed, never in argv or the shell
history, and it travels as a `Secret` until it is written to `.env`. Without a terminal,
`getpass` would fall back to reading a visible line, so setup refuses to run without one.
`hugo setup --show` prints the profile and asks nothing.

Two options let it run with no questions at all, for example over a remote session that
cannot answer prompts: `--name NAME` sets the name without asking, and `--keep-env` keeps
`.env` exactly as it is and only checks its login. With both, no terminal is needed. There is
never an option for the password, so it never reaches argv or the shell history.
"""

import getpass
import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TextIO

from hugo.brain.db import BrainError
from hugo.brain.mirror import mirror_after_runs, write_mirror
from hugo.brain.store import (
    OWNER_FALLBACK,
    Brain,
    OwnerProfile,
    check_mail_address,
    check_owner_name,
)
from hugo.config import AppConfig
from hugo.mail.imap import MailError, connect
from hugo.secret import Secret
from hugo.secrets_env import (
    YAHOO_ADDRESS,
    YAHOO_APP_PASSWORD,
    SecretsError,
    YahooAccount,
    read_env,
    yahoo_account,
)

SETUP_SKILL = "setup"
TRIES = 3
MAX_PASSWORD = 200


class SetupError(Exception):
    """Setup cannot run here, or an answer was refused. The message never holds a password."""


class Terminal(Protocol):
    @property
    def interactive(self) -> bool: ...

    def ask(self, prompt: str) -> str: ...

    def ask_secret(self, prompt: str) -> str: ...


class ConsoleTerminal:
    """The real terminal: `input` for answers, `getpass` for the password."""

    @property
    def interactive(self) -> bool:
        return sys.stdin.isatty() and sys.stdout.isatty()

    def ask(self, prompt: str) -> str:
        return input(prompt)

    def ask_secret(self, prompt: str) -> str:
        return getpass.getpass(prompt)


def run_setup(
    config: AppConfig,
    out: TextIO,
    terminal: Terminal,
    *,
    name: str | None = None,
    keep_env: bool = False,
) -> int:
    """Set up this install. `name` sets the owner's name without asking, and `keep_env` keeps
    `.env` as it is without asking; with both, nothing is asked."""
    if name is not None:
        name = _checked(check_owner_name, name)
    if not (name is not None and keep_env) and not terminal.interactive:
        raise SetupError(
            "hugo setup asks questions, so without --name and --keep-env it only runs in a "
            "terminal: run `uv run hugo setup` yourself"
        )
    try:
        return _setup(config, out, terminal, name=name, keep_env=keep_env)
    except EOFError, KeyboardInterrupt:
        print("", file=out)
        raise SetupError("setup stopped before it finished; run it again to finish") from None


def show_profile(config: AppConfig, out: TextIO) -> int:
    brain = Brain.open(config.paths.state_db)
    try:
        profile = brain.owner()
    finally:
        brain.close()
    _print_profile(profile, out)
    return 0


def _setup(
    config: AppConfig, out: TextIO, terminal: Terminal, *, name: str | None, keep_env: bool
) -> int:
    print("Hugo setup. Nothing you type here leaves this machine.", file=out)
    if keep_env:
        account = _kept_account(config.paths.env_file)
    brain = Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )
    try:
        current = brain.owner()
        if name is None:
            name = _ask_name(terminal, current.display_name)
        if keep_env:
            print(f"Keeping the login saved in {config.paths.env_file}.", file=out)
        else:
            account = _account(config.paths.env_file, terminal, out)
        with brain.run(SETUP_SKILL, dry_run=False) as run:
            brain.set_owner(run, display_name=name, mail_address=account.address)
        write_mirror(brain, config.paths.memory_mirror)
        profile = brain.owner()
    finally:
        brain.close()
    print("", file=out)
    print(f"brain ready   {config.paths.state_db}", file=out)
    print(f"memory mirror {config.paths.memory_mirror}", file=out)
    _print_profile(profile, out)
    print(
        f"app password  saved in {config.paths.env_file}, readable by you only, not shown", file=out
    )
    return _check_login(config, account, out)


def _ask_name(terminal: Terminal, current: str | None) -> str | None:
    hint = f" [{current}]" if current else f" (leave blank and Hugo says {OWNER_FALLBACK!r})"
    return _ask(
        terminal,
        f"Your name, as Hugo should call you{hint}: ",
        lambda answer: current if not answer.strip() else check_owner_name(answer),
    )


def _account(env: Path, terminal: Terminal, out: TextIO) -> YahooAccount:
    """The Yahoo account in `env`, after asking for a new one when there is none or the owner
    wants to replace it."""
    saved = _saved_account(env)
    if saved is not None:
        print(f"{env} already holds a Yahoo login for {saved.address}.", file=out)
        answer = terminal.ask("Replace the saved address and app password? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print(f"Keeping the login saved in {env}.", file=out)
            return saved
    default = saved.address if saved is not None else None
    hint = f" [{default}]" if default else ""
    address = _ask(
        terminal,
        f"Yahoo address{hint}: ",
        lambda answer: default if not answer.strip() and default else check_mail_address(answer),
    )
    print(
        "The app password comes from Yahoo: Account Security, Generate app password. "
        "It is not your normal Yahoo password.",
        file=out,
    )
    password = _ask_password(terminal)
    assert address is not None
    write_env(env, address, password)
    return yahoo_account(env)


def _kept_account(env: Path) -> YahooAccount:
    """The login `--keep-env` keeps, checked before anything is saved."""
    saved = _saved_account(env)
    if saved is None:
        raise SetupError(
            f"--keep-env needs a Yahoo login in {env}, and there is none: "
            "run `uv run hugo setup` in a terminal to save one"
        )
    return saved


def _checked[T](check: Callable[[str], T], answer: str) -> T:
    try:
        return check(answer)
    except BrainError as exc:
        raise SetupError(str(exc)) from None


def _saved_account(env: Path) -> YahooAccount | None:
    if not env.exists():
        return None
    values = read_env(env)
    if YAHOO_ADDRESS not in values or YAHOO_APP_PASSWORD not in values:
        return None
    return yahoo_account(env)


def _ask_password(terminal: Terminal) -> Secret:
    for _ in range(TRIES):
        value = terminal.ask_secret("Yahoo app password (not shown): ").strip()
        problem = _password_problem(value)
        if problem is None:
            return Secret(value)
        terminal.ask(f"{problem}. Press Enter to try again. ")
    raise SetupError("no usable app password was given, so nothing was saved")


def _password_problem(value: str) -> str | None:
    if not value:
        return "The app password is empty"
    if len(value) > MAX_PASSWORD or any(not char.isprintable() for char in value):
        return "That does not look like an app password"
    return None


def _ask[T](terminal: Terminal, prompt: str, parse: Callable[[str], T]) -> T:
    """Ask until `parse` accepts the answer, at most `TRIES` times."""
    for attempt in range(1, TRIES + 1):
        try:
            return parse(terminal.ask(prompt))
        except BrainError as exc:
            if attempt == TRIES:
                raise SetupError(f"{exc}; nothing more was saved") from None
            terminal.ask(f"{exc}. Press Enter to try again. ")
    raise AssertionError("unreachable")


def write_env(env: Path, address: str, password: Secret) -> None:
    """Save the Yahoo login in `env`, readable by its owner only, keeping every other line.

    The new file is written beside the old one and swapped in, so a reader never sees half a
    file. It is read back to prove both values survive the `.env` format.
    """
    keep: list[str] = []
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key = line.partition("=")[0].strip()
            if key not in (YAHOO_ADDRESS, YAHOO_APP_PASSWORD):
                keep.append(line)
    lines = [*keep, f"{YAHOO_ADDRESS}={address}", f"{YAHOO_APP_PASSWORD}={_quoted(password)}"]
    temp = env.with_name(f"{env.name}.tmp-{secrets.token_hex(4)}")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("\n".join(lines) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, env)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    saved = read_env(env)
    if saved.get(YAHOO_APP_PASSWORD) != password or saved.get(YAHOO_ADDRESS) != Secret(address):
        raise SecretsError(f"{env} did not read back as written: check it by hand")


def _quoted(password: Secret) -> str:
    """The password as `.env` must hold it: wrapped in quotes when it starts and ends with the
    same quote, which `read_env` would otherwise strip."""
    value = password.reveal()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        other = "'" if value[0] == '"' else '"'
        return f"{other}{value}{other}"
    return value


def _check_login(config: AppConfig, account: YahooAccount, out: TextIO) -> int:
    try:
        mail = connect(account, host=config.mail.host, live=False, timeout=config.mail.timeout_s)
        try:
            boxes = mail.mailboxes()
        finally:
            mail.close()
    except MailError as exc:
        print(f"login         failed: {exc}", file=out)
        print("Run `uv run hugo setup` again and replace the app password.", file=out)
        return 1
    found = ", ".join(
        f"{role} {box.name}"
        for role, box in (
            ("inbox", boxes.inbox),
            ("spam", boxes.junk),
            ("sent", boxes.sent),
            ("archive", boxes.archive),
        )
        if box is not None
    )
    print(f"login         ok, read-only: {found}", file=out)
    return 0


def _print_profile(profile: OwnerProfile, out: TextIO) -> None:
    name = profile.display_name or f"not set, so Hugo says {OWNER_FALLBACK!r}"
    print(f"owner name    {name}", file=out)
    print(f"mail address  {profile.mail_address or 'not set'}", file=out)
    print(f"saved         {profile.updated_at or 'never: run `uv run hugo setup`'}", file=out)
