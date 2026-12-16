"""`hugo money`: the owner's holdings, entered by hand, and the daily finance job run by hand.

Every change is the owner's own run, logged in `raw_log`. Hugo stores no account number, and
it cannot trade: these commands only record what the owner already did at the broker.
"""

import argparse
import json
from datetime import date, datetime
from typing import Any, TextIO

from hugo.brain.mirror import mirror_after_runs
from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.money import holdings, view
from hugo.money.daily import DAILY_SKILL, run_daily
from hugo.money.holdings import MONEY_SKILL, AccountKind, HoldingsError
from hugo.money.market import YahooMarket
from hugo.money.screen import RULE_TITLES, RulesError
from hugo.runtime.base import JobFailedError
from hugo.runtime.clock import system_clock
from hugo.setup import ConsoleTerminal, Terminal
from hugo.wiring import model_client


class MoneyError(Exception):
    """A `hugo money` command was refused; the message says why."""


def add_money_commands(groups: Any) -> None:
    money = groups.add_parser("money", help="your holdings, prices, metrics, screen and news")
    sub = money.add_subparsers(dest="action", required=True)

    account = sub.add_parser("account", help="your accounts").add_subparsers(
        dest="account_action", required=True
    )
    add = account.add_parser("add", help="add an account by name (never its number)")
    add.add_argument("name", help='a name in words, such as "Brokerage" or "Roth IRA"')
    add.add_argument("--kind", required=True, choices=[k.value for k in AccountKind])
    add.set_defaults(handler=_account_add)

    buy = sub.add_parser("buy", help="record shares you bought, as one lot")
    buy.add_argument("account", help="the account's name")
    buy.add_argument("ticker")
    buy.add_argument("shares")
    buy.add_argument("--cost", required=True, help="what you paid per share, in dollars")
    buy.add_argument("--date", required=True, help="the day you bought, YYYY-MM-DD")
    buy.set_defaults(handler=_buy)

    sell = sub.add_parser("sell", help="record shares you sold, from your oldest lots first")
    sell.add_argument("account", help="the account's name")
    sell.add_argument("ticker")
    sell.add_argument("shares")
    sell.add_argument("--price", required=True, help="the sale price per share, in dollars")
    sell.add_argument("--date", required=True, help="the day you sold, YYYY-MM-DD")
    sell.set_defaults(handler=_sell)

    remove = sub.add_parser(
        "remove-lot", help="delete a lot entered by mistake, after you confirm it"
    )
    remove.add_argument("lot", type=int, help="the lot's number, from 'hugo money list'")
    remove.set_defaults(handler=_remove_lot)

    cash = sub.add_parser("cash", help="cash balances").add_subparsers(
        dest="cash_action", required=True
    )
    cash_set = cash.add_parser("set", help="set an account's cash balance")
    cash_set.add_argument("account", help="the account's name")
    cash_set.add_argument("amount", help="the balance in dollars")
    cash_set.add_argument("--date", help="the day of the balance, YYYY-MM-DD (default today)")
    cash_set.set_defaults(handler=_cash_set)

    apy = sub.add_parser("apy", help="a cash account's interest rate").add_subparsers(
        dest="apy_action", required=True
    )
    apy_set = apy.add_parser("set", help="set a cash account's APY, as the bank quotes it")
    apy_set.add_argument("account", help="the cash account's name")
    apy_set.add_argument("rate", help='the yearly rate in percent, such as "3.5"')
    apy_set.add_argument("--date", help="the day the bank quoted it, YYYY-MM-DD (default today)")
    apy_set.set_defaults(handler=_apy_set)

    contribute = sub.add_parser("contribute", help="record a contribution to a Roth IRA")
    contribute.add_argument("account", help="the Roth IRA's name")
    contribute.add_argument("amount", help="the contribution in dollars")
    contribute.add_argument("--date", help="the day you made it, YYYY-MM-DD (default today)")
    contribute.add_argument(
        "--year", type=int, help="the tax year it counts for (default the year of --date)"
    )
    contribute.set_defaults(handler=_contribute)

    listing = sub.add_parser("list", help="accounts, open lots, cash, and the latest values")
    listing.set_defaults(handler=_list)

    update = sub.add_parser(
        "update", help="run the daily job now: prices, metrics, screen, and headlines"
    )
    update.add_argument("--no-model", action="store_true", help="skip the model's reasons")
    update.set_defaults(handler=_update)

    report = sub.add_parser("report", help="the stored metrics, screen matches, and headlines")
    report.add_argument("--json", action="store_true", help="as JSON")
    report.set_defaults(handler=_report)


def _open(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


def _today(config: AppConfig) -> date:
    return system_clock().astimezone(config.runtime.zone).date()


def _change(config: AppConfig, out: TextIO, work: Any) -> int:
    brain = _open(config)
    try:
        with brain.run(MONEY_SKILL, dry_run=False) as run:
            text = work(brain, run)
    except HoldingsError as exc:
        raise MoneyError(str(exc)) from exc
    finally:
        brain.close()
    print(text, file=out)
    return 0


def _account_add(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.add_account(brain, run, args.name, args.kind)
        return f"added account {account.id}: {account.name} ({account.kind.value})"

    return _change(config, out, work)


def _buy(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.account_named(brain, args.account)
        lot = holdings.buy(
            brain,
            run,
            account,
            ticker=args.ticker,
            shares=args.shares,
            cost_per_share=args.cost,
            bought_on=args.date,
            today=_today(config),
        )
        return f"added lot {lot} to {account.name}"

    return _change(config, out, work)


def _sell(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.account_named(brain, args.account)
        used = holdings.sell(
            brain,
            run,
            account,
            ticker=args.ticker,
            shares=args.shares,
            price=args.price,
            sold_on=args.date,
            today=_today(config),
        )
        return f"recorded the sale from lot(s) {', '.join(map(str, used))} in {account.name}"

    return _change(config, out, work)


def _terminal() -> Terminal:
    return ConsoleTerminal()


def _remove_lot(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    terminal = _terminal()
    if not terminal.interactive:
        raise MoneyError("remove-lot asks you to confirm, so run it in a terminal")
    brain = _open(config)
    try:
        try:
            lot = holdings.lot_numbered(brain, args.lot)
        except HoldingsError as exc:
            raise MoneyError(str(exc)) from exc
        names = {a.id: a.name for a in holdings.accounts(brain)}
        print(
            f"lot {lot.id}: {lot.ticker}, {lot.shares:,.4f} shares at "
            f"{view.dollars(lot.cost_per_share)} on {lot.bought_on}, "
            f"in {names.get(lot.account_id, '?')}",
            file=out,
        )
        if lot.sold:
            print(f"the {len(lot.sold)} sale(s) recorded from it are deleted too", file=out)
        expected = f"remove {lot.id}"
        answer = terminal.ask(f'This deletes it for good. Type "{expected}" to confirm: ')
        if answer.strip() != expected:
            print("kept: nothing was deleted", file=out)
            return 0
        with brain.run(MONEY_SKILL, dry_run=False) as run:
            holdings.remove_lot(brain, run, lot.id)
    finally:
        brain.close()
    print(f"removed lot {lot.id}; 'hugo money update' recomputes the values", file=out)
    return 0


def _cash_set(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.account_named(brain, args.account)
        holdings.set_cash(
            brain,
            run,
            account,
            amount=args.amount,
            as_of=args.date or _today(config),
            today=_today(config),
        )
        return f"set the cash balance of {account.name}"

    return _change(config, out, work)


def _apy_set(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.account_named(brain, args.account)
        rate = holdings.set_apy(
            brain,
            run,
            account,
            apy=args.rate,
            as_of=args.date or _today(config),
            today=_today(config),
        )
        return f"set the APY of {account.name} to {view.percent(rate, places=2)}"

    return _change(config, out, work)


def _contribute(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    def work(brain: Brain, run: Any) -> str:
        account = holdings.account_named(brain, args.account)
        made = holdings.add_contribution(
            brain,
            run,
            account,
            amount=args.amount,
            made_on=args.date or _today(config),
            today=_today(config),
            tax_year=args.year,
        )
        return f"recorded a {made.tax_year} contribution to {account.name}"

    return _change(config, out, work)


def _list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        page = view.money(
            brain, zone=config.runtime.zone, now=system_clock(), settings=config.money
        )
    finally:
        brain.close()
    if not page.accounts:
        print("no accounts yet: add one with 'hugo money account add NAME --kind KIND'", file=out)
        return 0
    for account in page.accounts:
        value = f"  {view.dollars(account.value)}" if account.value is not None else ""
        print(f"{account.id:>3}  {view.account_label(account)}{value}", file=out)
        for lot in account.lots:
            print(
                f"       lot {lot.id:>3}  {lot.ticker:<6} {lot.shares:>12,.4f} sh at "
                f"{view.dollars(lot.cost_per_share)} on {lot.bought_on}",
                file=out,
            )
        if account.cash is not None:
            print(f"       cash  {view.dollars(account.cash)} on {account.cash_as_of}", file=out)
        if account.apy is not None:
            print(
                f"       APY   {view.percent(account.apy, places=2)} as of {account.apy_as_of}",
                file=out,
            )
    if page.prices_day:
        print(f"prices as of {page.prices_day}", file=out)
    if page.stale:
        print("prices not updated: the last fetch failed", file=out)
    return 0


def _update(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        model = None if args.no_model else model_client(config, brain)
        with brain.run(DAILY_SKILL, dry_run=False) as run:
            try:
                report = run_daily(
                    brain,
                    run,
                    config,
                    YahooMarket(config.paths.market_cache),
                    model,
                    now=system_clock(),
                )
            except JobFailedError as exc:
                print(f"prices not updated: {exc}", file=out)
                return 1
    except RulesError as exc:
        raise MoneyError(str(exc)) from exc
    finally:
        brain.close()
    print(
        f"prices for {len(report.prices.fetched)} ticker(s), day {report.day or '-'}; "
        f"{report.matches} screen match(es), {report.reasons} reason(s); "
        f"{report.headlines} new headline(s), {report.sorted} sorted",
        file=out,
    )
    for note in report.notes:
        print(f"note: {note}", file=out)
    return 0


def _report(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        page = view.money(
            brain, zone=config.runtime.zone, now=system_clock(), settings=config.money
        )
    finally:
        brain.close()
    if args.json:
        print(json.dumps(view.as_json(page), indent=2, default=_plain), file=out)
        return 0
    print(
        f"prices as of {page.prices_day or '-'}{' (not updated)' if page.stale else ''}", file=out
    )
    for tile in page.tiles:
        print(f"  {tile.label:<22} {tile.text}", file=out)
    for pair in page.pairs:
        print(f"  correlation {pair[0]}/{pair[1]:<10} {pair[2]:.2f}", file=out)
    print("screen matches:", file=out)
    for match in page.matches:
        facts = ", ".join(f"{k} {v}" for k, v in match.facts.items())
        print(f"  [{RULE_TITLES[match.rule]}] {match.ticker}: {facts}", file=out)
        if match.reason:
            print(f"      Hugo: {match.reason}", file=out)
    print("headlines:", file=out)
    for item in page.headlines:
        tag = f"{item.about}{'*' if item.matters else ''}" if item.about else "unsorted"
        print(f"  [{tag}] {item.title} ({item.source})", file=out)
    return 0


def _plain(value: object) -> str:
    if isinstance(value, date | datetime):
        return value.isoformat()
    raise TypeError(type(value).__name__)


__all__ = ["MoneyError", "add_money_commands"]
