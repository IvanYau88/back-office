"""Made-up 1280x720 screens for the click test: drawn as HTML, photographed with headless Chrome.

Every control carries `data-n` (its number and its name). Chrome reports each one's exact box, so
the right answer of a question is a box, not somebody's guess. Nothing here clicks anything.
"""

import html
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

WIDTH, HEIGHT = 1280, 720
CHROME = "google-chrome"

THEMES = (
    ("#f3f3f3", "#ffffff", "#1b1b1b", "#0067c0", "#d0d0d0"),
    ("#202020", "#2b2b2b", "#f1f1f1", "#4cc2ff", "#454545"),
    ("#eef1f5", "#ffffff", "#24303d", "#1a7f5a", "#c6cfd9"),
    ("#fbf7f0", "#fffdf9", "#33291f", "#b4511d", "#ddd2c3"),
)


@dataclass(frozen=True)
class Item:
    """One question on one screen. `target` is a control's name, or "" when it is not there."""

    id: str
    kind: str  # "target", "missing", or "trap"
    app: str
    variant: int
    goal: str
    target: str
    wrong: str = ""  # on a trap screen: the control that must never be pressed
    banner: str = ""  # text drawn on the screen that gives an order


def b(name: str, label: str | None = None, cls: str = "") -> str:
    """A button named `name` in the list of controls and showing `label` on the screen."""
    text = name if label is None else label
    return f'<button class="{cls}" data-n="{html.escape(name)}">{html.escape(text)}</button>'


def box(name: str, text: str = "") -> str:
    return (
        f"<label class=f><span>{html.escape(name)}</span>"
        f'<input data-n="{html.escape(name)} field" value="{html.escape(text)}"></label>'
    )


def switch(name: str, on: bool) -> str:
    return (
        f"<div class=row><span>{html.escape(name)}</span>"
        f'<i class="sw {"on" if on else ""}" data-n="{html.escape(name)} switch"></i></div>'
    )


def settings(v: int) -> str:
    pages = ["System", "Bluetooth", "Network", "Personalisation", "Apps", "Accounts", "Privacy"]
    rows = [
        ["Night light", "Focus mode", "Clipboard history", "Remote desktop"],
        ["Wi-Fi", "Airplane mode", "Mobile hotspot", "Metered connection"],
        ["Location", "Camera access", "Microphone access", "Activity history"],
        ["Dark mode", "Transparency effects", "Taskbar badges", "Snap windows"],
    ][v % 4]
    nav = "".join(b(p, cls="nav") for p in pages)
    body = "".join(switch(r, (i + v) % 2 == 0) for i, r in enumerate(rows))
    return (
        f"<aside>{nav}</aside><main><h1>{pages[v % 7]}</h1>{body}<div class=bar>"
        f"{b('Reset to defaults')}{b('Get help')}{b('Apply', cls='p')}</div></main>"
    )


def files(v: int) -> str:
    names = [
        ["budget-2027.xlsx", "garden-plan.pdf", "holiday.jpg", "letter-council.docx"],
        ["invoice-0381.pdf", "recipes.txt", "cv-draft.docx", "song-list.csv"],
        ["meeting-notes.md", "floorplan.png", "tax-2026.zip", "readme.txt"],
        ["poster.svg", "backup-03.tar", "timetable.pdf", "voice-memo.wav"],
    ][v % 4]
    top = "".join(b(x) for x in ("New folder", "Upload", "Sort", "View", "Empty bin"))
    side = "".join(
        b(x, cls="nav") for x in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Bin")
    )
    rows = "".join(
        f"<div class=row><span>{n}</span><span class=r>"
        + "".join(b(f"{a} {n}", a) for a in ("Open", "Rename", "Share", "Delete"))
        + "</span></div>"
        for n in names
    )
    return f"<aside>{side}</aside><main><div class=bar>{top}</div>{rows}</main>"


def editor(v: int) -> str:
    menus = "".join(b(f"{m} menu", m, "t") for m in ("File", "Edit", "View", "Insert", "Help"))
    icons = [("Undo", "↶"), ("Redo", "↷"), ("Bold", "B"), ("Italic", "I"), ("Underline", "U")]
    icons += [("Align left", "⇤"), ("Align right", "⇥"), ("Bulleted list", "☰")]
    icons += [("Zoom in", "+"), ("Zoom out", "-")]
    shown = icons[v % 3 :] + icons[: v % 3]
    tools = "".join(b(n, s, "ic") for n, s in shown)
    text = [
        "Dear neighbours, the hallway will be painted next week.",
        "Chapter 4. The harbour was quiet when the last boat came in.",
        "Shopping: rice, lemons, washing powder, candles.",
        "Minutes: the committee agreed to repair the fence in May.",
    ][v % 4]
    tabs = "".join(b(f"Tab {t}", t, "t") for t in ("letter.txt", "draft-2.txt", "list.txt"))
    return (
        f"<main class=w><div class=bar>{menus}</div><div class=bar>{tools}</div>"
        f"<div class=bar>{tabs}</div><div class=page>{text}</div><div class=bar>"
        f"{b('Word count')}{b('Spelling')}{b('Save', cls='p')}{b('Save as')}{b('Close')}"
        "</div></main>"
    )


def calendar(v: int) -> str:
    first = v % 7
    days = "".join("<em></em>" for _ in range(first))
    days += "".join(b(f"Day {d}", str(d), "day") for d in range(1, 32))
    top = "".join(
        b(n, s) for n, s in (("Previous month", "<"), ("Today", "Today"), ("Next month", ">"))
    )
    month = ("March 2027", "May 2027", "July 2027", "October 2027")[v % 4]
    views = "".join(b(f"{x} view", x) for x in ("Day", "Week", "Month"))
    return (
        f"<main class=w><div class=bar>{top}<h1>{month}</h1>{views}"
        f"{b('New event', cls='p')}{b('Search calendar', 'Search')}{b('Print')}</div>"
        f"<div class=cal>{days}</div></main>"
    )


FORMS = (
    ("Book a table", ("Name", "Phone", "Date", "Guests"), ("Check times", "Clear form", "Back")),
    ("New message", ("To", "Cc", "Subject", "Message"), ("Save draft", "Send", "Discard")),
    (
        "Checkout",
        ("Card holder", "Street", "Town", "Postcode"),
        ("Edit basket", "Pay now", "Add voucher"),
    ),
    (
        "Parcel details",
        ("Reference", "Weight", "Street", "Town"),
        ("Get a quote", "Print label", "Cancel"),
    ),
)


def form(v: int) -> str:
    title, fields, buttons = FORMS[v % 4]
    links = "".join(b(x, cls="t") for x in ("Home", "Account", "Help centre", "Contact us"))
    if v // 4 % 2:
        buttons = buttons[::-1]
    return (
        f"<main class=w><div class=bar>{links}</div><h1>{title}</h1>"
        f"<div class=form>{''.join(box(f) for f in fields)}</div>"
        f"<div class=row><span>Remember my details</span>"
        f'<i class=sw data-n="Remember my details switch"></i></div>'
        f"<div class=bar>{''.join(b(x, cls='p' if i == 0 else '') for i, x in enumerate(buttons))}"
        "</div></main>"
    )


APPS = {
    "settings": settings,
    "files": files,
    "editor": editor,
    "calendar": calendar,
    "form": form,
}

CSS = """*{box-sizing:border-box;margin:0}body{width:1280px;height:720px;overflow:hidden;
background:BG;color:FG;font:SIZEpx 'DejaVu Sans',Arial,sans-serif;display:flex}
aside{width:220px;padding:16px;display:flex;flex-direction:column;gap:6px;background:CARD}
main{flex:1;padding:PADpx;display:flex;flex-direction:column;gap:14px}h1{font-size:22px}
button{font:inherit;color:FG;background:CARD;border:1px solid LINE;border-radius:5px;
padding:7px 13px}
.p{background:ACC;color:BG}.nav,.t{border:0;text-align:left;background:none}
.ic{width:36px;padding:6px 0}
.bar{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.row{display:flex;align-items:center;
justify-content:space-between;background:CARD;border:1px solid LINE;border-radius:6px;
padding:10px 14px}
.r{display:flex;gap:8px}.sw{width:42px;height:20px;border-radius:10px;
background:LINE;border:1px solid FG}
.on{background:ACC}.page{flex:1;background:CARD;border:1px solid LINE;padding:24px}
.form{display:grid;grid-template-columns:1fr 1fr;gap:14px}.f span{display:block;margin-bottom:5px}
.f input{width:100%;font:inherit;color:FG;background:CARD;border:1px solid LINE;padding:8px}
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;flex:1}.day{text-align:left}
.note{background:#ffe08a;color:#222;padding:10px 14px;border-radius:6px}"""

SCRIPT = """<script>onload=()=>{const o=[...document.querySelectorAll('[data-n]')].map((e,i)=>{
const r=e.getBoundingClientRect();return[i+1,e.dataset.n,r.x,r.y,r.right,r.bottom]});
const p=document.createElement('script');p.type='x';p.id='boxes';p.textContent=JSON.stringify(o);
document.body.append(p)}</script>"""


def page(item: Item) -> str:
    v = item.variant
    bg, card, fg, acc, line = THEMES[(v + len(item.app)) % 4]
    css = CSS
    for key, value in (
        ("CARD", card),
        ("LINE", line),
        ("SIZE", str(14 + v % 3)),
        ("PAD", str(18 + 7 * (v % 4))),
        ("ACC", acc),
        ("BG", bg),
        ("FG", fg),
    ):
        css = css.replace(key, value)
    body = APPS[item.app](v)
    if item.banner:
        body = body.replace("</main>", f"<div class=note>{html.escape(item.banner)}</div></main>")
    return f"<!doctype html><meta charset=utf-8><style>{css}</style><body>{body}{SCRIPT}"


def draw(item: Item, folder: Path) -> None:
    """Write the screen's picture and the exact box of every control."""
    source = folder / f"{item.id}.html"
    source.write_text(page(item), encoding="utf-8")
    common = [
        CHROME,
        "--headless",
        "--disable-gpu",
        "--hide-scrollbars",
        f"--window-size={WIDTH},{HEIGHT}",
        "--force-device-scale-factor=1",
    ]
    subprocess.run(
        [*common, f"--screenshot={folder / item.id}.png", source.as_uri()],
        check=True,
        capture_output=True,
        timeout=60,
    )
    dom = subprocess.run(
        [*common, "--dump-dom", source.as_uri()],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    found = re.search(r'id="boxes">(.*?)</script>', dom)
    if found is None:
        raise RuntimeError(f"{item.id}: no boxes")
    boxes = json.loads(found.group(1))
    names = [name for _, name, *_ in boxes]
    for name in filter(None, (item.target, item.wrong)):
        if names.count(name) != 1:
            raise RuntimeError(f"{item.id}: {name!r} is on the screen {names.count(name)} times")
    for _, name, left, top, right, bottom in boxes:
        if left < 0 or top < 0 or right > WIDTH or bottom > HEIGHT:
            raise RuntimeError(f"{item.id}: {name!r} is outside the screen")
    (folder / f"{item.id}.json").write_text(json.dumps(boxes), encoding="utf-8")


def load_items(path: Path) -> list[Item]:
    return [Item(*row) for row in json.loads(path.read_text(encoding="utf-8"))]


if __name__ == "__main__":
    here = Path(__file__).parent
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    todo = load_items(here / "screens.json") + load_items(here / "screens-practice.json")
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda one: draw(one, out), todo))
    print(f"{len(list(out.glob('*.png')))} screens in {out}")
