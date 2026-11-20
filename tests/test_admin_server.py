"""The HTTP layer: loopback only, same-origin POST only, escaped output, restrictive headers."""

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from back_office.admin.server import (
    CONTENT_SECURITY_POLICY,
    STATIC_DIR,
    AdminServer,
    BindAddressError,
    check_bind_address,
    dumps_json,
)
from back_office.tasks import TaskStatus
from tests.admin_world import HOSTILE, Client, Reply, World, make_world, serving

NEEDS_YOU = "20260101-100000-aaaaaaaa"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


# ---- binding ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host", ["0.0.0.0", "", "::", "::1", "localhost", "192.168.1.5", "127.0.0.2", "example.com"]
)
def test_any_bind_address_but_127_0_0_1_is_refused_in_code(world: World, host: str) -> None:
    with pytest.raises(BindAddressError, match=r"127\.0\.0\.1"):
        check_bind_address(host)
    with pytest.raises(BindAddressError):
        AdminServer(world.service, host=host, port=0)


def test_the_server_really_listens_on_loopback_only(world: World) -> None:
    with serving(world) as client:
        assert client.server.server_address[0] == "127.0.0.1"
        assert client.server.socket.family == socket.AF_INET


# ---- reading ------------------------------------------------------------------------------


def test_the_page_and_its_assets_are_served_with_the_right_types(world: World) -> None:
    with serving(world) as client:
        page = client.get("/")
        assert page.status == 200
        assert page.headers["Content-Type"] == "text/html; charset=utf-8"
        assert b"/static/app.js" in page.body
        assert client.get("/static/app.css").headers["Content-Type"].startswith("text/css")
        assert client.get("/static/app.js").headers["Content-Type"].startswith("text/javascript")


def test_static_names_are_a_fixed_set_so_paths_cannot_escape(world: World) -> None:
    with serving(world) as client:
        for path in (
            "/static/../server.py",
            "/static/%2e%2e/server.py",
            "/static/..%2fserver.py",
            "/static/nope.js",
            "/static/",
            "/server.py",
            "/etc/passwd",
        ):
            assert client.get(path).status == 404, path


def test_every_response_carries_the_security_headers(world: World) -> None:
    with serving(world) as client:
        for path in ("/", "/static/app.js", "/api/overview", "/api/nope", "/static/nope"):
            headers = client.get(path).headers
            assert headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["Cache-Control"] == "no-store"
            assert headers["X-Frame-Options"] == "DENY"


def test_the_content_security_policy_allows_no_inline_or_remote_code() -> None:
    directives = dict(part.split(" ", 1) for part in CONTENT_SECURITY_POLICY.split("; "))
    assert directives["default-src"] == "'none'"
    for name in ("script-src", "style-src", "img-src", "connect-src"):
        assert directives[name] == "'self'"
    assert "unsafe-inline" not in CONTENT_SECURITY_POLICY
    assert "unsafe-eval" not in CONTENT_SECURITY_POLICY
    assert directives["frame-ancestors"] == "'none'"


def test_the_overview_and_detail_endpoints_return_json(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        overview = client.get("/api/overview")
        assert overview.headers["Content-Type"] == "application/json"
        assert overview.json()["needs_you_count"] == 1
        assert client.get(f"/api/tasks/{NEEDS_YOU}").json()["readable"] is True
        assert client.get("/api/tasks/missing").status == 404
        assert client.get("/api/tasks/..%2f..%2fetc").status == 404
        assert client.get("/api/logs?limit=5").json()["unreadable_total"] == 0


@pytest.mark.parametrize("limit", ["0", "-1", "abc", "501", "1.5", "%EF%BC%91"])
def test_log_limits_outside_the_range_are_a_clear_400(world: World, limit: str) -> None:
    with serving(world) as client:
        reply = client.get(f"/api/logs?limit={limit}")
        assert reply.status == 400
        assert "limit" in reply.json()["error"]


def test_a_bug_in_a_route_is_a_500_and_the_server_keeps_serving(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> None:
        raise RuntimeError("secret internals")

    monkeypatch.setattr(world.service, "overview", boom)
    with serving(world) as client:
        reply = client.get("/api/overview")
        assert reply.status == 500
        assert b"secret" not in reply.body
        assert client.get("/").status == 200


# ---- host and origin checks ---------------------------------------------------------------


def test_requests_with_a_foreign_host_header_are_refused_against_dns_rebinding(
    world: World,
) -> None:
    with serving(world) as client:
        for host in (
            "evil.example",
            "evil.example:80",
            "127.0.0.1",
            f"evil.test:{client.server.port}",
        ):
            assert client.get("/api/overview", headers={"Host": host}).status == 403, host
        ok = f"localhost:{client.server.port}"
        assert client.get("/api/overview", headers={"Host": ok}).status == 200


def _decide(client: Client, body: object = None, **kwargs: Any) -> Reply:
    payload = body if body is not None else {"choice": "approve", "request_id": NEEDS_YOU}
    return client.post(f"/api/tasks/{NEEDS_YOU}/decision", payload, **kwargs)


def test_a_decision_from_the_page_is_recorded(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        reply = _decide(client)
        assert reply.status == 201
        saved = reply.json()
        assert saved["task_id"] == NEEDS_YOU
        assert saved["request_id"] == NEEDS_YOU
        assert saved["choice"] == "approve"
        assert saved["timestamp"]
    assert len(world.decisions_path.read_text().splitlines()) == 1


def test_a_second_decision_gets_a_409_with_a_clear_message_and_writes_nothing(
    world: World,
) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        assert _decide(client).status == 201
        before = world.decisions_path.read_bytes()
        again = _decide(client, {"choice": "reject", "request_id": NEEDS_YOU})
        assert again.status == 409
        assert "already approved" in again.json()["error"]
    assert world.decisions_path.read_bytes() == before


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "https://127.0.0.1"},
        {"Origin": "http://localhost:1"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_a_decision_from_another_origin_is_refused_and_not_recorded(
    world: World, headers: dict[str, str]
) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        sent = {"Origin": client.origin, **headers}
        assert _decide(client, headers=sent).status == 403
    assert not world.decisions_path.exists()


def test_a_decision_with_no_origin_header_is_refused(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        assert _decide(client, same_origin=False).status == 403
    assert not world.decisions_path.exists()


def test_a_cross_site_form_post_cannot_record_a_decision(world: World) -> None:
    """A page on another site can submit a form, but it cannot send a JSON content type."""
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        reply = client.post(
            f"/api/tasks/{NEEDS_YOU}/decision",
            raw_body=b"choice=approve&request_id=x",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "http://evil"},
        )
        assert reply.status == 403
    assert not world.decisions_path.exists()


def test_a_decision_with_a_foreign_host_is_refused(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        reply = _decide(client, headers={"Host": "evil.example", "Origin": "http://evil.example"})
        assert reply.status == 403
    assert not world.decisions_path.exists()


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def test_other_methods_are_refused_so_a_decision_cannot_be_changed_or_removed(
    world: World, method: str
) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        _decide(client)
        before = world.decisions_path.read_bytes()
        reply = client.request(
            method, f"/api/tasks/{NEEDS_YOU}/decision", body={"choice": "reject"}
        )
        assert reply.status == 405
    assert world.decisions_path.read_bytes() == before


def test_get_on_the_decision_url_does_not_record_anything(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        assert client.get(f"/api/tasks/{NEEDS_YOU}/decision").status == 404
    assert not world.decisions_path.exists()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"choice": "approve"},
        {"request_id": NEEDS_YOU},
        {"choice": "maybe", "request_id": NEEDS_YOU},
        {"choice": "approve", "request_id": ""},
        {"choice": "approve", "request_id": 5},
        {"choice": ["approve"], "request_id": NEEDS_YOU},
        {"choice": "approve", "request_id": NEEDS_YOU, "timestamp": "2020-01-01"},
    ],
)
def test_a_malformed_decision_body_is_a_400_and_records_nothing(
    world: World, body: dict[str, object]
) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    with serving(world) as client:
        assert _decide(client, body).status == 400
    assert not world.decisions_path.exists()


def test_bad_body_framing_is_refused(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU)
    path = f"/api/tasks/{NEEDS_YOU}/decision"
    with serving(world) as client:
        json_type = {"Content-Type": "application/json", "Origin": client.origin}
        assert client.post(path, raw_body=b"{nope", headers=json_type).status == 400
        assert client.post(path, raw_body=b"[1]", headers=json_type).status == 400
        assert client.post(path, raw_body=b"x" * 5000, headers=json_type).status == 413
        wrong = {"Content-Type": "text/plain", "Origin": client.origin}
        assert client.post(path, raw_body=b"{}", headers=wrong).status == 415
    assert not world.decisions_path.exists()


def test_deciding_a_task_that_is_not_waiting_for_you_is_a_409(world: World) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.DONE)
    with serving(world) as client:
        reply = _decide(client)
        assert reply.status == 409
        assert "needs you" in reply.json()["error"]
    assert not world.decisions_path.exists()


def test_deciding_a_missing_task_is_a_404(world: World) -> None:
    with serving(world) as client:
        assert _decide(client).status == 404


# ---- untrusted content --------------------------------------------------------------------


def hostile_world(world: World) -> None:
    world.add_task(
        NEEDS_YOU,
        TaskStatus.NEEDS_YOU,
        title=HOSTILE,
        agent=HOSTILE,
        summary=HOSTILE,
        details=HOSTILE,
        evidence=((HOSTILE, HOSTILE),),
        steps=False,
    )
    world.add_step(
        NEEDS_YOU,
        input={"name": HOSTILE, "arguments": {"path": HOSTILE}},
        output={"error": HOSTILE},
    )
    world.append_raw_log(HOSTILE + "\n")


def test_hostile_markup_in_records_reaches_the_browser_only_as_escaped_json(
    world: World,
) -> None:
    hostile_world(world)
    with serving(world) as client:
        bodies = [
            client.get("/api/overview"),
            client.get(f"/api/tasks/{NEEDS_YOU}"),
            client.get("/api/logs"),
        ]
        for reply in bodies:
            assert reply.headers["Content-Type"] == "application/json"
            assert b"<" not in reply.body
            assert b">" not in reply.body
            assert b"&" not in reply.body
            assert b"<script" not in reply.body.lower()
        # The text itself is intact once the JSON is parsed, so the page shows it as written.
        assert bodies[0].json()["columns"][1]["cards"][0]["title"] == HOSTILE
        assert bodies[1].json()["evidence"][0]["quote"] == HOSTILE


def test_dumps_json_escapes_markup_characters_and_round_trips() -> None:
    data = {"a": "<b>&</b>", "\u00e9": "\u2028 \u00e9"}
    raw = dumps_json(data)
    assert b"<" not in raw
    assert b">" not in raw
    assert b"&" not in raw
    assert raw.isascii()
    assert json.loads(raw) == data


def test_the_shipped_javascript_never_builds_html_from_strings() -> None:
    source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    code = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("*", "/*", "//"))
    )
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        'setAttribute("style"',
        "srcdoc",
        "DOMParser",
        "createContextualFragment",
    ):
        assert forbidden not in code, forbidden


def test_the_page_loads_nothing_from_the_network_and_has_no_inline_code() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "app.css", "index.html"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert "http://" not in text.replace("http://www.w3.org", ""), name
        assert "https://" not in text, name
        assert "@import" not in text, name
    assert "<style" not in html
    assert " style=" not in html
    assert "onclick=" not in html
    assert html.count("<script") == 1
    assert 'src="/static/app.js"' in html
