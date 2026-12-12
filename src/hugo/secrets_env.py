"""Read secrets from `.env`, next to `hugo.toml`. Values become `Secret` as soon as they are read.

The file is plain `KEY=value` lines; blank lines and lines starting with `#` are ignored, and a
value may be wrapped in single or double quotes. Nothing here prints or logs a value.
"""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from hugo.secret import Secret

YAHOO_ADDRESS = "YAHOO_ADDRESS"
YAHOO_APP_PASSWORD = "YAHOO_APP_PASSWORD"


class SecretsError(Exception):
    """`.env` is missing, malformed, unsafe, or lacks a value. The message never holds a value."""


@dataclass(frozen=True)
class YahooAccount:
    address: str  # an email address is not a secret, but it is personal: never log it
    app_password: Secret


def read_env(path: Path) -> dict[str, Secret]:
    try:
        mode = path.stat().st_mode
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SecretsError(f"cannot read {path}: {exc.strerror or type(exc).__name__}") from exc
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SecretsError(f"{path} must be readable by its owner only: run chmod 600 {path}")
    values: dict[str, Secret] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key.isidentifier():
            raise SecretsError(f"{path} line {number} is not KEY=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value:
            values[key] = Secret(value)
    return values


def yahoo_account(path: Path) -> YahooAccount:
    values = read_env(path)
    missing = [key for key in (YAHOO_ADDRESS, YAHOO_APP_PASSWORD) if key not in values]
    if missing:
        raise SecretsError(f"{path} is missing {', '.join(missing)} (see .env.example)")
    address = values[YAHOO_ADDRESS].reveal().strip().lower()
    if "@" not in address or " " in address:
        raise SecretsError(f"{YAHOO_ADDRESS} in {path} is not an email address")
    return YahooAccount(address=address, app_password=values[YAHOO_APP_PASSWORD])
