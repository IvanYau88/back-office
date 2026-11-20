"""Typed errors for Gmail sign-in. Every message is safe to print: none holds a secret."""

LOGIN_COMMAND = "back-office gmail-login"


class GmailAuthError(Exception):
    """Base class. `str(error)` is a plain message meant for the captain."""


class SignInRequiredError(GmailAuthError):
    """There is no usable sign-in for one account. The fix is to run the sign-in again.

    `account` is the captain's label for the mailbox. Code deep in the OAuth flow does not know
    it, so the caller that does may set it later; the message then names that account.
    """

    next_step = "to sign in again"

    def __init__(self, reason: str, account: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.account = account

    def __str__(self) -> str:
        command = f"{LOGIN_COMMAND} --account {self.account or '<label>'}"
        prefix = f"Gmail account '{self.account}': " if self.account else ""
        return f"{prefix}{self.reason} Run `{command}` {self.next_step}."


class TokenMissingError(SignInRequiredError):
    """No token file exists for the account yet."""

    next_step = "to sign in"


class TokenCorruptError(SignInRequiredError):
    """The token file exists but cannot be read as a sign-in."""


class TokenRevokedError(SignInRequiredError):
    """Google refused the sign-in: it expired, was revoked, or the password changed."""


class ScopeError(SignInRequiredError):
    """A token carries a scope other than exactly gmail.readonly."""


class AccountMismatchError(SignInRequiredError):
    """A token opens a different mailbox than the one recorded for its label."""


class LoginError(GmailAuthError):
    """The browser sign-in did not complete: declined, timed out, or refused."""


class StorageError(GmailAuthError):
    """The secrets directory could not be checked, read, or written."""


class InsecureStorageError(GmailAuthError):
    """The secrets directory or a file in it is unsafe: tracked by git or too permissive."""


class ClientFileError(GmailAuthError):
    """The OAuth client file from Google Cloud is missing or not a Desktop app client."""


class AccountLabelError(GmailAuthError):
    """An account label is not a short, plain name."""


class NetworkPolicyError(GmailAuthError):
    """Code tried to contact a host outside the allow-list."""


class GoogleApiError(GmailAuthError):
    """Google could not be reached or answered with an unexpected error."""
