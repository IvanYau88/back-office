"""One narrow model decision, checked by code, retried with its exact errors, then handed to the
owner.

`ModelClient.decide` is the only way Hugo asks the model anything:

1. Before the first call, the backend proves the model is a local file (`verify_local`). A
   cloud or missing model stops the run with `LocalModelError`.
2. The skill, the memory the retrieval gate allowed, and the input become messages
   (`prompt.py`), with the input between boundary markers keyed by the install's boundary key,
   and the server constrains the answer to the skill's output schema. An input that contains
   its own boundary code is refused before any model call: it is `needs_owner`, as a failed
   check, and is not retried, because the same input would fail the same way.
3. Code checks the answer: it must parse as JSON, match the schema, and pass every extra check
   the caller gives. Work counts only when all of them pass.
4. A failed check is sent back with its exact problems, at most `max_retries` times. After
   that the decision is `needs_owner` and the caller must leave the item as it is.
5. A server that cannot answer is `model_error`, never a guess. It is not retried.

Every decision writes one trace line, and `raw_log` entries that hold ids, counts and
statuses only.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from hugo.brain.health import record_model_health
from hugo.brain.retrieval import Recall
from hugo.brain.store import Actor, Brain, LogKind, Run, UnsafeLogDataError, check_log_data
from hugo.model.backends import LocalModelInfo, Message, ModelBackend, RawReply
from hugo.model.http import LocalModelError, ModelError, failure_cause
from hugo.model.prompt import (
    boundary,
    build_messages,
    cap_strings,
    contains_boundary,
    example_code,
    retry_messages,
    warm_messages,
)
from hugo.model.trace import MAX_TRACE_STRING, TraceWriter
from hugo.secret import Secret
from hugo.skills.loader import Skill

type Check = Callable[[Mapping[str, Any]], Sequence[str]]
"""An extra code check on a schema-valid answer: returns its problems, empty when it passes."""


class DecisionStatus(StrEnum):
    OK = "ok"
    NEEDS_OWNER = "needs_owner"
    MODEL_ERROR = "model_error"


@dataclass(frozen=True)
class Attempt:
    number: int
    reply: RawReply | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Decision:
    status: DecisionStatus
    output: Mapping[str, Any] | None  # set only when status is OK
    attempts: tuple[Attempt, ...]
    reason: str = ""  # for MODEL_ERROR: the error class and message, never the prompt
    wall_ms: float = 0.0
    problems: tuple[str, ...] = field(default=())  # the last attempt's, for NEEDS_OWNER

    @property
    def failed_checks(self) -> int:
        """Attempts whose answer failed a check, before any retry fixed it."""
        return sum(1 for attempt in self.attempts if attempt.problems)


class ModelClient:
    def __init__(
        self,
        backend: ModelBackend,
        *,
        max_retries: int,
        boundary_key: Secret,
        brain: Brain | None = None,
        traces: TraceWriter | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be 0 or more")
        self._backend = backend
        self._max_retries = max_retries
        self._boundary_key = boundary_key
        self._brain = brain
        self._traces = traces
        self._info: LocalModelInfo | None = None
        self._health_told = False

    @property
    def backend(self) -> ModelBackend:
        return self._backend

    def verify_local(self, run: Run | None = None) -> LocalModelInfo:
        """Prove the model is local, once per client. Raises `LocalModelError` if it is not.

        Given the run it is for, the result is recorded as the model's health when that
        changed (`brain/health.py`), so The Hub can say "model unavailable" while it lasts."""
        if self._info is None:
            try:
                self._info = self._backend.verify_local()
            except ModelError as exc:
                if run is not None and self._brain is not None:
                    record_model_health(self._brain, run, ok=False, cause=failure_cause(exc))
                raise
        if run is not None and self._brain is not None and not self._health_told:
            record_model_health(self._brain, run, ok=True)
            self._health_told = True
        return self._info

    def decide(
        self,
        run: Run,
        skill: Skill,
        payload: Mapping[str, Any],
        *,
        recall: Recall | None = None,
        checks: Sequence[Check] = (),
        item_ref: str | None = None,
        think: bool | None = None,
        boundary_key: Secret | None = None,
        log_output: bool = True,
        picture: str | None = None,
        trace_input: bool = True,
    ) -> Decision:
        """One checked decision. `boundary_key` replaces the install's key for this call only,
        so a caller can rerun an input under other keys to see how stable its answer is.
        With `log_output` false, raw_log gets the answer's keys only, never its values: for an
        answer that may quote what the owner typed. `picture` is a base64 PNG the model sees
        with the input; no record ever holds it. With `trace_input` false, the trace gets the
        keys of the input and of the answer only: for an input that holds what is on the owner's
        screen, which the answer may repeat."""
        info = self.verify_local(run)
        thinking = skill.thinking if think is None else think
        if thinking and info.supports_thinking is False:
            raise LocalModelError(
                f"{info.model} does not support thinking, but this call asks for it"
            )
        started = time.perf_counter()
        key = boundary_key or self._boundary_key
        delimiter = boundary(key, skill, payload)
        shown = example_code(key, skill) if skill.code_last else delimiter
        messages = build_messages(
            skill, payload, recall=recall, delimiter=delimiter, example_delimiter=shown
        )
        if picture is not None:
            messages[-1] = self._backend.with_picture(messages[-1], picture)
        if contains_boundary(payload, delimiter) or contains_boundary(payload, shown):
            problem = "the input contains its own data boundary code, so it could end its block"
            self._log_check_failed(run, item_ref, 0, 1)  # attempt 0: before any model call
            decision = Decision(DecisionStatus.NEEDS_OWNER, None, (), problems=(problem,))
        else:
            decision = self._ask(
                run,
                skill=skill,
                messages=messages,
                checks=checks,
                item_ref=item_ref,
                thinking=thinking,
            )
        decision = Decision(
            decision.status,
            decision.output,
            decision.attempts,
            reason=decision.reason,
            wall_ms=(time.perf_counter() - started) * 1000,
            problems=decision.problems,
        )
        self._log_decision(run, skill, item_ref, decision, log_output=log_output)
        self._trace(
            run,
            skill=skill,
            payload=payload if trace_input else {"input_keys": sorted(payload)},
            recall=recall,
            item_ref=item_ref,
            thinking=thinking,
            info=info,
            decision=decision if trace_input else _without_answers(decision),
        )
        return decision

    def warm(self, skill: Skill) -> None:
        """Have the server read a `code_last` skill's unchanging text ahead of the next question.

        It sends the skill's own text and no input, and what comes back is thrown away unread,
        so this is not a decision: `decide` stays the only way to an answer."""
        if not skill.code_last:
            raise ValueError(f"{skill.name} is not a code_last skill, so its start changes")
        self.verify_local()
        messages = warm_messages(skill, self._boundary_key)
        self._backend.chat(messages, skill.output_schema, think=skill.thinking, max_tokens=1)

    def _ask(
        self,
        run: Run,
        *,
        skill: Skill,
        messages: list[Message],
        checks: Sequence[Check],
        item_ref: str | None,
        thinking: bool,
    ) -> Decision:
        """Ask, check, and retry with the exact problems until an answer passes or retries end."""
        attempts: list[Attempt] = []
        for number in range(1, self._max_retries + 2):
            try:
                reply = self._backend.chat(messages, skill.output_schema, think=thinking)
            except LocalModelError:
                raise
            except ModelError as exc:
                attempts.append(Attempt(number, None, ()))
                return Decision(
                    DecisionStatus.MODEL_ERROR,
                    None,
                    tuple(attempts),
                    reason=f"{type(exc).__name__}: {exc}",
                )
            output, problems = check_answer(skill, reply.content, checks)
            attempts.append(Attempt(number, reply, tuple(problems)))
            if not problems:
                return Decision(DecisionStatus.OK, output, tuple(attempts))
            self._log_check_failed(run, item_ref, number, len(problems))
            messages = retry_messages(messages, reply.content, problems)
        return Decision(
            DecisionStatus.NEEDS_OWNER, None, tuple(attempts), problems=attempts[-1].problems
        )

    # --- records ---------------------------------------------------------------------------

    def _log_check_failed(
        self, run: Run, item_ref: str | None, attempt: int, problems: int
    ) -> None:
        if self._brain is not None:
            self._brain.log(
                run,
                LogKind.CHECK_FAILED,
                Actor.CODE,
                item_ref=item_ref,
                data={"attempt": attempt, "problems": problems},
            )

    def _log_decision(
        self,
        run: Run,
        skill: Skill,
        item_ref: str | None,
        decision: Decision,
        *,
        log_output: bool = True,
    ) -> None:
        if self._brain is None:
            return
        data: dict[str, Any] = {
            "skill": skill.name,
            "skill_version": skill.version,
            "status": decision.status,
            "attempts": len(decision.attempts),
            "wall_ms": round(decision.wall_ms),
        }
        if decision.output is not None and not log_output:
            data["output_keys"] = sorted(decision.output)
        elif decision.output is not None:
            try:
                check_log_data({"output": decision.output})
                data["output"] = dict(decision.output)
            except UnsafeLogDataError:
                data["output_keys"] = sorted(decision.output)
        if decision.status is DecisionStatus.MODEL_ERROR:
            data["error"] = decision.reason.split(":", 1)[0]
        kind = (
            LogKind.NEEDS_OWNER
            if decision.status is DecisionStatus.NEEDS_OWNER
            else LogKind.DECISION
        )
        actor = Actor.HUGO if decision.status is DecisionStatus.OK else Actor.CODE
        self._brain.log(run, kind, actor, item_ref=item_ref, data=data)

    def _trace(
        self,
        run: Run,
        *,
        skill: Skill,
        payload: Mapping[str, Any],
        recall: Recall | None,
        item_ref: str | None,
        thinking: bool,
        info: LocalModelInfo,
        decision: Decision,
    ) -> None:
        if self._traces is None:
            return
        self._traces.write(
            run.id,
            {
                "run_id": run.id,
                "item_ref": item_ref,
                "skill": skill.name,
                "skill_version": skill.version,
                "backend": info.backend,
                "model": info.model,
                "think": thinking,
                "input": cap_strings(payload, MAX_TRACE_STRING),
                "memory": recall.trace() if recall is not None else None,
                "attempts": [_attempt_record(attempt) for attempt in decision.attempts],
                "status": decision.status,
                "output": decision.output,
                "reason": decision.reason,
                "wall_ms": round(decision.wall_ms, 1),
            },
        )


def check_answer(
    skill: Skill, content: str, checks: Sequence[Check]
) -> tuple[Mapping[str, Any] | None, list[str]]:
    """The parsed answer and every problem code finds in it. No problems means it counts."""
    try:
        output = json.loads(content)
    except json.JSONDecodeError as exc:
        return None, [f"the answer is not valid JSON: {exc.msg} at character {exc.pos}"]
    problems = skill.check_output(output)
    if problems:
        return None, problems
    for check in checks:
        problems.extend(check(output))
    return (None, problems) if problems else (output, [])


def _without_answers(decision: Decision) -> Decision:
    attempts = tuple(
        replace(a, reply=None if a.reply is None else replace(a.reply, content="", thinking=""))
        for a in decision.attempts
    )
    keys = None if decision.output is None else {"output_keys": sorted(decision.output)}
    return replace(decision, attempts=attempts, output=keys)


def _attempt_record(attempt: Attempt) -> dict[str, Any]:
    reply = attempt.reply
    if reply is None:
        return {"number": attempt.number, "error": True}
    return {
        "number": attempt.number,
        "answer": cap_strings(reply.content, MAX_TRACE_STRING),
        "thinking_chars": len(reply.thinking),
        "problems": list(attempt.problems),
        "prompt_tokens": reply.prompt_tokens,
        "completion_tokens": reply.completion_tokens,
        "prompt_ms": round(reply.prompt_ms, 1),
        "generation_ms": round(reply.generation_ms, 1),
        "load_ms": round(reply.load_ms, 1),
        "wall_ms": round(reply.wall_ms, 1),
        "prompt_tokens_per_s": reply.prompt_tokens_per_s,
        "generation_tokens_per_s": reply.generation_tokens_per_s,
    }
