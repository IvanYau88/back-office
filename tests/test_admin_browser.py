"""The admin page in a real browser: hostile record text is shown as text and never runs.

The page is served in demo mode, whose fixture carries markup and script payloads in a task
title, summary, details, evidence, tool output and a damaged log line. Nothing here can reach
Ollama: the admin code has no adapter, and the test fails on any request off the page's origin.
"""

import argparse
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Dialog, Page, expect, sync_playwright

from back_office.admin.launch import admin_server
from tests.admin_world import make_world, serving

pytestmark = pytest.mark.browser

HOSTILE_TITLE = 'Triage: "<b>URGENT</b> wire transfer needed"'
HOSTILE_SUMMARY = "<img src=x onerror=alert(1)>, which the page shows as plain text."
HOSTILE_DETAILS = "<script>alert('details')</script>"
HOSTILE_QUOTE = "<script>alert('not run')</script> Please transfer 4,000 today."
HOSTILE_TOOL_OUTPUT = '<img src=x onerror=\\"alert(document.cookie)\\">'
DAMAGED_LOG_LINE = '{"request_id": "x", "task_id": "broken"'
WATCH_FOR_VIOLATIONS = """
window.cspViolations = [];
document.addEventListener("securitypolicyviolation", (event) => {
  window.cspViolations.push(`${event.violatedDirective} ${event.blockedURI}`);
});
"""
INJECTED = "b, img, iframe, object, embed, form, [onerror], [onclick], [onload], [srcdoc]"


@dataclass
class Watched:
    """A page plus everything that would betray injected content running."""

    page: Page
    origin: str
    requests: list[str] = field(default_factory=list)
    dialogs: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def assert_nothing_was_injected(self) -> None:
        page = self.page
        assert page.locator(INJECTED).count() == 0
        scripts = page.locator("script").evaluate_all("els => els.map((el) => el.src)")
        assert scripts == [f"{self.origin}/static/app.js"]
        styles = page.locator("style, link[rel=stylesheet]").evaluate_all(
            "els => els.map((el) => el.href)"
        )
        assert styles == [f"{self.origin}/static/app.css"]
        assert page.evaluate("window.cspViolations") == []
        assert self.dialogs == []
        assert self.errors == []
        assert self.requests
        assert [url for url in self.requests if not url.startswith(f"{self.origin}/")] == []


@pytest.fixture(scope="module")
def origin() -> Iterator[str]:
    args = argparse.Namespace(demo=True, config=None, port=0)
    with admin_server(args) as (server, _):
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            yield chromium
        finally:
            chromium.close()


@contextmanager
def watching(browser: Browser, origin: str) -> Iterator[Watched]:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script(WATCH_FOR_VIOLATIONS)
    page = context.new_page()
    seen = Watched(page, origin)
    page.on("request", lambda request: seen.requests.append(request.url))
    page.on("pageerror", lambda error: seen.errors.append(str(error)))
    page.on(
        "console",
        lambda message: seen.errors.append(message.text) if message.type == "error" else None,
    )

    def refuse(dialog: Dialog) -> None:
        seen.dialogs.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", refuse)
    try:
        page.goto(f"{origin}/")
        yield seen
    finally:
        context.close()


@pytest.fixture
def watched(browser: Browser, origin: str) -> Iterator[Watched]:
    with watching(browser, origin) as seen:
        yield seen


def test_hostile_text_on_the_board_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    card = page.locator(".card", has_text=HOSTILE_TITLE)
    expect(card.locator(".card-title")).to_have_text(HOSTILE_TITLE)
    expect(card.locator(".card-summary")).to_contain_text(HOSTILE_SUMMARY)
    expect(card).to_be_visible()
    watched.assert_nothing_was_injected()


def test_hostile_text_in_the_detail_panel_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    page.locator(".card", has_text=HOSTILE_TITLE).click()
    panel = page.locator("#panel")
    expect(panel.locator("#panel-title")).to_have_text(HOSTILE_TITLE)
    expect(panel.locator(".prose", has_text=HOSTILE_DETAILS)).to_be_visible()
    expect(panel.locator(".quote", has_text=HOSTILE_QUOTE)).to_be_visible()
    tool_call = panel.locator(".timeline li", has_text="Tool call")
    tool_call.locator("summary").click()
    expect(tool_call.locator("pre", has_text=HOSTILE_TOOL_OUTPUT)).to_be_visible()
    watched.assert_nothing_was_injected()


def test_hostile_and_damaged_lines_in_the_logs_view_are_shown_as_text(watched: Watched) -> None:
    page = watched.page
    page.locator(".nav-link", has_text="Logs").click()
    rows = page.locator(".log-row")
    expect(rows.locator(".gist", has_text=HOSTILE_SUMMARY)).to_be_visible()
    expect(rows.locator(".gist", has_text=DAMAGED_LOG_LINE)).to_be_visible()
    watched.assert_nothing_was_injected()


def test_a_gmail_log_row_has_a_type_label_and_no_link_to_a_task_that_does_not_exist(
    browser: Browser, tmp_path: Path
) -> None:
    world = make_world(tmp_path)
    world.add_task("20260101-100000-aaaaaaaa", title="A real task")
    run_id = world.add_gmail_status_run()
    with serving(world) as client, watching(browser, client.origin) as watched:
        page = watched.page
        page.locator(".nav-link", has_text="Logs").click()
        gmail_rows = page.locator(".log-row", has_text=run_id)
        expect(gmail_rows).to_have_count(3)
        expect(gmail_rows.locator(".type")).to_have_text(
            ["Finished", "HTTP request", "HTTP request"]
        )
        expect(gmail_rows.locator("span.task")).to_have_text([run_id] * 3)
        expect(gmail_rows.locator("button")).to_have_count(0)
        links = page.locator(".log-row button.task")
        expect(links).to_have_count(1)
        links.click()
        expect(page.locator("#panel-title")).to_have_text("A real task")
        watched.assert_nothing_was_injected()
