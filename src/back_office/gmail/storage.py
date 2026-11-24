"""The secrets directory: one OAuth client file shared by every account, one token per account.

Each mailbox is addressed by a short label the captain picks, such as `personal`. Its token is
`gmail-token-<label>.json` and records the address it was verified to open. Before anything is
read or written, `SecretsStore.check` refuses to go on when the directory is tracked by git, is
not gitignored, or is readable by anyone but the owner.

A label is a display name the captain picks. It decides nothing about what may be sent to the
cloud backend: the switch matches the address Google proves when `connect` opens the mailbox.
So that a label still means one mailbox to the captain, this module keeps the pairing tidy:

- A `StoredToken` can be made only here, by `SecretsStore.record_sign_in` or by reading a token
  file back, so no caller can build one, or copy one with `dataclasses.replace`, under another
  label.
- `record_sign_in` is the one place that keeps the pairing one to one in a secrets directory:
  a label keeps the address it was first signed in as, and an address signed in under one
  label is refused under any other.
- `connect` then proves, every time, that the token opens the address recorded with its label.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import InitVar, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TypeGuard

from back_office.decide.source import canonical_address, same_address
from back_office.gmail.errors import (
    LOGIN_COMMAND,
    AccountLabelError,
    ClientFileError,
    GmailAuthError,
    InsecureStorageError,
    LoginError,
    SignInRequiredError,
    StorageError,
    TokenCorruptError,
    TokenMissingError,
)
from back_office.gmail.policy import require_readonly_scope
from back_office.gmail.secret import Secret

CLIENT_FILE_NAME = "gmail-client.json"
TOKEN_FORMAT_VERSION = 1
TOKEN_PREFIX = "gmail-token-"
TOKEN_SUFFIX = ".json"
MAX_SECRET_FILE_BYTES = 65_536
_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def check_label(label: str) -> str:
    """A label is 1 to 32 lowercase letters, digits, '-' or '_', so it can never leave the
    secrets directory or name another file."""
    if not isinstance(label, str) or not _LABEL.fullmatch(label):
        raise AccountLabelError(
            f"Account label {label!r} is not allowed. Use 1 to 32 lowercase letters, digits, "
            "'-' or '_', starting with a letter or digit, for example: personal"
        )
    return label


@dataclass(frozen=True)
class ClientInfo:
    """A Desktop app OAuth client downloaded from Google Cloud."""

    client_id: str
    client_secret: Secret


_TOKEN_MINT: Final = object()


@dataclass(frozen=True)
class StoredToken:
    """One account's sign-in. Construction fails unless the scope is exactly read-only.

    Only this module can make one (`SecretsStore.record_sign_in`, or reading a token file), so
    a label and an address are paired only as the captain signed them in. `dataclasses.replace`
    is refused too, because it would need the mint.
    """

    account: str  # the captain's label
    email: str  # the address the Gmail profile endpoint returned at sign-in
    refresh_token: Secret
    scopes: frozenset[str]
    issued_at: datetime  # when the captain signed in, UTC
    _mint: InitVar[object]

    def __post_init__(self, _mint: object) -> None:
        if _mint is not _TOKEN_MINT:
            raise TypeError(
                "only the secrets store makes a StoredToken, so a label is never paired with "
                "another account's sign-in"
            )
        check_label(self.account)
        require_readonly_scope(self.scopes)
        if not self.email or not self.email.strip():
            raise ValueError("email must not be empty")
        if self.issued_at.tzinfo is None:
            raise ValueError("issued_at must be timezone-aware")

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": TOKEN_FORMAT_VERSION,
                "account": self.account,
                "email": self.email,
                "scope": " ".join(sorted(self.scopes)),
                "issued_at": self.issued_at.astimezone(UTC).isoformat(timespec="seconds"),
                "refresh_token": self.refresh_token.reveal(),
            },
            indent=2,
        )


class SecretsStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.client_file = directory / CLIENT_FILE_NAME

    def token_path(self, account: str) -> Path:
        return self.directory / f"{TOKEN_PREFIX}{check_label(account)}{TOKEN_SUFFIX}"

    def check(self) -> None:
        """Create the directory owner-only if needed, then refuse unsafe setups."""
        _check_git(self.directory, (self.client_file, self.token_path("example")))
        try:
            if not self.directory.exists():
                self.directory.mkdir(mode=0o700, parents=True)
                self.directory.chmod(0o700)
            info = self.directory.lstat()
        except OSError as exc:
            raise StorageError(
                f"cannot create or read {self.directory} ({type(exc).__name__})"
            ) from None
        if not stat.S_ISDIR(info.st_mode):
            raise InsecureStorageError(f"{self.directory} must be a plain directory, not a link")
        if info.st_uid != os.getuid():
            raise InsecureStorageError(f"{self.directory} must be owned by the current user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise InsecureStorageError(
                f"{self.directory} is readable by other users. Run: chmod 700 {self.directory}"
            )

    def accounts(self) -> list[str]:
        """Labels of every account that has a token file, sorted."""
        labels = []
        for path in self.directory.glob(f"{TOKEN_PREFIX}*{TOKEN_SUFFIX}"):
            label = path.name.removeprefix(TOKEN_PREFIX).removesuffix(TOKEN_SUFFIX)
            if _LABEL.fullmatch(label):
                labels.append(label)
        return sorted(labels)

    def load_client(self) -> ClientInfo:
        if not self.client_file.exists():
            raise ClientFileError(
                f"No OAuth client file at {self.client_file}. Create a Desktop app client in "
                "Google Cloud, download its JSON, and save it there (see README, Gmail sign-in)."
            )
        data = _read_json(self.client_file)
        if data is None:
            raise ClientFileError(f"{self.client_file} is not valid JSON from Google Cloud.")
        installed = data.get("installed")
        if not isinstance(installed, dict):
            kind = ", ".join(sorted(data)) or "nothing"
            raise ClientFileError(
                f"{self.client_file} holds a {kind!r} client. back-office needs a client of "
                "type Desktop app, whose file has an 'installed' section."
            )
        client_id = installed.get("client_id")
        client_secret = installed.get("client_secret")
        if not isinstance(client_id, str) or not client_id:
            raise ClientFileError(f"{self.client_file} has no client_id.")
        if not isinstance(client_secret, str) or not client_secret:
            raise ClientFileError(f"{self.client_file} has no client_secret.")
        return ClientInfo(client_id, Secret(client_secret))

    def load_token(self, account: str) -> StoredToken:
        path = self.token_path(account)
        try:
            return _parse_token(path, account)
        except SignInRequiredError as exc:
            exc.account = account
            raise

    def record_sign_in(
        self,
        account: str,
        email: str,
        refresh_token: Secret,
        scopes: frozenset[str],
        issued_at: datetime,
    ) -> StoredToken:
        """Save a new sign-in for `account` and return it. Only that account's file is written.

        `email` is the address Gmail's profile endpoint returned for this very sign-in. This
        is the one place the one-label-one-address rule lives: a label keeps the address it was
        signed in as, and an address recorded here under another label is refused. The rule
        keeps labels clear for the captain. It is not what protects mail: the cloud switch
        matches the address `connect` proves, never the label.
        """
        token = StoredToken(account, email, refresh_token, scopes, issued_at, _mint=_TOKEN_MINT)
        try:
            canonical_address(email.strip())
        except ValueError:
            raise LoginError(
                f"{email!r} is not an ASCII email address that back-office can compare. "
                "Nothing was saved."
            ) from None
        try:
            previous = self.load_token(account).email
        except SignInRequiredError:
            previous = None  # missing or corrupt: a fresh sign-in replaces it
        if previous is not None and not same_address(previous, email):
            raise LoginError(
                f"You signed in as {email}, but account '{account}' is {previous}. "
                f"Nothing was saved. Sign in as {previous}, or delete "
                f"{self.token_path(account)} first to use the label for another mailbox."
            )
        for label in self.accounts():
            if label == account:
                continue
            try:
                other = self.load_token(label).email
            except GmailAuthError:
                continue  # an unreadable or unsafe token is not trusted; status reports it
            if same_address(other, email):
                raise LoginError(
                    f"{email} is already signed in as account '{label}'. Nothing was saved. "
                    f"Use `{LOGIN_COMMAND} --account {label}` to renew that sign-in."
                )
        self._save(token)
        return token

    def _save(self, token: StoredToken) -> None:
        """Write one account's token atomically, mode 0600. No other file is touched."""
        target = self.token_path(token.account)
        try:
            self._replace(target, token.to_json() + "\n")
        except OSError as exc:
            raise StorageError(
                f"Could not save the sign-in to {target} ({type(exc).__name__}). "
                "Fix the directory or free disk space, then sign in again."
            ) from None

    def _replace(self, target: Path, text: str) -> None:
        fd, temp = tempfile.mkstemp(dir=self.directory, prefix=".token-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def _parse_token(path: Path, account: str) -> StoredToken:
    if not path.exists() and not path.is_symlink():
        raise TokenMissingError("This account is not signed in yet.")
    data = _read_json(path)
    corrupt = TokenCorruptError(f"The token file {path} is unreadable.")
    if data is None or data.get("version") != TOKEN_FORMAT_VERSION:
        raise corrupt
    if data.get("account") != account:
        raise corrupt  # a token renamed or copied from another account's file
    email, refresh_token, scope, issued_at = (
        data.get(k) for k in ("email", "refresh_token", "scope", "issued_at")
    )
    if not (_text(email) and _text(refresh_token) and _text(scope) and _text(issued_at)):
        raise corrupt
    try:
        issued = datetime.fromisoformat(issued_at)
    except ValueError:
        raise corrupt from None
    if issued.tzinfo is None:
        raise corrupt
    return StoredToken(
        account, email, Secret(refresh_token), frozenset(scope.split()), issued, _mint=_TOKEN_MINT
    )


def _text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _read_json(path: Path) -> dict[str, Any] | None:
    """Read an owner-only regular file as a JSON object; None when it is not valid JSON."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise InsecureStorageError(
            f"cannot open {path} ({type(exc).__name__}); it must be a plain file, not a link"
        ) from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise InsecureStorageError(f"{path} must be a regular file")
        if info.st_uid != os.getuid():
            raise InsecureStorageError(f"{path} must be owned by the current user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise InsecureStorageError(f"{path} is readable by other users. Run: chmod 600 {path}")
        raw = handle.read(MAX_SECRET_FILE_BYTES + 1)
    if len(raw) > MAX_SECRET_FILE_BYTES:
        return None
    try:
        data = json.loads(raw)
    except UnicodeDecodeError, json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _check_git(directory: Path, files: tuple[Path, ...]) -> None:
    """Refuse a secrets directory that git tracks or does not ignore."""
    git = shutil.which("git")
    anchor = next((p for p in (directory, *directory.parents) if p.is_dir()), None)
    if git is None or anchor is None:
        return  # no git, so nothing can be committed by accident
    top = _git(git, anchor, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return  # not inside a git work tree
    root = Path(top.stdout.strip())
    tracked = _git(git, root, "ls-files", "--", str(directory))
    if tracked.returncode != 0 or tracked.stdout.strip():
        raise InsecureStorageError(
            f"{directory} is tracked by git. Untrack it with: git rm -r --cached {directory}"
        )
    for path in files:
        ignored = _git(git, root, "check-ignore", "-q", "--", str(path))
        if ignored.returncode != 0:
            raise InsecureStorageError(
                f"{path} is not gitignored. Add {directory.name}/ to .gitignore first."
            )


def _git(git: str, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [git, "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StorageError(
            f"could not ask git whether {cwd} is safe for secrets ({type(exc).__name__})"
        ) from None
