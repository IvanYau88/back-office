"""Load and validate the single config file."""

import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ConfigError(Exception):
    """The config file is missing, malformed, or unsafe."""


@dataclass(frozen=True)
class ModelConfig:
    name: str
    base_url: str
    num_ctx: int
    temperature: float
    think: bool
    connect_timeout_s: float
    request_timeout_s: float


@dataclass(frozen=True)
class Limits:
    """Loop limits. Fixed before the loop starts; nothing at run time can change them."""

    max_steps: int
    token_budget: int
    max_retries: int
    max_repeated_calls: int


@dataclass(frozen=True)
class PathsConfig:
    state_dir: Path
    log_path: Path


@dataclass(frozen=True)
class ReadTextFileConfig:
    root: Path
    max_file_bytes: int
    max_return_bytes: int


class GmailAppMode(StrEnum):
    """How the Google Cloud app is set up, which decides how long a sign-in lasts."""

    TESTING = "testing"  # External app in Testing status: sign-ins expire after 7 days
    PRODUCTION = "production"  # In production or Personal mode: no fixed expiry


@dataclass(frozen=True)
class GmailConfig:
    """Where the Gmail sign-ins live. Paths only: no secret value is ever in the config.

    Every account shares `client_file`; each account's token is `gmail-token-<label>.json`,
    in the same `secrets_dir`.
    """

    secrets_dir: Path
    client_file: Path
    app_mode: GmailAppMode
    login_timeout_s: float
    request_timeout_s: float


DEFAULT_LEAD_NAME = "Lead"
MAX_LEAD_NAME_CHARS = 40


@dataclass(frozen=True)
class LeadConfig:
    """How the lead agent is shown to the captain. Roles in code and logs stay "lead"."""

    display_name: str = DEFAULT_LEAD_NAME


@dataclass(frozen=True)
class AppConfig:
    model: ModelConfig
    limits: Limits
    paths: PathsConfig
    read_text_file: ReadTextFileConfig
    gmail: GmailConfig
    lead: LeadConfig = LeadConfig()


def load_config(path: Path) -> AppConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return parse_config(raw, base_dir=path.resolve().parent)


def parse_config(raw: dict[str, Any], *, base_dir: Path) -> AppConfig:
    unknown = set(raw) - {"model", "limits", "paths", "tools", "gmail", "lead"}
    if unknown:
        raise ConfigError(f"unknown top-level keys: {sorted(unknown)}")
    model = _section(raw, "model")
    limits = _section(raw, "limits")
    paths = _section(raw, "paths")
    tools = _section(raw, "tools")
    read_file = _section(tools, "read_text_file", where="tools")
    gmail = _section(raw, "gmail")
    if set(tools) - {"read_text_file"}:
        raise ConfigError(f"unknown tools config: {sorted(set(tools) - {'read_text_file'})}")

    return AppConfig(
        lead=_lead(raw),
        model=ModelConfig(
            name=_str(model, "name", "model"),
            base_url=_loopback_url(_str(model, "base_url", "model")),
            num_ctx=_pos_int(model, "num_ctx", "model"),
            temperature=_float(model, "temperature", "model", minimum=0.0),
            think=_bool(model, "think", "model"),
            connect_timeout_s=_float(model, "connect_timeout_s", "model", positive=True),
            request_timeout_s=_float(model, "request_timeout_s", "model", positive=True),
        ),
        limits=Limits(
            max_steps=_pos_int(limits, "max_steps", "limits"),
            token_budget=_pos_int(limits, "token_budget", "limits"),
            max_retries=_pos_int(limits, "max_retries", "limits", allow_zero=True),
            max_repeated_calls=_pos_int(limits, "max_repeated_calls", "limits", allow_zero=True),
        ),
        paths=PathsConfig(
            state_dir=_path(paths, "state_dir", "paths", base_dir),
            log_path=_path(paths, "log_path", "paths", base_dir),
        ),
        read_text_file=ReadTextFileConfig(
            root=_path(read_file, "root", "tools.read_text_file", base_dir),
            max_file_bytes=_pos_int(read_file, "max_file_bytes", "tools.read_text_file"),
            max_return_bytes=_pos_int(read_file, "max_return_bytes", "tools.read_text_file"),
        ),
        gmail=_gmail(gmail, base_dir),
    )


def _gmail(section: dict[str, Any], base_dir: Path) -> GmailConfig:
    secrets_dir = _path(section, "secrets_dir", "gmail", base_dir)
    mode = _str(section, "app_mode", "gmail")
    if mode not in set(GmailAppMode):
        raise ConfigError(f"[gmail] app_mode must be one of {[m.value for m in GmailAppMode]}")
    return GmailConfig(
        secrets_dir=secrets_dir,
        client_file=secrets_dir / _file_name(section, "client_file"),
        app_mode=GmailAppMode(mode),
        login_timeout_s=_float(section, "login_timeout_s", "gmail", positive=True),
        request_timeout_s=_float(section, "request_timeout_s", "gmail", positive=True),
    )


def _file_name(section: dict[str, Any], key: str) -> str:
    """A bare file name, so the client file and the tokens always share secrets_dir."""
    name = _str(section, key, "gmail")
    if Path(name).name != name or name in {".", ".."} or name.startswith("gmail-token-"):
        raise ConfigError(f"[gmail] {key} must be a file name inside secrets_dir, got {name!r}")
    return name


_KNOWN_KEYS: dict[str, frozenset[str]] = {
    "model": frozenset(
        {
            "name",
            "base_url",
            "num_ctx",
            "temperature",
            "think",
            "connect_timeout_s",
            "request_timeout_s",
        }
    ),
    "limits": frozenset({"max_steps", "token_budget", "max_retries", "max_repeated_calls"}),
    "paths": frozenset({"state_dir", "log_path"}),
    "tools.read_text_file": frozenset({"root", "max_file_bytes", "max_return_bytes"}),
    "gmail": frozenset(
        {
            "secrets_dir",
            "client_file",
            "app_mode",
            "login_timeout_s",
            "request_timeout_s",
        }
    ),
    "lead": frozenset({"display_name"}),
}


def _section(raw: dict[str, Any], key: str, where: str = "") -> dict[str, Any]:
    value = raw.get(key)
    label = f"{where}.{key}" if where else key
    if not isinstance(value, dict):
        raise ConfigError(f"missing section [{label}]")
    unknown = set(value) - _KNOWN_KEYS.get(label, frozenset(value))
    if unknown:
        raise ConfigError(f"unknown keys in [{label}]: {sorted(unknown)}")
    return value


def _lead(raw: dict[str, Any]) -> LeadConfig:
    """The optional [lead] table. A display name is for people, so it is checked as plain text."""
    if "lead" not in raw:
        return LeadConfig()
    name = _str(_section(raw, "lead"), "display_name", "lead").strip()
    if len(name) > MAX_LEAD_NAME_CHARS or not name.isprintable():
        raise ConfigError(
            f"[lead] display_name must be printable text, at most {MAX_LEAD_NAME_CHARS} characters"
        )
    return LeadConfig(display_name=name)


def _get(section: dict[str, Any], key: str, where: str) -> Any:
    if key not in section:
        raise ConfigError(f"missing [{where}] {key}")
    return section[key]


def _str(section: dict[str, Any], key: str, where: str) -> str:
    value = _get(section, key, where)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[{where}] {key} must be a non-empty string")
    return value


def _bool(section: dict[str, Any], key: str, where: str) -> bool:
    value = _get(section, key, where)
    if not isinstance(value, bool):
        raise ConfigError(f"[{where}] {key} must be true or false")
    return value


def _pos_int(section: dict[str, Any], key: str, where: str, *, allow_zero: bool = False) -> int:
    value = _get(section, key, where)
    floor = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < floor:
        raise ConfigError(f"[{where}] {key} must be an integer >= {floor}")
    return value


def _float(
    section: dict[str, Any],
    key: str,
    where: str,
    *,
    minimum: float = 0.0,
    positive: bool = False,
) -> float:
    value = _get(section, key, where)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"[{where}] {key} must be a number")
    number = float(value)
    if (positive and number <= 0) or number < minimum:
        raise ConfigError(f"[{where}] {key} is out of range")
    return number


def _path(section: dict[str, Any], key: str, where: str, base_dir: Path) -> Path:
    path = Path(_str(section, key, where)).expanduser()
    return path if path.is_absolute() else (base_dir / path).resolve()


def _loopback_url(url: str) -> str:
    """Nothing leaves this machine, so the model endpoint must be a loopback address."""
    try:
        parts = urlsplit(url)
        _ = parts.port
        valid = parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError(
            f"[model] base_url must be an http loopback URL (127.0.0.1, localhost or ::1) "
            f"with a valid port, got {url!r}"
        )
    return url.rstrip("/")
