"""Stage 6d: the private board, The Hub. A real server on 127.0.0.1, in a thread, with the made-up
mailbox from `tests/board_world.py`; requests go through the real `http.client`."""

import ast
import http.client
import json
import re
import socket
import threading
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest

from hugo.board.commands import write_env_value
from hugo.board.home import headline
from hugo.board.page import Context, _segments
from hugo.board.server import (
    FAILURES_ALLOWED,
    PAGES,
    BoardApp,
    BoardTokenError,
    check_token,
    serve,
)
from hugo.board.views import RESCUED, Decision, Hub, Job, Jobs, MailRow, TriageRun
from hugo.brain.health import record_model_health
from hugo.brain.store import Brain
from hugo.cli import main
from hugo.config import (
    AppConfig,
    BoardConfig,
    ConfigError,
    MoneyConfig,
    RuntimeConfig,
    parse_config,
)
from hugo.model.client import ModelClient
from hugo.money.view import Brief, MoneyPage
from hugo.runtime.scheduler import ensure_timers
from hugo.secret import Secret
from hugo.secrets_env import read_env
from tests.board_world import seed
from tests.money_world import seed_money
from tests.test_cli import CONFIG

TOKEN = "t0ken-for-tests-only-0123456789abcdefghij"
# The board's clock in tests: 11:00 in Chicago, a fixed day in the past, so the logbook times
# and day counts never depend on when the tests run, and anything stamped with the real clock
# (a correction) comes after everything the made-up world holds.
NOW = datetime(2026, 6, 10, 16, 0, tzinfo=UTC)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@dataclass
class Board:
    config: AppConfig
    db: Path
    ids: dict[str, int]
    port: int
    cookie: str = ""
    csrf: str = ""

    def request(
        self,
        method: str,
        path: str,
        form: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], str]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        sent = {"Host": f"127.0.0.1:{self.port}"}
        if self.cookie:
            sent["Cookie"] = self.cookie
        body = None
        if form is not None:
            body = urlencode(form)
            sent["Content-Type"] = "application/x-www-form-urlencoded"
            sent["Origin"] = f"http://127.0.0.1:{self.port}"
            sent["Sec-Fetch-Site"] = "same-origin"
        sent.update(headers or {})
        try:
            connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    def sign_in(self) -> str:
        status, headers, _ = self.request("POST", "/login", {"token": TOKEN})
        assert status == 303
        self.cookie = headers["Set-Cookie"].split(";")[0]
        status, _, page = self.request("GET", "/")
        assert status == 200
        found = re.search(r'name="csrf" value="([^"]+)"', page)
        assert found is not None
        self.csrf = found.group(1)
        return page

    def post(self, path: str, **form: str) -> tuple[int, dict[str, str], str]:
        return self.request("POST", path, {"csrf": self.csrf, **form})

    def query(self, sql: str, *args: Any) -> Any:
        brain = Brain.open(self.db)
        try:
            return brain.conn.execute(sql, args).fetchall()
        finally:
            brain.close()


def start(config: AppConfig, db: Path, *, careerops: bool = False) -> Iterator[None]:
    """Serve the board in a thread, as the command does."""
    app = BoardApp(
        db_path=db, config=config, token=Secret(TOKEN), clock=lambda: NOW, careerops=careerops
    )
    server = serve(app)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    yield
    server.shutdown()
    server.server_close()
    thread.join(5)


def make_board(
    config: AppConfig, tmp_path: Path, *, allow_moves: bool, careerops: bool = False
) -> Iterator[Board]:
    port = free_port()
    config = replace(
        config,
        board=BoardConfig(port=port),
        runtime=RuntimeConfig(time_zone="America/Chicago"),
        triage=replace(config.triage, allow_moves=allow_moves),
    )
    db = tmp_path / "state.db"
    brain = Brain.open(db)
    ids = seed(brain, now=NOW)
    brain.close()
    for _ in start(config, db, careerops=careerops):
        yield Board(config, db, ids, port)


@pytest.fixture
def board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False)


@pytest.fixture
def live_board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=True)


# --- no token, no board --------------------------------------------------------------------


def test_every_page_needs_the_token(board: Board) -> None:
    status, headers, _ = board.request("GET", "/")
    assert (status, headers["Location"]) == (303, "/login")
    action = board.ids["action:102"]
    for path in PAGES:
        status, headers, _ = board.request("GET", path)
        assert (status, headers["Location"]) == (303, "/login")
    for path in (f"/decisions/a{action}", f"/decisions/m{action}", "/outbox/seen", "/logout"):
        status, _, _ = board.request("POST", path, {"csrf": "x", "do": "reject"})
        assert status == 401
    status, headers, page = board.request("POST", "/login", {"token": "not-the-token"})
    assert status == 401
    assert "Set-Cookie" not in headers
    assert "not the board token" in page
    assert board.query("SELECT status FROM pending_actions WHERE id = ?", action)[0][0] == "pending"


def test_wrong_tokens_pause_sign_in(board: Board) -> None:
    for _ in range(FAILURES_ALLOWED):
        board.request("POST", "/login", {"token": "wrong"})
    status, _, _ = board.request("POST", "/login", {"token": TOKEN})
    assert status == 429  # even the right token waits out the pause


def test_a_forged_cookie_is_not_a_session(board: Board) -> None:
    board.cookie = "hugo_board=made-up"
    status, _, _ = board.request("GET", "/")
    assert status == 303


def test_the_token_must_be_long_and_present() -> None:
    with pytest.raises(BoardTokenError):
        check_token(None)
    with pytest.raises(BoardTokenError):
        check_token(Secret("short"))
    assert check_token(Secret(TOKEN)).reveal() == TOKEN


# --- the page ------------------------------------------------------------------------------


def test_every_page_escapes_what_came_from_email(board: Board) -> None:
    board.sign_in()
    for path in [*PAGES, "/ask?q=today", "/ask?q=sort", "/ask?q=overdue", "/email?m=1"]:
        status, _, page = board.request("GET", path)
        assert status == 200, path
        assert "<script>" not in page, path  # a subject or company can never run as code
        assert "<b>Initech" not in page, path
        assert "<b>Prize" not in page, path  # nor can a sender's display name
        assert "<img" not in page, path  # nor an excerpt
    _, _, email = board.request("GET", "/email")
    assert "&lt;script&gt;alert(&#x27;you won&#x27;)&lt;/script&gt;" in email
    _, _, jobs = board.request("GET", "/jobs")
    assert "&lt;b&gt;Initech&lt;/b&gt;" in jobs
    _, _, today = board.request("GET", "/ask?q=today")
    assert "&lt;script&gt;alert(&#x27;you won&#x27;)&lt;/script&gt;" in today
    for key in deck_keys(board):
        _, _, card = board.request("GET", f"/decisions?d={key}")
        assert "<script>" not in card


PRIZE_NAME = "&lt;b&gt;Prize Desk&lt;/b&gt;"
PRIZE_FROM = f"{PRIZE_NAME} &lt;winner@sunny-prize.example&gt;"


def test_names_and_excerpts_are_escaped_wherever_they_show(board: Board) -> None:
    board.sign_in()
    _, _, today = board.request("GET", "/ask?q=today")
    assert f"Move {PRIZE_FROM} to Hugo/Promo" in today, today  # Waiting on you
    _, _, email = board.request("GET", f"/email?m={message_id(board, 107)}")
    assert f'<span class="t">{PRIZE_NAME}</span>' in email  # the list shows the name alone
    assert f'<b>{PRIZE_NAME} <span class="addr">&lt;winner@sunny-prize.example&gt;</span></b>' in (
        email
    )
    _, _, card = board.request("GET", f"/decisions?d=a{board.ids['action:107']}")
    assert f'<b>{PRIZE_NAME} <span class="addr">&lt;winner@sunny-prize.example&gt;</span></b>' in (
        card
    )
    assert (
        "<p>&lt;img src=x onerror=alert(1)&gt; You have been selected &amp; "
        "&quot;approved&quot; for a reward.</p>"
    ) in card


def test_a_card_shows_name_address_and_the_paper_excerpt(board: Board) -> None:
    board.sign_in()
    _, _, card = board.request("GET", f"/decisions?d=a{board.ids['action:201']}")
    assert (
        '<b>Trailhead Running Club <span class="addr">&lt;club@trailhead.example&gt;</span></b>'
    ) in card
    assert "<p>Heads up for this weekend: we&#x27;re starting an hour earlier" in card
    _, _, long = board.request("GET", f"/decisions?d=a{board.ids['action:102']}")
    excerpt = re.search(r'<div class="mail">.*?<p>(.*?)</p>', long, re.S)
    assert excerpt is not None
    assert len(excerpt.group(1)) <= 200
    assert excerpt.group(1).endswith("\N{HORIZONTAL ELLIPSIS}")
    _, _, needs = board.request("GET", f"/decisions?d=m{message_id(board, 105)}")
    assert "<p>Hi! Attaching the renewal pages again." in needs


def test_a_row_from_before_excerpts_shows_the_card_without_one(board: Board) -> None:
    board.sign_in()
    _, _, card = board.request("GET", f"/decisions?d=a{board.ids['action:104']}")
    paper = card[card.index('<div class="mail">') :]
    paper = paper[: paper.index("<fieldset")]
    assert "ParcelDesk" in paper
    assert "<p>" not in paper  # no placeholder, no empty paragraph


def test_a_sender_without_a_display_name_shows_the_address(board: Board) -> None:
    board.sign_in()
    _, _, email = board.request("GET", f"/email?m={message_id(board, 106)}")
    assert '<span class="t">billing@cityline.example</span>' in email
    assert "<b>billing@cityline.example</b>" in email  # no address repeated after it


def test_approve_is_disabled_while_live_moves_are_off(board: Board) -> None:
    board.sign_in()
    _, _, card = board.request("GET", f"/decisions?d=a{board.ids['action:102']}")
    assert '<button type="submit" name="do" value="approve" class="btn" disabled>' in card
    assert 'value="approve" class="btn primary"' not in card
    assert "Live moves are off, so Approve is refused" in card
    _, _, label = board.request("GET", f"/decisions?d=m{message_id(board, 105)}")
    assert 'value="approve" class="btn primary">Save label' in label  # labelling moves nothing


def test_approve_is_the_primary_button_with_live_moves_on(live_board: Board) -> None:
    live_board.sign_in()
    _, _, card = live_board.request("GET", f"/decisions?d=a{live_board.ids['action:102']}")
    assert 'value="approve" class="btn primary">Approve</button>' in card
    assert " disabled>" not in card
    assert "Nothing moves until you approve" in card


def test_the_owner_name_is_escaped_in_settings(board: Board) -> None:
    brain = Brain.open(board.db)
    with brain.run("setup", dry_run=False) as run:
        brain.set_owner(run, display_name='O\'Neil & "Co"', mail_address=None)
    brain.close()
    board.sign_in()
    _, _, page = board.request("GET", "/settings")
    assert "O&#x27;Neil &amp; &quot;Co&quot;" in page
    assert "Yahoo, read-only" in page
    assert "America/Chicago" in page


CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
    "font-src 'self'; connect-src 'self'; media-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
FONT_FILES = (
    "Geist-Regular.woff2",
    "Geist-Medium.woff2",
    "GeistMono-Regular.woff2",
    "GeistMono-Medium.woff2",
)
STATIC = Path(__file__).resolve().parents[1] / "src" / "hugo" / "board" / "static"


def _get_bytes(board: Board, path: str) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", board.port, timeout=5)
    try:
        connection.request("GET", path, headers={"Host": f"127.0.0.1:{board.port}"})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_the_board_serves_its_own_geist_files_and_nothing_else_from_fonts(board: Board) -> None:
    for name in FONT_FILES:
        status, headers, body = _get_bytes(board, f"/fonts/{name}")
        assert status == 200, name
        assert headers["Content-Type"] == "font/woff2"
        assert headers["Content-Security-Policy"] == CSP
        assert body == (STATIC / "fonts" / name).read_bytes()
        assert body[:4] == b"wOF2"
    served = {p.name for p in (STATIC / "fonts").glob("*.woff2")}
    assert served == set(FONT_FILES)  # every vendored face is served, and no other
    assert (STATIC / "fonts" / "OFL.txt").read_text().count("SIL OPEN FONT LICENSE") >= 1
    for path in (
        "/fonts/Geist-Bold.woff2",
        "/fonts/OFL.txt",
        "/fonts/README.md",
        "/fonts/",
        "/fonts/../board.css",
        "/fonts/%2e%2e/board.css",
        "/static/fonts/Geist-Regular.woff2",
    ):
        status, _, _ = _get_bytes(board, path)
        assert status in (302, 303, 404), path
    css = (STATIC / "board.css").read_text()
    assert sorted(re.findall(r'url\("/fonts/([^"]+)"\)', css)) == sorted(FONT_FILES)
    assert "url(http" not in css


def test_responses_allow_only_the_boards_own_script_and_style(board: Board) -> None:
    for path in ("/login", "/board.css", "/board.js"):
        status, headers, _ = board.request("GET", path)
        assert status == 200
        assert headers["Content-Security-Policy"] == CSP
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Cache-Control"] == "no-store"
    board.sign_in()
    for path in ("/login", *PAGES, "/ask?q=sort"):
        _, _, page = board.request("GET", path)
        assert "http://" not in page, path
        assert "https://" not in page, path
        assert "<script>" not in page, path
        assert " style=" not in page, path
        assert page.count("<script") == 1, path
        assert '<script src="/board.js">' in page, path
    _, _, script = board.request("GET", "/board.js")
    for word in ("XMLHttpRequest", "WebSocket", "sendBeacon", "http", "eval(", "createObjectURL"):
        assert word not in script
    # A call fetches from this board only: every fetch names a path on it.
    fetches = re.findall(r"fetch\(\s*(.)(.)", script)
    assert fetches
    assert all(quote in "`\"'" and first == "/" for quote, first in fetches), fetches


def test_the_session_cookie_is_http_only_and_same_site(board: Board) -> None:
    _, headers, _ = board.request("POST", "/login", {"token": TOKEN})
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie


def test_another_host_name_is_refused(board: Board) -> None:
    status, _, _ = board.request("GET", "/login", headers={"Host": "evil.example:80"})
    assert status == 421
    status, _, _ = board.request("GET", "/login", headers={"Host": f"localhost:{board.port}"})
    assert status == 200


# --- forms need the session's CSRF token and the board's own origin ------------------------


def test_a_post_without_the_csrf_token_is_refused(board: Board) -> None:
    board.sign_in()
    action = board.ids["action:102"]
    for path in (f"/decisions/a{action}", "/outbox/seen", "/logout"):
        status, _, _ = board.request("POST", path, {"csrf": "wrong", "do": "reject"})
        assert status == 403
        status, _, _ = board.request("POST", path, {"do": "reject"})
        assert status == 403
    assert board.query("SELECT status FROM pending_actions WHERE id = ?", action)[0][0] == "pending"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_a_cross_site_post_is_refused(board: Board, headers: dict[str, str]) -> None:
    board.sign_in()
    action = board.ids["action:102"]
    status, _, _ = board.request(
        "POST", f"/decisions/a{action}", {"csrf": board.csrf, "do": "reject"}, headers=headers
    )
    assert status == 403
    assert board.query("SELECT status FROM pending_actions WHERE id = ?", action)[0][0] == "pending"


# --- approvals go through 6c's code and checks ---------------------------------------------


def test_approving_is_refused_while_live_moves_are_off(board: Board) -> None:
    board.sign_in()
    action = board.ids["action:102"]
    status, headers, _ = board.post(f"/decisions/a{action}", do="approve", choice="move")
    assert (status, headers["Location"]) == (303, f"/decisions?d=a{action}")
    _, _, page = board.request("GET", f"/decisions?d=a{action}")
    assert "was not changed: live moves are off" in page
    assert "Live moves are off, so Approve is refused" in page
    row = board.query("SELECT status, decided_by FROM pending_actions WHERE id = ?", action)[0]
    assert tuple(row) == ("pending", None)
    assert board.query("SELECT count(*) FROM events WHERE kind = 'action_approved'")[0][0] == 0


def test_approving_with_live_moves_on_makes_an_owner_event(live_board: Board) -> None:
    live_board.sign_in()
    action = live_board.ids["action:102"]
    live_board.post(f"/decisions/a{action}", do="approve", choice="move")
    row = live_board.query(
        "SELECT status, decided_by, event_id FROM pending_actions WHERE id = ?", action
    )[0]
    assert (row["status"], row["decided_by"]) == ("approved", "owner")
    event = live_board.query("SELECT * FROM events WHERE id = ?", row["event_id"])[0]
    assert (event["source"], event["source_id"], event["kind"]) == (
        "owner",
        f"action:{action}",
        "action_approved",
    )
    logged = live_board.query(
        "SELECT actor FROM raw_log WHERE item_ref = ? AND data LIKE '%action_approved%'",
        f"action:{action}",
    )
    assert [r[0] for r in logged] == ["owner"]
    # A second approval of the same action is refused by 6c: it is no longer pending.
    live_board.post(f"/decisions/a{action}", do="approve", choice="move")
    _, _, page = live_board.request("GET", "/decisions")
    assert "is approved, not pending" in page


@pytest.mark.parametrize(("do", "choice"), [("reject", ""), ("approve", "leave")])
def test_rejecting_works_with_live_moves_off(board: Board, do: str, choice: str) -> None:
    board.sign_in()
    action = board.ids["action:103"]
    board.post(f"/decisions/a{action}", do=do, choice=choice)
    row = board.query("SELECT status, decided_by FROM pending_actions WHERE id = ?", action)[0]
    assert tuple(row) == ("rejected", "owner")
    _, _, page = board.request("GET", "/decisions")
    assert f"Rejected move {action}" in page
    assert f"a{action}" not in deck_keys(board)  # it left the deck
    assert board.query("SELECT count(*) FROM corrections")[0][0] == 0


def test_a_different_label_is_an_owner_correction_and_moves_nothing(board: Board) -> None:
    board.sign_in()
    action = board.ids["action:103"]  # Hugo said newsletter
    board.post(f"/decisions/a{action}", do="approve", choice="label:important")
    row = board.query("SELECT status FROM pending_actions WHERE id = ?", action)[0]
    assert row["status"] == "rejected"
    fixed = board.query("SELECT source, hugo_label, label, uid FROM corrections")
    assert [tuple(r) for r in fixed] == [("owner", "newsletter", "important", 103)]
    logged = board.query(
        "SELECT actor FROM raw_log WHERE kind = 'correction' AND item_ref LIKE 'yahoo:%'"
    )
    assert [r[0] for r in logged] == ["owner"]
    assert board.query("SELECT count(*) FROM events WHERE kind = 'action_approved'")[0][0] == 0


def test_labelling_an_email_hugo_could_not_decide(board: Board) -> None:
    board.sign_in()
    key = f"m{message_id(board, 105)}"
    assert key in deck_keys(board)
    _, _, card = board.request("GET", f"/decisions?d={key}")
    assert "How should Hugo label this email?" in card
    assert "alex.moreno@mailbox.example" in card
    assert "lease renewal" in card
    board.post(f"/decisions/{key}", do="approve", choice="label:personal")
    fixed = board.query("SELECT hugo_label, label FROM corrections WHERE uid = 105")
    assert [tuple(r) for r in fixed] == [(None, "personal")]
    assert key not in deck_keys(board)
    board.post(f"/decisions/{key}", do="approve", choice="label:nonsense")
    assert board.query("SELECT count(*) FROM corrections")[0][0] == 1


def test_later_puts_a_card_at_the_back_and_changes_nothing(board: Board) -> None:
    board.sign_in()
    first = deck_keys(board)[0]
    before = board.query("SELECT count(*) FROM raw_log")[0][0]
    board.post(f"/decisions/{first}", do="later")
    keys = deck_keys(board)
    assert keys[-1] == first
    assert keys[0] != first
    assert board.query("SELECT count(*) FROM raw_log")[0][0] == before
    assert board.query("SELECT count(*) FROM pending_actions WHERE status = 'pending'")[0][0] == 5


def test_the_page_shows_one_card_and_no_list(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/decisions")
    assert page.count('class="sheet') == 1 + page.count('class="sheet-')
    assert 'class="q' not in page
    assert "Decision 1 of 7" in page


@pytest.mark.parametrize("do", ["later", "reject"])
def test_an_answered_card_gives_way_to_the_one_after_it(board: Board, do: str) -> None:
    board.sign_in()
    keys = deck_keys(board)
    key, after = keys[1:3]  # past the first card, so going back to the start would show
    _, _, page = board.request("GET", f"/decisions?d={key}")
    assert f'name="next" value="{after}"' in page
    _, headers, _ = board.post(f"/decisions/{key}", do=do, next=after)
    _, _, page = board.request("GET", headers["Location"])
    assert f'action="/decisions/{after}"' in page
    _, headers, _ = board.post(f"/decisions/{keys[0]}", do="later", next="a1&d=x")
    assert headers["Location"] == "/decisions"  # only a card's key is passed on


def test_the_deck_holds_moves_undecided_emails_and_stuck_jobs(board: Board) -> None:
    board.sign_in()
    keys = deck_keys(board)
    assert sum(k.startswith("a") for k in keys) == 5
    assert keys.count(f"m{message_id(board, 105)}") == 1
    assert keys[-1] == f"e{board.ids['event']}"
    _, _, page = board.request("GET", "/decisions?d=" + f"a{board.ids['action:201']}")
    assert "Rescue this email from spam?" in page
    assert "Hugo's pick" in page
    assert "decided by fake-model on this PC" in page
    assert "Approve" in page
    assert "Reject" in page
    assert "Later" in page


def test_mark_seen_acknowledges_the_outbox(board: Board) -> None:
    board.sign_in()
    board.post("/outbox/seen")
    row = board.query("SELECT status, acked_at FROM outbox WHERE id = ?", board.ids["outbox"])[0]
    assert row["status"] == "shown"
    assert row["acked_at"] is not None


def test_an_idle_connection_does_not_hold_the_board_up(board: Board) -> None:
    with socket.create_connection(("127.0.0.1", board.port)):  # says nothing
        started = time.monotonic()
        status, _, _ = board.request("GET", "/login")
        assert status == 200
        assert time.monotonic() - started < 2


def test_unknown_actions_are_not_found(board: Board) -> None:
    board.sign_in()
    for path in ("/decisions/abc", "/decisions/x1", "/decisions/a1/approve", "/actions/1/reject"):
        status, _, _ = board.post(path)
        assert status == 404


# --- where it listens -----------------------------------------------------------------------


def test_the_board_listens_only_on_loopback_or_tailscale() -> None:
    raw = tomllib.loads(CONFIG)
    assert parse_config(raw, base_dir=Path("/x")).board == BoardConfig()
    for listen in ("0.0.0.0", "192.168.1.20", "::", "localhost", "100.101.102.103"):
        raw["board"] = {"listen": listen}
        with pytest.raises(ConfigError):
            parse_config(raw, base_dir=Path("/x"))
    raw["board"] = {"listen": "100.101.102.103", "tailscale": True}
    assert parse_config(raw, base_dir=Path("/x")).board.listen == "100.101.102.103"
    raw["board"] = {"listen": "192.168.1.20", "tailscale": True}
    with pytest.raises(ConfigError):
        parse_config(raw, base_dir=Path("/x"))


def test_tailscale_serve_names_are_allowed_only_when_tailscale_is_on(
    config: AppConfig, tmp_path: Path
) -> None:
    on = replace(config, board=BoardConfig(port=8765, tailscale=True))
    app = BoardApp(db_path=tmp_path / "s.db", config=on, token=Secret(TOKEN), clock=lambda: NOW)
    assert app.host_ok("pc.tail1234.ts.net")  # `tailscale serve`: HTTPS on 443, no port
    assert app.host_ok("pc.tail1234.ts.net:8765")
    assert app.host_ok("127.0.0.1:8765")
    for host in ("pc.tail1234.ts.net:443", "pc.ts.net", "evil.example", "pc.tail1234.ts.net.evil"):
        assert not app.host_ok(host), host
    off = replace(app, config=config)
    assert not off.host_ok("pc.tail1234.ts.net")


def test_a_new_token_goes_to_env_keeping_everything_else(config: AppConfig) -> None:
    env = config.paths.env_file
    env.write_text("YAHOO_ADDRESS=a@b.example\nHUGO_BOARD_TOKEN=old\n# note\n")
    env.chmod(0o600)
    write_env_value(env, "HUGO_BOARD_TOKEN", Secret(TOKEN))
    values = read_env(env)
    assert values["HUGO_BOARD_TOKEN"].reveal() == TOKEN
    assert values["YAHOO_ADDRESS"].reveal() == "a@b.example"
    assert "# note" in env.read_text()
    assert env.stat().st_mode & 0o777 == 0o600


def test_hugo_board_token_does_not_print_the_token_unless_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_file = tmp_path / "hugo.toml"
    config_file.write_text(CONFIG)
    env = tmp_path / ".env"
    env.write_text("")
    env.chmod(0o600)
    assert main(["--config", str(config_file), "board", "token", "--new"]) == 0
    token = read_env(env)["HUGO_BOARD_TOKEN"].reveal()
    assert len(token) >= 32
    assert token not in capsys.readouterr().out
    assert main(["--config", str(config_file), "board", "token"]) == 0


def test_the_jobs_page_has_a_column_per_stage_and_folds_ended_ones(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/jobs")
    assert "6 open applications" in page
    columns = re.findall(r'<section class="jcol.*?</section>', page, re.S)
    named = [re.findall(r"<h3>(.*?)</h3>", c) for c in columns]
    assert [len(n) for n in named] == [3, 1, 1, 1, 2]
    assert named[1:4] == [["Fabrikam"], ["Northwind Traders"], ["Woodgrove Bank"]]
    assert set(named[4]) == {"Tailspin Toys", "Adatum"}
    assert "<details><summary" in columns[4]  # folded
    assert '<p class="when bad">1 day overdue</p>' in columns[1]
    assert '<p class="when warn">Quiet for 18 days</p>' in columns[0]  # Contoso


def _stage(board: Board, company: str) -> tuple[str, dict[str, str]]:
    row = board.query("SELECT stage, owner_set FROM applications WHERE company = ?", company)[0]
    return row["stage"], json.loads(row["owner_set"])


def test_the_owner_moves_an_application_and_takes_it_back(board: Board) -> None:
    board.sign_in()
    job = board.ids["Contoso"]
    status, headers, _ = board.post(f"/jobs/{job}", stage="interviewing")
    assert (status, headers["Location"]) == (303, "/jobs")
    stage, owner_set = _stage(board, "Contoso")
    assert stage == "interviewing"
    assert "stage" in owner_set  # the owner's word, which wins over tracking
    logged = board.query("SELECT actor, kind FROM raw_log WHERE data LIKE '%old_stage%'")
    assert [tuple(r) for r in logged] == [("owner", "correction")]
    _, _, page = board.request("GET", "/jobs")
    assert "Moved Contoso to Interviewing." in page
    assert f'action="/jobs/{job}/undo"' in page
    assert f'action="/jobs/{job}/undo"' not in board.request("GET", "/jobs")[2]  # said once

    board.post(f"/jobs/{job}/undo")
    assert _stage(board, "Contoso") == ("applied", {})
    assert "Contoso is back in Applied." in board.request("GET", "/jobs")[2]
    board.post(f"/jobs/{job}/undo")  # nothing left to undo
    assert "Not moved: there is no stage change to undo." in board.request("GET", "/jobs")[2]


def test_a_job_moves_only_to_a_stage_and_only_with_the_token(board: Board) -> None:
    board.sign_in()
    job = board.ids["Contoso"]
    for path in (f"/jobs/{job}", f"/jobs/{job}/undo"):
        assert board.request("POST", path, {"csrf": "x", "stage": "offer"})[0] == 403
    for bad in ("", "hired", "applied"):  # none, unknown, and where it is already
        board.post(f"/jobs/{job}", stage=bad)
        assert "Not moved: " in board.request("GET", "/jobs")[2]
    board.post("/jobs/9999", stage="offer")
    assert "there is no application 9999" in board.request("GET", "/jobs")[2]
    assert _stage(board, "Contoso") == ("applied", {})


def test_home_shows_last_night_waiting_and_areas(board: Board) -> None:
    home = board.sign_in()
    mail = home[home.index('id="mail-h"') :]
    mail = mail[: mail.index("</section>")]
    assert '<span class="num">8</span><span class="unit">emails sorted</span>' in mail
    assert '<span class="pill">dry run</span>' in mail
    assert 'class="k-important"' in mail  # the bar's important segment, in Hugo's blue
    assert "Unsure" in mail
    wait = home[home.index('id="wait-h"') :]
    wait = wait[: wait.index("</section>")]
    assert re.search(r'<span class="tm">02:3\d</span>', wait)  # a waiting item's time
    assert wait.index('class="chip warn">Rescue<') < wait.index("Alex Moreno")  # rescues first
    assert "Contoso has been quiet for 18 days" in board.request("GET", "/ask?q=overdue")[2]


def test_home_counts_come_from_code(board: Board) -> None:
    home = board.sign_in()
    assert "Good " in home
    assert "1 email may need rescuing from spam.</h1>" in home  # the rescue leads
    rest = home.split('<p class="rest">')[1].split("</p>")[0]
    assert rest.startswith("4 other proposed moves, 1 to label, 1 stuck job, 1 overdue")
    wait = home[home.index('id="wait-h"') : home.index('id="money-h"')]
    assert '<span class="num">9</span>' in wait  # 7 decisions and 2 job follow-ups
    assert "7 decisions and 2 job follow-ups" in wait
    assert 'href="/decisions">Review all 7</a>' in wait
    assert 'href="/decisions">Review decisions</a>' in home


def test_home_has_no_system_card_and_no_ask_box(board: Board) -> None:
    home = board.sign_in()
    assert "Last sort" not in home
    assert "To look at" not in home
    assert home.count('action="/ask"') == 1  # the command bar's, which Ctrl+K opens


def test_home_due_soon_lists_late_steps_first(board: Board) -> None:
    home = board.sign_in()
    due = home[home.index('id="due-h"') :]
    due = due[: due.index("</section>")]
    assert '<span class="tag bad">1 day late</span>' in due
    assert due.index("Fabrikam") < due.index("Woodgrove Bank")


def test_later_areas_are_hidden_from_the_rail(board: Board) -> None:
    home = board.sign_in()
    rail = home[home.index('<header class="rail">') : home.index("</header>")]
    for name in ("Car", "House", "Health"):
        assert name not in rail
    names = re.findall(r'<span class="label">([^<]+)</span>', rail)
    assert names == [
        "Home",
        "Decisions",
        "Ask Hugo",
        "Email",
        "Jobs",
        "Money",
        "Notes",
        "Settings",
        "Status",
    ]
    assert 'href="/money"' in rail  # Money is live
    assert 'data-at="0"' in rail  # Home is selected
    assert 'data-later="Car"' not in home  # no Later tiles on Home


def test_the_email_page_lists_what_needs_you_then_each_label(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/email")
    assert "Last night&#x27;s dry run sorted 8 emails at 02:30. Nothing was moved" in page
    needs = page[page.index('id="needs-h"') : page.index('class="sheet-head ruled"')]
    assert "Alex Moreno" in needs
    assert needs.count('<a class="q') == 1
    assert page.count('<details class="grp"') == 6  # one per label Hugo used
    assert re.search(
        r'<span class="t">Promo</span><span class="w">Hugo/Promo</span>'
        r'<span class="n">2</span>',
        page,
    )
    # With nothing picked, the first email that needs you is open, with its way to Decisions.
    assert f'href="/decisions?d=m{message_id(board, 105)}">Choose a label</a>' in page
    _, _, bill = board.request("GET", f"/email?m={message_id(board, 106)}")
    assert '<details class="grp" open><summary><span class="t">Receipts and bills' in bill
    assert "Not right" in bill
    assert 'value="label:receipts_bills"' not in bill  # Hugo's own label is not offered


def test_not_right_records_a_correction_and_moves_nothing(board: Board) -> None:
    board.sign_in()
    bill = message_id(board, 106)
    moves = board.query("SELECT count(*) FROM pending_actions")[0][0]
    status, headers, _ = board.post(f"/email/{bill}", choice="label:important")
    assert (status, headers["Location"]) == (303, f"/email?m={bill}")
    rows = board.query("SELECT hugo_label, label, source FROM corrections")
    assert [tuple(r) for r in rows] == [("receipts_bills", "important", "owner")]
    assert board.query("SELECT count(*) FROM pending_actions")[0][0] == moves
    _, _, page = board.request("GET", f"/email?m={bill}")
    assert "Saved: important. Hugo learns from it." in page
    board.post(f"/email/{bill}", choice="label:nonsense")
    _, _, page = board.request("GET", f"/email?m={bill}")
    assert "Pick a label first." in page


def test_the_fixed_questions_never_call_the_model(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the board called the model")

    monkeypatch.setattr(ModelClient, "decide", refuse)
    board.sign_in()
    for key in ("today", "sort", "overdue"):
        status, _, page = board.request("GET", f"/ask?q={key}")
        assert status == 200
        assert 'class="answer"' in page
    _, _, typed = board.request("GET", "/ask?text=what+is+the+weather%3Cscript%3E")
    assert "weather" not in typed  # a question is posted and stored, never echoed from a URL


def test_the_board_never_imports_the_model() -> None:
    for path in (Path(__file__).parents[1] / "src/hugo/board").glob("*.py"):
        name = path.name
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("hugo.model"), (name, node.module)


def test_the_sphere_counts_come_from_the_database(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/ask")
    waiting = int(re.search(r'data-waiting="(\d+)"', page).group(1))  # type: ignore[union-attr]
    assert 'data-running="0"' in page
    assert f"idle · {waiting} things need you" in page  # under Hugo
    home = board.request("GET", "/")[2]
    assert f'<span class="num">{waiting}</span>' in home  # Home's "Waiting on you", the same
    # 5 moves, 1 email, 1 stuck job, and 2 jobs: 1 overdue, 1 quiet.
    assert waiting == 9
    brain = Brain.open(board.db)
    with brain.run("runtime", dry_run=True) as run:
        for n in range(2):
            brain.conn.execute(
                "INSERT INTO events (source, source_id, kind, status, run_id, created_at, "
                "not_before, updated_at) VALUES ('timer', ?, 'new_mail', 'running', ?, "
                "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                (f"t{n}", run.id),
            )
    brain.close()
    _, _, page = board.request("GET", "/ask")
    assert 'data-running="2"' in page
    assert "working · 2 running" in page


def test_the_hub_is_dark_only(board: Board) -> None:
    """The glass redesign dropped the light theme: no switch that does nothing is offered."""
    board.sign_in()
    _, _, page = board.request("GET", "/settings")
    assert '<html lang="en">' in page
    assert "data-theme" not in page
    assert "Appearance" not in page
    _, _, css = board.request("GET", "/board.css")
    assert 'data-theme="light"' not in css
    assert "prefers-color-scheme" not in css
    _, _, script = board.request("GET", "/board.js")
    assert "localStorage" in script  # hidden balances and the Money account stay in the browser


def deck_keys(board: Board) -> list[str]:
    """The deck's card keys in order, read from the pager."""
    keys: list[str] = []
    _, _, page = board.request("GET", "/decisions")
    while True:
        here = re.search(r'action="/decisions/([ame]\d+)"', page)
        if here is None:
            return keys
        keys.append(here.group(1))
        after = re.search(r'href="/decisions\?d=([ame]\d+)" aria-label="Next"', page)
        if after is None:
            return keys
        _, _, page = board.request("GET", f"/decisions?d={after.group(1)}")


def message_id(board: Board, uid: int) -> int:
    return int(board.query("SELECT id FROM messages WHERE uid = ?", uid)[0][0])


def test_a_money_entry_returns_to_the_account_it_was_sent_from(board: Board) -> None:
    board.sign_in()
    status, headers, _ = board.post("/money/account", name="Cash Plus", kind="cash", view="all")
    assert (status, headers["Location"]) == (303, "/money?account=all")
    status, headers, _ = board.post(
        "/money/cash", account="Cash Plus", amount="100", date="2020-01-01", view="1"
    )
    assert (status, headers["Location"]) == (303, "/money?account=1")
    _, _, page = board.request("GET", headers["Location"])
    assert "Set the cash balance of Cash Plus." in page  # the flash survives the redirect
    for bad in ("1?x=2", "../x", "<b>"):
        status, headers, _ = board.post("/money/account", name="Other", kind="cash", view=bad)
        assert headers["Location"] == "/money"


def test_only_the_money_page_says_when_prices_are_from_and_next_update(board: Board) -> None:
    config = replace(
        board.config,
        money=MoneyConfig(dir=Path(__file__).resolve().parents[1] / "money"),
        paths=replace(
            board.config.paths, skills_dir=Path(__file__).resolve().parents[1] / "skills"
        ),
    )
    brain = Brain.open(board.db)
    try:
        seed_money(brain, config, now=NOW)
        ensure_timers(brain, config, now=NOW)
    finally:
        brain.close()
    board.sign_in()
    _, _, page = board.request("GET", "/money")
    meta = page.split('<p class="pmeta">')[1].split("</p>")[0]
    assert re.search(r"prices at the Jun \d+ close · next update 17:00$", meta)
    lead = page.split('<p class="lead">')[1].split("</p>")[0]
    assert "close" not in lead  # said once, in the page's own line
    for path in ("/", "/ask", "/settings"):
        _, _, other = board.request("GET", path)
        assert "next update" not in other, path
    # Home's portfolio: the balance behind the hide toggle, which needs board.js, so it
    # starts hidden.
    _, _, home = board.request("GET", "/")
    assert re.search(
        r'<span class="secret"><span class="real"><span class="num">\$[\d,]+</span>', home
    )
    assert 'id="hide-balances" aria-pressed="false" aria-label="Hide balances" hidden>' in home
    assert '<svg class="spark"' in home


def test_last_night_with_no_important_mail_draws_a_zero() -> None:
    row = MailRow(
        id=1,
        folder="INBOX",
        uidvalidity=1,
        uid=1,
        sender="news@example.com",
        subject="Weekly digest",
        label="newsletter",
        status="labelled",
        decided_by="model",
        planned_folder=None,
        moved_to=None,
        updated_at="2026-12-16T08:00:00+00:00",
        run_id="r1",
    )
    run = TriageRun(
        id="r1",
        started_at="2026-12-16T08:00:00+00:00",
        finished_at="2026-12-16T08:01:00+00:00",
        dry_run=True,
        status="done",
        rows=[row],
    )
    segments = _segments(run)
    assert ("important", "c-important", 0) in segments
    assert ("newsletter", "c-newsletter", 1) in segments


def test_the_top_bar_says_model_unavailable_while_the_last_check_failed(board: Board) -> None:
    """The model client records a failed check; the board shows it, code-built and escaped,
    on every page's top bar and Hugo's own, and drops it once a check passes again."""
    brain = Brain.open(board.db)
    with brain.run("yahoo-triage", dry_run=True) as run:
        assert record_model_health(
            brain,
            run,
            ok=False,
            cause="ModelMissingError: the server on 127.0.0.1:11434 has no model "
            "gemma4:12b-it-q4_K_M (it lists no models); another Ollama may hold the port",
        )
    brain.close()
    board.sign_in()
    for path in ("/", "/decisions", "/email", "/ask"):
        _, _, page = board.request("GET", path)
        assert '<span class="dot off"></span><span>model unavailable</span>' in page, path
        assert 'title="ModelMissingError: the server on 127.0.0.1:11434 has no model' in page
    brain = Brain.open(board.db)
    with brain.run("yahoo-triage", dry_run=True) as run:
        assert record_model_health(brain, run, ok=True)
        assert not record_model_health(brain, run, ok=True)  # a steady state logs nothing
    brain.close()
    _, _, page = board.request("GET", "/")
    assert "model unavailable" not in page


# --- the glass shell and Home ---------------------------------------------------------------


def _ctx(hour: int = 19) -> Context:
    return Context(
        zone=ZoneInfo("America/Chicago"),
        now=datetime(2026, 12, 18, hour, 0, tzinfo=ZoneInfo("America/Chicago")),
        csrf="x",
        allow_moves=False,
        model="fake-model",
    )


def _hub(decisions: list[Decision], jobs: list[Job] | None = None, **money: Any) -> Hub:
    found = Jobs(open=jobs or [])
    return Hub(
        run=None,
        decisions=decisions,
        jobs=found,
        waiting=[],
        running=0,
        worker_alive=True,
        next_triage=None,
        unseen=0,
        money=MoneyPage(**money),
    )


def _move(key: str, target: str) -> Decision:
    return Decision(key=key, kind="move", at="2026-12-18T08:00:00Z", target=target)


def _job(stage: str, days: int | None) -> Job:
    return Job(1, "Initech", "Analyst", stage, "2026-12-01", "2026-12-17T00:00:00Z", None, 1, days)


def _brief(day_return: float) -> Brief:
    return Brief("2026-12-18", -500.0, day_return, 10000.0, [], [])


def test_the_headline_leads_with_rescues_then_overdue_then_interviews_then_money() -> None:
    rescue, move = _move("a1", RESCUED), _move("a2", "Hugo/Promo")
    late, today = _job("applied", -2), _job("interviewing", 0)
    big: dict[str, Any] = {
        "accounts": [object()],
        "brief": _brief(-0.031),
        "prices_day": "2026-12-18",
    }
    cases = [
        (
            _hub([rescue, rescue, move], [late, today], **big),
            "2 emails may need rescuing from spam.",
        ),
        (_hub([move], [late, today], **big), "1 job step is overdue."),
        (_hub([move], [today], **big), "You have an interview today."),
        (_hub([move], **big), "Your portfolio fell 3.1% at the close."),
        (_hub([move, move]), "2 decisions are waiting on you."),
        (_hub([]), "Nothing needs you right now."),
    ]
    for data, fact in cases:
        assert headline(data, _ctx()).fact == fact
    said = headline(cases[0][0], _ctx())
    assert said.greeting == "Good evening."
    assert said.day == "Friday, December 18"
    assert said.rest == (
        "1 other proposed move, 1 overdue, an interview today, portfolio at the Dec 18 close"
    )
    small = _hub([move], **{**big, "brief": _brief(0.004)})
    assert headline(small, _ctx(9)).fact == "1 decision is waiting on you."  # a calm move
    assert headline(small, _ctx(9)).greeting == "Good morning."
    assert headline(small, _ctx(9)).rest.endswith("portfolio at the Dec 18 close")


def test_the_headline_never_repeats_text_from_email() -> None:
    """A company and a sender came from email: Hugo's line carries counts and code's words."""
    named = replace(_move("a1", RESCUED), sender_name="<b>Prize Desk</b>", subject="You won")
    data = _hub([named], [replace(_job("interviewing", 0), company="<b>Initech</b>")])
    said = headline(data, _ctx())
    for text in (said.fact, said.rest):
        assert "Prize" not in text
        assert "Initech" not in text
        assert "won" not in text


def test_the_status_panel_says_worker_model_next_run_and_mode(board: Board) -> None:
    for path in ("/", "/decisions", "/email", "/jobs", "/money", "/settings", "/ask"):
        page = board.sign_in() if path == "/" else board.request("GET", path)[2]
        panel = page[page.index('<details class="status"') :]
        panel = panel[: panel.index("</details>")]
        assert '<summary class="ri" aria-label="Status: worker stopped">' in panel, path
        assert '<dt>Worker</dt><dd><span class="dot idle"></span><span>stopped</span>' in panel
        assert '<dd class="mono-v">fake-model</dd>' in panel
        assert "<dt>Next sort</dt>" in panel
        assert "Dry run: nothing moves, Approve is refused" in panel
        assert 'action="/logout"' in panel  # sign out lives here now


def test_the_command_bar_asks_through_the_ask_path(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/jobs")
    bar = page[page.index('<dialog class="cmdk"') : page.index("</dialog>")]
    assert '<form class="cmd-form" method="post" action="/ask">' in bar
    assert f'name="csrf" value="{board.csrf}"' in bar
    assert 'href="/ask"' in page  # the floating button works as a link without a script
    status, headers, _ = board.post("/ask", text="What needs me today?")
    assert status == 303
    assert headers["Location"].startswith("/ask?id=")
    assert board.query("SELECT text FROM questions")[-1][0] == "What needs me today?"


def test_no_page_carries_inline_style_script_or_handlers(board: Board) -> None:
    board.sign_in()
    for path in ("/login", *PAGES, "/ask?all=1", "/ask?q=sort", "/email?m=1"):
        _, _, page = board.request("GET", path)
        assert not re.search(r"\sstyle\s*=", page, re.I), path
        assert "<style" not in page, path
        assert not re.search(r"\son[a-z]+\s*=", page, re.I), path
        assert not re.search(r"<script(?![^>]*\bsrc=\"/board\.js\")", page), path
        assert "javascript:" not in page, path


def test_every_id_on_a_page_is_unique(board: Board) -> None:
    """board.js finds parts by id: a sprite symbol named like a part would shadow it."""
    board.sign_in()
    for path in ("/login", *PAGES, "/ask?all=1", "/email?m=1"):
        _, _, page = board.request("GET", path)
        ids = re.findall(r'\sid="([^"]+)"', page)
        assert len(ids) == len(set(ids)), (path, sorted(i for i in set(ids) if ids.count(i) > 1))


def test_the_stylesheet_has_no_stray_braces() -> None:
    """A rule cut in half closes early, and every rule after it is lost without a sound."""
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "board.css").read_text(), flags=re.S)
    depth = 0
    for line in css.splitlines():
        for char in line:
            depth += {"{": 1, "}": -1}.get(char, 0)
            assert depth >= 0, line
        if depth == 0 and line.strip():  # between rules: a selector, an at-rule, or an end
            assert line.rstrip().endswith(("}", ",", "{")), line
    assert depth == 0


# --- the glass redesign, stage 2: Ask Hugo in the shell and Hugo at work ------------------------


def test_ask_hugo_idle_greets_the_owner_and_offers_only_questions_it_answers(board: Board) -> None:
    from hugo.screens.catalog import CAN_ANSWER  # noqa: PLC0415

    board.sign_in()
    _, _, page = board.request("GET", "/ask")
    assert '<div class="hv" id="hv" data-mode="idle">' in page
    assert '<header class="rail">' in page  # in the shell, with the rail
    assert page.count('href="/settings"') == 1  # the rail's, no second Settings link
    assert '<span class="rl" id="hello-ask-h">Good morning, Owner.</span>' in page  # 11:00, Chicago
    form = page[page.index('<form class="suggest"') :]
    form = form[: form.index("</form>")]
    assert 'method="post" action="/ask"' in form
    assert f'name="csrf" value="{board.csrf}"' in form
    offered = re.findall(r'<button type="submit" name="text" value="([^"]+)">', form)
    assert offered
    assert all(unescape(question) in CAN_ANSWER for question in offered)
    status, headers, _ = board.post("/ask", text=unescape(offered[0]))
    assert status == 303
    assert headers["Location"].startswith("/ask?id=")  # a suggestion really asks


def test_ask_hugo_without_a_name_greets_plainly(board: Board) -> None:
    board.sign_in()
    brain = Brain.open(board.db)
    brain.conn.execute("UPDATE owner SET display_name = NULL")
    brain.close()
    _, _, page = board.request("GET", "/ask")
    assert '<span class="rl" id="hello-ask-h">Good morning.</span>' in page
    assert "the owner" not in page.lower().split('id="hello-ask-h"')[1][:80]


def test_ask_hugo_talking_keeps_hugo_central_with_the_exchanges_low(board: Board) -> None:
    """The ask-v2 layout in every state: Hugo, its state line, and the card's place over it,
    then the exchanges and the box at the foot; the greeting goes once something is asked."""
    board.sign_in()
    _, headers, _ = board.post("/ask", text="Where do my applications stand?")
    _, _, page = board.request("GET", headers["Location"])
    assert '<div class="hv" id="hv" data-mode="talk">' in page
    assert 'class="hello-ask"' not in page
    order = [
        '<div class="hstage">',
        'id="hugo"',
        'id="hugo-state"',
        'id="rcard-slot"',
        '<div class="hbottom">',
        'id="strip"',
        '<form class="input"',
    ]
    places = [page.index(part) for part in order]
    assert places == sorted(places)
    assert '<nav class="hv-tools" id="hv-tools"' in page
    assert ">New chat</button>" in page
    assert 'class="hm working mk"' in page  # Hugo at work on the reply
    assert "Working…" in page
    for path in (headers["Location"], "/ask?q=today", "/ask?all=1"):
        _, _, shown = board.request("GET", path)
        assert not re.search(r"\sstyle\s*=", shown, re.I), path
        assert not re.search(r"<script(?![^>]*\bsrc=\"/board\.js\")", shown), path


def test_every_id_on_a_page_is_its_own_and_no_icon_shares_one(board: Board) -> None:
    home = board.sign_in()
    _, headers, _ = board.post("/ask", text="Where do my applications stand?")
    pages = {"/": home}
    for path in (headers["Location"], "/ask", "/ask?all=1", "/ask?q=today", "/decisions", "/email"):
        pages[path] = board.request("GET", path)[2]
    for path, page in pages.items():
        ids = re.findall(r'\sid="([^"]+)"', page)  # the sprite's symbols and every element
        assert ids, path
        assert len(ids) == len(set(ids)), (path, sorted({i for i in ids if ids.count(i) > 1}))


def test_the_today_answer_lists_rows_as_links_not_stray_table_rows(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/ask?q=today")
    answer = page[page.index('<div class="answer">') :]
    answer = answer[: answer.index('<span class="stamp src">')]
    assert "<tr" not in answer  # rows of a list, never table rows outside a table
    assert answer.count('<a class="row" href="/decisions?d=') >= 1


def test_the_rail_shows_hugo_and_each_desks_needs_you_count(board: Board) -> None:
    home = board.sign_in()
    rail = home[home.index('<header class="rail">') : home.index("</header>")]
    assert '<svg class="hm idle logo-mark"' in rail  # Hugo itself, small
    assert rail.count('class="hm-eye"') == 2
    badges = {}
    for item in rail.split('<a href="/')[1:]:
        found = re.search(r'<span class="badge[^"]*" aria-hidden="true">(\d+)</span>', item)
        if found:
            badges[item.split('"')[0]] = found.group(1)
    assert badges == {"decisions": "7", "email": "6", "jobs": "2"}


def test_homes_desk_cards_show_hugo_at_work_and_what_it_did(board: Board) -> None:
    home = board.sign_in()
    mail = home[home.index('id="mail-h"') :]
    mail = mail[: mail.index("</section>")]
    assert '<span class="desk-hugo waiting"><svg class="hm waiting"' in mail
    assert '<span class="dh-l">6 need you</span>' in mail
    assert "I sorted 8 emails, nothing moved (dry run)</a>" in mail
    jobs = home[home.index('id="jobs-h"') :]
    jobs = jobs[: jobs.index("</section>")]
    assert '<span class="dh-l">2 need you</span>' in jobs
    money = home[home.index('id="money-h"') :]
    money = money[: money.index("</section>")]
    assert '<span class="desk-hugo idle">' in money
