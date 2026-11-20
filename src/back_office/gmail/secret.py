"""A wrapper that keeps secret strings out of output, logs, and exception text."""

from typing import Final, NoReturn

REDACTED: Final = "<redacted>"


class Secret:
    """Holds a token, client secret, authorization code, or PKCE verifier.

    `str`, `repr`, and `format` all print a placeholder. The value is only reachable through
    `reveal`, which the code calls exactly where a request body or the token file is built.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("a secret must be a non-empty string")
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"Secret({REDACTED})"

    def __str__(self) -> str:
        return REDACTED

    def __format__(self, spec: str) -> str:
        return REDACTED

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)

    def __reduce__(self) -> NoReturn:
        raise TypeError("secrets cannot be pickled")
