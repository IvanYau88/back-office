"""Load and validate the single config file."""

import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from back_office.decide.source import Source, canonical_address, check_entries

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# What each accepted host name connects to: a literal address, so no name lookup happens later.
_LOOPBACK_LITERALS = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}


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

    def __post_init__(self) -> None:
        # Checked on every ModelConfig, however it is made, because `OllamaAdapter` sends
        # whole prompts, mail included, to this URL.
        check_loopback_url(self.base_url)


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

    `secrets_dir` holds the one client file every account shares and one token per account.
    """

    secrets_dir: Path
    app_mode: GmailAppMode


DEFAULT_LEAD_NAME = "Lead"
MAX_LEAD_NAME_CHARS = 40


@dataclass(frozen=True)
class LeadConfig:
    """How the lead agent is shown to the captain. Roles in code and logs stay "lead"."""

    display_name: str = DEFAULT_LEAD_NAME


DEFAULT_DECISION_THRESHOLD = 0.8


@dataclass(frozen=True)
class CloudConfig:
    """The optional cloud decision backend. Off unless `enabled`, and even then it only sees
    content from the sources listed here. No entry means nothing is ever sent."""

    enabled: bool = False
    sources: tuple[Source, ...] = ()


@dataclass(frozen=True)
class DecisionConfig:
    """How `decide()` behaves. An answer below `threshold` is never acted on."""

    threshold: float = DEFAULT_DECISION_THRESHOLD
    cloud: CloudConfig = CloudConfig()


@dataclass(frozen=True)
class AppConfig:
    model: ModelConfig
    limits: Limits
    paths: PathsConfig
    read_text_file: ReadTextFileConfig
    gmail: GmailConfig
    lead: LeadConfig = LeadConfig()
    decision: DecisionConfig = DecisionConfig()


def load_config(path: Path) -> AppConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return parse_config(raw, base_dir=path.resolve().parent)


def parse_config(raw: dict[str, Any], *, base_dir: Path) -> AppConfig:
    unknown = set(raw) - {"model", "limits", "paths", "tools", "gmail", "lead", "decision"}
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
        decision=_decision(raw),
        model=ModelConfig(
            name=_str(model, "name", "model"),
            base_url=check_loopback_url(_str(model, "base_url", "model")),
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
    mode = _str(section, "app_mode", "gmail")
    if mode not in set(GmailAppMode):
        raise ConfigError(f"[gmail] app_mode must be one of {[m.value for m in GmailAppMode]}")
    return GmailConfig(
        secrets_dir=_path(section, "secrets_dir", "gmail", base_dir),
        app_mode=GmailAppMode(mode),
    )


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
    "gmail": frozenset({"secrets_dir", "app_mode"}),
    "lead": frozenset({"display_name"}),
    "decision": frozenset({"threshold", "cloud"}),
    "decision.cloud": frozenset({"enabled", "sources"}),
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


def check_threshold(value: object) -> float:
    """A confidence threshold is a number above 0 and at most 1. 0 would switch the check off."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= 1:
        raise ConfigError("[decision] threshold must be a number above 0 and at most 1")
    return float(value)


def _decision(raw: dict[str, Any]) -> DecisionConfig:
    """The optional [decision] table. Everything defaults to the safe choice: cloud off."""
    if "decision" not in raw:
        return DecisionConfig()
    section = _section(raw, "decision")
    threshold = (
        check_threshold(section["threshold"])
        if "threshold" in section
        else DEFAULT_DECISION_THRESHOLD
    )
    cloud = _section(section, "cloud", where="decision") if "cloud" in section else {}
    enabled = _bool(cloud, "enabled", "decision.cloud") if "enabled" in cloud else False
    return DecisionConfig(
        threshold=threshold,
        cloud=CloudConfig(enabled=enabled, sources=_cloud_sources(cloud.get("sources", []))),
    )


def _cloud_sources(value: Any) -> tuple[Source, ...]:
    """The explicit list of mailboxes and Gmail label ids switched on for the cloud backend.

    `address` is the mailbox's email address, as `back-office gmail-status` shows it. Letter
    case does not count. An account label is not accepted: a label is a name the captain picks
    and proves nothing about whose mail it is. `folder` is a Gmail label id such as `INBOX` or
    `Label_7`, never a label's display name.

    Any malformed, unknown, repeated, or ambiguous entry fails the whole config, so a typo can
    never silently widen or narrow what is sent.
    """
    where = "[[decision.cloud.sources]]"
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of tables")
    sources: list[Source] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"{where} entry {index} must be a table")
        if "account" in item:
            raise ConfigError(
                f"{where} entry {index} names an account label. Name the mailbox by its email "
                'address instead, for example: address = "you@example.com"'
            )
        unknown = set(item) - {"address", "folder"}
        if unknown:
            raise ConfigError(f"{where} entry {index} has unknown keys: {sorted(unknown)}")
        folder: Any = item.get("folder")
        try:
            sources.append(Source(address=canonical_address(item.get("address")), folder=folder))
        except ValueError as exc:
            raise ConfigError(f"{where} entry {index}: {exc}") from exc
    try:
        return check_entries(sources)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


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


@dataclass(frozen=True)
class LoopbackAddress:
    """Where a request to the model connects: a literal loopback address and a port.

    It is the value `loopback_address` checked, and the code that connects uses exactly its
    `host` and `port`, so what was checked is what is connected to. Both are plain `str` and
    `int`, never a subclass that could answer differently the next time it is read.
    """

    host: str
    port: int

    def __post_init__(self) -> None:
        if type(self.host) is not str or self.host not in _LOOPBACK_LITERALS.values():
            raise ConfigError("a model address must be a literal loopback address")
        if type(self.port) is not int or not 0 < self.port < 65_536:
            raise ConfigError("a model address must have a port from 1 to 65535")


def loopback_address(url: object) -> LoopbackAddress:
    """The one address `url` may connect to, or `ConfigError` if it is not an http loopback URL.

    Nothing leaves this machine, so the model endpoint must be a loopback address. `url` must
    be exactly a `str`: a subclass could say one thing to this check and another to the code
    that connects. It is parsed once, here, and `localhost` becomes `127.0.0.1`.
    """
    if type(url) is not str:
        raise ConfigError(f"[model] base_url must be an http loopback URL, got {url!r}")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = _LOOPBACK_LITERALS.get(parts.hostname or "") if parts.scheme == "http" else None
    except ValueError:
        host = port = None
    if host is None:
        raise ConfigError(
            f"[model] base_url must be an http loopback URL (127.0.0.1, localhost or ::1) "
            f"with a valid port, got {url!r}"
        )
    return LoopbackAddress(host, 80 if port is None else int(port))


def check_loopback_url(url: object) -> str:
    """`url` without a trailing slash, if it is an http loopback URL (`loopback_address`)."""
    loopback_address(url)
    return cast(str, url).rstrip("/")
