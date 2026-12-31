"""The Hub in a real browser: the shell's command bar and status panel, and the sphere standing
still unless the worker is running something. Skips itself without
Playwright for Python or a Chrome or Chromium to drive; run it with
`uv run --with playwright pytest tests/integration/test_board_browser.py`."""

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_board import TOKEN, Board, make_board

playwright = pytest.importorskip("playwright.sync_api")

CHROME = next(
    (
        path
        for path in (
            os.environ.get("HUGO_CHROME"),
            "/opt/pw-browsers/chromium",
            shutil.which("google-chrome"),
            shutil.which("chromium"),
        )
        if path and Path(path).exists()
    ),
    None,
)
if CHROME is None:
    pytest.skip("no Chrome or Chromium to drive", allow_module_level=True)


@pytest.fixture
def hub(config: Any, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False)


@pytest.fixture
def page(hub: Board) -> Iterator[Any]:
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        tab = context.new_page()
        errors: list[str] = []
        tab.on("pageerror", lambda exc: errors.append(str(exc)))
        tab.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        base = f"http://127.0.0.1:{hub.port}"
        tab.goto(f"{base}/login")
        tab.fill("#token", TOKEN)
        tab.click("button[type=submit]")
        tab.wait_for_url(f"{base}/")
        yield tab
        assert errors == []  # no script error and no CSP refusal
        browser.close()


def test_the_shell_opens_the_command_bar_and_the_status_panel(page: Any, hub: Board) -> None:
    """Ctrl+K opens the command bar wherever the page has no Ask box of its own, the status
    panel opens and closes, and the rail's selection follows the page."""
    base = f"http://127.0.0.1:{hub.port}"
    page.goto(f"{base}/jobs")
    assert page.get_attribute(".rail-nav", "data-at") == "4"
    assert page.is_hidden("#cmdk")
    page.keyboard.press("Control+k")
    assert page.is_visible("#cmdk")
    assert page.evaluate("document.activeElement.closest('#cmdk') !== null")
    page.keyboard.press("Escape")
    assert page.is_hidden("#cmdk")
    page.click("#ask-open")  # the floating button opens it too, instead of leaving the page
    assert page.is_visible("#cmdk")
    assert page.url == f"{base}/jobs"
    page.keyboard.press("Escape")
    page.click("#hub-status > summary")
    assert page.is_visible(".status-panel")
    page.mouse.click(700, 400)  # a press elsewhere closes it
    assert page.is_hidden(".status-panel")
    page.goto(f"{base}/")
    assert page.get_attribute(".rail-nav", "data-at") == "0"
    page.keyboard.press("Control+k")
    assert page.is_visible("#cmdk")
    assert page.evaluate("localStorage.getItem('hub-theme')") is None


def test_the_sphere_is_still_while_nothing_runs(page: Any, hub: Board) -> None:
    page.goto(f"http://127.0.0.1:{hub.port}/ask")
    page.wait_for_selector("#hugo[data-turning]")
    assert page.get_attribute("#hugo", "data-turning") == "false"


def test_a_reply_shows_only_once_stored_and_escape_closes_its_card(page: Any, hub: Board) -> None:
    from tests.test_screens import _answer_with_cards  # noqa: PLC0415

    page.goto(f"http://127.0.0.1:{hub.port}/ask")
    page.fill('input[name="text"]', "Show my applications")
    page.keyboard.press("Enter")
    page.wait_for_selector("#strip[data-pending]")
    assert page.text_content("#strip .r.hu .rl") == "Working…"
    # Every reply line the page ever shows: the waiting line, or words of the stored reply.
    page.evaluate(
        """() => {
        window.seen = [];
        new MutationObserver(() => {
            for (const line of document.querySelectorAll('#strip .r.hu .rl')) {
                window.seen.push(line.textContent);
            }
        }).observe(document.body, {subtree: true, childList: true, characterData: true});
    }"""
    )
    summary = "You have one application in interviews."
    _answer_with_cards(hub.db, summary)
    page.wait_for_function(
        """(said) => {
            const line = document.querySelector('#strip .ex:last-child .rl');
            return line?.textContent === said && !line.querySelector('.w');
        }""",
        arg=summary,
        timeout=10000,
    )
    seen = page.evaluate("window.seen")
    assert seen
    assert all(line == "Working…" or summary.startswith(line) for line in seen)
    assert page.is_visible("#rcard")
    assert page.get_attribute("#hugo", "data-mood") is None  # blue again
    page.keyboard.press("Escape")
    assert page.is_hidden("#rcard")
    page.click(".show-card")
    assert page.is_visible("#rcard")
    page.click("#rcard-x")
    assert page.is_hidden("#rcard")


def test_a_job_card_is_dragged_moved_by_keyboard_and_undone(page: Any, hub: Board) -> None:
    page.goto(f"http://127.0.0.1:{hub.port}/jobs")

    def column(stage: str) -> list[str]:
        return list(page.locator(f".jcol[data-stage={stage}] h3").all_inner_texts())

    card = page.locator(".jcard", has_text="Contoso")
    card.drag_to(page.locator(".jcol[data-stage=interviewing]"))
    page.wait_for_selector("#jobs-said button")
    assert column("interviewing") == ["Northwind Traders", "Contoso"]
    page.click("#jobs-said button")
    page.wait_for_selector("text=Contoso is back in Applied.")
    assert "Contoso" in column("applied")
    card.locator("summary").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")  # to the first other stage, Screening
    page.keyboard.press("Enter")
    page.wait_for_selector("text=Moved Contoso to Screening.")
    assert column("screening") == ["Contoso", "Fabrikam"]
