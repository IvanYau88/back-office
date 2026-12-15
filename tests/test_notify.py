"""Stages 6b and 6d: vague nudges from Hugo's Discord bot, faked at `http.client`."""

import http.client
import json
import os
import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.brain.store import Brain
from hugo.config import AppConfig, ConfigError, NotifyChannel, NotifyConfig, parse_config
from hugo.notify.discord import DiscordBot, SendResult
from hugo.notify.dispatch import dispatch, in_quiet_hours, recover_sending
from hugo.notify.policy import (
    ACK,
    SNOOZE,
    TEST_MESSAGE,
    NotifyPolicyError,
    check_bot_token,
    check_message,
    check_request,
    message,
    message_path,
    own_reaction_path,
    owner_reacted,
    payload,
    reaction_list_path,
)
from hugo.runtime import store
from hugo.runtime.jobs import EMAIL_NEEDS_OWNER
from hugo.runtime.store import LeaseLostError
from hugo.runtime.worker import EVENT_NEEDS_OWNER
from hugo.secret import Secret
from hugo.wiring import discord_bot
from tests.discord_fakes import (
    BOT,
    BOT_TOKEN,
    CHANNEL,
    OWNER,
    STRANGER,
    FakeDiscord,
    Killed,
    bot_env,
    token,
)
from tests.test_cli import CONFIG

CHICAGO = ZoneInfo("America/Chicago")
NOON = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)  # 12:00 in Chicago
ON = NotifyConfig(channel=NotifyChannel.DISCORD)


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


def bot() -> DiscordBot:
    return DiscordBot(token(), channel=CHANNEL, owner=OWNER, timeout=5.0, sleep=lambda s: None)


_POINTERS = iter(range(1, 1_000_000))


def needs_owner(brain: Brain, *, emails: int = 0, jobs: int = 0, at: datetime = NOON) -> int:
    reported = [
        (EMAIL_NEEDS_OWNER, f"yahoo:Inbox:7:{next(_POINTERS)}", "<m@x>") for _ in range(emails)
    ]
    reported += [(EVENT_NEEDS_OWNER, f"event:{next(_POINTERS)}", "") for _ in range(jobs)]
    with brain.run("yahoo-triage", dry_run=True) as run:
        return store.add_outbox(brain, run, "Dinner with Sam, $40 bill", reported=reported, now=at)


def send(brain: Brain, *, now: datetime = NOON, config: NotifyConfig = ON) -> Any:
    return dispatch(brain, config, CHICAGO, sender=bot(), holder="w", now=now)


def renew(brain: Brain, now: datetime) -> None:
    store.heartbeat(brain.conn, holder="w", seconds=90, now=now)


# --- the policy ---------------------------------------------------------------------------


def test_only_the_bots_own_few_requests_are_allowed() -> None:
    message_id = "900000000000000001"
    allowed = [
        ("POST", message_path(CHANNEL)),
        ("PUT", own_reaction_path(CHANNEL, message_id, "ack")),
        ("PUT", own_reaction_path(CHANNEL, message_id, "snooze")),
        ("GET", reaction_list_path(CHANNEL, message_id, "ack")),
        ("GET", reaction_list_path(CHANNEL, message_id, "snooze")),
    ]
    for method, path in allowed:
        assert check_request(method, path, channel=CHANNEL) == path
    other = "555555555555555555"
    thumbs = own_reaction_path(CHANNEL, message_id, "ack").replace("%E2%9C%85", "%F0%9F%91%8D")
    refused = [
        ("GET", message_path(CHANNEL)),  # reading the channel's messages
        ("GET", f"{message_path(CHANNEL)}/{message_id}"),  # reading one message
        ("POST", message_path(other)),  # another channel
        ("DELETE", own_reaction_path(CHANNEL, message_id, "ack")),
        ("PUT", thumbs),
        ("PUT", f"{message_path(CHANNEL)}/{message_id}/reactions/%E2%9C%85/{OWNER}"),
        ("POST", "/api/v10/users/@me/channels"),
        ("GET", reaction_list_path(CHANNEL, message_id, "ack") + "&after=1"),
        ("PATCH", f"{message_path(CHANNEL)}/{message_id}"),
    ]
    for method, path in refused:
        with pytest.raises(NotifyPolicyError):
            check_request(method, path, channel=CHANNEL)


def test_the_token_and_ids_are_checked_and_never_quoted() -> None:
    assert check_bot_token(Secret(f" {BOT_TOKEN}\n")).reveal() == BOT_TOKEN
    with pytest.raises(NotifyPolicyError) as refused:
        check_bot_token(Secret("short token with spaces"))
    assert "short" not in str(refused.value)
    for bad in ("12345", "abc", "0" * 18, f"{CHANNEL}/x"):
        with pytest.raises(NotifyPolicyError):
            message_path(bad)


def test_messages_are_fixed_sentences_built_from_counts() -> None:
    assert message(emails=1, jobs=0) == "1 email needs you, check Hugo."
    assert message(emails=3, jobs=0) == "3 emails need you, check Hugo."
    assert message(emails=0, jobs=2) == "2 Hugo jobs need you, check Hugo."
    assert message(emails=2, jobs=1) == "2 emails need you and 1 Hugo job needs you, check Hugo."
    with pytest.raises(NotifyPolicyError):
        message(emails=0, jobs=0)
    for text in ("Sam sent you a bill, check Hugo.", "3 emails need you, check Hugo. $40", ""):
        with pytest.raises(NotifyPolicyError):
            check_message(text)
    assert payload(TEST_MESSAGE) == {"content": TEST_MESSAGE, "allowed_mentions": {"parse": []}}


def test_only_the_owner_counts_and_bots_never_do() -> None:
    assert owner_reacted([{"id": OWNER, "username": "owner"}], OWNER)
    assert not owner_reacted([{"id": BOT, "bot": True}], OWNER)
    assert not owner_reacted([{"id": OWNER, "bot": True}], OWNER)  # a bot with the owner's id
    assert not owner_reacted([{"id": STRANGER}], OWNER)
    assert not owner_reacted([], OWNER)
    with pytest.raises(NotifyPolicyError):
        owner_reacted({"id": OWNER}, OWNER)


def test_unit_tests_cannot_open_a_real_https_connection() -> None:
    with pytest.raises(AssertionError, match="real HTTPS"):
        bot().send(TEST_MESSAGE)


def _sources_with(text: str) -> list[str]:
    source = Path(__file__).resolve().parents[1] / "src" / "hugo"
    return sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if text in path.read_text(encoding="utf-8")
    )


def test_only_the_discord_module_opens_https() -> None:
    assert _sources_with("HTTPSConnection") == ["notify/discord.py"]


def test_only_notify_names_discord_hosts() -> None:
    assert _sources_with("discord.com") == ["notify/policy.py"]


def test_quiet_hours_wrap_past_midnight() -> None:
    assert in_quiet_hours("22:00-07:00", CHICAGO, datetime(2026, 12, 15, 8, 30, tzinfo=UTC))
    assert not in_quiet_hours("22:00-07:00", CHICAGO, NOON)
    assert not in_quiet_hours("", CHICAGO, datetime(2026, 12, 15, 8, 30, tzinfo=UTC))


# --- the bot's requests -------------------------------------------------------------------


def test_a_send_posts_one_sentence_and_adds_both_reactions(discord: FakeDiscord) -> None:
    result = bot().send(TEST_MESSAGE)
    assert result.ok
    assert result.message_id == discord.last_message
    assert bot().react(result.message_id).ok
    post, *puts = discord.requests
    assert (post["host"], post["port"], post["tls"]) == ("discord.com", 443, True)
    assert post["body"] == {"content": TEST_MESSAGE, "allowed_mentions": {"parse": []}}
    assert post["headers"]["Authorization"] == f"Bot {BOT_TOKEN}"
    assert all(BOT_TOKEN not in r["path"] for r in discord.requests)
    assert [p["method"] for p in puts] == ["PUT", "PUT"]
    assert set(discord.messages[result.message_id]["reactions"]) == {ACK, SNOOZE}


def test_the_bot_keeps_only_whether_the_owner_reacted(discord: FakeDiscord) -> None:
    message_id = bot().send(TEST_MESSAGE).message_id
    assert message_id is not None
    bot().react(message_id)
    assert not bot().seen(message_id, "ack").owner  # only the bot's own reaction
    discord.react(message_id, ACK, STRANGER)
    assert not bot().seen(message_id, "ack").owner  # someone else's
    discord.react(message_id, ACK)
    assert bot().seen(message_id, "ack").owner
    assert not bot().seen(message_id, "snooze").owner


def test_a_network_failure_is_a_result_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unreachable:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def request(self, *args: Any, **kwargs: Any) -> None:
            raise ConnectionRefusedError

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Unreachable)
    result = bot().send(TEST_MESSAGE)
    assert result == SendResult(status=None, error="ConnectionRefusedError")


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
    assert discord.contents == ["3 emails need you and 1 Hugo job needs you, check Hugo."]
    assert set(discord.requests[0]["body"]) == {"content", "allowed_mentions"}
    sent = json.dumps([[r["body"], r["path"]] for r in discord.requests])
    assert "Sam" not in sent
    assert "$40" not in sent
    assert "yahoo" not in sent
    row = brain.conn.execute("SELECT * FROM notify_sends").fetchone()
    assert (row["discord_message"], row["reactions_added"]) == (discord.last_message, 1)
    assert send(brain).status == "nothing"  # nothing is sent twice
    assert len(discord.contents) == 1


def test_a_rate_limited_send_is_retried_once_later(brain: Brain, discord: FakeDiscord) -> None:
    discord.post_statuses = [429]
    needs_owner(brain, emails=1)
    first = send(brain)
    assert (first.status, first.why) == ("retry", "http 429")
    assert send(brain, now=NOON + timedelta(seconds=1)).status == "retry"  # still waiting
    assert len(discord.contents) == 1
    later = NOON + timedelta(seconds=3)
    renew(brain, later)
    assert send(brain, now=later).status == "sent"
    assert discord.contents == ["1 email needs you, check Hugo."] * 2


def test_a_lost_channel_fails_at_once(brain: Brain, discord: FakeDiscord) -> None:
    discord.post_statuses = [403]
    needs_owner(brain, jobs=1)
    assert send(brain).status == "failed"
    later = NOON + timedelta(hours=1)
    renew(brain, later)
    assert send(brain, now=later).status == "nothing"
    assert len(discord.contents) == 1


def test_a_crash_after_the_post_is_never_resent(brain: Brain, discord: FakeDiscord) -> None:
    discord.kill_after_post = True
    needs_owner(brain, emails=1)
    with pytest.raises(Killed):
        send(brain)
    with brain.run("runtime", dry_run=True) as run:
        assert recover_sending(brain, run, now=NOON) == [1]
    discord.kill_after_post = False
    assert send(brain).status == "nothing"
    assert len(discord.contents) == 1
    status = brain.conn.execute("SELECT status FROM notify_sends").fetchone()[0]
    assert status == "unknown"


def test_a_worker_without_the_lease_sends_nothing(brain: Brain, discord: FakeDiscord) -> None:
    needs_owner(brain, emails=1)
    with pytest.raises(LeaseLostError):
        dispatch(brain, ON, CHICAGO, sender=bot(), holder="someone else", now=NOON)
    assert discord.requests == []


def test_quiet_hours_and_the_daily_limit_hold_sends(brain: Brain, discord: FakeDiscord) -> None:
    night = datetime(2026, 12, 15, 8, 30, tzinfo=UTC)  # 02:30 in Chicago
    needs_owner(brain, emails=1, at=night)
    assert send(brain, now=night).why == "quiet hours"
    limited = replace(ON, max_per_day=1)
    assert send(brain, config=limited).status == "sent"  # the night's news, at noon
    needs_owner(brain, emails=1)
    assert send(brain, config=limited).why == "daily limit"
    tomorrow = NOON + timedelta(days=1, minutes=1)
    renew(brain, tomorrow)
    assert send(brain, now=tomorrow, config=limited).status == "sent"


def test_the_token_never_reaches_the_log(brain: Brain, discord: FakeDiscord) -> None:
    discord.post_statuses = [500]
    needs_owner(brain, emails=1)
    send(brain)
    rows = brain.conn.execute("SELECT data, item_ref FROM raw_log").fetchall()
    assert all(BOT_TOKEN not in (row["data"] + str(row["item_ref"])) for row in rows)
    assert all("discord.com" not in row["data"] for row in rows)


def test_the_bot_is_built_only_when_on_and_configured(config: AppConfig) -> None:
    env = config.paths.env_file
    env.write_text(bot_env())
    env.chmod(0o600)
    assert discord_bot(config) is None  # the channel is off by default
    on = replace(config, notify=ON)
    built = discord_bot(on)
    assert built is not None
    assert built.channel == CHANNEL
    env.write_text("DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/1/x\n")
    assert discord_bot(on) is None  # the old webhook is no longer used
    env.write_text(bot_env().replace(OWNER, "me"))
    with pytest.raises(NotifyPolicyError):
        discord_bot(on)


def test_the_notify_section_is_optional_and_checked() -> None:
    raw = tomllib.loads(CONFIG)
    assert parse_config(raw, base_dir=Path("/x")).notify.channel is NotifyChannel.NONE
    raw["notify"] = {
        "channel": "discord",
        "quiet_hours": "23:00-06:30",
        "max_per_day": 3,
        "snooze_until": "08:15",
        "reaction_poll_minutes": 2,
    }
    notify = parse_config(raw, base_dir=Path("/x")).notify
    assert (notify.channel, notify.max_per_day, notify.snooze_until) == (
        NotifyChannel.DISCORD,
        3,
        "08:15",
    )
    for bad in (
        {"channel": "email"},
        {"quiet_hours": "night"},
        {"max_per_day": 100},
        {"snooze_until": "9am"},
        {"reaction_poll_minutes": 0},
    ):
        raw["notify"] = bad
        with pytest.raises(ConfigError):
            parse_config(raw, base_dir=Path("/x"))
