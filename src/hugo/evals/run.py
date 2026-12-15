"""`hugo eval run`: score every labelled email through the production decision path, and save it.

Each email goes through `triage.pipeline.decide_email`, the function `hugo triage` uses: the
retrieval gate, settle-by-code, the model under the same checks, then the planned folder. The
eval only reads `data/eval/`, never the mail server. It runs in its own brain run, named
`eval:<skill>`, and it never counts lesson firings or writes the message ledger, so it does not
change what Hugo learns from.

A saved run, `data/eval/runs/<run id>.json` (owner-only), records what produced it (model,
backend, thinking, skill name, version, and file hash, prompt hash, git commit, the facts and
lessons the gate retrieved) and, per email, ids and decisions only: no sender, subject, or text.
Labels can change after a run is saved, such as when a new label arrives. So `compare` and
the gate never trust a run's saved `expected` labels: `rescore` scores its saved answers again
against the current answer key, the labels in `emails.csv` now. Nothing is re-run and no file
is edited. Each run records the hash of the answer key it was scored with (`answer_key`), and
every comparison prints the key it used.
A run records which named eval set it scored (`set`): dev, in `data/eval/`, or test, in
`data/eval/test/`, each with its own runs and baseline. A run saved before sets existed has no
`set` and counts as dev. A run is only read from its own set's folder, and `check_comparable`
refuses two runs from different sets, so compare and the gate never mix them.
Runs saved in format 1, before the owner became a role, are read with `hugo.legacy`'s names
mapped to today's; the files themselves are history and are never rewritten.

With `keys`, every email the model decided is decided again under that many fresh random
boundary keys, and an email whose answer changes under any of them is a flip. The extra keys
are never saved, and the extra answers never count in the headline metrics.
"""

import hashlib
import json
import os
import secrets
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hugo import legacy
from hugo.brain.store import Actor, Brain, Lesson, LogKind
from hugo.config import DEV_SET
from hugo.evals.dataset import EvalEmail, EvalError, EvalSet, legacy_fingerprints
from hugo.evals.metrics import compute_metrics
from hugo.model.client import ModelClient
from hugo.model.prompt import build_messages
from hugo.secret import Secret
from hugo.skills.loader import Skill
from hugo.triage.pipeline import EmailDecision, decide_email

RUN_FORMAT = 2
READABLE_FORMATS = (1, RUN_FORMAT)
RUNS_DIR = "runs"
BASELINE_NAME = "baseline.json"


@dataclass(frozen=True)
class EmailScored:
    """Progress for one scored email."""

    index: int
    total: int
    email: EvalEmail
    result: Mapping[str, Any]


def run_eval(
    brain: Brain,
    model: ModelClient,
    skill: Skill,
    eval_set: EvalSet,
    *,
    name: str,
    think: bool | None,
    keys: int = 0,
    progress: Callable[[EmailScored], None] | None = None,
    extra_rules: Sequence[Lesson] = (),
) -> dict[str, Any]:
    """Score every email in `eval_set` and return the run, ready to save.

    `extra_rules` are rule lessons applied as if promoted, for `hugo lesson replay`. The run
    records them, and a lesson's firings are never counted here.
    """
    if keys < 0:
        raise EvalError("--keys must be 0 or more")
    info = model.verify_local()
    thinking = skill.thinking if think is None else think
    started_at = _now()
    results: list[dict[str, Any]] = []
    memory: dict[str, set[int]] = {"facts": set(), "rule_lessons": set(), "guidance_lessons": set()}
    flips: list[dict[str, Any]] = []
    with brain.run(f"eval:{skill.name}", dry_run=True) as run:
        started = time.perf_counter()
        for index, email in enumerate(eval_set.emails, 1):
            decided = _decide(brain, model, run, skill, email, think=think, rules=extra_rules)
            result = _result(email, decided)
            results.append(result)
            for kind, ids in result["memory"].items():
                memory[kind].update(ids)
            if progress is not None:
                progress(EmailScored(index, len(eval_set.emails), email, result))
        total_seconds = time.perf_counter() - started
        if keys:
            for email, result in zip(eval_set.emails, results, strict=True):
                if result["model_asked"]:
                    others = [
                        _outcome(
                            _decide(
                                brain,
                                model,
                                run,
                                skill,
                                email,
                                think=think,
                                key=_fresh_key(),
                                rules=extra_rules,
                            )
                        )
                        for _ in range(keys)
                    ]
                    if any(other != _outcome_of(result) for other in others):
                        flips.append(
                            {"id": email.id, "outcome": _outcome_of(result), "others": others}
                        )
        metrics = compute_metrics(results, total_seconds)
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            data={
                "eval_emails": metrics["emails"],
                "eval_correct": metrics["correct"],
                "missed_important": metrics["missed_important"],
                "hidden_from_owner": metrics["hidden_from_owner"],
            },
        )
    record: dict[str, Any] = {
        "format": RUN_FORMAT,
        "id": run.id,
        "name": name,
        "set": eval_set.name,
        "started_at": started_at,
        "finished_at": _now(),
        "model": {
            "backend": str(info.backend),
            "name": info.model,
            "detail": info.detail,
            "base_url": model.backend.config.base_url,
            "thinking": thinking,
        },
        "skill": {
            "name": skill.name,
            "version": skill.version,
            "sha256": hashlib.sha256(skill.path.read_bytes()).hexdigest(),
        },
        "prompt_sha256": prompt_hash(skill),
        "git": git_state(),
        "memory": {kind: sorted(ids) for kind, ids in memory.items()},
        "replayed_lessons": sorted(lesson.id for lesson in extra_rules),
        "dataset": {
            "emails": len(eval_set.emails),
            "skipped": eval_set.skipped,
            "csv_sha256": eval_set.csv_sha256,
            "inputs_sha256": eval_set.inputs_sha256,
        },
        "answer_key": answer_key_sha256(answer_key(eval_set)),
        "emails": results,
        "metrics": metrics,
    }
    if keys:
        model_decided = sum(1 for r in results if r["model_asked"])
        record["flips"] = {
            "keys": keys,
            "emails": model_decided,
            "flipped": flips,
            "rate": len(flips) / model_decided if model_decided else None,
        }
    return record


def _decide(
    brain: Brain,
    model: ModelClient,
    run: Any,
    skill: Skill,
    email: EvalEmail,
    *,
    think: bool | None,
    key: Secret | None = None,
    rules: Sequence[Lesson] = (),
) -> EmailDecision:
    return decide_email(
        brain,
        model,
        run,
        skill=skill,
        sender=email.sender,
        payload=email.payload,
        signals=email.signals,
        item_ref=email.id,
        think=think,
        boundary_key=key,
        extra_rules=rules,
    )


def _fresh_key() -> Secret:
    return Secret(secrets.token_hex(32))


def _outcome(decided: EmailDecision) -> str:
    return decided.label if decided.label is not None else decided.status


def _outcome_of(result: Mapping[str, Any]) -> str:
    return str(result["label"]) if result["label"] is not None else str(result["status"])


def _result(email: EvalEmail, decided: EmailDecision) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    failed_checks = 0
    if decided.model_decision is not None:
        failed_checks = decided.model_decision.failed_checks
        for attempt in decided.model_decision.attempts:
            if attempt.reply is None:
                continue
            reply = attempt.reply
            attempts.append(
                {
                    "prompt_tokens": reply.prompt_tokens,
                    "completion_tokens": reply.completion_tokens,
                    "prompt_ms": round(reply.prompt_ms, 1),
                    "generation_ms": round(reply.generation_ms, 1),
                    "thinking_chars": len(reply.thinking),
                    "passed": not attempt.problems,
                }
            )
    trace = decided.recall.trace() if decided.recall is not None else {}
    return {
        "id": email.id,
        "expected": email.expected,
        "in_spam": email.in_spam,
        "input_sha256": email.input_sha256,
        "label": decided.label,
        "status": decided.status,
        "decided_by": decided.decided_by,
        "model_asked": decided.model_decision is not None,
        "planned_folder": decided.planned_folder,
        "attempts": len(decided.model_decision.attempts) if decided.model_decision else 0,
        "failed_checks": failed_checks,
        "seconds": round(decided.seconds, 3),
        "model_attempts": attempts,
        "memory": {
            "facts": trace.get("facts", []),
            "rule_lessons": sorted({*trace.get("rule_lessons", []), *decided.settled_by_lessons}),
            "guidance_lessons": trace.get("guidance_lessons", []),
        },
    }


def answer_key(eval_set: EvalSet) -> dict[str, str]:
    """The owner's current label for each labelled email, by id."""
    return {email.id: email.expected for email in eval_set.emails}


def answer_key_sha256(key: Mapping[str, str]) -> str:
    text = json.dumps(sorted(key.items()), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rescore(record: Mapping[str, Any], key: Mapping[str, str]) -> dict[str, Any]:
    """`record` scored again from its saved answers against `key`, in memory only.

    Emails the key no longer labels are left out, and every metric is computed again, so two
    runs rescored with one key are compared on the same answers.
    """
    emails = [
        {**email, "expected": key[email["id"]]} for email in record["emails"] if email["id"] in key
    ]
    if not emails:
        raise EvalError(f"run {record['id']} scored none of the emails labelled now")
    metrics = compute_metrics(emails, float(record["metrics"]["total_seconds"]))
    return {**record, "emails": emails, "metrics": metrics, "answer_key": answer_key_sha256(key)}


def prompt_hash(skill: Skill) -> str:
    """A hash of the prompt's fixed parts: the template, the skill text, and its examples.

    The boundary, the memory, and the input change per email, so they are held fixed here.
    """
    messages = build_messages(skill, {}, recall=None, delimiter="0" * 16)
    text = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git_state() -> dict[str, Any]:
    """The commit this code is at, and whether the working tree had changes."""
    here = Path(__file__).resolve().parent
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=here, capture_output=True, text=True, check=True
        ).stdout
    except OSError, subprocess.CalledProcessError:
        return {"commit": None, "dirty": None}
    return {"commit": commit, "dirty": bool(status.strip())}


# --- the run store ---------------------------------------------------------------------------


def save_run(eval_dir: Path, record: Mapping[str, Any]) -> Path:
    """Write `record` to `runs/<id>.json`, readable by its owner only, never over another."""
    runs = eval_dir / RUNS_DIR
    runs.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = runs / f"{record['id']}.json"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        json.dump(record, out, ensure_ascii=False, indent=2)
        out.write("\n")
    return path


def run_set(record: Mapping[str, Any]) -> str:
    """The eval set a run scored. A run saved before sets existed scored dev."""
    return str(record.get("set", DEV_SET))


def load_run(eval_dir: Path, ref: str, set_name: str = DEV_SET) -> dict[str, Any]:
    """A saved run of set `set_name`, by its id or by its name when exactly one run has that
    name. A run that records another set is refused, so a misplaced file cannot mix sets."""
    runs = eval_dir / RUNS_DIR
    by_id = runs / f"{ref}.json"
    if by_id.is_file():
        return _of_set(_read_run(by_id, eval_dir), set_name)
    named = [r for r in all_runs(eval_dir) if r.get("name") == ref]
    if len(named) == 1:
        return _of_set(named[0], set_name)
    if len(named) > 1:
        ids = ", ".join(r["id"] for r in named)
        raise EvalError(f"{len(named)} runs are named {ref!r} ({ids}): use a run id")
    raise EvalError(f"no eval run {ref!r} in {runs}")


def _of_set(record: dict[str, Any], set_name: str) -> dict[str, Any]:
    if run_set(record) != set_name:
        raise EvalError(
            f"run {record['id']} scored the {run_set(record)} set, not the {set_name} set"
        )
    return record


def all_runs(eval_dir: Path) -> list[dict[str, Any]]:
    runs = eval_dir / RUNS_DIR
    if not runs.is_dir():
        return []
    return [_read_run(path, eval_dir) for path in sorted(runs.glob("*.json"))]


def _read_run(path: Path, eval_dir: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvalError(f"cannot read eval run {path.name}: {exc}") from None
    if not isinstance(record, dict) or record.get("format") not in READABLE_FORMATS:
        raise EvalError(f"{path.name} is not an eval run this Hugo can read")
    if record["format"] == 1:
        return upgrade_format_1(record, legacy_fingerprints(eval_dir))
    return record


def upgrade_format_1(
    record: Mapping[str, Any], fingerprints: Mapping[str, tuple[str, str]]
) -> dict[str, Any]:
    """A format 1 run as today's code reads it, in memory only.

    Statuses, outcomes, and metric keys get today's names. An email's input hash becomes
    today's only when it is exactly the old-names hash of the input in `emails.jsonl`
    (`dataset.legacy_fingerprints`), which proves the run saw the same input.
    """

    def value(item: Any) -> Any:
        return legacy.VALUES.get(item, item) if isinstance(item, str) else item

    def keys(mapping: Mapping[str, Any]) -> dict[str, Any]:
        return {legacy.KEYS.get(key, key): item for key, item in mapping.items()}

    emails = []
    for email in record["emails"]:
        old, new = fingerprints.get(email["id"], ("", ""))
        same_input = old and email["input_sha256"] == old
        emails.append(
            {
                **email,
                "status": value(email["status"]),
                "input_sha256": new if same_input else email["input_sha256"],
            }
        )
    metrics = keys(record["metrics"])
    metrics["confusion"] = {
        label: keys(row) for label, row in record["metrics"]["confusion"].items()
    }
    upgraded: dict[str, Any] = {**record, "emails": emails, "metrics": metrics}
    if record.get("flips"):
        upgraded["flips"] = {
            **record["flips"],
            "flipped": [
                {
                    **flip,
                    "outcome": value(flip["outcome"]),
                    "others": [value(other) for other in flip["others"]],
                }
                for flip in record["flips"]["flipped"]
            ],
        }
    return upgraded


def set_baseline(eval_dir: Path, ref: str, set_name: str = DEV_SET) -> dict[str, Any]:
    record = load_run(eval_dir, ref, set_name)
    path = eval_dir / BASELINE_NAME
    tmp = path.with_suffix(".json.tmp")
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        json.dump({"run": record["id"], "set_at": _now()}, out)
        out.write("\n")
    os.replace(tmp, path)
    return record


def baseline_run(eval_dir: Path, set_name: str = DEV_SET) -> dict[str, Any]:
    path = eval_dir / BASELINE_NAME
    try:
        ref = json.loads(path.read_text(encoding="utf-8"))["run"]
    except FileNotFoundError:
        flag = "" if set_name == DEV_SET else f" --set {set_name}"
        raise EvalError(
            f"no baseline yet: approve a run with `hugo eval baseline set RUN{flag}`"
        ) from None
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise EvalError(f"cannot read {path.name}: {exc}") from None
    return load_run(eval_dir, str(ref), set_name)


def check_comparable(a: Mapping[str, Any], b: Mapping[str, Any]) -> None:
    """Refuse two runs unless they scored the same set and emails, with the same labels and
    inputs."""
    if run_set(a) != run_set(b):
        raise EvalError(
            f"runs {a['id']} and {b['id']} scored different eval sets "
            f"({run_set(a)} and {run_set(b)}): compare runs of one set only"
        )
    left = {r["id"]: (r["expected"], r["input_sha256"]) for r in a["emails"]}
    right = {r["id"]: (r["expected"], r["input_sha256"]) for r in b["emails"]}
    problems: list[str] = []
    only_a, only_b = sorted(left.keys() - right.keys()), sorted(right.keys() - left.keys())
    if only_a:
        problems.append(f"{len(only_a)} email(s) only in {a['id']}, such as {only_a[0]}")
    if only_b:
        problems.append(f"{len(only_b)} email(s) only in {b['id']}, such as {only_b[0]}")
    relabelled = sorted(i for i in left.keys() & right.keys() if left[i][0] != right[i][0])
    if relabelled:
        problems.append(f"{len(relabelled)} email(s) labelled differently, such as {relabelled[0]}")
    changed = sorted(i for i in left.keys() & right.keys() if left[i][1] != right[i][1])
    if changed:
        problems.append(
            f"{len(changed)} email(s) with a different model input, such as {changed[0]}"
        )
    if problems:
        raise EvalError(
            f"runs {a['id']} and {b['id']} did not score the same labelled emails: "
            + "; ".join(problems)
        )


def results_by_id(record: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {r["id"]: r for r in record["emails"]}


def ordered_ids(record: Mapping[str, Any]) -> Sequence[str]:
    return [r["id"] for r in record["emails"]]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
