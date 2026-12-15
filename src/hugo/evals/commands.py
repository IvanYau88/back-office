"""`hugo eval ...`: run the triage eval, compare runs, and gate a release on the baseline.

Every command takes `--set`: dev (the default), in `data/eval/`, or test, the held-out set in
`data/eval/test/`. Each set has its own runs and baseline, and runs of different sets are never
compared.

The model options override `hugo.toml` for one run only and never change it. A base URL must
still be a loopback address, which `ModelConfig` checks however it is made.
"""

import argparse
import dataclasses
from typing import Any, TextIO

from hugo.brain.mirror import mirror_after_runs
from hugo.brain.store import Brain, OwnerProfile
from hugo.config import DEV_SET, EVAL_SETS, AppConfig, Backend, ConfigError
from hugo.evals.dataset import EvalError, EvalSet, load_eval_set
from hugo.evals.gate import compare, gate
from hugo.evals.report import Display, compare_report, gate_report, run_report
from hugo.evals.run import (
    EmailScored,
    answer_key,
    baseline_run,
    load_run,
    rescore,
    run_eval,
    save_run,
    set_baseline,
)
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import load_boundary_key
from hugo.model.trace import TraceWriter
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME


def add_eval_commands(groups: Any) -> None:
    evals = groups.add_parser(
        "eval", help="score triage against your labels in data/eval/, and the release gate"
    ).add_subparsers(dest="action", required=True)
    run = evals.add_parser("run", help="score every labelled email and save the run")
    run.add_argument("--name", default="", help="a name for this run, such as baseline")
    set_argument(run)
    run.add_argument("--model", help="model name, for this run only")
    run.add_argument("--backend", choices=[b.value for b in Backend], help="for this run only")
    run.add_argument("--base-url", help="model server URL, loopback only, for this run only")
    run.add_argument("--think", choices=("on", "off"), help="default: the skill's setting")
    run.add_argument(
        "--keys",
        type=int,
        default=0,
        help="also rerun each model-decided email under N random boundary keys, for a flip rate",
    )
    run.set_defaults(handler=eval_run)
    comparison = evals.add_parser("compare", help="two runs side by side on the same emails")
    comparison.add_argument("a")
    comparison.add_argument("b")
    set_argument(comparison)
    comparison.set_defaults(handler=eval_compare)
    baseline = evals.add_parser("baseline", help="the approved run").add_subparsers(
        dest="baseline_action", required=True
    )
    chosen = baseline.add_parser("set", help="approve RUN as the baseline the gate compares to")
    chosen.add_argument("run")
    set_argument(chosen)
    chosen.set_defaults(handler=eval_baseline_set)
    check = evals.add_parser("gate", help="pass only if RUN is no worse than the baseline")
    check.add_argument("run")
    set_argument(check)
    check.set_defaults(handler=eval_gate)


def set_argument(parser: Any, what: str = "eval set") -> None:
    parser.add_argument(
        "--set",
        dest="eval_set",
        choices=EVAL_SETS,
        default=DEV_SET,
        help=f"{what}: dev, in data/eval/ (default), or the held-out test set in data/eval/test/",
    )


def eval_run(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    eval_dir = config.paths.eval_set_dir(args.eval_set)
    eval_set = load_eval_set(eval_dir, args.eval_set)
    model_config = _model_config(args, config)
    think = None if args.think is None else args.think == "on"
    brain = Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )
    try:
        profile = brain.owner()
        owner = profile.label
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=profile.display_name)
        model = ModelClient(
            make_backend(model_config),
            max_retries=config.limits.max_retries,
            boundary_key=load_boundary_key(config.paths.boundary_key),
            brain=brain,
            traces=TraceWriter(config.paths.traces_dir),
        )
        print(
            f"scoring {len(eval_set.emails)} labelled emails of the {eval_set.name} set "
            f"({eval_set.skipped} unlabelled skipped) with {model_config.name}",
            file=out,
            flush=True,
        )
        record = run_eval(
            brain,
            model,
            skill,
            eval_set,
            name=args.name,
            think=think,
            keys=args.keys,
            progress=lambda event: print(_progress(event, owner), file=out, flush=True),
        )
    finally:
        brain.close()
    path = save_run(eval_dir, record)
    print("", file=out)
    for line in run_report(record, _display(eval_set), owner):
        print(line, file=out)
    print(f"\nsaved {path}", file=out)
    return 0


def eval_compare(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    eval_dir = config.paths.eval_set_dir(args.eval_set)
    eval_set = load_eval_set(eval_dir, args.eval_set)
    key = answer_key(eval_set)
    a = rescore(load_run(eval_dir, args.a, args.eval_set), key)
    b = rescore(load_run(eval_dir, args.b, args.eval_set), key)
    owner = _owner(config).label
    for line in compare_report(compare(a, b), _display(eval_set), owner):
        print(line, file=out)
    return 0


def eval_baseline_set(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    eval_dir = config.paths.eval_set_dir(args.eval_set)
    record = set_baseline(eval_dir, args.run, args.eval_set)
    m = record["metrics"]
    owner = _owner(config).label
    print(
        f"{args.eval_set} baseline is now {record['id']} {record['name']}: "
        f"{m['correct']}/{m['emails']} right, "
        f"{m['missed_important']} important missed, {m['hidden_from_owner']} hidden from {owner}",
        file=out,
    )
    return 0


def eval_gate(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    eval_dir = config.paths.eval_set_dir(args.eval_set)
    key = answer_key(load_eval_set(eval_dir, args.eval_set))
    baseline = rescore(baseline_run(eval_dir, args.eval_set), key)
    candidate = rescore(load_run(eval_dir, args.run, args.eval_set), key)
    result = gate(baseline, candidate)
    emails = candidate["metrics"]["emails"]
    for line in gate_report(result, emails, candidate["answer_key"], args.eval_set):
        print(line, file=out)
    return 0 if result.passed else 1


def _model_config(args: argparse.Namespace, config: AppConfig) -> Any:
    changes: dict[str, Any] = {}
    if args.model:
        changes["name"] = args.model
    if args.backend:
        changes["backend"] = Backend(args.backend)
    if args.base_url:
        changes["base_url"] = args.base_url
    try:
        return dataclasses.replace(config.model, **changes)
    except ConfigError as exc:
        raise EvalError(f"--base-url: {exc}") from None


def _owner(config: AppConfig) -> OwnerProfile:
    brain = Brain.open(config.paths.state_db)
    try:
        return brain.owner()
    finally:
        brain.close()


def _progress(event: EmailScored, owner: str) -> str:
    result = event.result
    answer = result["label"] or result["status"]
    mark = "ok " if result["label"] == result["expected"] else "XX "
    return (
        f"{event.index:>3}/{event.total} {mark} {owner} {result['expected']:14} Hugo {answer:14} "
        f"{result['decided_by']:5} {result['seconds']:5.1f}s"
    )


def _display(eval_set: EvalSet) -> Display:
    return {e.id: (e.display_from, e.display_subject) for e in eval_set.emails}
