"""The Money tab's account picker and what it shows per account: the owner's APY and Roth
contributions, risk from today's mix replayed over a year of closes, targets, and the CLI
commands that enter them. Offline: the market is the made-up one in `tests/money_world.py`."""

import argparse
import io
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hugo.board import money as tab
from hugo.brain.store import Brain, Run, RunStatus
from hugo.config import AppConfig, ConfigError, MoneyConfig, RuntimeConfig, load_config
from hugo.money import commands as money_commands
from hugo.money import holdings, quant, view
from hugo.money.daily import run_daily
from hugo.money.holdings import HoldingsError
from hugo.money.net import Close
from tests.money_world import made_up_market, trading_days, walk

REPO = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 16)
NOW = datetime(2026, 12, 16, 23, 0, tzinfo=UTC)
ZONE = RuntimeConfig(time_zone="America/Chicago").zone
SETTINGS = MoneyConfig(dir=REPO / "money")


@pytest.fixture
def money_config(config: AppConfig) -> AppConfig:
    return replace(
        config,
        paths=replace(config.paths, skills_dir=REPO / "skills"),
        money=SETTINGS,
        runtime=RuntimeConfig(time_zone="America/Chicago"),
    )


@pytest.fixture
def brain(tmp_path: Path) -> Iterator[Brain]:
    opened = Brain.open(tmp_path / "state.db")
    yield opened
    opened.close()


def owner_run(brain: Brain) -> Run:
    return brain.start_run(holdings.MONEY_SKILL, dry_run=False)


def portfolio(brain: Brain) -> dict[str, holdings.Account]:
    """A brokerage with a fund and an over-limit stock, a Roth IRA, and a cash account."""
    run = owner_run(brain)
    found = {
        "broker": holdings.add_account(brain, run, "Brokerage", "brokerage"),
        "roth": holdings.add_account(brain, run, "Roth IRA", "roth_ira"),
        "cash": holdings.add_account(brain, run, "Cash Plus", "cash"),
    }
    for account, ticker, shares, cost in (
        ("broker", "VTI", "40", "205"),
        ("broker", "XOM", "25", "98"),
        ("roth", "VXUS", "120", "54.5"),
    ):
        holdings.buy(
            brain,
            run,
            found[account],
            ticker=ticker,
            shares=shares,
            cost_per_share=cost,
            bought_on="2025-12-01",
            today=TODAY,
        )
    holdings.set_cash(brain, run, found["cash"], amount="6,250", as_of="2025-12-01", today=TODAY)
    holdings.set_apy(brain, run, found["cash"], apy="3.5%", as_of="2025-12-01", today=TODAY)
    holdings.add_contribution(
        brain, run, found["roth"], amount="2,050", made_on="2026-01-02", today=TODAY
    )
    brain.finish_run(run, RunStatus.DONE)
    return found


def daily(brain: Brain, config: AppConfig) -> None:
    with brain.run("money-daily", dry_run=False) as run:
        run_daily(brain, run, config, made_up_market(TODAY), None, now=NOW)


def page(brain: Brain) -> view.MoneyPage:
    return view.money(brain, zone=ZONE, now=NOW, settings=SETTINGS)


# --- the owner's entries ---------------------------------------------------------------------


def test_apy_is_entered_in_percent_and_the_newest_quote_wins(brain: Brain) -> None:
    run = owner_run(brain)
    cash = holdings.add_account(brain, run, "Cash Plus", "cash")
    holdings.set_apy(brain, run, cash, apy="4.25", as_of="2026-01-05", today=TODAY)
    holdings.set_apy(brain, run, cash, apy="3.5%", as_of="2026-06-01", today=TODAY)
    newest = holdings.apys(brain)[cash.id]
    assert newest.apy == pytest.approx(0.035)
    assert newest.as_of == date(2026, 6, 1)
    assert view.rate(newest.apy) == "3.5%"
    assert view.rate(0.0425) == "4.25%"


def test_apy_needs_a_cash_account_and_a_sane_rate(brain: Brain) -> None:
    run = owner_run(brain)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    cash = holdings.add_account(brain, run, "Cash Plus", "cash")
    with pytest.raises(HoldingsError, match="not a cash account"):
        holdings.set_apy(brain, run, broker, apy="3.5", as_of=TODAY, today=TODAY)
    for bad in ("-1", "30", "lots", "nan"):
        with pytest.raises(HoldingsError, match="APY"):
            holdings.set_apy(brain, run, cash, apy=bad, as_of=TODAY, today=TODAY)
    with pytest.raises(sqlite3.IntegrityError):  # the schema refuses it too
        brain.conn.execute(
            "INSERT INTO money_apy (account_id, apy, as_of, run_id, created_at) "
            "VALUES (?, 0.5, '2026-01-01', ?, 'x')",
            (cash.id, run.id),
        )


def test_contributions_need_a_roth_ira_and_count_by_tax_year(brain: Brain) -> None:
    run = owner_run(brain)
    roth = holdings.add_account(brain, run, "Roth IRA", "roth_ira")
    cash = holdings.add_account(brain, run, "Cash Plus", "cash")
    with pytest.raises(HoldingsError, match="not a Roth IRA"):
        holdings.add_contribution(brain, run, cash, amount="100", made_on=TODAY, today=TODAY)
    holdings.add_contribution(brain, run, roth, amount="1,000", made_on="2026-02-01", today=TODAY)
    holdings.add_contribution(
        brain, run, roth, amount="500", made_on="2026-03-01", today=TODAY, tax_year=2025
    )
    with pytest.raises(HoldingsError, match="year before"):
        holdings.add_contribution(
            brain, run, roth, amount="5", made_on="2026-03-01", today=TODAY, tax_year=2024
        )
    with pytest.raises(HoldingsError, match="future"):
        holdings.add_contribution(brain, run, roth, amount="5", made_on="2027-01-01", today=TODAY)
    assert [c.amount for c in holdings.contributions(brain, 2026)] == [1000.0]
    assert [c.amount for c in holdings.contributions(brain, 2025)] == [500.0]
    logged = brain.conn.execute(
        "SELECT data FROM raw_log WHERE item_ref = 'money:contribution_added'"
    ).fetchall()
    assert logged
    assert all("1000" not in row["data"] and "500" not in row["data"] for row in logged)


def test_the_cli_enters_an_apy_and_a_contribution(money_config: AppConfig) -> None:
    brain = Brain.open(money_config.paths.state_db)
    portfolio(brain)
    brain.close()
    out = io.StringIO()
    args = argparse.Namespace(account="cash plus", rate="4", date="2026-12-01")
    assert money_commands._apy_set(args, money_config, out) == 0
    args = argparse.Namespace(account="Roth IRA", amount="500", date="2026-12-01", year=None)
    assert money_commands._contribute(args, money_config, out) == 0
    args = argparse.Namespace(account="Brokerage", amount="500", date="2026-12-01", year=None)
    with pytest.raises(money_commands.MoneyError, match="not a Roth IRA"):
        money_commands._contribute(args, money_config, out)
    text = out.getvalue()
    assert "set the APY of Cash Plus to 4.00%" in text
    assert "recorded a 2026 contribution to Roth IRA" in text
    brain = Brain.open(money_config.paths.state_db)
    assert sum(c.amount for c in holdings.contributions(brain, 2026)) == pytest.approx(2550)
    brain.close()


def test_hugo_money_list_never_repeats_a_name(money_config: AppConfig) -> None:
    brain = Brain.open(money_config.paths.state_db)
    run = owner_run(brain)
    holdings.add_account(brain, run, "Brokerage", "brokerage")
    holdings.add_account(brain, run, "Fidelity", "roth_ira")
    assert view.account_label(holdings.Account(9, "Cash Plus", holdings.AccountKind.CASH)) == (
        "Cash Plus"
    )
    brain.finish_run(run, RunStatus.DONE)
    brain.close()
    out = io.StringIO()
    money_commands._list(argparse.Namespace(), money_config, out)
    assert "Brokerage (Brokerage)" not in out.getvalue()
    assert re.search(r"^ +\d+  Brokerage$", out.getvalue(), re.M)
    assert "Fidelity (Roth IRA)" in out.getvalue()
    assert "Cash" not in out.getvalue()


# --- settings ----------------------------------------------------------------------------------


def test_the_money_settings_have_defaults_and_are_checked(tmp_path: Path) -> None:
    assert SETTINGS.emergency_fund == 5000
    assert (SETTINGS.core_target, SETTINGS.single_stock_max, SETTINGS.rebalance_band) == (
        70,
        10,
        5,
    )
    with pytest.raises(ConfigError, match="core_target"):
        MoneyConfig(dir=tmp_path, core_target=120)
    loaded = load_config(REPO / "hugo.toml")
    assert loaded.money.emergency_fund == 5000
    assert loaded.money.profile == "aggressive"


# --- risk from today's mix -------------------------------------------------------------------


def closes(ticker: str, count: int, *, drift: float = 0.0004) -> list[Close]:
    return walk(ticker, trading_days(TODAY, count), start=100.0, drift=drift)


def mix(
    brain: Brain, prices: dict[str, list[Close]], *, cash_apy: float | None = None
) -> dict[str, dict[str, float]]:
    return quant.mix_risk(
        holdings.accounts(brain),
        holdings.lots(brain),
        holdings.cash_history(brain),
        {}
        if cash_apy is None
        else {
            a.id: holdings.Apy(a.id, cash_apy, TODAY)
            for a in holdings.accounts(brain)
            if a.kind == holdings.AccountKind.CASH
        },
        prices,
        benchmark="VTI",
        end=TODAY,
    )


def test_a_new_account_has_risk_from_its_first_day(brain: Brain) -> None:
    run = owner_run(brain)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    holdings.buy(
        brain,
        run,
        broker,
        ticker="XOM",
        shares="10",
        cost_per_share="100",
        bought_on=TODAY,
        today=TODAY,
    )
    found = mix(brain, {"XOM": closes("XOM", 400), "VTI": closes("VTI", 400)})
    risk = found[broker.scope]
    assert risk["mix_days"] >= 360  # a year of XOM's closes, though it was bought today
    assert {"mix_volatility", "mix_max_drawdown", "mix_beta", "mix_var_95"} <= set(risk)
    assert not any(name.startswith("mix_new:") for name in risk)
    assert risk["mix_var_95_usd"] == pytest.approx(risk["mix_var_95"] * risk["mix_value"])
    assert found[quant.TOTAL]["mix_volatility"] == pytest.approx(risk["mix_volatility"])


def test_a_short_history_shortens_the_window_and_names_the_ticker(brain: Brain) -> None:
    run = owner_run(brain)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    for ticker in ("VTI", "NEWCO"):
        holdings.buy(
            brain,
            run,
            broker,
            ticker=ticker,
            shares="10",
            cost_per_share="100",
            bought_on=TODAY,
            today=TODAY,
        )
    newco = closes("NEWCO", 126)
    risk = mix(brain, {"VTI": closes("VTI", 400), "NEWCO": newco})[broker.scope]
    assert "mix_new:NEWCO" in risk
    assert risk["mix_days"] == (TODAY - newco[0].day).days  # never padded before its first close
    note = view._risk_note(risk, has_shares=True, has_metrics=True)
    assert note == "today's mix over 6 months, NEWCO is new"


def test_too_few_closes_give_no_numbers_and_say_why(brain: Brain) -> None:
    run = owner_run(brain)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    holdings.buy(
        brain,
        run,
        broker,
        ticker="NEWCO",
        shares="1",
        cost_per_share="100",
        bought_on=TODAY,
        today=TODAY,
    )
    risk = mix(brain, {"NEWCO": closes("NEWCO", 10), "VTI": closes("VTI", 400)})[broker.scope]
    assert "mix_volatility" not in risk
    assert view._risk_note(risk, has_shares=True, has_metrics=True).endswith(
        "too few closes yet for risk numbers"
    )


def test_cash_is_a_steady_part_and_cash_alone_has_no_risk(brain: Brain) -> None:
    run = owner_run(brain)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    cash = holdings.add_account(brain, run, "Cash Plus", "cash")
    holdings.buy(
        brain,
        run,
        broker,
        ticker="VTI",
        shares="10",
        cost_per_share="100",
        bought_on=TODAY,
        today=TODAY,
    )
    prices = {"VTI": closes("VTI", 400)}
    stocks_only = mix(brain, prices)[quant.TOTAL]["mix_volatility"]
    holdings.set_cash(brain, run, cash, amount="100000", as_of=TODAY, today=TODAY)
    found = mix(brain, prices, cash_apy=0.04)
    assert cash.scope not in found  # cash alone does not swing
    assert found[quant.TOTAL]["mix_volatility"] < stocks_only / 10  # mostly steady cash
    assert found[quant.TOTAL]["mix_value"] == pytest.approx(100000 + 10 * prices["VTI"][-1].close)


# --- the page per account --------------------------------------------------------------------


def test_each_account_gets_its_own_scope(brain: Brain, money_config: AppConfig) -> None:
    accounts = portfolio(brain)
    daily(brain, money_config)
    data = page(brain)
    assert set(data.scopes) == {"all", *(str(a.id) for a in accounts.values())}
    whole = data.scopes["all"]
    broker = data.scopes[str(accounts["broker"].id)]
    cash = data.scopes[str(accounts["cash"].id)]
    assert whole.lead.startswith("3 accounts")
    assert broker.lead.startswith("Brokerage · first lot Dec 1, 2025")
    assert cash.lead == "Cash Plus · your emergency fund · 3.5% APY"
    assert [r.ticker for r in broker.holdings] == ["VTI", "XOM"]
    assert whole.risk
    assert broker.risk
    assert not cash.risk
    assert cash.risk_note == "cash does not swing, so there are no risk numbers"
    assert whole.risk_note == "today's mix over the past year"
    assert {t.source for t in whole.risk} == {"computed", "common guidance"}
    assert whole.series[-1][2] == pytest.approx(  # paid in: the lots' cost plus the cash
        40 * 205 + 25 * 98 + 120 * 54.5 + 6250
    )
    assert len(whole.series) < 80  # about three months of closes
    assert data.fund == view.Meter("Emergency fund", 6250, 5000, "your setting")
    assert data.roth is not None
    assert (data.roth.value, data.roth.goal) == (2050, 7500)


def test_targets_flag_drift_and_a_stock_over_its_limit(
    brain: Brain, money_config: AppConfig
) -> None:
    accounts = portfolio(brain)
    daily(brain, money_config)
    broker = page(brain).scopes[str(accounts["broker"].id)].targets
    assert broker is not None
    rows = {r.name: r for r in broker.rows}
    assert rows["XOM"].limit
    assert rows["XOM"].flag == "over"
    assert rows["XOM"].hot
    assert rows["Core funds"].share + rows["Single stocks"].share == pytest.approx(1.0)
    assert rows["Core funds"].flag.startswith("+")
    assert rows["Core funds"].hot
    assert broker.next_step.startswith("Next contribution: putting it into a single stock")
    cash = page(brain).scopes[str(accounts["cash"].id)].targets
    assert cash is not None
    assert cash.scope_note == "all accounts"


def test_no_irs_limit_is_carried_into_a_year_it_does_not_name(
    brain: Brain, money_config: AppConfig
) -> None:
    portfolio(brain)
    later = view.money(
        brain, zone=ZONE, now=datetime(2030, 2, 1, 12, tzinfo=UTC), settings=SETTINGS
    )
    assert later.roth is not None
    assert later.roth.goal is None
    assert later.roth.value == 0
    html = tab.accounts_panel(later)
    assert "no IRS limit stored for 2030" in html


def test_swing_words_follow_the_number() -> None:
    assert view.swing_words(0.06) == "calmer than the market's usual 15 to 20%"
    assert view.swing_words(0.17) == "about the market's usual 15 to 20%"
    assert view.swing_words(0.34) == "about twice the market's usual 15 to 20%"
    assert view.swing_words(0.52) == "about 3 times the market's usual 15 to 20%"


# --- the board -------------------------------------------------------------------------------


def test_the_picker_shows_one_account_and_never_echoes_a_bad_choice(
    brain: Brain, money_config: AppConfig
) -> None:
    accounts = portfolio(brain)
    daily(brain, money_config)
    data = page(brain)
    cash_id = str(accounts["cash"].id)
    html = tab.main(data, csrf="t", today="2026-12-16", account=cash_id)
    assert f'<option value="{cash_id}" selected>Cash Plus</option>' in html
    assert 'data-pick="money"' in html
    assert 'method="get" action="/money"' in html
    assert "cash does not swing" in html
    assert "about $18 interest a month at 3.5%" in html
    assert "Holdings" not in html.split("Record a change")[0]
    evil = '"><script>alert(1)</script>'
    fallback = tab.main(data, csrf="t", today="2026-12-16", account=evil)
    assert "<script" not in fallback
    assert "alert(1)" not in fallback
    assert '<option value="all" selected>All accounts</option>' in fallback


def test_the_money_tab_draws_with_classes_only(brain: Brain, money_config: AppConfig) -> None:
    accounts = portfolio(brain)
    daily(brain, money_config)
    data = page(brain)
    for key in ("all", *(str(a.id) for a in accounts.values())):
        html = tab.main(data, csrf="t", today="2026-12-16", account=key)
        assert "style=" not in html  # the CSP allows no inline style
        assert "<script" not in html
        assert "Brokerage (Brokerage)" not in html
        assert html.count('id="v-fill"') == 1  # one gradient, one id
    html = tab.main(data, csrf="t", today="2026-12-16", account="all")
    assert "Risk, in plain words" in html
    assert "today&#x27;s mix over the past year" in html
    assert "found by code · not advice" in html
    assert "$5,450 left this year" in html
    assert "IRS limit" in html
    assert "$6,250 of $5,000 target" in html
    assert "your setting" in html
    assert re.search(r"cost \+ cash \$[\d,]+</text>", html)  # All holds cash, so says so
    broker = tab.main(data, csrf="t", today="2026-12-16", account=str(accounts["broker"].id))
    assert re.search(r">cost \$[\d,]+</text>", broker)
    assert 'name="view" value="all"' in html
    assert "not advice" in html.split('id="tgt-h"')[1].split("</h2>")[0]


def test_board_js_remembers_the_account_without_inline_script() -> None:
    script = (REPO / "src/hugo/board/static/board.js").read_text()
    assert 'select[data-pick="money"]' in script
    assert "localStorage" in script
    assert "location.replace" in script


def test_an_idea_shows_the_models_reason_only_when_it_passed_its_checks(
    brain: Brain, money_config: AppConfig
) -> None:
    portfolio(brain)
    daily(brain, money_config)
    found = page(brain).matches
    xom = next(m for m in found if (m.rule, m.ticker) == ("concentration", "XOM"))
    assert not any(m.rule == "concentration" and m.ticker == "VTI" for m in found)  # a core fund
    assert xom.reason is None
    html = tab.ideas_panel(found)
    assert tab.MODEL_STAMP not in html  # no reason yet: nothing extra
    share = xom.facts["share of invested value"]
    said = f"XOM is {share} of invested value, above the 10% <single-stock> max."
    for line, shown in ((said, True), ("XOM is 99.9% of invested value.", False)):
        brain.conn.execute(
            "UPDATE money_matches SET reason = ? WHERE rule = 'concentration' AND ticker = 'XOM'",
            (line,),
        )
        html = tab.ideas_panel(page(brain).matches)
        assert (tab.MODEL_STAMP in html) is shown
        assert ("&lt;single-stock&gt;" in html) is shown  # escaped like every stored value
        assert "99.9%" not in html  # a number the facts do not hold is never shown


def test_ideas_and_headlines_fold_all_but_the_top_three() -> None:
    def ideas(n: int) -> str:
        return tab.ideas_panel(
            [view.MatchRow("overlap", "t", f"TK{i}", "", {}, None, new=False) for i in range(n)]
        )

    def news(n: int) -> str:
        row = view.HeadlineRow("t", "https://news.example/", "s", "market", None, None, None)
        return tab.headlines_panel([replace(row, title=f"TK{i}") for i in range(n)], "2026-12-30")

    for panel in (ideas, news):
        assert "<details" not in panel(3)
        shown, folded = panel(5).split("<details")
        assert [f"TK{i}" in shown for i in range(5)] == [True, True, True, False, False]
        assert "Show all 5" in folded
        assert "TK3" in folded
        assert "TK4" in folded


def test_a_figure_that_rounds_to_zero_never_shows_a_minus_sign() -> None:
    assert view.percent(-0.00004, sign=True) == "0.0%"
    assert view.percent(0.00004, sign=True) == "0.0%"
    assert view.percent(-0.0123) == "-1.2%"
    assert view.percent(0.0123, sign=True) == "+1.2%"
    assert view.dollars(-0.001, sign=True) == "$0.00"
    assert view.dollars(-1.5) == "-$1.50"
    assert view.dollars(2.0, sign=True) == "+$2.00"


def test_one_accounts_page_says_its_ideas_cover_all_accounts(
    brain: Brain, money_config: AppConfig
) -> None:
    accounts = portfolio(brain)
    daily(brain, money_config)
    data = page(brain)
    every = tab.main(data, csrf="t", today="2026-12-16", account="all")
    assert "found by code · not advice" in every
    one = tab.main(data, csrf="t", today="2026-12-16", account=str(accounts["broker"].id))
    assert "found by code · all accounts · not advice" in one


def test_cash_is_named_dated_and_split_from_investments(
    brain: Brain, money_config: AppConfig
) -> None:
    accounts = portfolio(brain)
    run = brain.start_run(holdings.MONEY_SKILL, dry_run=False)
    checking = holdings.add_account(brain, run, "Checking", "cash")
    holdings.set_cash(brain, run, checking, amount="1,000", as_of="2026-01-05", today=TODAY)
    daily(brain, money_config)
    data = page(brain)
    total = data.scopes["all"]
    assert total.value is not None
    html = tab.main(data, csrf="t", today="2026-12-16")
    assert "Total: investments + cash" in html
    invested = view.whole(total.value - 7250)
    assert f"Invested <b>{invested}</b></span> <span>Cash in bank accounts <b>$7,250</b>" in html
    assert "Counts Cash Plus and Checking" in html
    assert "You entered this on Jan 5" in html
    assert "A cash balance changed" not in html

    # A newer balance shows at once; the total says it follows.
    holdings.set_cash(brain, run, checking, amount="400", as_of=TODAY, today=TODAY)
    data = page(brain)
    assert data.scopes[str(checking.id)].value == 400
    assert "A cash balance changed" in tab.main(data, csrf="t", today="2026-12-16")
    assert data.scopes[str(accounts["broker"].id)].cash_as_of is None
    own = tab.main(data, csrf="t", today="2026-12-16", account=str(checking.id))
    assert "$400 of $5,000 target" not in own  # the target covers both cash accounts
