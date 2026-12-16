"""A stored answer drawn for The Hub: each block from the data a tool fetched.

Every stored value is escaped. Charts are inline SVG with classes and attributes only, as the
board's CSP allows no inline style. The summary, the only words the model wrote, is shown apart
from the figures and marked as Hugo's; without one, a summary block draws its figures instead.
This module never imports the model.
"""

from collections.abc import Sequence
from html import escape

from hugo.board.money import CHART_H, CHART_W, PAD_B, PAD_L, PAD_R, PAD_T
from hugo.screens.catalog import CAN_ANSWER
from hugo.screens.store import INVALID_PLAN, Block, Question
from hugo.screens.tools import Count, Data, Item, Stat

MAX_TILES = 6
MAX_COMPARE = 4
MAX_BARS = 10
MAX_POINTS = 400
# The label colours of the sort's stacked bar, reused in order for any stacked bar.
STACK_COLOURS = (
    "c-important",
    "c-newsletter",
    "c-promo",
    "c-personal",
    "c-receipts_bills",
    "c-notification",
    "c-social",
    "c-cold_outreach",
    "c-spam",
)
REFUSALS = {
    "action": "Ask Hugo only shows what Hugo knows; it cannot do things for you from here.",
    "no_data": "Hugo keeps no data that answers that.",
    "unclear": "Hugo could not tell what to show for that.",
    INVALID_PLAN: "Hugo could not plan a screen for that after its checks.",
}


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def answer_html(question: Question) -> str:
    """The answer bubble's contents: a refusal, or the summary and the blocks."""
    if question.status == "refused":
        return refusal_html(question.refusal or INVALID_PLAN)
    answer = question.answer
    if answer is None:
        return ""
    layout = "grid" if answer.layout == "grid" and len(answer.blocks) > 1 else "stack"
    wide = _wide(answer.blocks) if layout == "grid" else [False] * len(answer.blocks)
    blocks = "".join(
        _block(b, question.summary if b.block == "summary" else None, wide=w)
        for b, w in zip(answer.blocks, wide, strict=True)
    )
    return f'<div class="screen {layout}">{blocks}</div>'


def refusal_html(refusal: str) -> str:
    why = REFUSALS.get(refusal, REFUSALS[INVALID_PLAN])
    can = "".join(f"<li>{_e(q)}</li>" for q in CAN_ANSWER)
    return (
        f"<p>I can't answer that yet. {_e(why)}</p>"
        f'<div class="box can"><span class="stamp">Questions Hugo can answer</span>'
        f"<ul>{can}</ul></div>"
    )


WIDE_BLOCKS = frozenset({"summary", "table", "line_chart", "item_list", "pipeline"})


def _wide(blocks: Sequence[Block]) -> list[bool]:
    """Which blocks span the grid: the wide kinds, and a half block left without a partner."""
    wide = [b.block in WIDE_BLOCKS for b in blocks]
    i = 0
    while i < len(blocks):
        if wide[i]:
            i += 1
        elif i + 1 < len(blocks) and not wide[i + 1]:
            i += 2
        else:
            wide[i] = True
            i += 1
    return wide


def _block(block: Block, summary: str | None, *, wide: bool) -> str:
    data = block.data
    body = BLOCK_DRAW[block.block](data, summary)
    span = " wide" if wide else ""
    return f'<section class="block{span}"><h3>{_e(data.title)}</h3>{body or _empty(data)}</section>'


def _empty(data: Data) -> str:
    return f'<p class="empty">{_e(data.empty or "Nothing to show yet.")}</p>'


def _summary(data: Data, summary: str | None) -> str:
    if summary:
        return (
            f'<p class="said"><span class="who">Hugo</span>{_e(summary)}</p>'
            '<span class="stamp">written by the local model, checked against the figures</span>'
        )
    return _tiles(data.stats[:MAX_TILES]) if data.stats else _bars(data.counts)


def _tiles(stats: Sequence[Stat], *, compare: bool = False) -> str:
    if not stats:
        return ""
    tiles = "".join(
        f'<div class="tile"{f" title={_q(s.hint)}" if s.hint else ""}>'
        f'<span class="s">{_e(s.label)}</span>'
        f'<span class="figure">{_e(s.text)}</span>'
        + (f'<span class="hint">{_e(s.hint)}</span>' if s.hint else "")
        + "</div>"
        for s in stats
    )
    return f'<div class="tiles{" compare" if compare else ""}">{tiles}</div>'


def _q(text: str) -> str:
    return f'"{_e(text)}"'


def _stat_tiles(data: Data, summary: str | None) -> str:
    return _tiles(data.stats[:MAX_TILES])


def _comparison(data: Data, summary: str | None) -> str:
    return _tiles(data.stats[:MAX_COMPARE], compare=True)


def _table(data: Data, summary: str | None) -> str:
    if not data.rows:
        return ""
    numeric = set(data.numeric)
    head = "".join(
        f"<th{' class=num' if i in numeric else ''}>{_e(c)}</th>"
        for i, c in enumerate(data.columns)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f"<td{' class=num' if i in numeric else ''}>{_e(cell)}</td>"
            for i, cell in enumerate(row)
        )
        + "</tr>"
        for row in data.rows
    )
    return (
        f'<div class="table"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def _bars(counts: Sequence[Count]) -> str:
    shown = list(counts[:MAX_BARS])
    if not shown:
        return ""
    top = max((c.value for c in shown), default=0) or 1
    rows = "".join(
        f'<div class="share"><span class="name">{_e(c.label)}</span>'
        f'<svg class="track" role="img" aria-label="{_e(c.label)} {_e(c.text)}">'
        f'<rect class="fill" width="{max(c.value / top * 100, 0.5):.2f}%" height="100%" rx="4"/>'
        f'</svg><span class="n">{_e(c.text)}</span></div>'
        for c in shown
    )
    return f'<div class="shares">{rows}</div>'


def _bar_chart(data: Data, summary: str | None) -> str:
    return _bars(data.counts)


def _stacked_bar(data: Data, summary: str | None) -> str:
    parts = [c for c in data.counts[: len(STACK_COLOURS)] if c.value > 0]
    total = sum(c.value for c in parts)
    if not parts or total <= 0:
        return ""
    rects, x = [], 0.0
    for colour, c in zip(STACK_COLOURS, parts, strict=False):
        width = 100 * c.value / total
        rects.append(
            f'<rect class="{colour}" x="{x:.3f}%" width="{max(width - 0.2, 0.1):.3f}%" '
            f'height="100%"><title>{_e(c.label)}: {_e(c.text)}</title></rect>'
        )
        x += width
    legend = "".join(
        f'<div><i class="{colour}"></i>{_e(c.label)}<span class="n">{_e(c.text)}</span></div>'
        for colour, c in zip(STACK_COLOURS, parts, strict=False)
    )
    return (
        f'<svg class="bar" role="img" aria-label="{_e(data.title)}">{"".join(rects)}</svg>'
        f'<div class="legend">{legend}</div>'
    )


def _pipeline(data: Data, summary: str | None) -> str:
    if not data.counts:
        return ""
    stages = "".join(
        f'<li><span class="figure">{_e(c.text)}</span><span class="s">{_e(c.label)}</span></li>'
        for c in data.counts
    )
    return f'<ol class="pipeline">{stages}</ol>'


def _item(item: Item) -> str:
    inner = (
        f'<span class="stamp">{_e(item.stamp)}</span><span class="t">{_e(item.title)}</span>'
        + (f'<span class="s">{_e(item.detail)}</span>' if item.detail else "")
    )
    if item.href.startswith("/") and not item.href.startswith("//"):
        return f'<a class="row" href="{_e(item.href)}">{inner}</a>'
    if item.href.startswith("https://"):
        return f'<a class="row" href="{_e(item.href)}" rel="noopener noreferrer">{inner}</a>'
    return f'<div class="row">{inner}</div>'


def _item_list(data: Data, summary: str | None) -> str:
    if not data.items:
        return ""
    return f'<div class="box list">{"".join(_item(i) for i in data.items)}</div>'


def _thin(points: Sequence[tuple[str, float]]) -> list[tuple[str, float]]:
    if len(points) <= MAX_POINTS:
        return list(points)
    step = (len(points) - 1) / (MAX_POINTS - 1)
    return [points[round(i * step)] for i in range(MAX_POINTS)]


def _line_chart(data: Data, summary: str | None) -> str:
    if len(data.series) < 2:
        return ""
    points = _thin(data.series)
    texts = dict(zip((d for d, _ in data.series), data.series_text, strict=False))
    low, high = min(v for _, v in points), max(v for _, v in points)
    low, high = (low * 0.98, high * 1.02) if high > low else (low - 1, high + 1)
    plot_w, plot_h = CHART_W - PAD_L - PAD_R, CHART_H - PAD_T - PAD_B

    def x(i: int) -> float:
        return PAD_L + plot_w * i / (len(points) - 1)

    def y(value: float) -> float:
        return PAD_T + plot_h * (1 - (value - low) / (high - low))

    line = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    grid = "".join(
        f'<line class="grid" x1="{PAD_L}" x2="{CHART_W - PAD_R}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
        for v in (low + (high - low) * k / 3 for k in range(4))
    )
    first, last = points[0][0], points[-1][0]
    ends = (
        f'<text class="axis" x="{PAD_L}" y="{CHART_H - 6}">'
        f"{_e(texts.get(first, first).split(':')[0])}</text>"
        f'<text class="axis" x="{CHART_W - PAD_R}" y="{CHART_H - 6}" text-anchor="end">'
        f"{_e(texts.get(last, last).split(':')[0])}</text>"
    )
    end = f'<circle class="v-dot" cx="{x(len(points) - 1):.1f}" cy="{y(points[-1][1]):.1f}" r="4"/>'
    label = texts.get(last, "")
    return (
        f'<svg class="chart" viewBox="0 0 {CHART_W} {CHART_H}" role="img" '
        f'aria-label="{_e(data.title)}, {_e(label)}">{grid}{ends}'
        f'<polyline class="v-line" points="{line}"/>{end}</svg>'
        f'<p class="stamp">{_e(texts.get(first, ""))} · {_e(label)}</p>'
    )


BLOCK_DRAW = {
    "summary": _summary,
    "stat_tiles": _stat_tiles,
    "table": _table,
    "line_chart": _line_chart,
    "bar_chart": _bar_chart,
    "stacked_bar": _stacked_bar,
    "item_list": _item_list,
    "pipeline": _pipeline,
    "comparison": _comparison,
}

__all__ = ["BLOCK_DRAW", "answer_html", "refusal_html"]
