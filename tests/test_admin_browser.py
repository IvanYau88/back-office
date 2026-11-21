"""The admin page in a real browser: hostile record text is shown as text and never runs.

The page is served in demo mode, whose fixture carries markup and script payloads in a task
title, summary, details, evidence, tool output, a chat message and a damaged log line. Nothing here
can reach Ollama: the admin code has no adapter, and the test fails on any request off the page's
origin. The layout checks run at desktop and phone width.
"""

import argparse
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Dialog, Page, ViewportSize, expect, sync_playwright

from back_office.admin.chat import ChatMessage, Role, write_chat
from back_office.admin.launch import admin_server
from back_office.tasks import TaskStatus
from tests.admin_world import HOSTILE, make_world, serving

pytestmark = pytest.mark.browser

HOSTILE_TITLE = 'Triage: "<b>URGENT</b> wire transfer needed"'
HOSTILE_SUMMARY = "<img src=x onerror=alert(1)>, which the page shows as plain text."
HOSTILE_DETAILS = "<script>alert('details')</script>"
HOSTILE_QUOTE = "<script>alert('not run')</script> Please transfer 4,000 today."
HOSTILE_TOOL_OUTPUT = '<img src=x onerror=\\"alert(document.cookie)\\">'
HOSTILE_CHAT = '"<b>URGENT</b> wire transfer", asks for 4,000 today and carries <img src=x'
CATERING = "Draft a reply to the venue about the catering headcount"
PHONE: ViewportSize = {"width": 390, "height": 844}
DESKTOP: ViewportSize = {"width": 1440, "height": 900}
ROUTES = ("#/lead", "#/board", "#/subagents/mail", "#/subagents/files", "#/logs")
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
def watching(
    browser: Browser, origin: str, path: str = "/", viewport: ViewportSize | None = None
) -> Iterator[Watched]:
    context = browser.new_context(viewport=viewport or DESKTOP)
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
        page.goto(f"{origin}{path}")
        yield seen
    finally:
        context.close()


@pytest.fixture
def watched(browser: Browser, origin: str) -> Iterator[Watched]:
    with watching(browser, origin) as seen:
        yield seen


@pytest.fixture
def fresh_demo() -> Iterator[str]:
    """A demo server of its own, for tests that record a decision."""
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


def test_hostile_text_on_the_board_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    page.locator(".nav-link", has_text="Board").click()
    card = page.locator(".card", has_text=HOSTILE_TITLE)
    expect(card.locator(".card-title")).to_have_text(HOSTILE_TITLE)
    expect(card.locator(".card-summary")).to_contain_text(HOSTILE_SUMMARY)
    expect(card).to_be_visible()
    watched.assert_nothing_was_injected()


def test_hostile_text_in_the_detail_panel_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    page.locator(".nav-link", has_text="Board").click()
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
        expect(gmail_rows.locator("a, button")).to_have_count(0)
        links = page.locator(".log-row a.task")
        expect(links).to_have_count(1)
        links.click()
        expect(page.locator("#panel-title")).to_have_text("A real task")
        watched.assert_nothing_was_injected()


# ---- the lead chat ----------------------------------------------------------------------------


def test_hostile_text_in_the_chat_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    expect(page.locator(".chat-head h1")).to_have_text("Hugo")
    expect(page.locator(".message.theirs .bubble-text", has_text=HOSTILE_CHAT)).to_be_visible()
    card = page.locator(".approval", has_text=HOSTILE_TITLE)
    expect(card.locator(".approval-title")).to_have_text(HOSTILE_TITLE)
    expect(card.locator(".approval-summary")).to_contain_text(HOSTILE_SUMMARY)
    expect(card.locator(".pill")).to_have_text("Needs your OK")
    expect(card.get_by_role("button", name="Allow")).to_be_enabled()
    expect(card.get_by_role("button", name="Deny")).to_be_enabled()
    watched.assert_nothing_was_injected()


def test_dispatch_chips_pair_their_state_with_an_icon_and_a_word(watched: Watched) -> None:
    page = watched.page
    running = page.locator(".chip.dispatch.running").first
    expect(running).to_contain_text("Sent Projects: check overdue invoices")
    expect(running.locator("svg.icon-ring")).to_have_count(1)
    expect(running.locator(".sr-only")).to_have_text(" (running)")
    done = page.locator(".chip.dispatch.done", has_text="Sent Mail: sort unread")
    expect(done.locator("svg.icon-check")).to_have_count(1)
    expect(done.locator(".sr-only")).to_have_text(" (done)")
    watched.assert_nothing_was_injected()


def test_the_composer_is_disabled_and_says_why(watched: Watched) -> None:
    page = watched.page
    composer = page.get_by_placeholder("Give Hugo a job or ask a question")
    expect(composer).to_be_disabled()
    expect(page.locator(".composer-note")).to_contain_text("Sending arrives with the lead stage")
    expect(page.locator(".composer button")).to_have_count(0)


def test_activity_shows_the_latest_request_and_the_guardrails(watched: Watched) -> None:
    side = watched.page.locator("#side")
    expect(side.locator(".side-title")).to_have_text("Activity")
    expect(side.locator("#ran-title")).to_have_text("How request req-a1b2c3d4 ran")
    expect(side.locator(".run-step.done").first).to_contain_text("5 briefs from Hugo")
    expect(side.locator(".run-step.waiting", has_text="Your OK")).to_contain_text("2 waiting")
    expect(side.locator(".chip")).to_contain_text(
        ["Step limit 8", "Up to 2 retries", "Subagents read-only", "You approve writes"]
    )
    expect(side.locator(".closing")).to_have_text(
        "Subagents can only read. Anything that changes something waits for you."
    )


def test_allow_in_the_chat_records_the_decision_inline(browser: Browser, fresh_demo: str) -> None:
    with watching(browser, fresh_demo) as watched:
        page = watched.page
        card = page.locator(".approval", has_text=CATERING)
        card.get_by_role("button", name="Allow").click()
        expect(card.locator(".pill")).to_have_text("Approved")
        expect(card.get_by_role("button")).to_have_count(0)
        expect(page.locator(".nav-link .badge")).to_contain_text("1")
        page.locator(".nav-link", has_text="Board").click()
        decided = page.locator(".card", has_text=CATERING)
        expect(decided.locator(".pill")).to_have_text("Approved")
        watched.assert_nothing_was_injected()


def test_next_decision_opens_the_oldest_task_waiting_on_you(watched: Watched) -> None:
    page = watched.page
    page.get_by_role("button", name="Next decision").click()
    panel = page.locator("#panel")
    expect(panel.locator("#panel-title")).to_have_text(HOSTILE_TITLE)
    expect(panel.locator(".panel-meta .pill")).to_have_text("Waiting on you")
    expect(panel.get_by_role("button", name="Allow")).to_be_visible()
    expect(panel.get_by_role("button", name="Deny")).to_be_visible()
    expect(panel.locator(".decision")).to_contain_text(
        "Nothing is sent, deleted, or changed without your OK. "
        "Your decision is recorded and cannot be edited."
    )
    expect(panel.locator(".tile dt")).to_have_text(["Subagent", "Model", "Steps and time"])
    expect(panel.get_by_role("link", name="Open the full logs")).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(page.get_by_role("button", name="Next decision")).to_be_focused()
    watched.assert_nothing_was_injected()


# ---- the rail and the board ------------------------------------------------------------------


def test_the_rail_lists_the_lead_and_each_subagent_with_a_status_word(watched: Watched) -> None:
    rail = watched.page.locator("#rail")
    expect(rail.locator(".brand")).to_contain_text("Back OfficeRunning on this computer")
    expect(rail.locator(".lead-row .agent-name")).to_have_text("Hugo")
    expect(rail.locator(".crew .label")).to_have_text("Working for Hugo")
    rows = rail.locator(".crew .agent-row")
    expect(rows.locator(".agent-name")).to_have_text(["Mail", "Projects", "Files"])
    expect(rows.locator(".agent-state")).to_have_text(["2 waiting on you", "Working", "Done"])
    expect(rail.locator(".models")).to_contain_text("Subagent modeldemo-model")
    expect(rail.locator(".models")).to_contain_text("Lead modelnot set")


def test_board_cards_show_progress_and_waiting_and_the_detail_uses_allow_and_deny(
    watched: Watched,
) -> None:
    page = watched.page
    page.locator(".nav-link", has_text="Board").click()
    working = page.locator(".column.running .card").first
    expect(working.locator(".progress-text")).to_have_text("Step 3 of 8")
    expect(working.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "3")
    waiting = page.locator(".card", has_text=CATERING)
    expect(waiting.locator(".pill")).to_have_text("Waiting on you")
    waiting.click()
    expect(page.locator("#panel .actions button")).to_have_text(["Allow", "Deny"])
    # The buttons say Allow and Deny. "Approved" and "Rejected" only label a decision already made.
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Reject", exact=True)).to_have_count(0)


# ---- the subagent page -----------------------------------------------------------------------


def test_hostile_text_on_the_subagent_page_is_shown_as_text(watched: Watched) -> None:
    page = watched.page
    page.locator(".crew .agent-row", has_text="Mail").click()
    expect(page).to_have_url(f"{watched.origin}/#/subagents/mail")
    expect(page.locator(".sub-head h1")).to_have_text("Mail subagent")
    brief = page.locator(".brief")
    expect(brief.locator(".label")).to_have_text("Brief from Hugo")
    expect(brief.locator(".brief-goal")).to_have_text(HOSTILE_TITLE)
    expect(page.locator(".tool-chip")).to_have_text(["read_text_file inbox/urgent.txt"])
    result = page.locator(".message.result")
    expect(result.locator(".bubble-text")).to_contain_text(HOSTILE_SUMMARY)
    expect(result.locator(".evidence-quote")).to_contain_text(HOSTILE_QUOTE)
    expect(page.locator(".work-section .chip.ok:not(.tool-chip)")).to_have_text("Done check passed")
    watched.assert_nothing_was_injected()


def test_the_subagent_page_is_read_only_and_points_back_to_the_lead(watched: Watched) -> None:
    page = watched.page
    page.goto(f"{watched.origin}/#/subagents/mail")
    bar = page.locator(".readonly-bar")
    expect(bar).to_contain_text("This is a read-only view of Mail's work. You only talk to Hugo.")
    expect(page.locator("#main textarea, #main input, #main .actions")).to_have_count(0)
    side = page.locator("#side")
    expect(side.locator(".tile dt")).to_have_text(["Model", "Step limit", "Access"])
    expect(side.locator(".tile dd")).to_have_text(["demo-model", "8", "Read only"])
    tools = side.locator("table").first
    expect(tools.locator("tbody tr")).to_have_text(["read_text_fileRead"])
    expect(side.locator(".runs tbody tr")).to_have_count(4)
    expect(side.locator(".runs .pill", has_text="Approved")).to_have_count(1)
    expect(side.locator(".chips").last.locator(".chip")).to_have_count(4)
    bar.get_by_role("link", name="Go to Hugo's chat").click()
    expect(page.locator(".chat-head h1")).to_have_text("Hugo")


def test_a_brief_written_by_the_captain_says_so(watched: Watched) -> None:
    page = watched.page
    page.goto(f"{watched.origin}/#/subagents/files")
    page.locator(".runs .table-link", has_text="Find the signed contract").click()
    expect(page.locator("#panel-title")).to_have_text(
        "Find the signed contract in the shared folder"
    )
    page.goto(f"{watched.origin}/#/subagents/nobody")
    expect(page.locator("#view-title")).to_have_text("No such subagent")


# ---- real mode -------------------------------------------------------------------------------


def test_without_a_lead_the_chat_is_an_empty_shell(browser: Browser, tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.NEEDS_YOU, title=HOSTILE)
    with serving(world) as client, watching(browser, client.origin) as watched:
        page = watched.page
        expect(page.locator(".empty-chat h2")).to_have_text("Hugo is not here yet")
        expect(page.locator(".empty-chat")).to_contain_text("Chat arrives with the lead stage.")
        expect(page.locator(".messages")).to_have_count(0)
        expect(page.get_by_placeholder("Give Hugo a job or ask a question")).to_be_disabled()
        expect(page.locator(".composer-note")).to_have_text("Chat arrives with the lead stage.")
        card = page.locator(".approval")
        expect(card.locator(".approval-title")).to_have_text(HOSTILE)
        expect(page.locator(".models")).to_contain_text("Lead modelnot set")
        expect(page.locator(".banner.demo")).to_have_count(0)
        watched.assert_nothing_was_injected()


# ---- layout ----------------------------------------------------------------------------------


TARGET_SIZES = """
() => [...document.querySelectorAll("a[href], button, summary")]
  .filter((el) => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden")
  .filter((el) => el.closest("[inert]") === null)
  .map((el) => [el.textContent.trim().slice(0, 40) || el.getAttribute("aria-label"),
                el.getBoundingClientRect().height])
  .filter(([, height]) => height < 44)
"""


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_every_screen_fits_the_width_and_every_target_is_44px_tall(
    browser: Browser, origin: str, viewport: ViewportSize
) -> None:
    with watching(browser, origin, viewport=viewport) as watched:
        page = watched.page
        for route in ROUTES:
            page.goto(f"{origin}/{route}")
            expect(page.locator("#view-title")).to_be_visible()
            page.locator("details.raw").evaluate_all("els => els.forEach((d) => (d.open = true))")
            width = page.evaluate("document.documentElement.scrollWidth")
            assert width <= viewport["width"], (route, width)
            assert page.evaluate(TARGET_SIZES) == [], route
        page.goto(f"{origin}/#/board")
        page.locator(".card").first.click()
        expect(page.locator("#panel-title")).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth") <= viewport["width"]
        assert page.evaluate(TARGET_SIZES) == []
        watched.assert_nothing_was_injected()


def test_keyboard_focus_is_visible(watched: Watched) -> None:
    page = watched.page
    expect(page.locator(".nav-link").first).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.locator(".skip-link")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(".nav-link", has_text="Board")).to_be_focused()
    outline = page.evaluate(
        "() => { const s = getComputedStyle(document.activeElement);"
        " return [s.outlineStyle, s.outlineWidth, s.outlineColor]; }"
    )
    assert outline == ["solid", "2px", "rgb(31, 95, 191)"]


def chat_world(root: Path, messages: int) -> Path:
    path = root / "chat.jsonl"
    write_chat(
        path,
        [
            ChatMessage(
                Role.LEAD if n % 2 else Role.CAPTAIN,
                f"Message {n}. " + "A longer line of chat text. " * (n % 4),
                f"2026-01-01T10:{n % 60:02d}:00+00:00",
            )
            for n in range(messages)
        ],
    )
    return path


DOCUMENT_HEIGHT = "document.documentElement.scrollHeight"
THREAD_FITS = """
() => { const t = document.querySelector(".thread"); return [t.scrollHeight, t.clientHeight]; }
"""


def test_the_demo_chat_is_exactly_the_viewport_tall_and_only_the_thread_scrolls(
    browser: Browser, origin: str
) -> None:
    with watching(browser, origin, "/#/lead") as watched:
        page = watched.page
        expect(page.locator(".thread")).to_be_visible()
        assert page.evaluate(DOCUMENT_HEIGHT) == DESKTOP["height"]
        scroll_height, client_height = page.evaluate(THREAD_FITS)
        assert scroll_height > client_height
        composer = page.locator(".composer").bounding_box()
        assert composer is not None
        assert composer["y"] + composer["height"] <= DESKTOP["height"]
        page.mouse.wheel(0, 5000)
        assert page.evaluate("window.scrollY") == 0


@pytest.mark.parametrize("count", [1, 120], ids=["few", "many"])
def test_the_chat_stays_the_viewport_tall_with_few_and_many_messages(
    browser: Browser, tmp_path: Path, count: int
) -> None:
    world = make_world(tmp_path, chat_path=chat_world(tmp_path, count))
    with serving(world) as client, watching(browser, client.origin, "/#/lead") as watched:
        page = watched.page
        expect(page.locator(".messages > li")).to_have_count(count)
        assert page.evaluate(DOCUMENT_HEIGHT) <= DESKTOP["height"]
        scroll_height, client_height = page.evaluate(THREAD_FITS)
        assert (scroll_height > client_height) == (count > 20)
        composer = page.locator(".composer").bounding_box()
        assert composer is not None
        assert composer["y"] + composer["height"] == pytest.approx(DESKTOP["height"], abs=1)
        watched.assert_nothing_was_injected()


def test_the_board_and_logs_still_scroll_the_page(browser: Browser, origin: str) -> None:
    with watching(browser, origin, "/#/logs") as watched:
        page = watched.page
        expect(page.locator(".log-row").first).to_be_visible()
        assert page.evaluate(DOCUMENT_HEIGHT) > DESKTOP["height"]
        page.goto(f"{origin}/#/board")
        expect(page.locator(".card").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= DESKTOP["width"]


# ---- the badge and the Needs you column agree ------------------------------------------------


def count_in_header(page: Page, key: str) -> int:
    return int(page.locator(f".column.{key} .column-count").inner_text())


def badge_count(page: Page) -> int:
    badge = page.locator(".nav-link .badge")
    return int(badge.first.inner_text().split()[0]) if badge.count() else 0


def test_the_badge_and_the_needs_you_column_agree_before_and_after_a_decision(
    browser: Browser, fresh_demo: str
) -> None:
    with watching(browser, fresh_demo) as watched:
        page = watched.page
        page.locator(".nav-link", has_text="Board").click()
        needs = page.locator(".column.needs_you .card")
        done = page.locator(".column.done .card")
        expect(needs).to_have_count(2)
        assert badge_count(page) == count_in_header(page, "needs_you") == 2
        # The task the captain already approved is in Done, labelled, and not in Needs you.
        earlier = page.locator(".card", has_text="Renew the co-working desk")
        expect(
            page.locator(".column.done .card", has_text="Renew the co-working desk")
        ).to_have_count(1)
        expect(earlier.locator(".pill")).to_have_text("Approved")
        expect(done).to_have_count(4)
        needs.filter(has_text=CATERING).click()
        page.locator("#panel").get_by_role("button", name="Deny").click()
        expect(needs).to_have_count(1)
        expect(page.locator(".nav-link .badge")).to_contain_text("1")
        denied = page.locator(".column.done .card", has_text=CATERING)
        expect(denied.locator(".pill")).to_have_text("Rejected")
        expect(done).to_have_count(5)
        assert badge_count(page) == needs.count() == count_in_header(page, "needs_you") == 1
        watched.assert_nothing_was_injected()
