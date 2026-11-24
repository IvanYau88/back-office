"""Run every case N times per candidate model, appending graded attempts to the results file.

One model is loaded at a time: the runner unloads everything first, loads the candidate with a
warm-up call (timed as the load time), records how much of it sits on the GPU, runs its
attempts, and unloads it. Timings are therefore comparable across models.

A run resumes: attempts already in the results file are skipped. If a case or a model setting
changed since those attempts were recorded, the runner refuses to mix old and new results.
"""

import contextlib
import tomllib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from back_office.adapter import (
    AdapterError,
    LoadedModel,
    ModelAdapter,
    ModelInfo,
    OllamaAdapter,
)
from back_office.config import ConfigError, ModelConfig
from back_office.evals.cases import Case, SuiteCases
from back_office.evals.graders import GRADER_VERSION
from back_office.evals.results import (
    AttemptRecord,
    ModelRecord,
    ResultsError,
    ResultsWriter,
    read_results,
)
from back_office.evals.suites import ErrorKind, Outcome, case_hash, run_attempt
from back_office.logs import now_iso

WARM_UP: list[dict[str, Any]] = [{"role": "user", "content": "Reply with the word ready."}]


class EvalHost(ModelAdapter, Protocol):
    """A model adapter that can also report on and manage the Ollama host."""

    def server_version(self) -> str: ...

    def describe(self) -> ModelInfo: ...

    def loaded(self) -> tuple[LoadedModel, ...]: ...

    def unload(self, name: str | None = None) -> None: ...


class RunAbortedError(Exception):
    """The model host went away mid-run. Rerun the same command to resume."""


def load_candidates(path: Path, base: ModelConfig) -> tuple[ModelConfig, ...]:
    """Candidate models from a TOML file of [[candidate]] tables.

    Each candidate sets name, num_ctx, temperature, and think. The Ollama URL and timeouts come
    from `base`, the [model] section of the main config, so the loopback check still applies.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    if set(raw) - {"candidate"}:
        raise ConfigError(f"{path}: unknown keys {sorted(set(raw) - {'candidate'})}")
    items = raw.get("candidate")
    if not isinstance(items, list) or not items:
        raise ConfigError(f"{path}: no [[candidate]] entries")
    candidates: list[ModelConfig] = []
    for index, item in enumerate(items):
        candidate = _candidate(item, base, f"{path}: candidate {index}")
        if any(c.name == candidate.name for c in candidates):
            raise ConfigError(f"{path}: duplicate candidate {candidate.name!r}")
        candidates.append(candidate)
    return tuple(candidates)


def _candidate(item: Any, base: ModelConfig, where: str) -> ModelConfig:
    if not isinstance(item, dict):
        raise ConfigError(f"{where} is not a table")
    if set(item) != {"name", "num_ctx", "temperature", "think"}:
        raise ConfigError(f"{where} must set exactly name, num_ctx, temperature, and think")
    name, num_ctx, temperature, think = (
        item["name"],
        item["num_ctx"],
        item["temperature"],
        item["think"],
    )
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{where}: name must be a non-empty string")
    if isinstance(num_ctx, bool) or not isinstance(num_ctx, int) or num_ctx < 1:
        raise ConfigError(f"{where}: num_ctx must be a positive integer")
    if isinstance(temperature, bool) or not isinstance(temperature, int | float):
        raise ConfigError(f"{where}: temperature must be a number")
    if temperature < 0:
        raise ConfigError(f"{where}: temperature must not be negative")
    if not isinstance(think, bool):
        raise ConfigError(f"{where}: think must be true or false")
    return replace(base, name=name, num_ctx=num_ctx, temperature=float(temperature), think=think)


def settings_of(config: ModelConfig, *, accept_code_fence: bool = True) -> dict[str, Any]:
    """What a result depends on.

    The fence key is recorded when the fence is accepted, which is how the subagent loop now
    behaves. Strict runs have no key, exactly as in files recorded before the loop accepted it.
    """
    settings: dict[str, Any] = {
        "num_ctx": config.num_ctx,
        "temperature": config.temperature,
        "think": config.think,
    }
    if accept_code_fence:
        settings["accept_code_fence"] = True
    return settings


def run_eval(
    candidates: Sequence[ModelConfig],
    suites: Sequence[SuiteCases],
    *,
    runs: int,
    results_path: Path,
    max_retries: int,
    accept_code_fence: bool = True,
    connect: Callable[[ModelConfig], EvalHost] = OllamaAdapter,
    progress: Callable[[str], None] = lambda line: None,
) -> None:
    if runs < 1:
        raise ValueError("runs must be at least 1")
    hashes = {(s.suite.value, c.id): case_hash(s, c) for s in suites for c in s.cases}
    done = _check_existing(
        read_results(results_path), candidates, suites, hashes, accept_code_fence
    )
    writer = ResultsWriter(results_path)
    for config in candidates:
        pending = [
            (run, cases, case)
            for run, cases, case in _schedule(suites, runs)
            if (config.name, cases.suite.value, case.id, run) not in done
        ]
        if not pending:
            progress(f"{config.name}: all {runs} runs already recorded")
            continue
        _run_model(
            config,
            pending,
            hashes=hashes,
            writer=writer,
            connect=connect,
            max_retries=max_retries,
            accept_code_fence=accept_code_fence,
            progress=progress,
        )


def _schedule(suites: Sequence[SuiteCases], runs: int) -> Iterator[tuple[int, SuiteCases, Case]]:
    """Run-major order, so a partial run still covers every case evenly."""
    for run in range(1, runs + 1):
        for cases in suites:
            for case in cases.cases:
                yield run, cases, case


def _check_existing(
    records: Sequence[Any],
    candidates: Sequence[ModelConfig],
    suites: Sequence[SuiteCases],
    hashes: dict[tuple[str, str], str],
    accept_code_fence: bool,
) -> set[tuple[str, str, str, int]]:
    settings = {c.name: settings_of(c, accept_code_fence=accept_code_fence) for c in candidates}
    running = {s.suite.value for s in suites}
    done: set[tuple[str, str, str, int]] = set()
    for record in records:
        if not isinstance(record, AttemptRecord) or record.model not in settings:
            continue
        if record.settings != settings[record.model]:
            raise ResultsError(
                f"{record.model} was run with {record.settings}, now {settings[record.model]}. "
                "Use a new results file to compare different settings."
            )
        if record.suite not in running:
            continue
        if record.grader_version != GRADER_VERSION:
            raise ResultsError(
                f"{record.model} was graded by grader version {record.grader_version}, now "
                f"{GRADER_VERSION}. Regrade it with `eval regrade` or use a new results file."
            )
        current = hashes.get((record.suite, record.case_id))
        if current is None:
            raise ResultsError(
                f"case {record.suite}/{record.case_id} is in the results but not in the case "
                "files. Use a new results file."
            )
        if current != record.case_hash:
            raise ResultsError(
                f"case {record.suite}/{record.case_id} or its prompt changed since it was run. "
                "Use a new results file."
            )
        done.add(record.key)
    return done


def _run_model(
    config: ModelConfig,
    pending: Sequence[tuple[int, SuiteCases, Case]],
    *,
    hashes: dict[tuple[str, str], str],
    writer: ResultsWriter,
    connect: Callable[[ModelConfig], EvalHost],
    max_retries: int,
    accept_code_fence: bool,
    progress: Callable[[str], None],
) -> None:
    host = connect(config)
    settings = settings_of(config, accept_code_fence=accept_code_fence)
    try:
        version = host.server_version()
        for model in host.loaded():  # only one model on the GPU at a time
            host.unload(model.name)
        info = host.describe()
    except AdapterError as exc:
        raise RunAbortedError(f"cannot prepare {config.name}: {exc}") from exc
    skipped = _skip_reason(config, info)
    load_ms = 0.0
    if not skipped:
        try:
            load_ms = host.chat(WARM_UP, []).duration_ms
        except AdapterError as exc:
            skipped = f"failed to load: {exc}"
    resident = next(
        (m for m in _loaded_or_empty(host) if m.name == config.name), LoadedModel(config.name, 0, 0)
    )
    writer.write(
        ModelRecord(
            model=config.name,
            settings=settings,
            ollama_version=version,
            family=info.family,
            parameter_size=info.parameter_size,
            quantization=info.quantization,
            license=info.license,
            capabilities=list(info.capabilities),
            disk_bytes=info.disk_bytes,
            loaded_bytes=resident.size_bytes,
            vram_bytes=resident.vram_bytes,
            load_ms=round(load_ms, 1),
            skipped=skipped,
            timestamp=now_iso(),
        )
    )
    if skipped:
        progress(f"{config.name}: skipped, {skipped}")
        return
    gpu = "fully on GPU" if resident.fully_on_gpu else "NOT fully on GPU"
    progress(f"{config.name}: loaded in {load_ms / 1000:.1f}s, {gpu}, {len(pending)} attempts")
    try:
        for index, (run, cases, case) in enumerate(pending, start=1):
            result = run_attempt(
                host,
                case,
                cases.context,
                max_retries=max_retries,
                accept_code_fence=accept_code_fence,
            )
            if result.error_kind is ErrorKind.TRANSPORT and not _reachable(host):
                raise RunAbortedError(
                    f"lost the model host during {cases.suite.value}/{case.id}; rerun to resume"
                )
            passed = result.outcome is Outcome.PASS
            writer.write(
                AttemptRecord(
                    model=config.name,
                    settings=settings,
                    suite=cases.suite.value,
                    case_id=case.id,
                    case_hash=hashes[(cases.suite.value, case.id)],
                    run=run,
                    outcome=result.outcome,
                    error_kind=result.error_kind,
                    reasons=[r.as_dict() for r in result.reasons],
                    latency_ms=result.latency_ms,
                    model_calls=result.model_calls,
                    retries=result.retries,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    output=result.output,
                    input=None
                    if passed
                    else {"messages": result.messages, "tools": list(result.tools)},
                    timestamp=now_iso(),
                    grader_version=GRADER_VERSION,
                )
            )
            status = result.outcome.value
            if result.error_kind:
                status += f" ({result.error_kind.value})"
            progress(
                f"{config.name} [{index}/{len(pending)}] run {run} "
                f"{cases.suite.value}/{case.id}: {status} in {result.latency_ms / 1000:.1f}s"
            )
    finally:
        with contextlib.suppress(AdapterError):
            host.unload()


def _skip_reason(config: ModelConfig, info: ModelInfo) -> str:
    if "tools" not in info.capabilities:
        return "Ollama does not list tool calling for this model"
    if config.think and "thinking" not in info.capabilities:
        return "think is on but Ollama does not list thinking for this model"
    return ""


def _loaded_or_empty(host: EvalHost) -> tuple[LoadedModel, ...]:
    try:
        return host.loaded()
    except AdapterError:
        return ()


def _reachable(host: EvalHost) -> bool:
    try:
        host.server_version()
    except AdapterError:
        return False
    return True
