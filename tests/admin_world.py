"""Builders for admin page tests: task folders, step logs, and a running server."""

import io
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from back_office.admin.decisions import DecisionStore
from back_office.admin.server import AdminServer
from back_office.admin.service import AdminService
from back_office.brief import Brief
from back_office.gmail import commands as gmail
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType
from back_office.tasks import BriefAuthor, TaskStatus, ToolAccess, brief_fields, render_result
from tests.fakes import DEFAULT_LIMITS, make_gmail_config
from tests.gmail_fakes import NOW, FakeGoogle, write_client, write_token

HOSTILE = "<script>alert('x')</script><img src=x onerror=alert(1)> & \"quoted\""


@dataclass
class World:
    root: Path
    service: AdminService
    server: AdminServer | None = None

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    @property
    def log_path(self) -> Path:
        return self.root / "logs" / "steps.jsonl"

    @property
    def decisions_path(self) -> Path:
        return self.root / "data" / "decisions.jsonl"

    def add_task(
        self,
        task_id: str,
        status: TaskStatus = TaskStatus.DONE,
        *,
        title: str = "A task",
        agent: str = "file-reader",
        summary: str = "All good.",
        details: str = "Some details.",
        evidence: tuple[tuple[str, str], ...] = (("notes.txt", "a quote"),),
        steps: bool = True,
        request_id: str | None = None,
        brief_by: BriefAuthor | None = None,
        created_at: str = "2026-01-01T10:00:00.000+00:00",
    ) -> Path:
        directory = self.state_dir / task_id
        directory.mkdir(parents=True)
        meta: dict[str, Any] = {
            "id": task_id,
            "agent": agent,
            "title": title,
            "status": status.value,
            "model": "m",
            "created_at": created_at,
            "finished_at": None,
            "failure_reason": None,
            "steps": 1,
        }
        if brief_by is not None:
            brief = Brief(title or "goal", ("notes.txt",), ("read_text_file",), "A quote.")
            meta |= brief_fields(brief, brief_by, [ToolAccess("read_text_file", True)])
        (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        if status is not TaskStatus.RUNNING:
            result = render_result(summary, details, list(evidence))
            (directory / "result.md").write_text(result, encoding="utf-8")
        if steps:
            self.add_step(task_id, request_id=request_id or task_id)
        return directory

    def add_step(
        self,
        task_id: str,
        *,
        request_id: str | None = None,
        step: int = 1,
        step_type: StepType = StepType.TOOL_CALL,
        input: Any = None,
        output: Any = "ok",
        status: StepStatus = StepStatus.OK,
    ) -> None:
        JsonlLogger(self.log_path).write(
            LogRecord(
                request_id=request_id or task_id,
                task_id=task_id,
                timestamp="2026-01-01T10:00:01.000+00:00",
                agent="file-reader",
                model="m",
                step=step,
                step_type=step_type,
                input=input if input is not None else {"name": "read_text_file", "arguments": {}},
                output=output,
                duration_ms=2.5,
                status=status,
            )
        )

    def add_gmail_status_run(self) -> str:
        """Run the real `gmail-status` against a fake Google, logging here. Returns its run id."""
        config = make_gmail_config(self.root)
        write_client(config)
        write_token(config)
        env = gmail.Env(
            logger=JsonlLogger(self.log_path),
            transport=FakeGoogle(),
            out=io.StringIO(),
            err=io.StringIO(),
            clock=lambda: NOW,
        )
        assert gmail.status(config, env) == gmail.EXIT_OK
        last = self.log_path.read_text(encoding="utf-8").splitlines()[-1]
        return str(json.loads(last)["task_id"])

    def append_raw_log(self, text: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(text)


def make_world(root: Path, *, lead_name: str = "Hugo", chat_path: Path | None = None) -> World:
    service = AdminService(
        state_dir=root / "state",
        log_path=root / "logs" / "steps.jsonl",
        limits=DEFAULT_LIMITS,
        decisions=DecisionStore(root / "data" / "decisions.jsonl"),
        lead_name=lead_name,
        subagent_model="m",
        chat_path=chat_path,
    )
    (root / "state").mkdir(parents=True, exist_ok=True)
    return World(root, service)


@contextmanager
def serving(world: World) -> Iterator[Client]:
    server = AdminServer(world.service, port=0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield Client(server)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class Client:
    def __init__(self, server: AdminServer) -> None:
        self.server = server

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.port}"

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        raw_body: bytes | None = None,
        same_origin: bool = True,
    ) -> Reply:
        sent: dict[str, str] = {}
        if method == "POST" and same_origin:
            sent["Origin"] = self.origin
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        conn = HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host="Host" in sent)
            if data is not None:
                sent.setdefault("Content-Length", str(len(data)))
            for name, value in sent.items():
                conn.putheader(name, value)
            conn.endheaders(data)
            response = conn.getresponse()
            return Reply(response.status, dict(response.getheaders()), response.read())
        finally:
            conn.close()

    def get(self, path: str, **kwargs: Any) -> Reply:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, body: Any = None, **kwargs: Any) -> Reply:
        return self.request("POST", path, body=body, **kwargs)
