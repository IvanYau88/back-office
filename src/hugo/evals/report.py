"""Plain-text tables for eval runs, comparisons, and the gate. Senders and subjects come from
`emails.csv` at print time, because a saved run holds ids and decisions only. `owner` is how
the tables name whoever labelled the emails: the owner's name, or "the owner"."""

from collections.abc import Mapping
from typing import Any

from hugo.evals.gate import Comparison, GateResult
from hugo.evals.metrics import MUST_REACH_OWNER, LabelScore, is_correct, outcome
from hugo.evals.run import run_set
from hugo.triage.signals import LABELS, UNSURE

type Display = Mapping[str, tuple[str, str]]  # id to (from, subject)

_SHORT = {
    "important": "imp",
    "personal": "pers",
    "receipts_bills": "rcpt",
    "newsletter": "news",
    "notification": "notif",
    "social": "social",
    "promo": "promo",
    "cold_outreach": "cold",
    "spam": "spam",
    UNSURE: "unsure",
    "needs_owner": "needs",
    "model_error": "error",
}


def run_report(record: Mapping[str, Any], display: Display, owner: str) -> list[str]:
    m = record["metrics"]
    model, skill, git = record["model"], record["skill"], record["git"]
    memory = record["memory"]
    lessons = memory["rule_lessons"] + memory["guidance_lessons"]
    commit = (git["commit"] or "unknown")[:7] + (
        " with uncommitted changes" if git["dirty"] else ""
    )
    lines = [
        f"run       {record['id']}  {record['name']}",
        f"eval set  {run_set(record)}",
        f"model     {model['name']} on {model['backend']}, thinking "
        f"{'on' if model['thinking'] else 'off'}",
        f"skill     {skill['name']} v{skill['version']} (file {skill['sha256'][:8]}), "
        f"prompt {record['prompt_sha256'][:8]}, git {commit}, "
        f"answer key {record.get('answer_key', 'not recorded')[:8]}",
        f"memory    facts {_ids(memory['facts'])}, lessons {_ids(lessons)}",
        "",
        f"accuracy          {m['correct']}/{m['emails']} = {_pct(m['accuracy'])}  "
        f"(95% CI {_pct(m['accuracy_low'])} to {_pct(m['accuracy_high'])})",
        f"missed_important  {m['missed_important']} of {m['important']}",
        f"hidden_from_owner {m['hidden_from_owner']} of {m['must_reach_owner']} important or "
        "personal",
        f"decided           {m['decided_by_code']} by code, {m['decided_by_model']} by the model",
        f"failed checks     {m['failed_checks']} before retries",
        f"needs_owner       {m['needs_owner']}",
        f"model errors      {m['model_errors']}",
        f"time              {m['total_seconds']:.1f}s for all emails, "
        f"{m['seconds_per_email']:.2f}s per email",
        f"speed             {_rate(m['output_tokens_per_s'])} output tokens/s, "
        f"{_rate(m['prompt_tokens_per_s'])} prompt tokens/s",
        "",
        *label_table(m["per_label"]),
        "",
        *confusion_table(m["confusion"], owner),
    ]
    flips = record.get("flips")
    if flips:
        rate = "no model decisions" if flips["rate"] is None else _pct(flips["rate"])
        lines += [
            "",
            f"flips under {flips['keys']} extra boundary keys: {len(flips['flipped'])} of "
            f"{flips['emails']} model-decided emails ({rate})",
        ]
        for flip in flips["flipped"]:
            sender, subject = display.get(flip["id"], ("", ""))
            lines.append(
                f"  {flip['outcome']} -> {', '.join(flip['others'])}  {sender[:30]}  {subject[:50]}"
            )
    wrong = [r for r in record["emails"] if r["expected"] in MUST_REACH_OWNER and not is_correct(r)]
    lines += ["", f"important or personal emails Hugo got wrong: {len(wrong)}"]
    for r in wrong:
        sender, subject = display.get(r["id"], ("(not in emails.csv)", ""))
        where = r["planned_folder"] or ("stays in spam" if r["in_spam"] else "stays in inbox")
        lines.append(
            f"  {owner} {r['expected']:9} Hugo {outcome(r):14} {where:22} {sender[:40]}  "
            f"{subject[:60]}"
        )
    return lines


def label_table(per_label: list[Mapping[str, Any]]) -> list[str]:
    lines = [f"{'label':15} {'examples':>8} {'predicted':>9}  {'precision':18} recall"]
    for row in per_label:
        score = LabelScore(**row)
        precision = (
            "none predicted"
            if score.precision is None
            else f"{score.agreed}/{score.predicted} = {_pct(score.precision)}"
        )
        recall = (
            "no examples"
            if score.recall is None
            else f"{score.agreed}/{score.examples} = {_pct(score.recall)}"
        )
        lines.append(
            f"{score.label:15} {score.examples:>8} {score.predicted:>9}  {precision:18} {recall}"
        )
    return lines


def confusion_table(confusion: Mapping[str, Mapping[str, int]], owner: str) -> list[str]:
    columns = [
        c
        for c in (*LABELS, UNSURE, "needs_owner", "model_error")
        if c in LABELS or any(c in row for row in confusion.values())
    ]
    corner = "labels \\ Hugo"
    header = f"{corner:15}" + "".join(f"{_SHORT[c]:>7}" for c in columns) + f"{'total':>7}"
    lines = [f"confusion matrix: rows are {owner}'s labels, columns are Hugo's answers", header]
    for label in LABELS:
        row = confusion.get(label, {})
        cells = "".join(f"{row.get(c, 0) or '.':>7}" for c in columns)
        lines.append(f"{label:15}{cells}{sum(row.values()):>7}")
    return lines


def compare_report(comparison: Comparison, display: Display, owner: str) -> list[str]:
    a, b = comparison.a, comparison.b
    ma, mb = a["metrics"], b["metrics"]
    width = 30

    def row(name: str, left: str, right: str) -> str:
        return f"{name:20} {left:{width}} {right}"

    lines = [
        row("", f"A {a['id']}", f"B {b['id']}"),
        row("name", a["name"], b["name"]),
        row("eval set", run_set(a), run_set(b)),
        row("answer key", a.get("answer_key", "")[:8], b.get("answer_key", "")[:8]),
        row("model", _model(a), _model(b)),
        row("accuracy", _accuracy(ma), _accuracy(mb)),
        row(
            "missed_important",
            f"{ma['missed_important']} of {ma['important']}",
            f"{mb['missed_important']} of {mb['important']}",
        ),
        row(
            "hidden_from_owner",
            f"{ma['hidden_from_owner']} of {ma['must_reach_owner']}",
            f"{mb['hidden_from_owner']} of {mb['must_reach_owner']}",
        ),
        row("failed checks", str(ma["failed_checks"]), str(mb["failed_checks"])),
        row("needs_owner", str(ma["needs_owner"]), str(mb["needs_owner"])),
        row("model errors", str(ma["model_errors"]), str(mb["model_errors"])),
        row(
            "seconds per email",
            f"{ma['seconds_per_email']:.2f}",
            f"{mb['seconds_per_email']:.2f}",
        ),
        row("total seconds", f"{ma['total_seconds']:.1f}", f"{mb['total_seconds']:.1f}"),
        row(
            "output tokens/s",
            _rate(ma["output_tokens_per_s"]),
            _rate(mb["output_tokens_per_s"]),
        ),
        "",
    ]
    p = comparison.paired
    verdict = "beyond noise" if p.beyond_noise else "within noise"
    lines.append(
        f"paired bootstrap on {p.cases} emails: A minus B = {_points(p.difference)} "
        f"(95% CI {_points(p.low)} to {_points(p.high)}), A right where B was wrong on "
        f"{p.a_better}, B right where A was wrong on {p.b_better}: {verdict}"
    )
    lines += ["", f"emails whose answer changed: {len(comparison.changed)}"]
    for changed in comparison.changed:
        sender, subject = display.get(changed.id, ("(not in emails.csv)", ""))
        lines.append(
            f"  {owner} {changed.expected:14} A {changed.a:14} B {changed.b:14} "
            f"{sender[:34]}  {subject[:50]}"
        )
    return lines


def gate_report(result: GateResult, emails: int, key: str, set_name: str) -> list[str]:
    lines = [
        f"gate: {result.candidate_id} against baseline {result.baseline_id}, {emails} emails "
        f"of the {set_name} set, both scored against answer key {key[:8]}"
    ]
    for rule in result.rules:
        lines.append(f"  {'PASS' if rule.passed else 'FAIL'}  {rule.name}: {rule.why}")
    failed = [rule.name for rule in result.rules if not rule.passed]
    lines.append("gate passed" if not failed else "gate failed: " + "; ".join(failed))
    return lines


def _model(record: Mapping[str, Any]) -> str:
    model = record["model"]
    return f"{model['name'][:20]} think {'on' if model['thinking'] else 'off'}"


def _accuracy(m: Mapping[str, Any]) -> str:
    return f"{m['correct']}/{m['emails']} = {_pct(m['accuracy'])}"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _points(value: float) -> str:
    return f"{value * 100:+.1f} points"


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def _ids(ids: list[int]) -> str:
    return ", ".join(map(str, ids)) if ids else "none"
