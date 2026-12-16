"""The Money tab and the morning brief card, drawn by code from `hugo.money.view`.

Every number shown was entered by the owner, fetched, or computed by code; the model's only
words are a screen match's one checked line, shown apart from the facts as Hugo's line. Charts
are inline SVG with classes and attributes only (the board's CSP allows no inline style), and
every stored value is escaped. A headline's link is shown only if it is http or https, which
the schema also enforces.
"""

from collections.abc import Sequence
from datetime import date
from html import escape

from hugo.money.holdings import KIND_NAMES, AccountKind
from hugo.money.view import (
    Brief,
    HeadlineRow,
    MatchRow,
    MoneyPage,
    Share,
    dollars,
    percent,
)

CHART_W, CHART_H = 720, 220
DD_H = 96
PAD_L, PAD_R, PAD_T, PAD_B = 64, 16, 12, 24
MAX_POINTS = 1500
HOVER_POINTS = 60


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


def _compact(value: float) -> str:
    if abs(value) >= 1e6:
        return f"${value / 1e6:.1f}M"
    if abs(value) >= 1e3:
        return f"${value / 1e3:.0f}k"
    return f"${value:.0f}"


# --- charts ------------------------------------------------------------------------------------


def value_chart(series: Sequence[tuple[str, float, float]]) -> str:
    """Value and cost over time: one y-axis in dollars, a legend, and the ends labelled."""
    if len(series) < 2:
        return '<p class="empty">The chart starts after two closes.</p>'
    points = _thin(series, MAX_POINTS)
    low = min(min(v, c) for _, v, c in points)
    high = max(max(v, c) for _, v, c in points)
    low, high = (low * 0.98, high * 1.02) if high > low else (low - 1, high + 1)
    plot_w, plot_h = CHART_W - PAD_L - PAD_R, CHART_H - PAD_T - PAD_B

    def x(i: int) -> float:
        return PAD_L + plot_w * i / (len(points) - 1)

    def y(value: float) -> float:
        return PAD_T + plot_h * (1 - (value - low) / (high - low))

    value_path = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v, _) in enumerate(points))
    cost_path = " ".join(f"{x(i):.1f},{y(c):.1f}" for i, (_, _, c) in enumerate(points))
    grid = "".join(
        f'<line class="grid" x1="{PAD_L}" x2="{CHART_W - PAD_R}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
        f'<text class="axis" x="{PAD_L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">'
        f"{_e(_compact(v))}</text>"
        for v in (low + (high - low) * k / 3 for k in range(4))
    )
    dates = (
        f'<text class="axis" x="{PAD_L}" y="{CHART_H - 6}">{_e(_short(points[0][0]))}</text>'
        f'<text class="axis" x="{CHART_W - PAD_R}" y="{CHART_H - 6}" text-anchor="end">'
        f"{_e(_short(points[-1][0]))}</text>"
    )
    hover = "".join(
        f'<rect class="hit" x="{x(points.index(p)) - 6:.1f}" y="{PAD_T}" width="12" '
        f'height="{plot_h}"><title>{_e(_day(p[0]))}: value {_e(dollars(p[1]))}, '
        f"cost {_e(dollars(p[2]))}</title></rect>"
        for p in _thin(points, HOVER_POINTS)
    )
    last = points[-1]
    end = f'<circle class="v-dot" cx="{x(len(points) - 1):.1f}" cy="{y(last[1]):.1f}" r="4"/>'
    return (
        '<div class="chart-legend" aria-hidden="true"><span><i class="v-key"></i>Value</span>'
        '<span><i class="c-key"></i>Cost</span></div>'
        f'<svg class="chart" viewBox="0 0 {CHART_W} {CHART_H}" role="img" '
        f'aria-label="Value {_e(dollars(last[1]))} against cost {_e(dollars(last[2]))} on '
        f'{_e(_day(last[0]))}">{grid}{dates}'
        f'<polyline class="c-line" points="{cost_path}"/>'
        f'<polyline class="v-line" points="{value_path}"/>{end}{hover}</svg>'
    )


def drawdown_chart(series: Sequence[tuple[str, float]]) -> str:
    if len(series) < 2:
        return ""
    points = _thin(series, MAX_POINTS)
    deepest = min(d for _, d in points)
    floor = min(deepest * 1.1, -0.01)
    plot_w, plot_h = CHART_W - PAD_L - PAD_R, DD_H - PAD_T - PAD_B

    def x(i: int) -> float:
        return PAD_L + plot_w * i / (len(points) - 1)

    def y(value: float) -> float:
        return PAD_T + plot_h * (value / floor)

    line = " ".join(f"{x(i):.1f},{y(d):.1f}" for i, (_, d) in enumerate(points))
    area = f"{x(0):.1f},{PAD_T} {line} {x(len(points) - 1):.1f},{PAD_T}"
    worst = min(range(len(points)), key=lambda i: points[i][1])
    return (
        f'<svg class="chart dd" viewBox="0 0 {CHART_W} {DD_H}" role="img" '
        f'aria-label="Drawdown, deepest {_e(percent(deepest))} on {_e(_day(points[worst][0]))}">'
        f'<line class="grid" x1="{PAD_L}" x2="{CHART_W - PAD_R}" y1="{PAD_T}" y2="{PAD_T}"/>'
        f'<text class="axis" x="{PAD_L - 8}" y="{PAD_T + 4}" text-anchor="end">0%</text>'
        f'<text class="axis" x="{PAD_L - 8}" y="{y(deepest) + 4:.1f}" text-anchor="end">'
        f"{_e(percent(deepest, places=0))}</text>"
        f'<polygon class="dd-area" points="{area}"/><polyline class="dd-line" points="{line}"/>'
        f'<text class="axis" x="{PAD_L}" y="{DD_H - 6}">{_e(_short(points[0][0]))}</text>'
        f'<text class="axis" x="{CHART_W - PAD_R}" y="{DD_H - 6}" text-anchor="end">'
        f"{_e(_short(points[-1][0]))}</text></svg>"
    )


def shares(rows: Sequence[Share], label: str) -> str:
    if not rows:
        return '<p class="empty">No values yet.</p>'
    items = "".join(
        f'<div class="share"><span class="name">{_e(row.name)}'
        f'<span class="v">{_e(dollars(row.value))}</span></span>'
        f'<svg class="track" role="img" aria-label="{_e(row.name)} {_e(percent(row.share))}">'
        f'<rect class="fill" width="{max(row.share * 100, 0.5):.2f}%" height="100%" rx="4"/>'
        f'</svg><span class="n">{_e(percent(row.share))}</span></div>'
        for row in rows
    )
    return f'<div class="shares" aria-label="{_e(label)}">{items}</div>'


# --- pieces ----------------------------------------------------------------------------------


def tiles(page: MoneyPage) -> str:
    return "".join(
        f'<div class="tile" title="{_e(t.hint)}"><span class="s">{_e(t.label)}</span>'
        f'<span class="figure{" " + t.tone if t.tone else ""}">{_e(t.text)}</span>'
        f'<span class="hint">{_e(t.hint)}</span></div>'
        for t in page.tiles
    )


def match_row(match: MatchRow) -> str:
    facts = "".join(
        f'<span class="fact">{_e(name)} <b>{_e(value)}</b></span>'
        for name, value in match.facts.items()
    )
    reason = (
        f'<p class="said"><span class="who">Hugo</span>{_e(match.reason)}</p>'
        if match.reason
        else ""
    )
    new = '<span class="tag key">new</span>' if match.new else ""
    name = f'<span class="sub">{_e(match.name)}</span>' if match.name else ""
    return (
        f'<li class="match"><div class="m-head"><b class="mono">{_e(match.ticker)}</b>'
        f'{name}{new}</div><div class="facts">{facts}</div>{reason}</li>'
    )


def matches_panel(found: Sequence[MatchRow]) -> str:
    if not found:
        body = '<p class="empty">No matches today.</p>'
    else:
        groups: dict[str, list[MatchRow]] = {}
        for match in found:
            groups.setdefault(match.title, []).append(match)
        body = "".join(
            f'<h3>{_e(title)}</h3><ul class="matches">{"".join(map(match_row, rows))}</ul>'
            for title, rows in groups.items()
        )
    return (
        '<section class="panel" aria-labelledby="screen-h"><div class="run-head">'
        '<h2 id="screen-h">Screen</h2><span class="stamp">found by code, not advice</span>'
        f"</div>{body}</section>"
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


def headlines_panel(items: Sequence[HeadlineRow]) -> str:
    body = (
        f'<ul class="newslist">{"".join(map(headline_row, items))}</ul>'
        if items
        else '<p class="empty">No headlines yet. The daily job reads the feeds.</p>'
    )
    return (
        '<section class="panel" aria-labelledby="news-h"><div class="run-head">'
        '<h2 id="news-h">Headlines</h2><span class="stamp">as published</span></div>'
        f"{body}</section>"
    )


def holdings_table(page: MoneyPage) -> str:
    rows = []
    for account in page.accounts:
        value = dollars(account.value) if account.value is not None else "-"
        rows.append(
            f'<tr class="acct"><td>{_e(account.name)}</td>'
            f'<td class="sub">{_e(account.kind_name)}</td><td></td><td></td>'
            f'<td class="num">{_e(value)}</td></tr>'
        )
        for lot in account.lots:
            worth = dollars(lot.value) if lot.value is not None else "no price"
            rows.append(
                f'<tr><td class="lot mono">{_e(lot.ticker)}</td>'
                f'<td class="sub">{_e(f"{lot.shares:,.4f}".rstrip("0").rstrip("."))} sh</td>'
                f'<td class="sub">{_e(dollars(lot.cost_per_share))}</td>'
                f'<td class="stamp">{_e(_day(lot.bought_on))}</td>'
                f'<td class="num">{_e(worth)}</td></tr>'
            )
        if account.cash is not None:
            rows.append(
                '<tr><td class="lot">Cash</td><td></td><td></td>'
                f'<td class="stamp">{_e(_day(account.cash_as_of or ""))}</td>'
                f'<td class="num">{_e(dollars(account.cash))}</td></tr>'
            )
    return (
        '<div class="table"><table><thead><tr><th>Holding</th><th>Shares</th>'
        '<th>Cost per share</th><th>Since</th><th class="num">Value</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def pairs_table(page: MoneyPage) -> str:
    if not page.pairs:
        return ""
    body = "".join(
        f'<tr><td class="mono">{_e(a)} / {_e(b)}</td><td class="num">{value:.2f}</td></tr>'
        for a, b, value in page.pairs
    )
    return (
        '<section class="panel" aria-labelledby="corr-h"><div class="run-head">'
        '<h2 id="corr-h">Correlation</h2><span class="stamp">1 year of daily returns</span>'
        f'</div><table class="mini"><tbody>{body}</tbody></table></section>'
    )


def _options(page: MoneyPage, *, holds_shares: bool) -> str:
    return "".join(
        f'<option value="{_e(a.name)}">{_e(a.name)}</option>'
        for a in page.accounts
        if not holds_shares or a.kind != AccountKind.CASH.value
    )


def forms(page: MoneyPage, csrf: str, today: str) -> str:
    token = f'<input type="hidden" name="csrf" value="{_e(csrf)}">'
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
        '<p class="hint">Never an account number.</p>'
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


def main(page: MoneyPage, *, csrf: str, today: str) -> str:
    """The Money tab's content, inside the board's frame."""
    if page.empty:
        return (
            "<h1>Money</h1>"
            '<p class="lead">Enter your holdings to start: an account, then what you bought. '
            "Hugo fetches closes after the market closes and does the math.</p>"
            f'<section class="panel">{forms(page, csrf, today)}</section>'
        )
    when = f" at the {_day(page.prices_day)} close" if page.prices_day else ""
    lead = f"{len(page.accounts)} account{'s' if len(page.accounts) != 1 else ''}{when}"
    if page.missing:
        lead += f". No close yet for {', '.join(page.missing)}"
    figure = (
        f'<div class="figure">{_e(dollars(page.value))}<small>total value</small></div>'
        if page.value is not None
        else '<p class="empty">No values yet: the daily job computes them.</p>'
    )
    return (
        f'<h1>Money</h1><p class="lead">{_e(lead)}</p>{stale_note(page)}'
        '<div class="home money">'
        '<section class="panel" aria-labelledby="value-h"><div class="run-head">'
        '<h2 id="value-h">Value over time</h2><span class="stamp">against cost</span></div>'
        f"{figure}{value_chart(page.series)}"
        f'<h3 class="sub-h">Drawdown</h3>{drawdown_chart(page.drawdown)}</section>'
        '<section class="panel" aria-labelledby="alloc-h"><div class="run-head">'
        '<h2 id="alloc-h">Allocation</h2></div>'
        f'<h3 class="sub-h">By account</h3>{shares(page.by_account, "by account")}'
        f'<h3 class="sub-h">By holding</h3>{shares(page.by_holding, "by holding")}</section>'
        "</div>"
        f'<div class="tiles">{tiles(page)}</div>'
        f'<div class="home money">{matches_panel(page.matches)}'
        f"{headlines_panel(page.headlines)}</div>"
        '<div class="home money"><section class="panel" aria-labelledby="hold-h">'
        '<div class="run-head"><h2 id="hold-h">Holdings</h2>'
        '<span class="stamp">entered by you</span></div>'
        f"{holdings_table(page)}</section>{pairs_table(page)}</div>"
        '<section class="panel" aria-labelledby="rec-h"><div class="run-head">'
        '<h2 id="rec-h">Record a change</h2><span class="stamp">what you did at Vanguard; '
        f"Hugo cannot trade</span></div>{forms(page, csrf, today)}</section>"
    )


# --- Home ------------------------------------------------------------------------------------


def brief_card(brief: Brief | None, *, stale: bool) -> str:
    if brief is None:
        return ""
    change = ""
    if brief.day_change is not None and brief.day_return is not None:
        tone = "good" if brief.day_change > 0 else "bad" if brief.day_change < 0 else ""
        change = (
            f'<div class="figure {tone}">{_e(dollars(brief.day_change, sign=True))}'
            f"<small>{_e(percent(brief.day_return, places=2, sign=True))} on "
            f"{_e(_short(brief.day))}</small></div>"
        )
    news = "".join(headline_row(h) for h in brief.headlines)
    news_block = (
        f'<ul class="newslist">{news}</ul>' if news else '<p class="empty">No headline matters.</p>'
    )
    if brief.new_matches:
        names = ", ".join(m.ticker for m in brief.new_matches[:6])
        found = f"{len(brief.new_matches)} new screen match(es): {names}"
    else:
        found = "No new screen matches."
    note = '<p class="flash bad">Prices not updated.</p>' if stale else ""
    return (
        '<section class="panel brief" aria-labelledby="brief-h"><div class="run-head">'
        '<h2 id="brief-h">Morning brief</h2>'
        f'<a class="stamp" href="/money">{_e(_day(brief.day))} close</a></div>{note}'
        f'{change}<h3 class="sub-h">Top headlines</h3>{news_block}'
        f'<p class="s"><a href="/money">{_e(found)}</a></p></section>'
    )


def area_card(page: MoneyPage, icon: str) -> str:
    if page.empty:
        figure, line = "0", "no accounts yet"
    elif page.value is None:
        figure, line = "-", "waiting for prices"
    else:
        figure = _compact(page.value)
        line = "prices not updated" if page.stale else f"{len(page.matches)} screen matches"
    return (
        f'<a class="area" href="/money"><span class="name">{icon}Money</span>'
        f'<span class="figure">{_e(figure)}</span><span class="s">{_e(line)}</span></a>'
    )


__all__ = ["area_card", "brief_card", "main"]
