"""The Money tab and the morning brief card, drawn by code from `hugo.money.view`.

Every number and word shown was entered by the owner, fetched, or computed by code: the tab
shows no model text. One page shows All accounts or one account, picked with `?account=`.
Charts and bars are inline SVG with classes and attributes only (the board's CSP allows no
inline style), and every stored value is escaped. A headline's link is shown only if it is
http or https, which the schema also enforces.
"""

import math
from collections.abc import Sequence
from datetime import date
from html import escape

from hugo.money.holdings import KIND_NAMES, AccountKind
from hugo.money.view import (
    ALL,
    HeadlineRow,
    MatchRow,
    Meter,
    MoneyPage,
    Scope,
    TargetRow,
    Targets,
    cash_label,
    dollars,
    percent,
    rate,
    whole,
)

MAX_POINTS = 1500
HOVER_POINTS = 60
MODEL_STAMP = "written by the local model, checked against the figures"  # as on Ask Hugo


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _day(text: str) -> str:
    return date.fromisoformat(text[:10]).strftime("%b %-d, %Y")


def _short(text: str) -> str:
    return date.fromisoformat(text[:10]).strftime("%b %-d")


def _link(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def _thin[T](points: Sequence[T], limit: int) -> list[T]:
    if len(points) <= limit:
        return list(points)
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


# --- charts ------------------------------------------------------------------------------------


HERO_W, HERO_H = 688, 248
HERO_L, HERO_R, HERO_T, HERO_B = 52, 4, 28, 40  # room for y labels, the cost label, the dates


def _nice_step(span: float, wanted: int = 3) -> float:
    raw = span / wanted
    power = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


def _tick(value: float, step: float) -> str:
    if abs(value) >= 1e6:
        return f"${value / 1e6:.{1 if step < 1e6 else 0}f}M"
    if abs(value) >= 1e3:
        text = f"{value / 1e3:.1f}" if step % 1000 else f"{value / 1e3:.0f}"
        return f"${text}k"
    return f"${value:.0f}"


def _ends(first: str, last: str) -> tuple[str, str]:
    """The chart's end dates, with the year when the range crosses one."""
    if first[:4] != last[:4]:
        return _day(first), _day(last)
    return _short(first), _short(last)


def value_chart(
    series: Sequence[tuple[str, float, float]],
    *,
    cost_line: bool,
    cost_name: str = "cost",
    legend: bool = True,
    width: int = HERO_W,
    height: int = HERO_H,
) -> str:
    """Dollar value over time, a line with a soft fill and a dot at the newest close, against
    what was paid in as a dashed line labelled at its end. Ticks are round dollars on a muted
    grid. The Money tab's hero and Ask Hugo's line charts both draw with this."""
    if len(series) < 2:
        return '<p class="empty">The chart starts after two closes.</p>'
    points = _thin(series, MAX_POINTS)
    seen = [v for _, v, _ in points] + ([c for _, _, c in points] if cost_line else [])
    low, high = min(seen), max(seen)
    pad = (high - low) * 0.08 or max(high * 0.02, 1.0)
    low, high = max(low - pad, 0.0), high + pad
    bottom_pad = HERO_B if legend else 28
    plot_w, plot_h = width - HERO_L - HERO_R, height - HERO_T - bottom_pad
    bottom = HERO_T + plot_h

    def x(i: int) -> float:
        return HERO_L + plot_w * i / (len(points) - 1)

    def y(value: float) -> float:
        return HERO_T + plot_h * (1 - (value - low) / (high - low))

    step = _nice_step(high - low)
    first = math.ceil(low / step) * step
    ticks = [first + step * k for k in range(int((high - first) // step) + 1)]
    grid = "".join(
        f'<line class="grid" x1="{HERO_L}" x2="{width - HERO_R}" y1="{y(v):.1f}" '
        f'y2="{y(v):.1f}"/><text class="axis" x="0" y="{y(v) + 4:.1f}">{_e(_tick(v, step))}</text>'
        for v in ticks
    )
    line = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v, _) in enumerate(points))
    area = f"{x(0):.1f},{bottom} {line} {x(len(points) - 1):.1f},{bottom}"
    last = points[-1]
    cost = ""
    if cost_line:
        cost_points = " ".join(f"{x(i):.1f},{y(c):.1f}" for i, (_, _, c) in enumerate(points))
        label_y = y(last[2]) - 8 if y(last[2]) - 8 > 12 else y(last[2]) + 16
        cost = (
            f'<polyline class="c-line" points="{cost_points}"/>'
            f'<text class="axis" x="{width - HERO_R}" y="{label_y:.1f}" text-anchor="end">'
            f"{_e(cost_name)} {_e(whole(last[2]))}</text>"
        )
    hover = "".join(
        f'<rect class="hit" x="{x(points.index(p)) - 6:.1f}" y="{HERO_T}" width="12" '
        f'height="{plot_h}"><title>{_e(_day(p[0]))}: value {_e(dollars(p[1]))}'
        + (f", {_e(cost_name)} {_e(dollars(p[2]))}" if cost_line else "")
        + "</title></rect>"
        for p in _thin(points, HOVER_POINTS)
    )
    mid = HERO_L + plot_w / 2
    key_y = height - 6
    key = ""
    if legend:
        key = (
            f'<line class="v-key" x1="{mid - 72}" x2="{mid - 56}" y1="{key_y - 4}" '
            f'y2="{key_y - 4}"/><text class="axis" x="{mid - 48}" y="{key_y}">value</text>'
        )
    if legend and cost_line:
        key += (
            f'<line class="c-key" x1="{mid + 4}" x2="{mid + 20}" y1="{key_y - 4}" '
            f'y2="{key_y - 4}"/><text class="axis" x="{mid + 28}" y="{key_y}">'
            f"{_e(cost_name)}</text>"
        )
    start, end = _ends(points[0][0], last[0])
    said = f"Value {dollars(last[1])} on {_day(last[0])}" + (
        f", against {cost_name} {dollars(last[2])}" if cost_line else ""
    )
    return (
        f'<svg class="hero-chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_e(said)}"><defs><linearGradient id="v-fill" x1="0" x2="0" y1="0" '
        'y2="1"><stop class="v-fill-top" offset="0"/><stop class="v-fill-end" offset="1"/>'
        f'</linearGradient></defs>{grid}<polygon class="v-area" points="{area}"/>{cost}'
        f'<polyline class="v-line" points="{line}"/>'
        f'<circle class="v-dot" cx="{x(len(points) - 1):.1f}" cy="{y(last[1]):.1f}" r="4"/>'
        f'<text class="axis" x="0" y="{key_y}">{_e(start)}</text>'
        f'<text class="axis" x="{width - HERO_R}" y="{key_y}" text-anchor="end">'
        f"{_e(end)}</text>{key}{hover}</svg>"
    )


def meter(share: float, label: str) -> str:
    """A bar toward a goal, drawn as SVG so its width needs no inline style."""
    width = min(max(share, 0.0), 1.0) * 100
    fill = f'<rect class="fill" width="{width:.2f}%" height="100%" rx="4"/>' if width else ""
    return (
        f'<svg class="meter" role="img" aria-label="{_e(label)}">'
        f'<rect class="track" width="100%" height="100%" rx="4"/>{fill}</svg>'
    )


def headline_row(item: HeadlineRow) -> str:
    about = ""
    if item.about:
        tone = " key" if item.matters else ""
        about = f'<span class="tag{tone}">{_e(item.about)}</span>'
    when = f" · {_e(_short(item.published_at))}" if item.published_at else ""
    title = (
        f'<a href="{_e(item.link)}" target="_blank" rel="noopener noreferrer">{_e(item.title)}</a>'
        if _link(item.link)
        else _e(item.title)
    )
    return (
        f'<li class="news"><span class="t">{title}</span>'
        f'<span class="stamp">{_e(item.source)}{when} {about}</span></li>'
    )


def _tone(value: float | None) -> str:
    if value is None or round(value * 1000) == 0:
        return ""
    return "good" if value > 0 else "bad"


def _src(source: str, name: str) -> str:
    return f'<span class="src"><b>{_e(source)}</b> · {_e(name)}</span>'


def picker(page: MoneyPage, chosen: Scope) -> str:
    """The account picker: a GET form, so `?account=` names the choice; board.js submits it on
    change and remembers it in this browser."""
    options = "".join(
        f'<option value="{_e(scope.key)}"{" selected" if scope.key == chosen.key else ""}>'
        f"{_e(scope.name)}</option>"
        for scope in page.scopes.values()
    )
    return (
        '<form class="pick" method="get" action="/money"><label><span class="sr">Account</span>'
        f'<select name="account" data-pick="money">{options}</select></label>'
        '<noscript><button class="btn small" type="submit">Show</button></noscript></form>'
    )


TOTAL = "Total: investments + cash"


def _typed(as_of: str | None) -> str:
    """Where a cash balance comes from: Hugo has no link to a bank."""
    return f"You entered this on {_short(as_of)}" if as_of else "No balance entered yet"


def _what(page: MoneyPage, scope: Scope, value: float) -> tuple[str, str]:
    """What the big number is, and the investments and cash in it."""
    if scope.kind == AccountKind.CASH.value:
        return f"{scope.name} balance · {_typed(scope.cash_as_of)}", ""
    label = TOTAL if scope.kind is None else f"{scope.name} value"
    split = ""
    if scope.cash > 0:
        cash = cash_label(page.accounts) if scope.kind is None else "Cash"
        split = (
            f'<p class="split"><span>Invested <b>{_e(whole(value - scope.cash))}</b></span> '
            f"<span>{_e(cash)} <b>{_e(whole(scope.cash))}</b></span></p>"
        )
    if scope.kind is None and abs(sum(a.cash or 0.0 for a in page.accounts) - scope.cash) >= 0.01:
        split += '<p class="src">A cash balance changed. This total follows at the next update.</p>'
    return label, split


def hero(page: MoneyPage, scope: Scope, today: str) -> str:
    if scope.value is None:
        return '<p class="empty">No values yet: the daily job computes them.</p>'
    label, split = _what(page, scope, scope.value)
    parts = [f'<span class="big">{_e(whole(scope.value))}</span>']
    if scope.kind == AccountKind.CASH.value:
        fund = page.fund
        # The target covers all cash, so it is measured here only when this is all of it.
        if fund is not None and fund.goal and fund.value == scope.value:
            tone = "good" if scope.value >= fund.goal else ""
            parts.append(
                f'<span class="chg {tone}">{_e(whole(scope.value))} of '
                f"{_e(whole(fund.goal))} target</span>"
            )
        if scope.apy:
            monthly = scope.value * scope.apy / 12
            parts.append(
                f'<span class="chg muted">about {_e(whole(monthly))} interest a month at '
                f"{_e(rate(scope.apy))}</span>"
            )
        else:
            parts.append('<span class="chg muted">no APY entered yet</span>')
    else:
        if scope.gain is not None:
            pct = f" ({percent(scope.gain_pct, sign=True)})" if scope.gain_pct is not None else ""
            parts.append(
                f'<span class="chg {_tone(scope.gain)}">'
                f"{_e(whole(scope.gain, sign=True))}{_e(pct)} vs cost</span>"
            )
        if scope.day_return is not None and scope.day:
            when = "today" if scope.day == today else _short(scope.day)
            parts.append(
                f'<span class="chg muted">{_e(when)} '
                f"{_e(percent(scope.day_return, sign=True))}</span>"
            )
    # The line is what was paid in; with cash in the scope it counts the cash too, and says so.
    name = "cost + cash" if scope.holdings and scope.cash > 0 else "cost"
    chart = value_chart(scope.series, cost_line=bool(scope.holdings), cost_name=name)
    return (
        f'<p class="hero-k">{_e(label)}</p><div class="hero">{"".join(parts)}</div>{split}{chart}'
    )


def _fund_meter(fund: Meter, names: Sequence[str]) -> str:
    goal = fund.goal or 0.0
    share = fund.value / goal if goal else 1.0
    said = f"{whole(fund.value)} of {whole(goal)} target"
    whose = f"Counts {' and '.join(names)}"
    return (
        f'<div class="acct-row"><span>{_e(fund.label)}</span>'
        f'<span class="mono">{_e(said)}</span></div>{meter(share, said)}'
        f'<span class="src">{_e(whose)} · target is <b>{_e(fund.source)}</b></span>'
    )


def _roth_meter(roth: Meter) -> str:
    if roth.goal is None:
        return (
            f'<div class="acct-row"><span>{_e(roth.label)}</span>'
            f'<span class="mono">{_e(whole(roth.value))}</span></div>'
            f'<span class="src">no IRS limit stored for {roth.year}</span>'
        )
    left = roth.goal - roth.value
    said = f"{whole(left)} left this year" if left >= 0 else f"{whole(-left)} over the limit"
    return (
        f'<div class="acct-row"><span>{_e(roth.label)}</span><span class="mono">'
        f"{_e(whole(roth.value))} of {_e(whole(roth.goal))}</span></div>"
        f"{meter(roth.value / roth.goal, f'{whole(roth.value)} of {whole(roth.goal)}')}"
        f'<span class="src{" bad" if left < 0 else ""}">{_e(said)} · '
        f"<b>{_e(roth.source)}</b></span>"
    )


def accounts_panel(page: MoneyPage) -> str:
    cash_names = [a.name for a in page.accounts if a.kind == AccountKind.CASH.value]
    items = []
    for account in page.accounts:
        value = whole(account.value) if account.value is not None else "-"
        head = (
            f'<div class="acct-row"><span>{_e(account.name)}</span>'
            f'<span class="mono">{_e(value)}</span></div>'
        )
        if account.kind == AccountKind.CASH.value:
            apy = (
                f'<span class="stamp" title="as of {_e(_day(account.apy_as_of or ""))}">'
                f"{_e(rate(account.apy))} APY</span>"
                if account.apy is not None
                else '<span class="stamp">no APY entered</span>'
            )
            body = f'<span class="stamp">{_e(_typed(account.cash_as_of))}</span>{apy}'
        elif account.gain_pct is not None:
            body = (
                f'<span class="chg {_tone(account.gain_pct)}">'
                f"{_e(percent(account.gain_pct, sign=True))} vs cost</span>"
            )
        else:
            body = '<span class="stamp">no cost yet</span>'
        items.append(f'<div class="acct">{head}{body}</div>')
    if page.fund is not None:
        items.append(f'<div class="acct">{_fund_meter(page.fund, cash_names)}</div>')
    if page.roth is not None:
        items.append(f'<div class="acct">{_roth_meter(page.roth)}</div>')
    return (
        '<section class="panel accts" aria-labelledby="accts-h"><h2 id="accts-h">Accounts</h2>'
        f"{''.join(items)}</section>"
    )


def risk_section(scope: Scope) -> str:
    tiles = "".join(
        f'<div class="rtile"><span class="lbl">{_e(t.label)}</span>'
        f'<span class="v{" " + t.tone if t.tone else ""}">{_e(t.text)}</span>'
        f'<span class="say">{_e(t.say)}</span>{_src(t.source, t.name)}</div>'
        for t in scope.risk
    )
    grid = f'<div class="risk">{tiles}</div>' if tiles else ""
    return (
        '<section class="risk-sec" aria-labelledby="risk-h"><h2 class="sec" id="risk-h">'
        f'Risk, in plain words<span class="stamp">{_e(scope.risk_note)}</span></h2>'
        f"{grid}</section>"
    )


SHOWN = 3  # ideas and headlines in view; the rest open in place


def _top(rows: Sequence[str]) -> str:
    """The first few rows, and the rest behind one control, which works without a script."""
    if len(rows) <= SHOWN:
        return "".join(rows)
    return (
        f'{"".join(rows[:SHOWN])}<details class="rest"><summary>'
        f'<span class="closed">Show all {len(rows)}</span><span class="opened">Show top {SHOWN}'
        f"</span></summary>{''.join(rows[SHOWN:])}</details>"
    )


def targets_panel(page: MoneyPage, targets: Targets | None) -> str:
    stamp = f"{page.profile} profile · rebalance past {page.band} points · not advice"
    if targets is None:
        body = '<p class="empty">Targets appear once a holding has a price.</p>'
    else:
        rows = "".join(
            f'<div class="tgt"><span{_CORE_TITLE if r.name == "Core funds" else ""}>'
            f"{_e(r.name)}</span>"
            f"{target_bar(r)}"
            f'<span class="d">{_e(percent(r.share))} of {_e(percent(r.target, places=0))}'
            f"{' max' if r.limit else ''}"
            + (
                f' <span class="flag{" hot" if r.hot else ""}">{_e(r.flag)}</span>'
                if r.flag
                else ""
            )
            + "</span></div>"
            for r in targets.rows
        )
        whose = f" · shares of {targets.scope_note}" if targets.scope_note else ""
        body = (
            f'{rows}<p class="src note">{_e(targets.next_step)}{_e(whose)} · <b>common '
            "guidance</b>: no single stock above 5 to 10%, rebalance at about 5 points</p>"
        )
    return (
        '<section class="panel" aria-labelledby="tgt-h"><h2 class="sec" id="tgt-h">Targets'
        f'<span class="stamp">{_e(stamp)}</span></h2>{body}</section>'
    )


_CORE_TITLE = ' title="the funds listed in money/universe.toml; your settings are in hugo.toml"'


def target_bar(row: TargetRow) -> str:
    share = min(max(row.share, 0.0), 1.0) * 100
    mark = min(max(row.target, 0.0), 1.0) * 100
    return (
        f'<svg class="bars" role="img" aria-label="{_e(percent(row.share))} against '
        f'{_e(percent(row.target, places=0))}"><rect class="track" width="100%" height="10" '
        f'y="4" rx="5"/><rect class="fill" width="{share:.2f}%" height="10" y="4" rx="5"/>'
        f'<rect class="mark" x="{mark:.2f}%" width="2" height="18" transform="translate(-1 0)"/>'
        "</svg>"
    )


def ideas_panel(found: Sequence[MatchRow], *, whole_portfolio: bool = True) -> str:
    """The screen's matches. They are found across all accounts, which one account's page
    says, so their shares are not read as the account's own."""
    if not found:
        body = '<p class="empty">No ideas today.</p>'
    else:
        body = _top(
            [
                f'<div class="idea"><div class="t"><b class="mono">{_e(m.ticker)}</b>'
                f'<span class="muted">{_e(m.title)}</span>'
                + ('<span class="tag key">new</span>' if m.new else "")
                + '</div><div class="why">'
                + " · ".join(f"{_e(k)} {_e(v)}" for k, v in m.facts.items())
                + "</div>"
                + (
                    f'<p class="said">{_e(m.reason)}</p><span class="stamp">{MODEL_STAMP}</span>'
                    if m.reason
                    else ""
                )
                + "</div>"
                for m in found
            ]
        )
    return (
        '<section class="panel" aria-labelledby="ideas-h"><h2 class="sec" id="ideas-h">Ideas'
        f'<span class="stamp">found by code{"" if whole_portfolio else " · all accounts"}'
        f" · not advice</span></h2>{body}</section>"
    )


def headlines_panel(items: Sequence[HeadlineRow], today: str) -> str:
    if not items:
        body = '<p class="empty">No headlines yet. The daily job reads the feeds.</p>'
    else:
        rows = []
        for item in items:
            when = ""
            if item.published_at:
                when = "today" if item.published_at[:10] == today else _short(item.published_at)
            about = " · ".join(x for x in (item.about or item.source, when) if x)
            title = (
                f'<a href="{_e(item.link)}" target="_blank" rel="noopener noreferrer">'
                f"{_e(item.title)}</a>"
                if _link(item.link)
                else f"<span>{_e(item.title)}</span>"
            )
            rows.append(f'<div class="hl"><span class="stamp">{_e(about)}</span>{title}</div>')
        body = _top(rows)
    return (
        '<section class="panel news-panel" aria-labelledby="news-h"><h2 class="sec" '
        'id="news-h">Headlines<span class="stamp">as published</span></h2>'
        f"{body}</section>"
    )


def _shares(n: float) -> str:
    return f"{n:,.4f}".rstrip("0").rstrip(".")


def holdings_table(scope: Scope) -> str:
    rows = "".join(
        f'<tr><td class="mono">{_e(r.ticker)}</td><td class="num sub">{_e(_shares(r.shares))}</td>'
        f'<td class="num sub">{r.lots}</td>'
        f'<td class="num sub">{_e(dollars(r.cost / r.shares))}</td>'
        f'<td class="num">{_e(whole(r.value) if r.value is not None else "no price")}</td>'
        f'<td class="num chg {_tone(r.gain_pct)}">'
        f"{_e(percent(r.gain_pct, sign=True) if r.gain_pct is not None else '-')}</td></tr>"
        for r in scope.holdings
    )
    lots = sum(r.lots for r in scope.holdings)
    return (
        '<section class="panel" aria-labelledby="hold-h"><h2 class="sec" id="hold-h">Holdings'
        f'<span class="stamp">entered by you · {lots} lot{"s" if lots != 1 else ""}</span></h2>'
        '<div class="table"><table class="lots"><thead><tr><th>Holding</th>'
        + "".join(
            f'<th class="num">{h}</th>' for h in ("Shares", "Lots", "Avg cost", "Value", "Gain")
        )
        + f"</tr></thead><tbody>{rows}</tbody></table></div></section>"
    )


def _options(page: MoneyPage, *, holds_shares: bool) -> str:
    return "".join(
        f'<option value="{_e(a.name)}">{_e(a.name)}</option>'
        for a in page.accounts
        if not holds_shares or a.kind != AccountKind.CASH.value
    )


def forms(page: MoneyPage, csrf: str, today: str, view: str = "all") -> str:
    token = (
        f'<input type="hidden" name="csrf" value="{_e(csrf)}">'
        f'<input type="hidden" name="view" value="{_e(view)}">'
    )
    kinds = "".join(f'<option value="{k.value}">{_e(n)}</option>' for k, n in KIND_NAMES.items())
    trade = _options(page, holds_shares=True)
    every = _options(page, holds_shares=False)

    def field(name: str, label: str, kind: str = "text", extra: str = "") -> str:
        return (
            f'<label><span>{_e(label)}</span><input name="{name}" type="{kind}" required '
            f'autocomplete="off"{extra}></label>'
        )

    number = ' inputmode="decimal" pattern="[0-9,]*[.]?[0-9]*"'
    date_extra = f' value="{_e(today)}" max="{_e(today)}"'
    account_form = (
        f'<form method="post" action="/money/account" class="mform">{token}'
        "<h3>Add an account</h3>"
        + field("name", "Name, in words", extra=' maxlength="40" placeholder="Brokerage"')
        + f'<label><span>Kind</span><select name="kind">{kinds}</select></label>'
        '<p class="hint">Never an account number</p>'
        '<button class="btn small" type="submit">Add account</button></form>'
    )
    if not page.accounts:
        return f'<div class="mforms one">{account_form}</div>'
    pick = f'<label><span>Account</span><select name="account">{trade}</select></label>'
    pick_all = f'<label><span>Account</span><select name="account">{every}</select></label>'
    buy = (
        f'<form method="post" action="/money/buy" class="mform">{token}<h3>Bought</h3>{pick}'
        + field("ticker", "Ticker", extra=' maxlength="10" placeholder="VTI"')
        + field("shares", "Shares", extra=number)
        + field("cost", "Cost per share", extra=number)
        + field("date", "Date", "date", date_extra)
        + '<button class="btn small" type="submit">Record lot</button></form>'
    )
    sell = (
        f'<form method="post" action="/money/sell" class="mform">{token}<h3>Sold</h3>{pick}'
        + field("ticker", "Ticker", extra=' maxlength="10"')
        + field("shares", "Shares", extra=number)
        + field("price", "Price per share", extra=number)
        + field("date", "Date", "date", date_extra)
        + '<button class="btn small" type="submit">Record sale</button></form>'
    )
    cash = (
        f'<form method="post" action="/money/cash" class="mform">{token}<h3>Cash balance</h3>'
        f"{pick_all}"
        + field("amount", "Balance", extra=number)
        + field("date", "As of", "date", date_extra)
        + '<button class="btn small" type="submit">Set cash</button></form>'
    )
    return f'<div class="mforms">{buy}{sell}{cash}{account_form}</div>'


def stale_note(page: MoneyPage) -> str:
    if not page.stale:
        return ""
    since = f" Values use the {_day(page.prices_day)} close." if page.prices_day else ""
    text = f"Prices not updated: the last fetch failed.{since}"
    return f'<p class="flash bad" role="alert">{_e(text)}</p>'


def main(page: MoneyPage, *, csrf: str, today: str, account: str | None = None) -> str:
    """The Money tab's content, inside the board's frame, for All accounts or one account."""
    if page.empty:
        return (
            "<h1>Money</h1>"
            '<p class="lead">Enter your holdings to start: an account, then what you bought. '
            "Hugo fetches closes after the market closes and does the math.</p>"
            f'<section class="panel">{forms(page, csrf, today)}</section>'
        )
    scope = page.scope(account)
    assert scope is not None  # an account gives the page an All accounts scope
    lead = scope.lead  # the prices' close and next update are in the top bar
    if page.missing:
        lead += f" · no close yet for {', '.join(page.missing)}"
    targets = targets_panel(page, scope.targets)
    ideas = ideas_panel(page.matches, whole_portfolio=scope.key == ALL)
    news = headlines_panel(page.headlines, today)
    # Side by side, each as tall as its own content. Cash only has no holdings to list.
    if scope.holdings:
        held = f'<div class="grid2 pair">{targets}{holdings_table(scope)}</div>'
    else:
        held = f'<div class="solo">{targets}</div>'
    lower = f'{held}<div class="grid2 pair">{ideas}{news}</div>'
    return (
        f'<div class="mhead"><h1>Money</h1>{picker(page, scope)}</div>'
        f'<p class="lead">{_e(lead)}</p>{stale_note(page)}'
        '<div class="grid2"><section class="panel first" aria-label="Value">'
        f"{hero(page, scope, today)}</section>{accounts_panel(page)}</div>"
        f"{risk_section(scope)}{lower}"
        '<section class="panel last" aria-labelledby="rec-h"><div class="run-head">'
        '<h2 id="rec-h">Record a change</h2><span class="stamp">what you did at Vanguard; '
        f"Hugo cannot trade</span></div>{forms(page, csrf, today, scope.key)}</section>"
    )


# --- Home ------------------------------------------------------------------------------------


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def portfolio_stat(page: MoneyPage) -> str:
    """Home's header number for money: what the holdings were worth at the newest close."""
    if page.empty:
        figure, line = "None", "no accounts yet"
    elif page.value is None:
        figure, line = "-", "waiting for prices"
    else:
        figure = dollars(page.value)
        if page.stale:
            line = "prices not updated"
        elif page.prices_day:
            line = f"{_short(page.prices_day)} close"
        else:
            line = ""
    return (
        '<div class="stat"><span class="k">Portfolio</span>'
        f'<span class="v">{_e(figure)}</span><span class="s">{_e(line)}</span></div>'
    )


__all__ = ["TOTAL", "main", "portfolio_stat"]
