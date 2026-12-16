"""Stage 6d: the private board. A real server on 127.0.0.1, in a thread, with the made-up
mailbox from `tests/board_world.py`; requests go through the real `http.client`."""

import http.client
import re
import socket
import threading
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from hugo.board.commands import write_env_value
from hugo.board.server import (
    FAILURES_ALLOWED,
    BoardApp,
    BoardTokenError,
    check_token,
    serve,
)
from hugo.brain.store import Brain
from hugo.cli import main
from hugo.config import AppConfig, BoardConfig, ConfigError, RuntimeConfig, parse_config
from hugo.secret import Secret
from hugo.secrets_env import read_env
from tests.board_world import seed
from tests.test_cli import CONFIG

TOKEN = "t0ken-for-tests-only-0123456789abcdefghij"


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


def start(config: AppConfig, db: Path) -> Iterator[None]:
    """Serve the board in a thread, as the command does."""
    app = BoardApp(db_path=db, config=config, token=Secret(TOKEN), clock=lambda: datetime.now(UTC))
    server = serve(app)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    yield
    server.shutdown()
    server.server_close()
    thread.join(5)


def make_board(config: AppConfig, tmp_path: Path, *, allow_moves: bool) -> Iterator[Board]:
    port = free_port()
    config = replace(
        config,
        board=BoardConfig(port=port),
        runtime=RuntimeConfig(time_zone="America/Chicago"),
        triage=replace(config.triage, allow_moves=allow_moves),
    )
    db = tmp_path / "state.db"
    brain = Brain.open(db)
    ids = seed(brain, now=datetime.now(UTC))
    brain.close()
    for _ in start(config, db):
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
    for path in (f"/actions/{action}/approve", f"/actions/{action}/reject", "/outbox/seen"):
        status, _, _ = board.request("POST", path, {"csrf": "x"})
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


def test_the_board_shows_three_sections_escaped(board: Board) -> None:
    page = board.sign_in()
    for heading in ("Needs you", "Waiting for approval", "Recent"):
        assert f">{heading}<" in page
    assert "Alex Moreno" in page
    assert "lease renewal" in page
    assert "kept failing" in page  # the stuck job
    assert "<script>" not in page  # an email's subject can never run as code
    assert "&lt;script&gt;alert(&#x27;you won&#x27;)&lt;/script&gt;" in page
    assert "Move</span> from" in page
    assert "Hugo/Newsletters" in page
    assert "Nothing is deleted, answered, or unsubscribed" in page
    assert "Live moves are off" in page
    assert page.count('disabled title="Live moves are off"') == 5
    assert "code overruled the model" in page
    assert "failed a check" in page


def test_responses_forbid_scripts_frames_and_caching(board: Board) -> None:
    for path in ("/login", "/board.css"):
        status, headers, _ = board.request("GET", path)
        assert status == 200
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert "script-src" not in headers["Content-Security-Policy"]
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Cache-Control"] == "no-store"
    _, _, page = board.request("GET", "/login")
    assert "http://" not in page
    assert "https://" not in page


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
    status, _, _ = board.request("POST", f"/actions/{action}/reject", {"csrf": "wrong"})
    assert status == 403
    status, _, _ = board.request("POST", f"/actions/{action}/reject", {})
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
        "POST", f"/actions/{action}/reject", {"csrf": board.csrf}, headers=headers
    )
    assert status == 403
    assert board.query("SELECT status FROM pending_actions WHERE id = ?", action)[0][0] == "pending"


# --- approvals go through 6c's code and checks ---------------------------------------------


def test_approving_is_refused_while_live_moves_are_off(board: Board) -> None:
    board.sign_in()
    action = board.ids["action:102"]
    status, headers, _ = board.post(f"/actions/{action}/approve")
    assert (status, headers["Location"]) == (303, "/")
    _, _, page = board.request("GET", "/")
    assert "was not changed: live moves are off" in page
    row = board.query("SELECT status, decided_by FROM pending_actions WHERE id = ?", action)[0]
    assert tuple(row) == ("pending", None)
    assert board.query("SELECT count(*) FROM events WHERE kind = 'action_approved'")[0][0] == 0


def test_approving_with_live_moves_on_makes_an_owner_event(live_board: Board) -> None:
    live_board.sign_in()
    action = live_board.ids["action:102"]
    live_board.post(f"/actions/{action}/approve")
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
    live_board.post(f"/actions/{action}/approve")
    _, _, page = live_board.request("GET", "/")
    assert "is approved, not pending" in page


def test_rejecting_works_with_live_moves_off(board: Board) -> None:
    board.sign_in()
    action = board.ids["action:103"]
    board.post(f"/actions/{action}/reject")
    row = board.query("SELECT status, decided_by FROM pending_actions WHERE id = ?", action)[0]
    assert tuple(row) == ("rejected", "owner")
    _, _, page = board.request("GET", "/")
    assert f"Rejected move {action}" in page
    assert page.count('formaction="/actions/') == 0  # approve stays disabled
    assert "weeklyfold" not in page  # it left the waiting list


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
    for path in ("/actions/abc/approve", "/actions/1/delete", "/actions/1/approve/x"):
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


def test_the_jobs_section_shows_the_pipeline_next_steps_and_quiet_ones(board: Board) -> None:
    page = board.sign_in()
    jobs = page[page.index('id="jobs"') : page.index('id="recent"')]
    assert "6 open applications, 2 ended." in jobs
    for stage in ("Applied", "Screening", "Interviewing", "Offer", "Rejected", "Withdrawn"):
        assert stage in jobs
    assert "&lt;b&gt;Initech&lt;/b&gt;" in jobs
    assert "<script>" not in jobs
    assert "1 day overdue" in jobs
    assert jobs.index("Fabrikam") < jobs.index("Woodgrove Bank")  # soonest first
    quiet = jobs[jobs.index(">Quiet<") :]
    assert "Contoso" in quiet
    assert "18 days" in quiet
    assert "Litware" not in quiet
