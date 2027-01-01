"""`hugo runtime scheduler|worker|status` and `hugo outbox`."""

import argparse
import signal
import sys
import time
from collections.abc import Callable
from typing import Any, NoReturn, TextIO

from hugo.act.job import ActJob
from hugo.brain.db import BrainError
from hugo.brain.mirror import mirror_after_runs
from hugo.brain.store import Actor, Brain, LogKind
from hugo.careerops.client import career_chat
from hugo.careerops.desk import CareerDesk
from hugo.config import AppConfig
from hugo.jobsearch.followup import FollowupJob
from hugo.money.daily import MoneyBriefJob, MoneyDailyJob
from hugo.money.market import YahooMarket
from hugo.notes.job import NotesJob
from hugo.notify.discord import DiscordBot
from hugo.notify.dispatch import dispatch, recover_sending, summary
from hugo.notify.policy import TEST_MESSAGE, NotifyPolicyError
from hugo.notify.reactions import poll_reactions
from hugo.point.job import PointJob
from hugo.runtime.actions import ActionJob, actions, approve, reject
from hugo.runtime.attention import ReactionJob
from hugo.runtime.clock import iso, parse_iso, system_clock
from hugo.runtime.jobs import TriageJob
from hugo.runtime.scheduler import TickReport, mail_poll, run_scheduler
from hugo.runtime.store import (
    RETRYABLE,
    RUNTIME_SKILL,
    EventKind,
    EventStatus,
    events,
    lease,
    lease_is_dead,
    mark_shown,
    outbox,
    retry_event,
    timers,
)
from hugo.runtime.wake import wake, wake_path
from hugo.runtime.worker import BatchReport, Worker
from hugo.screens.job import AskJob
from hugo.secrets_env import SecretsError, yahoo_account
from hugo.wiring import discord_bot, mail_client, model_client

NOTIFY_EVERY_S = 30.0


def add_runtime_commands(groups: Any) -> None:
    runtime = groups.add_parser(
        "runtime", help="the always-on runtime: scheduler, worker, status"
    ).add_subparsers(dest="action", required=True)
    scheduler = runtime.add_parser("scheduler", help="turn due timers into events, every minute")
    scheduler.add_argument("--once", action="store_true", help="one tick, then stop")
    scheduler.set_defaults(handler=_scheduler)
    worker = runtime.add_parser("worker", help="run pending events; one worker at a time")
    worker.add_argument("--once", action="store_true", help="stop when nothing is pending")
    worker.set_defaults(handler=_worker)
    runtime.add_parser("status", help="the lease, events, timers, and the outbox").set_defaults(
        handler=_status
    )
    retry = runtime.add_parser(
        "retry", help="give events that need you one more try, after fixing what failed"
    )
    retry.add_argument("ids", nargs="*", type=int)
    retry.add_argument(
        "--all", action="store_true", help="every event that needs you, of a kind that may retry"
    )
    retry.set_defaults(handler=_retry)
    notify = groups.add_parser("notify", help="notifications to your channel").add_subparsers(
        dest="action", required=True
    )
    notify.add_parser(
        "test", help="send one fixed test message to the channel, with the bot's reactions"
    ).set_defaults(handler=_notify_test)
    acting = groups.add_parser(
        "actions", help="moves Hugo wants, waiting for your approval"
    ).add_subparsers(dest="action", required=True)
    listed = acting.add_parser("list", help="pending moves, or every one with --all")
    listed.add_argument("--all", action="store_true")
    listed.set_defaults(handler=_actions_list)
    for name, handler, what in (
        ("approve", _actions_approve, "approve moves; needs allow_moves = true"),
        ("reject", _actions_reject, "reject moves"),
    ):
        sub = acting.add_parser(name, help=what)
        sub.add_argument("ids", nargs="*", type=int)
        sub.add_argument("--all", action="store_true", help="every pending move")
        sub.set_defaults(handler=handler)
    shown = groups.add_parser("outbox", help="show what Hugo has for you, and mark it shown")
    shown.add_argument("--all", action="store_true", help="include what was already shown")
    shown.set_defaults(handler=_outbox)


def _open(config: AppConfig) -> Brain:
    return Brain.open(config.paths.state_db)


def _terminate(signum: int, frame: object) -> NoReturn:
    raise SystemExit(128 + signum)


def _scheduler(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    signal.signal(signal.SIGTERM, _terminate)
    brain = Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )
    try:
        yahoo_account(config.paths.env_file)  # a missing login is refused now, not each poll
        poll = mail_poll(lambda: mail_client(config, live=False))
    except SecretsError as exc:
        print(f"no mail login, so no polling: {exc}", file=sys.stderr)
        poll = None
    print(f"scheduler started, time zone {config.runtime.time_zone}", file=out, flush=True)

    def tell(report: TickReport) -> None:
        if report.fired or report.poll_error:
            fired = ", ".join(report.fired) or "nothing"
            made = ", ".join(map(str, report.events)) or "none"
            error = f", poll failed: {report.poll_error}" if report.poll_error else ""
            print(
                f"{iso(system_clock())} fired {fired}; events {made}{error}", file=out, flush=True
            )

    try:
        run_scheduler(brain, config, clock=system_clock, poll=poll, once=args.once, on_tick=tell)
    except KeyboardInterrupt:
        pass
    finally:
        brain.close()
    return 0


def _worker(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    signal.signal(signal.SIGTERM, _terminate)
    brain = _open(config)
    triage = TriageJob(
        config,
        open_mail=lambda: mail_client(config, live=False),
        open_model=lambda b: model_client(config, b),
    )
    ask = AskJob(config, open_model=lambda b: model_client(config, b))
    worker = Worker(
        brain,
        config,
        {
            EventKind.TRIAGE_NIGHTLY: triage,
            EventKind.NEW_MAIL: triage,
            EventKind.ACTION_APPROVED: ActionJob(
                config, open_mail=lambda live: mail_client(config, live=live), clock=system_clock
            ),
            EventKind.DISCORD_REACTION: ReactionJob(config),
            EventKind.APPLICATION_FOLLOWUP: FollowupJob(config),
            EventKind.MONEY_DAILY: MoneyDailyJob(
                config,
                open_market=lambda: YahooMarket(config.paths.market_cache),
                open_model=lambda b: model_client(config, b),
            ),
            EventKind.NOTES_NIGHTLY: NotesJob(config, open_model=lambda b: model_client(config, b)),
            EventKind.POINT_SCREEN: PointJob(config, open_model=lambda b: model_client(config, b)),
            EventKind.DO_TASK: ActJob(config, open_model=lambda b: model_client(config, b)),
            EventKind.ASK_QUESTION: ask,
            EventKind.MONEY_BRIEF: MoneyBriefJob(
                config,
                open_market=lambda: YahooMarket(config.paths.market_cache),
                open_model=lambda b: model_client(config, b),
            ),
        },
        clock=system_clock,
        db_path=config.paths.state_db,
        wake_file=wake_path(config.paths.state_db),
        after_commit=mirror_after_runs(config.paths.memory_mirror),
    )
    try:
        how = worker.start()
        print(f"worker {worker.holder} holds the lease ({how})", file=out, flush=True)
        notify = _notifier(brain, config, worker.holder, out)
        chat = career_chat(config.paths.env_file, config.paths.data_dir)
        career = CareerDesk(chat, clock=system_clock) if chat else None
        print(f"careerops {'connected' if chat else 'not connected'}", file=out, flush=True)

        def idle() -> None:
            notify()
            if career is not None:
                career.tick(brain)
            ask.warm(brain)

        def tell(report: BatchReport) -> None:
            counts = ", ".join(f"{k} {v}" for k, v in report.counts.items())
            line = (
                f"{iso(system_clock())} run {report.run_id} {report.status}: events "
                f"{', '.join(map(str, report.events))}"
            )
            line += f" ({counts})" if counts else ""
            line += f", error {report.error}" if report.error else ""
            line += f", outbox {report.outbox_id}" if report.outbox_id else ""
            print(line, file=out, flush=True)

        try:
            worker.run_forever(on_batch=tell, idle=idle, once=args.once)
        except KeyboardInterrupt:
            pass
        finally:
            worker.stop()
    finally:
        brain.close()
    return 0


def _notifier(brain: Brain, config: AppConfig, holder: str, out: TextIO) -> Callable[[], None]:
    """Send what is new in the outbox, at most every 30 seconds, and read the owner's
    reactions every `reaction_poll_minutes`, under the worker's lease."""
    sender: DiscordBot | None
    try:
        sender = discord_bot(config)
    except NotifyPolicyError as exc:
        print(f"notifications off: {exc}", file=sys.stderr, flush=True)
        sender = None
    with brain.run(RUNTIME_SKILL, dry_run=True) as run:
        recover_sending(brain, run, now=system_clock())
    last = [0.0]
    polled = [0.0]
    poll_every = config.notify.reaction_poll_minutes * 60.0

    def notify() -> None:
        if sender is not None and time.monotonic() - polled[0] >= poll_every:
            polled[0] = time.monotonic()
            seen = poll_reactions(brain, sender, holder=holder, now=system_clock())
            if seen.events or seen.error:
                error = f", error {seen.error}" if seen.error else ""
                print(
                    f"{iso(system_clock())} reactions: {seen.checked} message(s), events "
                    f"{', '.join(map(str, seen.events)) or 'none'}{error}",
                    file=out,
                    flush=True,
                )
        if time.monotonic() - last[0] < NOTIFY_EVERY_S:
            return
        last[0] = time.monotonic()
        report = dispatch(
            brain,
            config.notify,
            config.runtime.zone,
            sender=sender,
            holder=holder,
            now=system_clock(),
        )
        if report.status in ("sent", "failed") or (report.status == "retry" and report.why):
            why = f" ({report.why})" if report.why else ""
            print(
                f"{iso(system_clock())} send {report.send_id} {report.status}{why}",
                file=out,
                flush=True,
            )

    return notify


def _notify_test(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    sender = discord_bot(config)
    if sender is None:
        print(
            'nothing sent: set channel = "discord" under [notify] in hugo.toml, and '
            "DISCORD_BOT_TOKEN, DISCORD_OWNER_ID and DISCORD_CHANNEL_ID in .env",
            file=out,
        )
        return 1
    result = sender.send(TEST_MESSAGE)
    if result.ok and result.message_id:
        reacted = sender.react(result.message_id)
        if not reacted.ok:
            print(f"sent, but the bot could not add its reactions: {reacted.error}", file=out)
    brain = Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )
    try:
        with brain.run(RUNTIME_SKILL, dry_run=True) as run:
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.OWNER,
                item_ref="send:test",
                data={"change": "send_test", "http": result.status, "error": result.error},
            )
    finally:
        brain.close()
    print("sent" if result.ok else f"not sent: {result.error}", file=out)
    return 0 if result.ok else 1


def _actions_list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        statuses = (
            ("pending", "approved", "executing", "done", "rejected", "stale", "expired")
            if args.all
            else ("pending",)
        )
        found = actions(brain, statuses=statuses)
    finally:
        brain.close()
    if not found:
        print("no moves waiting" if not args.all else "no moves yet", file=out)
        return 0
    for item in found:
        subject = " ".join(item.subject.split())[:60]
        reason = f" ({item.reason})" if item.reason else ""
        print(
            f"{item.id:>5} [{item.status}] {item.folder} uid {item.uid} -> {item.target} "
            f"({item.label}) {subject}{reason}",
            file=out,
        )
    if not config.triage.allow_moves:
        print("live moves are off (allow_moves = false), so these cannot be approved", file=out)
    return 0


def _chosen(brain: Brain, args: argparse.Namespace) -> list[int]:
    if args.all == bool(args.ids):
        raise BrainError("name action ids, or use --all, but not both")
    return [a.id for a in actions(brain)] if args.all else list(args.ids)


def _actions_approve(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open_mirrored(config)
    try:
        ids = _chosen(brain, args)
        with brain.run(RUNTIME_SKILL, dry_run=not config.triage.allow_moves) as run:
            made = approve(brain, run, ids, config=config, now=system_clock())
    finally:
        brain.close()
    print(f"approved {len(ids)} move(s); the worker runs them (events {made})", file=out)
    return 0


def _actions_reject(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open_mirrored(config)
    try:
        ids = _chosen(brain, args)
        with brain.run(RUNTIME_SKILL, dry_run=True) as run:
            reject(brain, run, ids, now=system_clock())
    finally:
        brain.close()
    print(f"rejected {len(ids)} move(s)", file=out)
    return 0


def _retry(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    """Send events that need the owner back to the worker. Each gets one more attempt."""
    if bool(args.ids) == args.all:
        raise BrainError("name event ids, or --all, not both")
    brain = _open_mirrored(config)
    try:
        ids = args.ids or [
            item.id
            for item in events(brain, statuses=(EventStatus.NEEDS_OWNER,))
            if item.kind in RETRYABLE
        ]
        with brain.run(RUNTIME_SKILL, dry_run=True) as run:
            for event_id in ids:
                retry_event(brain, run, event_id, now=system_clock())
    finally:
        brain.close()
    wake(wake_path(config.paths.state_db))
    print(f"{len(ids)} event(s) go back to the worker, one more try each", file=out)
    return 0


def _open_mirrored(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


def _status(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        now = system_clock()
        zone = config.runtime.zone
        held = lease(brain)
        if held is None:
            print("lease: free, no worker running", file=out)
        else:
            why = lease_is_dead(held, now=now)
            state = f"stale ({why})" if why else "live"
            print(
                f"lease: {held.holder}, {state}, heartbeat {held.heartbeat_at}, "
                f"expires {held.expires_at}",
                file=out,
            )
        open_events = events(
            brain, statuses=(EventStatus.PENDING, EventStatus.RUNNING, EventStatus.NEEDS_OWNER)
        )
        print(f"events: {len(open_events)} open", file=out)
        for item in open_events:
            error = f", last error {item.last_error}" if item.last_error else ""
            print(
                f"  event {item.id} {item.kind} {item.status}, attempts {item.attempts}, "
                f"not before {item.not_before}{error}",
                file=out,
            )
        print("timers:", file=out)
        for timer_row in timers(brain):
            due = (
                parse_iso(timer_row.next_due).astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")
                if timer_row.next_due
                else "-"
            )
            poll_error = timer_row.state.get("last_error")
            extra = f", poll error {poll_error}" if poll_error else ""
            print(
                f"  {timer_row.name} ({timer_row.kind}, {timer_row.status}): next {due}, "
                f"last fired {timer_row.last_fired or 'never'}{extra}",
                file=out,
            )
        proposed = actions(brain, statuses=("pending", "approved", "executing"))
        moves = "on" if config.triage.allow_moves else "off, so nothing can be approved"
        print(f"actions: {len(proposed)} waiting (hugo actions list); live moves {moves}", file=out)
        waiting = outbox(brain, pending_only=True)
        print(f"outbox: {len(waiting)} to show (hugo outbox)", file=out)
        try:
            bot = discord_bot(config) is not None
        except NotifyPolicyError:
            bot = False
        print(summary(brain, config.notify, bot=bot), file=out)
    finally:
        brain.close()
    return 0


def _outbox(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )
    try:
        items = outbox(brain, pending_only=not args.all)
        if not items:
            print("nothing to show", file=out)
            return 0
        for item in items:
            print(f"{item.id:>4} {item.created_at} [{item.status}] {item.text}", file=out)
        pending = [item.id for item in items if item.status == "pending"]
        if pending:
            with brain.run(RUNTIME_SKILL, dry_run=True) as run:
                mark_shown(brain, run, pending, now=system_clock())
    finally:
        brain.close()
    return 0
