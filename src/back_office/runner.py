"""Wiring: run one subagent on one brief and record the task."""

from back_office.adapter import ModelAdapter, OllamaAdapter
from back_office.brief import Brief
from back_office.config import AppConfig
from back_office.logs import JsonlLogger, StepLogger
from back_office.subagent import State, Subagent, SubagentResult
from back_office.tasks import (
    BriefAuthor,
    TaskRecord,
    TaskStatus,
    TaskStore,
    ToolAccess,
    render_result,
)
from back_office.tools.read_text_file import make_read_text_file
from back_office.tools.registry import ToolRegistry


def build_registry(config: AppConfig) -> ToolRegistry:
    return ToolRegistry([make_read_text_file(config.read_text_file)])


def run_brief(
    brief: Brief,
    config: AppConfig,
    *,
    adapter: ModelAdapter | None = None,
    registry: ToolRegistry | None = None,
    logger: StepLogger | None = None,
    request_id: str | None = None,
) -> tuple[TaskRecord, SubagentResult]:
    """Run a subagent on `brief`. Every dependency can be replaced, which is how tests run offline.

    `request_id` joins this task to a request that already owns other tasks; without it the
    task starts a new request with its own generated id.
    """
    adapter = adapter or OllamaAdapter(config.model)
    registry = registry or build_registry(config)
    logger = logger or JsonlLogger(config.paths.log_path)
    # Fail on unknown tools before a task folder exists.
    allowed = registry.subset(brief.allowed_tools)
    # Only the tools this brief allowed, with their read-only flags as they are right now.
    tools = [
        ToolAccess(name, tool.read_only)
        for name in brief.allowed_tools
        if (tool := allowed.get(name)) is not None
    ]

    store = TaskStore(config.paths.state_dir)
    record = store.create(
        model=adapter.model,
        title=brief.goal,
        brief=brief,
        brief_by=BriefAuthor.CAPTAIN,
        tools=tools,
        request_id=request_id,
    )
    subagent = Subagent(adapter=adapter, registry=registry, limits=config.limits, logger=logger)
    try:
        result = subagent.run(brief, task_id=record.id, request_id=record.request_id)
    except BaseException as exc:
        store.finish(
            record,
            status=TaskStatus.FAILED,
            result_md=render_result(
                f"Task failed (internal_error): {type(exc).__name__}",
                f"The subagent crashed: {exc!r}",
                [],
            ),
            terminal_state=State.FAILED,
            failure_reason="internal_error",
            steps=0,
            tokens_used=0,
        )
        raise
    store.finish(
        record,
        status=TaskStatus.DONE if result.ok else TaskStatus.FAILED,
        result_md=render_result(
            result.summary,
            result.details,
            [(e.source, e.quote) for e in result.evidence],
        ),
        terminal_state=result.state,
        failure_reason=result.failure_reason.value if result.failure_reason else None,
        steps=result.steps,
        tokens_used=result.tokens_used,
    )
    return record, result
