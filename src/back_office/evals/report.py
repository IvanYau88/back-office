"""Render one Markdown report from a results file. Deterministic: same file, same report."""

import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from back_office.adapter import is_tool_call_parse_error
from back_office.evals.cases import Suite
from back_office.evals.events import Event, attempt_span
from back_office.evals.regrade import RegradeRecord, RegradeStatus
from back_office.evals.results import AttemptRecord, ModelRecord, Record
from back_office.evals.stats import (
    PairedComparison,
    paired_bootstrap,
    pass_hat_k,
    percentile,
    wilson_interval,
)
from back_office.evals.suites import ErrorKind, Outcome
from back_office.subagent import FenceUse, check_fence

RAW_FAILURES_PER_MODEL = 5
ALL = "all"

SUITE_TITLES = {
    Suite.TOOL_CALLING.value: "Tool calling",
    Suite.EMAIL_CLASSIFICATION.value: "Email classification",
    Suite.GROUNDED_SUMMARY.value: "Grounded summary",
    ALL: "All suites",
}


@dataclass(frozen=True)
class Row:
    """The numbers for one model on one suite (or on all suites)."""

    cases: int
    runs_min: int
    runs_max: int
    attempts: int
    passes: int
    wrong: int
    errors: Counter[str]
    low: float
    high: float
    pass_k: float | None
    p50_ms: float | None
    p90_ms: float | None
    retries: int

    @property
    def rate(self) -> float:
        return self.passes / self.attempts


def summarize(attempts: Sequence[AttemptRecord]) -> Row:
    """Pass rate is passes over all attempts: an error is never a pass.

    Latency percentiles cover attempts that produced a gradable answer (pass or wrong), so a
    timeout does not pose as a slow answer. Errors are counted on their own.
    """
    runs = by_case(attempts)
    counts = [len(v) for v in runs.values()]
    passes = sum(a.outcome is Outcome.PASS for a in attempts)
    low, high = wilson_interval(passes, len(attempts))
    latencies = [a.latency_ms for a in attempts if a.outcome is not Outcome.ERROR]
    return Row(
        cases=len(runs),
        runs_min=min(counts),
        runs_max=max(counts),
        attempts=len(attempts),
        passes=passes,
        wrong=sum(a.outcome is Outcome.FAIL for a in attempts),
        errors=Counter(a.error_kind.value for a in attempts if a.error_kind is not None),
        low=low,
        high=high,
        pass_k=pass_hat_k(runs, max(counts)),
        p50_ms=percentile(latencies, 50) if latencies else None,
        p90_ms=percentile(latencies, 90) if latencies else None,
        retries=sum(a.retries for a in attempts),
    )


def by_case(attempts: Sequence[AttemptRecord]) -> dict[str, list[bool]]:
    """Pass or not per run, keyed by suite/case, in run order."""
    runs: dict[str, list[tuple[int, bool]]] = defaultdict(list)
    for a in attempts:
        runs[f"{a.suite}/{a.case_id}"].append((a.run, a.outcome is Outcome.PASS))
    return {case: [ok for _, ok in sorted(items)] for case, items in runs.items()}


def latest_attempts(records: Sequence[Record]) -> list[AttemptRecord]:
    """One attempt per (model, suite, case, run); a later line replaces an earlier one."""
    latest: dict[tuple[str, str, str, int], AttemptRecord] = {}
    for record in records:
        if isinstance(record, AttemptRecord):
            latest[record.key] = record
    return list(latest.values())


def latest_models(records: Sequence[Record]) -> dict[str, ModelRecord]:
    """The last record per model, preferring one where the model actually loaded."""
    models: dict[str, ModelRecord] = {}
    for record in records:
        if isinstance(record, ModelRecord):
            current = models.get(record.model)
            if current is None or not record.skipped or current.skipped:
                models[record.model] = record
    return models


def render(
    records: Sequence[Record],
    *,
    source_name: str,
    notes: str = "",
    events: Sequence[Event] = (),
    compare: Sequence[tuple[str, str]] = (),
    regrades: Sequence[RegradeRecord] = (),
) -> str:
    """Render the report. The top two models are always paired; `compare` adds more pairs.

    `regrades` adds a table that shows the recorded and the regraded summary verdicts side by
    side. The recorded verdicts stay the ones in every other table.
    """
    attempts = latest_attempts(records)
    models = latest_models(records)
    order = list(dict.fromkeys([*models, *(a.model for a in attempts)]))
    suites = [s.value for s in Suite if any(a.suite == s.value for a in attempts)]
    grouped: dict[tuple[str, str], list[AttemptRecord]] = defaultdict(list)
    for a in attempts:
        grouped[(a.model, a.suite)].append(a)
        grouped[(a.model, ALL)].append(a)
    evaluated = [m for m in order if grouped.get((m, ALL))]

    out: list[str] = ["# Model eval report", ""]
    out.append(f"Rendered by `back-office eval report` from `{source_name}`.")
    out.append("Regenerate it from the same file to get the same report.")
    out.append("")
    if notes.strip():
        out += [notes.strip(), ""]
    out += _setup(records, attempts, suites, grouped, evaluated)
    out += _models(order, models)
    for suite in [*suites, ALL]:
        out += _suite_table(suite, evaluated, grouped)
    out += _grader_versions(regrades, evaluated, grouped)
    out += _events(events, evaluated, attempts)
    out += _comparison(evaluated, grouped, suites, None)
    for pair in compare:
        out += _comparison(evaluated, grouped, suites, pair)
    out += _per_case(suites, evaluated, attempts)
    out += _reasons(evaluated, attempts)
    out += _fences(evaluated, attempts)
    out += _raw_failures(evaluated, attempts, suites)
    return "\n".join(out).rstrip() + "\n"


# --- sections -------------------------------------------------------------------------------


def _setup(
    records: Sequence[Record],
    attempts: Sequence[AttemptRecord],
    suites: Sequence[str],
    grouped: dict[tuple[str, str], list[AttemptRecord]],
    evaluated: Sequence[str],
) -> list[str]:
    out = ["## Setup", ""]
    if not attempts:
        return [*out, "The results file has no attempts yet.", ""]
    stamps = sorted(r.timestamp for r in records)
    versions = sorted({r.ollama_version for r in records if isinstance(r, ModelRecord)})
    out.append(f"- Recorded from {stamps[0][:16]} to {stamps[-1][:16]} UTC.")
    if versions:
        out.append(f"- Ollama version: {', '.join(versions)}.")
    for suite in suites:
        cases = {a.case_id for a in attempts if a.suite == suite}
        out.append(f"- {SUITE_TITLES[suite]}: {len(cases)} cases.")
    runs = sorted({summarize(grouped[(m, ALL)]).runs_max for m in evaluated})
    out.append(f"- Runs per case: {', '.join(map(str, runs))}.")
    fenced = sorted({a.model for a in attempts if a.settings.get("accept_code_fence")})
    strict = sorted({a.model for a in attempts} - set(fenced))
    if not strict:
        out.append(
            "- Output parsing: an answer wrapped in one Markdown code fence is accepted, "
            "as in the subagent loop."
        )
    elif not fenced:
        out.append(
            "- Output parsing: only a bare JSON object is accepted. "
            "The subagent loop accepted only that when these results were recorded, "
            "and now also accepts one Markdown code fence."
        )
    else:
        out.append(
            "- Output parsing: an answer wrapped in one Markdown code fence is accepted for "
            + ", ".join(f"`{m}`" for m in fenced)
            + ", as in the subagent loop, and only a bare JSON object for "
            + ", ".join(f"`{m}`" for m in strict)
            + "."
        )
    out += [
        "- Pass rate counts every attempt; errors count as not passing.",
        "  The interval is a Wilson 95 percent interval over attempts.",
        "  Runs of the same case are correlated, so read it as a lower bound on the uncertainty.",
        "- pass^k is the share of cases that passed all k runs.",
        "- Latency is wall time per attempt, retries included, over attempts that gave a "
        "gradable answer.",
        "- Wrong answers and errors are separate columns.",
        "  An error is a transport failure (Ollama unreachable or refusing the request), "
        "a timeout, output that was still invalid after every retry or that Ollama could not "
        "parse as a tool call, or a prompt over the context window.",
        *_legacy_parse_errors(attempts),
        "",
    ]
    return out


def _legacy_parse_errors(attempts: Sequence[AttemptRecord]) -> list[str]:
    """Older results file tool-call parse errors under transport; say so, they are not network."""
    count = sum(
        a.error_kind is ErrorKind.TRANSPORT
        and any(is_tool_call_parse_error(r.get("detail", "")) for r in a.reasons)
        for a in attempts
    )
    if not count:
        return []
    return [
        f"  {count} of the transport errors are Ollama rejecting tool-call text the model wrote, "
        "not network failures; results recorded before the adapter classed them as invalid "
        "output keep the old label."
    ]


def _models(order: Sequence[str], models: dict[str, ModelRecord]) -> list[str]:
    out = [
        "## Models",
        "",
        "| Model | Params | Quant | Disk | Loaded | Fully on GPU | Load time | License "
        "| think | temperature | num_ctx |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    skipped: list[str] = []
    for name in order:
        m = models.get(name)
        if m is None:
            out.append(f"| `{name}` | | | | | | | | | | |")
            continue
        if m.skipped:
            skipped.append(f"- `{name}` was not evaluated: {m.skipped}.")
        gpu = "yes" if m.fully_on_gpu else ("no" if m.loaded_bytes else "")
        share = f" ({m.vram_bytes / m.loaded_bytes:.0%})" if m.loaded_bytes and gpu == "no" else ""
        out.append(
            f"| `{name}` | {m.parameter_size} | {m.quantization} | {_gb(m.disk_bytes)} "
            f"| {_gb(m.loaded_bytes)} | {gpu}{share} | {m.load_ms / 1000:.1f} s | {m.license} "
            f"| {_on(m.settings.get('think'))} | {m.settings.get('temperature')} "
            f"| {m.settings.get('num_ctx')} |"
        )
    out += [
        "",
        "Sizes are GB (10^9 bytes). Loaded is the memory Ollama reports for the model "
        "with its context, which is what has to fit in VRAM.",
        "",
    ]
    if skipped:
        out += [*skipped, ""]
    return out


def _suite_table(
    suite: str, evaluated: Sequence[str], grouped: dict[tuple[str, str], list[AttemptRecord]]
) -> list[str]:
    out = [
        f"## {SUITE_TITLES[suite]}",
        "",
        "| Model | Cases | Runs | Pass rate (95% CI) | pass^k | Wrong | Transport | Timeout "
        "| Invalid output | Context overflow | Format retries | p50 | p90 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for model in evaluated:
        attempts = grouped.get((model, suite))
        if not attempts:
            continue
        row = summarize(attempts)
        runs = (
            str(row.runs_max)
            if row.runs_min == row.runs_max
            else (f"{row.runs_min}-{row.runs_max}")
        )
        pass_k = "n/a" if row.pass_k is None else f"{row.pass_k:.0%} (k={row.runs_max})"
        out.append(
            f"| `{model}` | {row.cases} | {runs} | {row.rate:.0%} "
            f"({row.low:.0%}-{row.high:.0%}) | {pass_k} | {row.wrong} "
            f"| {row.errors[ErrorKind.TRANSPORT]} | {row.errors[ErrorKind.TIMEOUT]} "
            f"| {row.errors[ErrorKind.INVALID_OUTPUT]} | {row.errors[ErrorKind.CONTEXT_OVERFLOW]} "
            f"| {row.retries} | {_seconds(row.p50_ms)} | {_seconds(row.p90_ms)} |"
        )
    return [*out, ""]


def _grader_versions(
    regrades: Sequence[RegradeRecord],
    evaluated: Sequence[str],
    grouped: dict[tuple[str, str], list[AttemptRecord]],
) -> list[str]:
    """Recorded and regraded pass counts side by side. Empty when there is no regrade file.

    An attempt that was not regraded keeps its recorded outcome in the new column and is counted
    in the last column.
    """
    if not regrades:
        return []
    summary = Suite.GROUNDED_SUMMARY.value
    out = [
        "## Grader versions",
        "",
        "Recorded verdicts are unchanged in every other table.",
        "The regraded column applies the current summary grader to the saved answers, "
        "with no model call.",
        "",
        "| Model | Summary recorded | Summary regraded | All suites recorded "
        "| All suites regraded | Failed to passed | Passed to failed | Not regraded |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for model in evaluated:
        mine = {r.key: r for r in regrades if r.model == model}
        flipped_up = flipped_down = not_regraded = 0
        for a in grouped.get((model, summary), []):
            r = mine.get(a.key)
            if r is None or r.new is None:
                not_regraded += r is not None and r.status != RegradeStatus.ALREADY_CURRENT
                continue
            was, now = r.old.outcome == Outcome.PASS.value, r.new.outcome == Outcome.PASS.value
            flipped_up += now and not was
            flipped_down += was and not now
        every = grouped.get((model, ALL), [])
        old_all = sum(a.outcome is Outcome.PASS for a in every)
        sum_runs = grouped.get((model, summary), [])
        old_sum = sum(a.outcome is Outcome.PASS for a in sum_runs)
        out.append(
            f"| `{model}` | {_score(old_sum, len(sum_runs))} "
            f"| {_score(old_sum + flipped_up - flipped_down, len(sum_runs))} "
            f"| {_score(old_all, len(every))} "
            f"| {_score(old_all + flipped_up - flipped_down, len(every))} "
            f"| {flipped_up} | {flipped_down} | {not_regraded} |"
        )
    return [*out, ""]


def _score(passed: int, total: int) -> str:
    return f"{passed}/{total} ({passed / total:.0%})" if total else "n/a"


def _events(
    events: Sequence[Event], evaluated: Sequence[str], attempts: Sequence[AttemptRecord]
) -> list[str]:
    if not events:
        return []
    out = [
        "## Disturbances during the run",
        "",
        "Known events on the machine while the eval ran, from the events file.",
        "An attempt is flagged when its time span overlaps an event.",
        "Flagged attempts stay in the numbers above, so the effect can be read here.",
        "",
        "| Kind | Window (UTC) | Note | Flagged attempts |",
        "|---|---|---|---|",
    ]
    flagged: dict[tuple[str, str, str, int], AttemptRecord] = {}
    for event in events:
        hits = [a for a in attempts if event.overlaps(a)]
        flagged.update({a.key: a for a in hits})
        out.append(
            f"| {event.kind} | {_stamp(event.start)} to {_stamp(event.end)} "
            f"| {_inline(event.label)} | {len(hits)} |"
        )
    out.append("")
    if not flagged:
        return [*out, "No attempt overlaps any event.", ""]
    out += [
        "| Model | Attempts | Flagged | p50 all | p50 without flagged | p90 all "
        "| p90 without flagged |",
        "|---|---|---|---|---|---|---|",
    ]
    for model in evaluated:
        mine = [a for a in attempts if a.model == model]
        hit = [a for a in mine if a.key in flagged]
        if not hit:
            continue
        everything = [a.latency_ms for a in mine if a.outcome is not Outcome.ERROR]
        clean = [
            a.latency_ms for a in mine if a.outcome is not Outcome.ERROR and a.key not in flagged
        ]
        out.append(
            f"| `{model}` | {len(mine)} | {len(hit)} | {_seconds(percentile(everything, 50))} "
            f"| {_seconds(percentile(clean, 50) if clean else None)} "
            f"| {_seconds(percentile(everything, 90))} "
            f"| {_seconds(percentile(clean, 90) if clean else None)} |"
        )
    out += ["", "Flagged attempts:", ""]
    for a in sorted(flagged.values(), key=lambda a: attempt_span(a)[1]):
        started, finished = attempt_span(a)
        out.append(
            f"- `{a.model}` {a.suite}/{a.case_id} run {a.run}: {a.outcome.value}, "
            f"{a.latency_ms / 1000:.1f} s, {started:%H:%M:%S} to {finished:%H:%M:%S} UTC "
            f"on {finished:%Y-%m-%d}"
        )
    return [*out, ""]


def _stamp(moment: Any) -> str:
    return f"{moment:%Y-%m-%d %H:%M:%S}"


def _comparison(
    evaluated: Sequence[str],
    grouped: dict[tuple[str, str], list[AttemptRecord]],
    suites: Sequence[str],
    compare: tuple[str, str] | None,
) -> list[str]:
    if compare is None:
        out = ["## Paired comparison of the top two models", ""]
        if len(evaluated) < 2:
            return [*out, "Fewer than two models were evaluated.", ""]
        ranked = sorted(evaluated, key=lambda m: -summarize(grouped[(m, ALL)]).rate)
        a, b = ranked[0], ranked[1]
        why = "have the highest pass rates over all suites"
    else:
        out = [f"## Paired comparison: {compare[0]} and {compare[1]}", ""]
        a, b = compare
        missing = [m for m in compare if m not in evaluated]
        if missing:
            raise ValueError(f"cannot compare models without results: {missing}")
        why = "were chosen for this comparison"
    rows: list[str] = []
    verdicts: list[str] = []
    for suite in [*suites, ALL]:
        left, right = grouped.get((a, suite)), grouped.get((b, suite))
        if not left or not right:
            continue
        left_runs, right_runs = by_case(left), by_case(right)
        if not left_runs.keys() & right_runs.keys():
            continue
        result = paired_bootstrap(left_runs, right_runs)
        rows.append(
            f"| {SUITE_TITLES[suite]} | {result.cases} | {result.rate_a:.0%} "
            f"| {result.rate_b:.0%} | {_points(result.difference)} "
            f"| {_points(result.low)} to {_points(result.high)} | {result.a_better} "
            f"| {result.b_better} | {'yes' if result.beyond_noise else 'no'} |"
        )
        verdicts.append(_verdict(SUITE_TITLES[suite], a, b, result))
    if not rows:
        return [*out, f"`{a}` and `{b}` share no cases, so they cannot be paired.", ""]
    out += [
        f"`{a}` (A) and `{b}` (B) {why}.",
        "Each case is compared on its own pass rate over its runs, and cases are resampled "
        "10,000 times (paired bootstrap, fixed seed).",
        "The gap is bigger than the noise when the 95 percent interval of the gap excludes zero.",
        "",
        "| Suite | Cases | A | B | Gap (A - B) | 95% CI of gap | Cases A better "
        "| Cases B better | Bigger than noise |",
        "|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        *verdicts,
        "",
    ]
    return out


def _verdict(title: str, a: str, b: str, result: PairedComparison) -> str:
    if result.beyond_noise:
        leader = a if result.difference > 0 else b
        return (
            f"- {title}: `{leader}` is ahead by {_points(abs(result.difference))[1:]}, "
            "and the gap is bigger than the noise."
        )
    return (
        f"- {title}: the gap of {_points(result.difference)} is within the noise; "
        "these results do not separate the two models."
    )


def _per_case(
    suites: Sequence[str], evaluated: Sequence[str], attempts: Sequence[AttemptRecord]
) -> list[str]:
    out = [
        "## Per case",
        "",
        "Each cell is passes over runs. `e` counts errors among the runs.",
        "",
    ]
    table: dict[tuple[str, str, str], list[AttemptRecord]] = defaultdict(list)
    for a in attempts:
        table[(a.suite, a.case_id, a.model)].append(a)
    for suite in suites:
        cases = sorted({a.case_id for a in attempts if a.suite == suite})
        out += [
            f"### {SUITE_TITLES[suite]}",
            "",
            "| Case | " + " | ".join(f"`{m}`" for m in evaluated) + " |",
            "|---|" + "---|" * len(evaluated),
        ]
        for case in cases:
            cells = []
            for model in evaluated:
                runs = table.get((suite, case, model), [])
                if not runs:
                    cells.append("-")
                    continue
                passes = sum(r.outcome is Outcome.PASS for r in runs)
                errors = sum(r.outcome is Outcome.ERROR for r in runs)
                cells.append(f"{passes}/{len(runs)}" + (f" e{errors}" if errors else ""))
            out.append(f"| {case} | " + " | ".join(cells) + " |")
        out.append("")
    return out


def _reasons(evaluated: Sequence[str], attempts: Sequence[AttemptRecord]) -> list[str]:
    counts: Counter[tuple[str, str, str]] = Counter()
    for a in attempts:
        for code in {r["code"] for r in a.reasons}:
            counts[(a.suite, code, a.model)] += 1
    out = [
        "## Why attempts did not pass",
        "",
        "Attempts per reason code. One attempt can have several reasons.",
        "",
    ]
    keys = sorted({(suite, code) for suite, code, _ in counts})
    if not keys:
        return [*out, "Every attempt passed.", ""]
    out += [
        "| Suite | Reason | " + " | ".join(f"`{m}`" for m in evaluated) + " |",
        "|---|---|" + "---|" * len(evaluated),
    ]
    for suite, code in keys:
        cells = [str(counts[(suite, code, m)]) for m in evaluated]
        out.append(f"| {SUITE_TITLES[suite]} | {code} | " + " | ".join(cells) + " |")
    return [*out, ""]


def pick_failures(
    attempts: Sequence[AttemptRecord], suites: Sequence[str], limit: int
) -> list[AttemptRecord]:
    """Up to `limit` attempts that did not pass, one per case, taking suites in turn."""
    queues: list[list[AttemptRecord]] = []
    for suite in suites:
        seen: set[str] = set()
        queue: list[AttemptRecord] = []
        for a in sorted(attempts, key=lambda a: (a.case_id, a.run)):
            if a.suite == suite and a.outcome is not Outcome.PASS and a.case_id not in seen:
                seen.add(a.case_id)
                queue.append(a)
        queues.append(queue)
    picked: list[AttemptRecord] = []
    while len(picked) < limit and any(queues):
        for queue in queues:
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
    return picked


def _fences(evaluated: Sequence[str], attempts: Sequence[AttemptRecord]) -> list[str]:
    """How often each model wrapped its answer in a code fence, and whether the done check takes it.

    Every attempt is judged by `check_fence`, which calls the done check's own parser, whatever
    rule the run used. Only the last reply of an attempt is recorded, so a fence in an earlier,
    retried reply is not seen.
    """
    replies: Counter[str] = Counter()
    uses: Counter[tuple[str, FenceUse]] = Counter()
    variants: Counter[tuple[str, str]] = Counter()
    for a in attempts:
        content = a.output.get("content", "")
        if not content:
            continue
        replies[a.model] += 1
        check = check_fence(content)
        uses[(a.model, check.use)] += 1
        if check.use is FenceUse.REJECTED:
            variants[(a.model, check.variant)] += 1
    out = [
        "## Code fences in final answers",
        "",
        "Attempts whose last reply was text, by how it uses a Markdown code fence around a "
        "JSON object.",
        "The subagent loop's done check accepts one fence, with or without a lowercase `json` "
        "tag, and nothing else around the object.",
        "Both counts come from calling that check's own parser on the recorded reply, "
        "whichever parsing rule the run used.",
        "Only the last reply of each attempt is recorded, so a fence in an earlier reply that "
        "was retried is not counted.",
        "",
        "| Model | Text replies | Single fence accepted | Fence rejected |",
        "|---|---|---|---|",
    ]
    for m in evaluated:
        out.append(
            f"| `{m}` | {replies[m]} | {uses[(m, FenceUse.ACCEPTED)]} "
            f"| {uses[(m, FenceUse.REJECTED)]} |"
        )
    out.append("")
    if variants:
        out += [
            "Rejected fences by variant:",
            "",
            "| Model | Variant | Attempts |",
            "|---|---|---|",
        ]
        for (m, variant), count in sorted(
            variants.items(), key=lambda kv: (kv[0][0], -kv[1], kv[0][1])
        ):
            out.append(f"| `{m}` | `` {variant} `` | {count} |")
        out.append("")
    else:
        out += ["No model used a fence that the done check rejects.", ""]
    return out


def _raw_failures(
    evaluated: Sequence[str], attempts: Sequence[AttemptRecord], suites: Sequence[str]
) -> list[str]:
    out = [
        "## Raw failures",
        "",
        f"Up to {RAW_FAILURES_PER_MODEL} attempts per model that did not pass, one per case, "
        "with the exact input, the model output, and why it failed.",
        "",
    ]
    for model in evaluated:
        mine = [a for a in attempts if a.model == model]
        picked = pick_failures(mine, suites, RAW_FAILURES_PER_MODEL)
        out += [f"### `{model}`", ""]
        if not picked:
            out += ["No failures.", ""]
            continue
        for number, a in enumerate(picked, start=1):
            kind = f"error ({a.error_kind.value})" if a.error_kind else "wrong answer"
            out += [
                f"#### {number}. {SUITE_TITLES[a.suite]} / {a.case_id}, run {a.run}: {kind}",
                "",
            ]
            out += [f"- `{r['code']}`: {_inline(r['detail'])}" for r in a.reasons]
            out += ["", "<details><summary>Input</summary>", "", _fence(_render_input(a.input))]
            out += ["", "</details>", "", "Output:", "", _fence(_render_output(a.output)), ""]
    return out


# --- formatting -----------------------------------------------------------------------------


def _render_input(data: dict[str, Any] | None) -> str:
    if not data:
        return "(not recorded)"
    parts = []
    if data.get("tools"):
        parts.append(f"[tools offered] {', '.join(data['tools'])}")
    for message in data.get("messages", []):
        header = f"[{message.get('role')}]"
        if message.get("tool_name"):
            header += f" {message['tool_name']}"
        body = message.get("content") or ""
        if message.get("tool_calls"):
            calls = json.dumps(message["tool_calls"], ensure_ascii=False)
            body = f"{body}\ntool_calls: {calls}".strip()
        parts.append(f"{header}\n{body}")
    return "\n\n".join(parts)


def _render_output(output: dict[str, Any]) -> str:
    parts = []
    if output.get("content"):
        parts.append(output["content"])
    if output.get("tool_calls"):
        parts.append("tool_calls: " + json.dumps(output["tool_calls"], ensure_ascii=False))
    return "\n".join(parts) or "(empty)"


def _fence(text: str) -> str:
    fence = "````"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}\n{fence}"


def _inline(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _gb(value: int) -> str:
    return f"{value / 1e9:.1f}" if value else ""


def _seconds(ms: float | None) -> str:
    return "n/a" if ms is None else f"{ms / 1000:.1f} s"


def _points(value: float) -> str:
    return f"{value * 100:+.0f} pts"


def _on(value: Any) -> str:
    return "on" if value else "off"
