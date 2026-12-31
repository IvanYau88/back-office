"""A stored answer drawn for The Hub: each block from the data a tool fetched.

Every stored value is escaped. Charts are inline SVG with classes and attributes only, as the
board's CSP allows no inline style. The reply comes first, in the first person, and the cards
under it back it up; a reply the model wrote is marked as checked against those figures, and
without one a line code wrote introduces the cards.
This module never imports the model.
"""

import re
from collections.abc import Sequence
from html import escape

from hugo.board.money import value_chart
from hugo.screens.catalog import CAN_ANSWER
from hugo.screens.store import INVALID_PLAN, Block, Question
from hugo.screens.tools import Count, Data, Item, Stat

MAX_TILES = 6
MAX_COMPARE = 4
MAX_BARS = 10
SCREEN_W, SCREEN_H = 800, 248  # about the answer block's size at 1440 wide, so text draws near 12px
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
    "action": "I can only look things up here. For something on your PC, type it starting with "
    "open or click, such as: open Discord.",
    "no_data": "I don't keep any data that answers that.",
    "unclear": "I couldn't tell what you'd like to see.",
    INVALID_PLAN: "I couldn't plan an answer for that that passed my checks.",
}
CANT = "I can't answer that yet."
FOUND = "Here's what I found."  # above the cards when no checked reply came back
CAN_ASK = "Things you can ask me"


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def answer_html(question: Question, *, first: bool = True) -> str:
    """The answer bubble's contents: a refusal, or the reply and the cards that back it.
    Small talk lists what to ask only when it starts the conversation (`first`); a later
    greeting gets the short reply alone, so the thread never repeats the list."""
    if question.status == "refused":
        return refusal_html(question.refusal or INVALID_PLAN)
    answer = question.answer
    if answer is None:
        return ""
    if answer.chat:  # small talk: code's fixed reply, and what to ask when it opens a thread
        return f'<p class="reply">{_e(question.summary or "")}</p>{_can_ask() if first else ""}'
    reply = (
        f'<p class="reply">{_e(question.summary)}</p>'
        '<span class="stamp">written by the local model, checked against the figures below</span>'
        if question.summary
        else f'<p class="reply">{_e(code_line(answer.blocks) or FOUND)}</p>'
    )
    if not answer.blocks:
        return reply
    layout = "grid" if answer.layout == "grid" and len(answer.blocks) > 1 else "stack"
    wide = _wide(answer.blocks) if layout == "grid" else [False] * len(answer.blocks)
    titles = _titles(answer.blocks)
    blocks = "".join(
        _block(b, title, wide=w) for b, title, w in zip(answer.blocks, titles, wide, strict=True)
    )
    return f'{reply}<div class="screen {layout}">{blocks}</div>'


def reply_text(question: Question) -> str:
    """The reply line alone, as Ask Hugo's last exchanges show it: a refusal, code's small-talk
    reply, the checked reply, or the line code wrote above the cards. Plain text, unescaped."""
    if question.status == "refused":
        why = REFUSALS.get(question.refusal or INVALID_PLAN, REFUSALS[INVALID_PLAN])
        return f"{CANT} {why}"
    if question.answer is None:
        return ""
    if question.summary:
        return question.summary
    return "" if question.answer.chat else code_line(question.answer.blocks) or FOUND


_SENDER_ADDRESS = re.compile(r"<([^<>\s]+@[^<>\s]+)>\s*$")


def code_line(blocks: Sequence[Block]) -> str | None:
    """The line code writes when no checked reply came back, for an answer led by emails:
    who the latest is from, its label, and whether it needs the owner. Only code's fields
    (`provenance.CODE_KEYS`): the sender's address, never a display name, subject, or excerpt.
    None for any other answer, which keeps `FOUND`."""
    if not blocks or blocks[0].data.tool != "emails" or not blocks[0].data.records:
        return None
    data, latest = blocks[0].data, blocks[0].data.records[0]
    sender = latest.get("From", "")
    if "<" in sender:  # an answer stored before the name and the address were apart
        found = _SENDER_ADDRESS.search(sender)
        sender = found.group(1) if found else ""
    if "@" not in sender:
        return None
    label = latest.get("Label", "")
    filed = "I sent it to you" if label == "Sent to you" else f"I filed it as {label.lower()}"
    total = data.facts().get("Emails", "")
    if data.title == "Emails" or not total:
        lead = "Your latest email is"
    elif total == "1":
        lead = "I found 1 email. It's"
    else:
        lead = f"I found {total} emails. The latest is"
    needs = "It needs you." if latest.get("Needs you") == "yes" else "It doesn't need you."
    return f"{lead} from {sender}, and {filed}. {needs}"


def card_title(question: Question) -> str:
    """The result card's title: its first block's title, else the question asked."""
    answer = question.answer
    first = answer.blocks[0].data.title if answer is not None and answer.blocks else None
    return first or question.text


def card_html(question: Question) -> str | None:
    """The blocks of an answer, or of what was fetched while its reply is still being written,
    for the card that floats over Hugo; None for an answer that is its reply line alone.
    A block never repeats the card's own title."""
    answer = question.answer
    if answer is None or not answer.blocks:
        return None
    layout = "grid" if answer.layout == "grid" and len(answer.blocks) > 1 else "stack"
    wide = _wide(answer.blocks) if layout == "grid" else [False] * len(answer.blocks)
    titles = _titles(answer.blocks, shown=card_title(question))
    blocks = "".join(
        _block(b, title, wide=w) for b, title, w in zip(answer.blocks, titles, wide, strict=True)
    )
    return f'<div class="screen {layout}">{blocks}</div>'


def _titles(blocks: Sequence[Block], *, shown: str | None = None) -> list[str | None]:
    """Each block's card title, never one already shown above it."""
    seen: set[str] = {shown} if shown else set()
    out: list[str | None] = []
    for block in blocks:
        title: str | None = block.data.title
        if title in seen:
            title = None
        if title:
            seen.add(title)
        out.append(title)
    return out


def _can_ask() -> str:
    can = "".join(f"<li>{_e(q)}</li>" for q in CAN_ANSWER)
    return f'<div class="box can"><span class="stamp">{_e(CAN_ASK)}</span><ul>{can}</ul></div>'


def refusal_html(refusal: str) -> str:
    why = REFUSALS.get(refusal, REFUSALS[INVALID_PLAN])
    return f'<p class="reply">{_e(CANT)} {_e(why)}</p>{_can_ask()}'


WIDE_BLOCKS = frozenset({"table", "line_chart", "item_list", "pipeline"})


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


def _block(block: Block, title: str | None, *, wide: bool) -> str:
    data = block.data
    body = BLOCK_DRAW[block.block](data)
    span = " wide" if wide else ""
    head = f"<h3>{_e(title)}</h3>" if title else ""
    return f'<section class="block{span}">{head}{body or _empty(data)}</section>'


def _empty(data: Data) -> str:
    return f'<p class="empty">{_e(data.empty or "Nothing to show yet.")}</p>'


def _summary(data: Data) -> str:
    """A summary block, which plans no longer name: an older answer's figures, as cards."""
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
    # The count picks the columns (board.css), so a short last row never sits half empty.
    return f'<div class="tiles n{len(stats)}{" compare" if compare else ""}">{tiles}</div>'


def _q(text: str) -> str:
    return f'"{_e(text)}"'


def _stat_tiles(data: Data) -> str:
    return _tiles(data.stats[:MAX_TILES])


def _comparison(data: Data) -> str:
    return _tiles(data.stats[:MAX_COMPARE], compare=True)


def _table(data: Data) -> str:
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


def _bar_chart(data: Data) -> str:
    return _bars(data.counts)


def _stacked_bar(data: Data) -> str:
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


def _pipeline(data: Data) -> str:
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


def _item_list(data: Data) -> str:
    if not data.items:
        return ""
    return f'<div class="box list">{"".join(_item(i) for i in data.items)}</div>'


def _line_chart(data: Data) -> str:
    """The Money tab's chart (`board.money.value_chart`): a dollar scale on a muted grid, a
    soft fill, and a dot at the newest point. Only `value_history` fills a series."""
    if len(data.series) < 2:
        return ""
    texts = dict(zip((d for d, _ in data.series), data.series_text, strict=False))
    first, last = data.series[0][0], data.series[-1][0]
    chart = value_chart(
        [(d, v, v) for d, v in data.series],
        cost_line=False,
        legend=False,
        width=SCREEN_W,
        height=SCREEN_H,
    )
    return f'{chart}<p class="stamp">{_e(texts.get(first, ""))} · {_e(texts.get(last, ""))}</p>'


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

__all__ = [
    "BLOCK_DRAW",
    "CANT",
    "FOUND",
    "REFUSALS",
    "answer_html",
    "card_html",
    "card_title",
    "code_line",
    "refusal_html",
    "reply_text",
]
