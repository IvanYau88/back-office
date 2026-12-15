"""Stage 6b: vague nudges to a Discord webhook, faked at `http.client.HTTPSConnection`."""

import http.client
import json
import os
import tomllib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.brain.store import Brain
from hugo.config import AppConfig, ConfigError, NotifyChannel, NotifyConfig, parse_config
from hugo.notify.discord import DiscordSender, SendResult
from hugo.notify.dispatch import dispatch, in_quiet_hours, recover_sending
from hugo.notify.policy import (
    TEST_MESSAGE,
    NotifyPolicyError,
    check_message,
    check_webhook,
    message,
    payload,
)
from hugo.runtime import store
from hugo.runtime.jobs import EMAIL_NEEDS_OWNER
from hugo.runtime.store import LeaseLostError
from hugo.runtime.worker import EVENT_NEEDS_OWNER
from hugo.secret import Secret
from hugo.wiring import discord_sender
from tests.test_cli import CONFIG

TOKEN = "AbCdEf_ghIJkl-mnOPqrstUVwxyz0123456789"
URL = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
CHICAGO = ZoneInfo("America/Chicago")
NOON = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)  # 12:00 in Chicago
ON = NotifyConfig(channel=NotifyChannel.DISCORD)


class Killed(BaseException):
    """Stands in for kill -9 after the POST went out."""


@dataclass
class FakeDiscord:
    """Answers webhook POSTs with scripted statuses, recording what was sent and where."""

    statuses: list[int] = field(default_factory=lambda: [204])
    requests: list[dict[str, Any]] = field(default_factory=list)
    retry_after: float = 2.5
    kill_after_post: bool = False

    def connection(self, host: str, port: int, **kwargs: Any) -> Any:
        fake = self

        class Connection:
            def request(self, method: str, path: str, body: bytes, headers: Any) -> None:
                fake.requests.append(
                    {
                        "host": host,
                        "port": port,
                        "method": method,
                        "path": path,
                        "body": json.loads(body),
                        "tls": kwargs.get("context") is not None,
                    }
                )
                if fake.kill_after_post:
                    raise Killed

            def getresponse(self) -> Any:
                status = fake.statuses.pop(0)
                raw = json.dumps({"retry_after": fake.retry_after}).encode()

                class Response:
                    def __init__(self) -> None:
                        self.status = status

                    def read(self, amount: int | None = None) -> bytes:
                        return raw if status == 429 else b""

                return Response()

            def close(self) -> None:
                pass

        return Connection()

    @property
    def contents(self) -> list[str]:
        return [r["body"]["content"] for r in self.requests]


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch) -> FakeDiscord:
    fake = FakeDiscord()
    monkeypatch.setattr(http.client, "HTTPSConnection", fake.connection)
    return fake


@pytest.fixture
def brain(tmp_path: Path) -> Brain:
    brain = Brain.open(tmp_path / "state.db")
    with brain.run("runtime", dry_run=True) as run:
        store.take_lease(brain, run, holder="w", pid=os.getpid(), seconds=90, now=NOON)
    return brain


def sender() -> DiscordSender:
    return DiscordSender(check_webhook(Secret(URL)), timeout=5.0)


_POINTERS = iter(range(1, 1_000_000))


def needs_owner(brain: Brain, *, emails: int = 0, jobs: int = 0, at: datetime = NOON) -> int:
    reported = [
        (EMAIL_NEEDS_OWNER, f"yahoo:Inbox:7:{next(_POINTERS)}", "<m@x>") for _ in range(emails)
    ]
    reported += [(EVENT_NEEDS_OWNER, f"event:{next(_POINTERS)}", "") for _ in range(jobs)]
    with brain.run("yahoo-triage", dry_run=True) as run:
        return store.add_outbox(brain, run, "Dinner with Sam, $40 bill", reported=reported, now=at)


def send(brain: Brain, *, now: datetime = NOON, config: NotifyConfig = ON) -> Any:
    return dispatch(brain, config, CHICAGO, sender=sender(), holder="w", now=now)


def renew(brain: Brain, now: datetime) -> None:
    store.heartbeat(brain.conn, holder="w", seconds=90, now=now)


# --- the policy ---------------------------------------------------------------------------


def test_only_a_discord_webhook_over_https_is_accepted() -> None:
    hook = check_webhook(Secret(URL))
    assert hook.host == "discord.com"
    assert str(hook.path) == "<redacted>"
    for bad in (
        URL.replace("https", "http"),
        URL.replace("discord.com", "discord.com.evil.example"),
        URL.replace("discord.com", "discord.com:8443"),
        URL + "?wait=true",
        URL.replace("/api/webhooks/", "/api/other/"),
        URL.replace("https://", f"https://me:{TOKEN}@"),
        "https://example.com/api/webhooks/123456789012345678/" + TOKEN,
    ):
        with pytest.raises(NotifyPolicyError) as refused:
            check_webhook(Secret(bad))
        assert TOKEN not in str(refused.value)


def test_messages_are_fixed_sentences_built_from_counts() -> None:
    assert message(emails=1, jobs=0) == "1 email needs you, check Hugo."
    assert message(emails=3, jobs=0) == "3 emails need you, check Hugo."
    assert message(emails=0, jobs=2) == "2 Hugo jobs need you, check Hugo."
    assert (
        message(emails=2, jobs=1) == "2 emails need you and 1 Hugo job needs you too, check Hugo."
    )
    with pytest.raises(NotifyPolicyError):
        message(emails=0, jobs=0)
    for text in ("Sam sent you a bill, check Hugo.", "3 emails need you, check Hugo. $40", ""):
        with pytest.raises(NotifyPolicyError):
            check_message(text)
    assert payload(TEST_MESSAGE) == {"content": TEST_MESSAGE, "allowed_mentions": {"parse": []}}


def test_unit_tests_cannot_open_a_real_https_connection() -> None:
    with pytest.raises(AssertionError, match="real HTTPS"):
        sender().send(TEST_MESSAGE)


def test_only_the_discord_module_opens_https() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "hugo"
    users = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if "HTTPSConnection" in path.read_text(encoding="utf-8")
    )
    assert users == ["notify/discord.py"]


def test_quiet_hours_wrap_past_midnight() -> None:
    assert in_quiet_hours("22:00-07:00", CHICAGO, datetime(2026, 12, 15, 8, 30, tzinfo=UTC))
    assert not in_quiet_hours("22:00-07:00", CHICAGO, NOON)
    assert not in_quiet_hours("", CHICAGO, datetime(2026, 12, 15, 8, 30, tzinfo=UTC))


# --- the dispatcher -----------------------------------------------------------------------


def test_nothing_is_sent_by_default(brain: Brain, discord: FakeDiscord) -> None:
    needs_owner(brain, emails=2)
    report = send(brain, config=NotifyConfig())
    assert report.status == "nothing"
    assert discord.requests == []
    assert brain.conn.execute("SELECT count(*) FROM notify_sends").fetchone()[0] == 0


def test_new_outbox_entries_go_out_as_one_vague_message(brain: Brain, discord: FakeDiscord) -> None:
    needs_owner(brain, emails=2)
    needs_owner(brain, emails=1, jobs=1)
    report = send(brain)
    assert report.status == "sent"
    assert discord.contents == ["3 emails need you and 1 Hugo job needs you too, check Hugo."]
    (request,) = discord.requests
    assert (request["host"], request["port"], request["tls"]) == ("discord.com", 443, True)
    assert set(request["body"]) == {"content", "allowed_mentions"}
    assert "Sam" not in json.dumps(request["body"])
    assert send(brain).status == "nothing"  # nothing is sent twice
    assert len(discord.requests) == 1


def test_a_rate_limited_send_is_retried_once_later(brain: Brain, discord: FakeDiscord) -> None:
    discord.statuses = [429, 204]
    needs_owner(brain, emails=1)
    first = send(brain)
    assert (first.status, first.why) == ("retry", "http 429")
    assert send(brain, now=NOON + timedelta(seconds=1)).status == "retry"  # still waiting
    assert len(discord.requests) == 1
    later = NOON + timedelta(seconds=3)
    renew(brain, later)
    assert send(brain, now=later).status == "sent"
    assert discord.contents == ["1 email needs you, check Hugo."] * 2


def test_a_deleted_webhook_fails_at_once(brain: Brain, discord: FakeDiscord) -> None:
    discord.statuses = [404]
    needs_owner(brain, jobs=1)
    assert send(brain).status == "failed"
    later = NOON + timedelta(hours=1)
    renew(brain, later)
    assert send(brain, now=later).status == "nothing"
    assert len(discord.requests) == 1


def test_a_crash_after_the_post_is_never_resent(brain: Brain, discord: FakeDiscord) -> None:
    discord.kill_after_post = True
    needs_owner(brain, emails=1)
    with pytest.raises(Killed):
        send(brain)
    with brain.run("runtime", dry_run=True) as run:
        assert recover_sending(brain, run, now=NOON) == [1]
    discord.kill_after_post = False
    assert send(brain).status == "nothing"
    assert len(discord.requests) == 1
    status = brain.conn.execute("SELECT status FROM notify_sends").fetchone()[0]
    assert status == "unknown"


def test_a_worker_without_the_lease_sends_nothing(brain: Brain, discord: FakeDiscord) -> None:
    needs_owner(brain, emails=1)
    with pytest.raises(LeaseLostError):
        dispatch(brain, ON, CHICAGO, sender=sender(), holder="someone else", now=NOON)
    assert discord.requests == []


def test_quiet_hours_and_the_daily_limit_hold_sends(brain: Brain, discord: FakeDiscord) -> None:
    night = datetime(2026, 12, 15, 8, 30, tzinfo=UTC)  # 02:30 in Chicago
    needs_owner(brain, emails=1, at=night)
    assert send(brain, now=night).why == "quiet hours"
    limited = replace(ON, max_per_day=1)
    discord.statuses = [204, 204]
    assert send(brain, config=limited).status == "sent"  # the night's news, at noon
    needs_owner(brain, emails=1)
    assert send(brain, config=limited).why == "daily limit"
    tomorrow = NOON + timedelta(days=1, minutes=1)
    renew(brain, tomorrow)
    assert send(brain, now=tomorrow, config=limited).status == "sent"


def test_the_webhook_never_reaches_the_log(brain: Brain, discord: FakeDiscord) -> None:
    discord.statuses = [500, 204]
    needs_owner(brain, emails=1)
    send(brain)
    rows = brain.conn.execute("SELECT data, item_ref FROM raw_log").fetchall()
    assert all(TOKEN not in (row["data"] + str(row["item_ref"])) for row in rows)
    assert all("discord.com" not in row["data"] for row in rows)


def test_the_sender_is_built_only_when_on_and_configured(tmp_path: Path, config: AppConfig) -> None:
    env = config.paths.env_file
    env.write_text(f"DISCORD_WEBHOOK_URL={URL}\n")
    env.chmod(0o600)
    assert discord_sender(config) is None  # the channel is off by default
    on = replace(config, notify=ON)
    assert discord_sender(on) is not None
    env.write_text("YAHOO_ADDRESS=a@b.example\n")
    assert discord_sender(on) is None
    env.write_text("DISCORD_WEBHOOK_URL=https://example.com/hook\n")
    with pytest.raises(NotifyPolicyError):
        discord_sender(on)


def test_a_network_failure_is_a_result_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unreachable:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def request(self, *args: Any, **kwargs: Any) -> None:
            raise ConnectionRefusedError

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Unreachable)
    result = sender().send(TEST_MESSAGE)
    assert result == SendResult(status=None, error="ConnectionRefusedError")


def test_the_notify_section_is_optional_and_checked() -> None:
    raw = tomllib.loads(CONFIG)
    assert parse_config(raw, base_dir=Path("/x")).notify.channel is NotifyChannel.NONE
    raw["notify"] = {"channel": "discord", "quiet_hours": "23:00-06:30", "max_per_day": 3}
    notify = parse_config(raw, base_dir=Path("/x")).notify
    assert (notify.channel, notify.max_per_day) == (NotifyChannel.DISCORD, 3)
    for bad in ({"channel": "email"}, {"quiet_hours": "night"}, {"max_per_day": 100}):
        raw["notify"] = bad
        with pytest.raises(ConfigError):
            parse_config(raw, base_dir=Path("/x"))
