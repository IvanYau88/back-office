"""Load and validate the single config file, `hugo.toml`.

It holds no secrets: those live in `.env`. Paths in it resolve against the file's own folder.
"""

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Named eval sets. `dev` is what skills, prompts, examples and code rules are tuned on, and
# `test` is held out: mail that arrived after the dev set, used only to check a change.
DEV_SET = "dev"
TEST_SET = "test"
EVAL_SETS = (DEV_SET, TEST_SET)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# What each accepted host name connects to: a literal address, so no name lookup happens later.
_LOOPBACK_LITERALS = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}


class ConfigError(Exception):
    """The config file is missing, malformed, or unsafe."""


class Backend(StrEnum):
    """Which local model server Hugo talks to. Both must run on this machine."""

    OLLAMA = "ollama"
    LLAMA_SERVER = "llama-server"  # llama.cpp's server, through its OpenAI-compatible API


class ThinkingControl(StrEnum):
    """How llama-server is told to think or not; it depends on the model's chat template."""

    ENABLE_THINKING = "enable_thinking"  # a true/false template flag, as Qwen and Gemma use
    REASONING_EFFORT = "reasoning_effort"  # an effort level, as Inkling 2 uses


type Effort = str | float


@dataclass(frozen=True)
class ModelConfig:
    """The model server and model. Whether to think is chosen per skill; how to say it to
    llama-server is `thinking_control`, with the efforts to send for off and on."""

    backend: Backend
    name: str
    base_url: str
    num_ctx: int
    temperature: float
    connect_timeout_s: float
    request_timeout_s: float
    thinking_control: ThinkingControl = ThinkingControl.ENABLE_THINKING
    reasoning_effort_off: Effort = "none"
    reasoning_effort_on: Effort = "high"
    # Ollama only: minutes the model stays on the graphics card after a call; -1 is always.
    keep_loaded_minutes: int = 5

    def __post_init__(self) -> None:
        # Checked on every ModelConfig, however it is made, because the model client sends
        # whole prompts, mail included, to this URL.
        check_loopback_url(self.base_url)


@dataclass(frozen=True)
class Limits:
    """How often a failed check may be retried with its exact error before an item needs the
    owner."""

    max_retries: int


@dataclass(frozen=True)
class MailConfig:
    """The mail server. The address and app password are secrets, so they live in `.env`."""

    host: str
    timeout_s: float


@dataclass(frozen=True)
class TriageConfig:
    inbox_limit: int  # newest inbox messages read per run
    spam_limit: int  # newest spam-folder messages read per run
    history_days: int  # how long a sender's looked-up history is reused
    allow_moves: bool  # a live run may move mail only when this is true


@dataclass(frozen=True)
class JobsConfig:
    """Job tracking (`hugo jobs`): run after each runtime triage, always a dry run."""

    after_triage: bool = True  # the runtime tracks new recruiting mail after each triage
    quiet_days: int = 14  # an open application this long without news gets a follow-up

    def __post_init__(self) -> None:
        if not 1 <= self.quiet_days <= 365:
            raise ConfigError("jobs.quiet_days must be 1 to 365")


@dataclass(frozen=True)
class RuntimeConfig:
    """The always-on runtime (`hugo runtime`). Schedules are in the owner's time zone and
    stored in UTC; nightly triage is always a dry run."""

    time_zone: str = "UTC"  # an IANA name, such as "America/Chicago"
    nightly_triage: str = "02:30"  # local time, HH:MM
    notes_at: str = "03:15"  # local time: Hugo proposes lines for the owner's notes
    poll_minutes: int = 5  # how often the inbox is checked for new mail
    lease_seconds: int = 90  # a worker that misses heartbeats this long can be taken over

    def __post_init__(self) -> None:
        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"[runtime] time_zone {self.time_zone!r} is not a time zone") from exc
        local_time(self.nightly_triage)
        local_time(self.notes_at)
        if not 1 <= self.poll_minutes <= 1440:
            raise ConfigError("[runtime] poll_minutes must be 1 to 1440")
        if not 30 <= self.lease_seconds <= 3600:
            raise ConfigError("[runtime] lease_seconds must be 30 to 3600")

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)


def local_time(text: str) -> tuple[int, int]:
    """`HH:MM` as (hour, minute), or `ConfigError`."""
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text)
    if match is None:
        raise ConfigError(f"{text!r} is not a time of day as HH:MM")
    return int(match.group(1)), int(match.group(2))


class NotifyChannel(StrEnum):
    NONE = "none"  # nothing leaves this machine: the outbox is only shown locally
    DISCORD = "discord"  # a Discord bot: DISCORD_BOT_TOKEN, DISCORD_OWNER_ID, DISCORD_CHANNEL_ID


@dataclass(frozen=True)
class NotifyConfig:
    """Stages 6b and 6d: vague nudges from the outbox to the owner's channel, and the owner's
    reactions to them. Off unless set."""

    channel: NotifyChannel = NotifyChannel.NONE
    quiet_hours: str = "22:00-07:00"  # local times when nothing is sent; "" for none
    max_per_day: int = 6  # sends in any 24 hours, reminders included
    timeout_s: float = 10.0
    snooze_until: str = "09:00"  # a snoozed nudge comes back at this local time the next day
    reaction_poll_minutes: int = 3  # how often the bot's own messages are checked for reactions

    def __post_init__(self) -> None:
        if self.quiet_hours:
            quiet_window(self.quiet_hours)
        local_time(self.snooze_until)
        if not 1 <= self.reaction_poll_minutes <= 60:
            raise ConfigError("[notify] reaction_poll_minutes must be 1 to 60")
        if not 1 <= self.max_per_day <= 48:
            raise ConfigError("[notify] max_per_day must be 1 to 48")
        if not 0 < self.timeout_s <= 60:
            raise ConfigError("[notify] timeout_s must be above 0 and at most 60")


@dataclass(frozen=True)
class BoardConfig:
    """Stage 6d: the private board, a small web page served on this machine.

    It listens on 127.0.0.1 unless the owner turns on `tailscale` and names this machine's
    Tailscale address (100.64.0.0/10), and never on any other address.
    """

    listen: str = "127.0.0.1"
    port: int = 8765
    tailscale: bool = False

    def __post_init__(self) -> None:
        check_board_address(self.listen, tailscale=self.tailscale)
        if not 1024 <= self.port <= 65535:
            raise ConfigError("[board] port must be 1024 to 65535")


TAILSCALE_NETWORK = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class VoiceConfig:
    """The voice service (`hugo voice serve`): speech to text and text to speech for a call on
    The Hub. It always listens on 127.0.0.1, and only the board talks to it."""

    port: int = 8766

    def __post_init__(self) -> None:
        if not 1024 <= self.port <= 65_535:
            raise ConfigError("[voice] port must be 1024 to 65535")


def check_board_address(text: str, *, tailscale: bool) -> str:
    """`text`, if the board may listen there: IPv4 loopback, or a Tailscale address when the
    owner turned Tailscale on. Never a wildcard or a LAN address."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError as exc:
        raise ConfigError(f"[board] listen must be an IP address, got {text!r}") from exc
    if address.version == 4 and address.is_loopback:
        return text
    if tailscale and address in TAILSCALE_NETWORK:
        return text
    if address in TAILSCALE_NETWORK:
        raise ConfigError("[board] listen is a Tailscale address, but tailscale = false")
    raise ConfigError(
        "[board] listen must be 127.0.0.1, or this machine's Tailscale address (100.x.y.z) "
        "with tailscale = true"
    )


def quiet_window(text: str) -> tuple[tuple[int, int], tuple[int, int]]:
    """`HH:MM-HH:MM` as its start and end, or `ConfigError`."""
    start, dash, end = text.partition("-")
    if not dash:
        raise ConfigError(f"{text!r} is not a time window as HH:MM-HH:MM")
    return local_time(start.strip()), local_time(end.strip())


@dataclass(frozen=True)
class PathsConfig:
    """`data_dir` is gitignored and holds everything personal. `skills_dir` is in the repo.

    `env_file` holds secrets and must be readable by its owner only."""

    data_dir: Path
    skills_dir: Path
    env_file: Path

    @property
    def state_db(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def memory_mirror(self) -> Path:
        return self.data_dir / "MEMORY.md"

    @property
    def boundary_key(self) -> Path:
        return self.data_dir / "prompt.key"

    @property
    def traces_dir(self) -> Path:
        return self.data_dir / "traces"

    @property
    def money_rules(self) -> Path:
        """The owner's own screening rules; the committed example is used until it exists."""
        return self.data_dir / "money-rules.toml"

    @property
    def market_cache(self) -> Path:
        """yfinance's cookie and time-zone caches."""
        return self.data_dir / "cache" / "yfinance"

    @property
    def instructions(self) -> Path:
        """The owner's standing instructions, loaded by every runtime run if present."""
        return self.data_dir / "instructions.md"

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"

    def eval_set_dir(self, name: str) -> Path:
        """Where eval set `name` keeps its files, runs and baseline: dev in `data/eval/`, as
        always, and test in `data/eval/test/`, with the same layout."""
        if name == DEV_SET:
            return self.eval_dir
        if name == TEST_SET:
            return self.eval_dir / TEST_SET
        raise ConfigError(f"unknown eval set {name!r}, use one of {', '.join(EVAL_SETS)}")


@dataclass(frozen=True)
class MoneyConfig:
    """Finance (`hugo money`): a daily job after the US market closes (prices, metrics, the
    screen, and headlines) and a morning brief, both at local times in the owner's zone.
    `dir` holds the committed universe and example rules; the owner's own rules file is
    `data/money-rules.toml`."""

    dir: Path
    daily_at: str = "17:00"
    brief_at: str = "06:30"
    # The owner's own settings for the Money tab, shown there as "your setting". The target
    # numbers are an aggressive profile from common guidance: mostly broad funds, no single
    # stock above about 10%, and a rebalance once a share drifts about 5 points.
    emergency_fund: float = 5000.0  # dollars the cash accounts should hold
    profile: str = "aggressive"
    core_target: int = 70  # percent of invested value in core funds; single stocks get the rest
    single_stock_max: int = 10  # percent of invested value in any one stock
    rebalance_band: int = 5  # points a share may drift from its target before it is flagged

    def __post_init__(self) -> None:
        local_time(self.daily_at)
        local_time(self.brief_at)
        if not 0 <= self.emergency_fund <= 1e9:
            raise ConfigError("[money] emergency_fund must be 0 or more dollars")
        for name in ("core_target", "single_stock_max", "rebalance_band"):
            if not 0 <= getattr(self, name) <= 100:
                raise ConfigError(f"[money] {name} must be a percent from 0 to 100")

    @property
    def universe(self) -> Path:
        return self.dir / "universe.toml"

    @property
    def example_rules(self) -> Path:
        return self.dir / "rules.example.toml"


@dataclass(frozen=True)
class AppConfig:
    model: ModelConfig
    limits: Limits
    paths: PathsConfig
    mail: MailConfig
    triage: TriageConfig
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    board: BoardConfig = field(default_factory=BoardConfig)
    jobs: JobsConfig = field(default_factory=JobsConfig)
    money: MoneyConfig = field(default_factory=lambda: MoneyConfig(dir=Path("money")))
    voice: VoiceConfig = field(default_factory=VoiceConfig)


_KNOWN_KEYS: dict[str, frozenset[str]] = {
    "model": frozenset(
        {
            "backend",
            "name",
            "base_url",
            "num_ctx",
            "temperature",
            "connect_timeout_s",
            "request_timeout_s",
            "thinking_control",
            "reasoning_effort_off",
            "reasoning_effort_on",
            "keep_loaded_minutes",
        }
    ),
    "limits": frozenset({"max_retries"}),
    "paths": frozenset({"data_dir", "skills_dir", "env_file"}),
    "mail": frozenset({"host", "timeout_s"}),
    "triage": frozenset({"inbox_limit", "spam_limit", "history_days", "allow_moves"}),
    "runtime": frozenset(
        {"time_zone", "nightly_triage", "notes_at", "poll_minutes", "lease_seconds"}
    ),
    "notify": frozenset(
        {
            "channel",
            "quiet_hours",
            "max_per_day",
            "timeout_s",
            "snooze_until",
            "reaction_poll_minutes",
        }
    ),
    "board": frozenset({"listen", "port", "tailscale"}),
    "voice": frozenset({"port"}),
    "jobs": frozenset({"after_triage", "quiet_days"}),
    "money": frozenset(
        {
            "dir",
            "daily_at",
            "brief_at",
            "emergency_fund",
            "profile",
            "core_target",
            "single_stock_max",
            "rebalance_band",
        }
    ),
}


def load_config(path: Path) -> AppConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return parse_config(raw, base_dir=path.resolve().parent)


def parse_config(raw: dict[str, Any], *, base_dir: Path) -> AppConfig:
    unknown = set(raw) - set(_KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"unknown top-level keys: {sorted(unknown)}")
    model = _section(raw, "model")
    limits = _section(raw, "limits")
    paths = _section(raw, "paths")
    mail = _section(raw, "mail")
    triage = _section(raw, "triage")
    runtime = _section(raw, "runtime") if "runtime" in raw else {}
    notify = _section(raw, "notify") if "notify" in raw else {}
    board = _section(raw, "board") if "board" in raw else {}
    jobs = _section(raw, "jobs") if "jobs" in raw else {}
    money = _section(raw, "money") if "money" in raw else {}
    voice = _section(raw, "voice") if "voice" in raw else {}
    return AppConfig(
        model=ModelConfig(
            backend=_backend(model),
            name=_str(model, "name", "model"),
            base_url=check_loopback_url(_str(model, "base_url", "model")),
            num_ctx=_pos_int(model, "num_ctx", "model"),
            temperature=_float(model, "temperature", "model", minimum=0.0),
            connect_timeout_s=_float(model, "connect_timeout_s", "model", positive=True),
            request_timeout_s=_float(model, "request_timeout_s", "model", positive=True),
            **_thinking(model),
            keep_loaded_minutes=-1
            if model.get("keep_loaded_minutes") == -1
            else _pos_int({"keep_loaded_minutes": 5, **model}, "keep_loaded_minutes", "model"),
        ),
        limits=Limits(max_retries=_pos_int(limits, "max_retries", "limits", allow_zero=True)),
        paths=PathsConfig(
            data_dir=_path(paths, "data_dir", "paths", base_dir),
            skills_dir=_path(paths, "skills_dir", "paths", base_dir),
            env_file=_path(paths, "env_file", "paths", base_dir),
        ),
        mail=MailConfig(
            host=_str(mail, "host", "mail"),
            timeout_s=_float(mail, "timeout_s", "mail", positive=True),
        ),
        triage=TriageConfig(
            inbox_limit=_pos_int(triage, "inbox_limit", "triage"),
            spam_limit=_pos_int(triage, "spam_limit", "triage", allow_zero=True),
            history_days=_pos_int(triage, "history_days", "triage"),
            allow_moves=_bool(triage, "allow_moves", "triage"),
        ),
        runtime=_runtime(runtime),
        notify=_notify(notify),
        board=_board(board),
        jobs=JobsConfig(
            after_triage=_bool(jobs, "after_triage", "jobs") if "after_triage" in jobs else True,
            quiet_days=_pos_int(jobs, "quiet_days", "jobs") if "quiet_days" in jobs else 14,
        ),
        money=MoneyConfig(
            dir=_path(money, "dir", "money", base_dir)
            if "dir" in money
            else (base_dir / "money").resolve(),
            daily_at=_str(money, "daily_at", "money") if "daily_at" in money else "17:00",
            brief_at=_str(money, "brief_at", "money") if "brief_at" in money else "06:30",
            **_money_settings(money),
        ),
        voice=VoiceConfig(port=_pos_int(voice, "port", "voice"))
        if "port" in voice
        else VoiceConfig(),
    )


def _money_settings(money: dict[str, Any]) -> dict[str, Any]:
    """The Money tab's optional settings; a missing key keeps its default."""
    found: dict[str, Any] = {}
    if "emergency_fund" in money:
        found["emergency_fund"] = _float(money, "emergency_fund", "money")
    if "profile" in money:
        found["profile"] = _str(money, "profile", "money")
    for key in ("core_target", "single_stock_max", "rebalance_band"):
        if key in money:
            found[key] = _pos_int(money, key, "money", allow_zero=True)
    return found


def _runtime(section: dict[str, Any]) -> RuntimeConfig:
    """The optional [runtime] section; a missing key keeps its default."""
    default = RuntimeConfig()
    return RuntimeConfig(
        time_zone=_str(section, "time_zone", "runtime")
        if "time_zone" in section
        else default.time_zone,
        nightly_triage=_str(section, "nightly_triage", "runtime")
        if "nightly_triage" in section
        else default.nightly_triage,
        notes_at=_str(section, "notes_at", "runtime")
        if "notes_at" in section
        else default.notes_at,
        poll_minutes=_pos_int(section, "poll_minutes", "runtime")
        if "poll_minutes" in section
        else default.poll_minutes,
        lease_seconds=_pos_int(section, "lease_seconds", "runtime")
        if "lease_seconds" in section
        else default.lease_seconds,
    )


def _notify(section: dict[str, Any]) -> NotifyConfig:
    """The optional [notify] section; a missing key keeps its default, which sends nothing."""
    default = NotifyConfig()
    channel = default.channel
    if "channel" in section:
        value = _str(section, "channel", "notify")
        try:
            channel = NotifyChannel(value)
        except ValueError as exc:
            names = ", ".join(c.value for c in NotifyChannel)
            raise ConfigError(f"[notify] channel must be one of {names}") from exc
    for key in ("quiet_hours", "snooze_until"):
        if key in section and not isinstance(section[key], str):
            raise ConfigError(f"[notify] {key} must be text")
    return NotifyConfig(
        channel=channel,
        quiet_hours=section.get("quiet_hours", default.quiet_hours),
        max_per_day=_pos_int(section, "max_per_day", "notify")
        if "max_per_day" in section
        else default.max_per_day,
        timeout_s=_float(section, "timeout_s", "notify", positive=True)
        if "timeout_s" in section
        else default.timeout_s,
        snooze_until=section.get("snooze_until", default.snooze_until),
        reaction_poll_minutes=_pos_int(section, "reaction_poll_minutes", "notify")
        if "reaction_poll_minutes" in section
        else default.reaction_poll_minutes,
    )


def _board(section: dict[str, Any]) -> BoardConfig:
    """The optional [board] section; a missing key keeps its default, 127.0.0.1:8765."""
    default = BoardConfig()
    return BoardConfig(
        listen=_str(section, "listen", "board") if "listen" in section else default.listen,
        port=_pos_int(section, "port", "board") if "port" in section else default.port,
        tailscale=_bool(section, "tailscale", "board")
        if "tailscale" in section
        else default.tailscale,
    )


def _thinking(section: dict[str, Any]) -> dict[str, Any]:
    """The optional thinking keys of [model]. Missing keys keep their defaults."""
    found: dict[str, Any] = {}
    if "thinking_control" in section:
        value = section["thinking_control"]
        try:
            found["thinking_control"] = ThinkingControl(value)
        except ValueError:
            choices = ", ".join(control.value for control in ThinkingControl)
            raise ConfigError(f"[model] thinking_control must be one of {choices}") from None
        if (
            found["thinking_control"] is ThinkingControl.REASONING_EFFORT
            and section.get("backend") != Backend.LLAMA_SERVER
        ):
            raise ConfigError("[model] thinking_control = reasoning_effort is for llama-server")
    for key in ("reasoning_effort_off", "reasoning_effort_on"):
        if key in section:
            found[key] = _effort(section[key], key)
    return found


def _effort(value: object, key: str) -> Effort:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, int | float) and not isinstance(value, bool) and 0.0 <= value <= 0.99:
        return float(value)
    raise ConfigError(f"[model] {key} must be a level name or a number from 0.0 to 0.99")


def _backend(section: dict[str, Any]) -> Backend:
    value = _str(section, "backend", "model")
    try:
        return Backend(value)
    except ValueError:
        choices = ", ".join(backend.value for backend in Backend)
        raise ConfigError(f"[model] backend must be one of {choices}, got {value!r}") from None


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"missing section [{key}]")
    unknown = set(value) - _KNOWN_KEYS[key]
    if unknown:
        raise ConfigError(f"unknown keys in [{key}]: {sorted(unknown)}")
    return value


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
