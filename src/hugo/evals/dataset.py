"""The labelled eval set: the owner's labels in `emails.csv`, joined by id to the exact model
inputs.

`emails.csv` is what the owner edits, often in Excel, which adds a byte-order mark, so it is read as
`utf-8-sig`. A blank label skips that email. Any other label must be one of the triage labels,
in any letter case; anything else is refused with its row id, as is a labelled id that has no
model input. `emails.jsonl` holds, per email, the model input and the signals code decides
with, exactly as `hugo mail export` wrote them, so an eval never needs the mail server.
"""

import csv
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hugo import legacy
from hugo.config import DEV_SET
from hugo.triage.export import CSV_NAME, INPUTS_NAME
from hugo.triage.signals import LABELS, Signals, signals_from_record


class EvalError(Exception):
    """The eval set or a saved run is missing, malformed, or cannot be compared."""


@dataclass(frozen=True)
class EvalEmail:
    id: str
    expected: str  # the owner's label
    in_spam: bool
    sender: str
    signals: Signals
    payload: Mapping[str, Any]  # the model input, exactly as exported
    input_sha256: str  # of the input and signals, so two runs can prove they saw the same
    display_from: str  # for reports only, never saved in a run
    display_subject: str


@dataclass(frozen=True)
class EvalSet:
    emails: tuple[EvalEmail, ...]
    skipped: int  # rows with a blank label
    csv_sha256: str
    inputs_sha256: str
    name: str = DEV_SET  # which named set: dev or test


def load_eval_set(eval_dir: Path, name: str = DEV_SET) -> EvalSet:
    csv_path, inputs_path = eval_dir / CSV_NAME, eval_dir / INPUTS_NAME
    try:
        csv_bytes = csv_path.read_bytes()
        inputs_bytes = inputs_path.read_bytes()
    except OSError as exc:
        raise EvalError(
            f"cannot read {exc.filename}: run `hugo mail export` and label the emails first"
        ) from None
    records = _inputs(inputs_bytes, inputs_path)
    emails: list[EvalEmail] = []
    seen: set[str] = set()
    skipped = 0
    rows = csv.DictReader(csv_bytes.decode("utf-8-sig").splitlines())
    if rows.fieldnames is None or not {"id", "label"} <= set(rows.fieldnames):
        raise EvalError(f"{csv_path} needs an id and a label column")
    for number, row in enumerate(rows, 2):
        item_id = (row.get("id") or "").strip()
        label = (row.get("label") or "").strip().lower()
        if not label:
            skipped += 1
            continue
        where = f"{csv_path.name} row {number} ({item_id or 'no id'})"
        if label not in LABELS:
            raise EvalError(f"{where}: unknown label {label!r}, use one of {', '.join(LABELS)}")
        if item_id in seen:
            raise EvalError(f"{where}: this id is labelled twice")
        seen.add(item_id)
        record = records.get(item_id)
        if record is None:
            raise EvalError(f"{where}: no model input with this id in {inputs_path.name}")
        emails.append(_email(record, label, row, where))
    if not emails:
        raise EvalError(f"{csv_path} has no labelled emails yet")
    return EvalSet(
        emails=tuple(emails),
        skipped=skipped,
        csv_sha256=hashlib.sha256(csv_bytes).hexdigest(),
        inputs_sha256=hashlib.sha256(inputs_bytes).hexdigest(),
        name=name,
    )


def fingerprint(payload: Mapping[str, Any], signals: Mapping[str, Any]) -> str:
    """The hash a run records for one email's input, so two runs can prove they saw the same."""
    text = json.dumps(
        {"input": payload, "signals": signals},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def legacy_fingerprints(eval_dir: Path) -> dict[str, tuple[str, str]]:
    """Per email id, its input hash under the field names of before `hugo.legacy`, and now.

    A run saved before the rename hashed the same input with the old names. The pair lets
    `run.load_run` accept that hash as this input, and only an exact match of it: an input
    that changed in any other way still fails `check_comparable`.
    """
    try:
        records = _inputs((eval_dir / INPUTS_NAME).read_bytes(), eval_dir / INPUTS_NAME)
    except OSError, EvalError:
        return {}
    pairs: dict[str, tuple[str, str]] = {}
    for item_id, record in records.items():
        payload, signals = record.get("input"), record.get("signals")
        if not isinstance(payload, dict) or not isinstance(signals, dict):
            continue
        facts = payload.get("facts")
        old_payload = {**payload, "facts": _old_keys(facts)} if isinstance(facts, dict) else payload
        old = fingerprint(old_payload, _old_keys(signals))
        pairs[item_id] = (old, fingerprint(payload, signals))
    return pairs


def _old_keys(mapping: Mapping[str, Any]) -> dict[str, Any]:
    old_names = {new: old for old, new in legacy.KEYS.items()}
    return {old_names.get(key, key): value for key, value in mapping.items()}


def _inputs(data: bytes, path: Path) -> dict[str, Mapping[str, Any]]:
    records: dict[str, Mapping[str, Any]] = {}
    for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            raise EvalError(f"{path.name} line {number} is not JSON") from None
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise EvalError(f"{path.name} line {number} has no id")
        records[record["id"]] = record
    return records


def _email(record: Mapping[str, Any], label: str, row: Mapping[str, str], where: str) -> EvalEmail:
    if "signals" not in record:
        raise EvalError(
            f"{where}: its model input has no signals, so it was exported by an older Hugo; "
            "copy your labels out, run `hugo mail export --force`, and merge them back by id"
        )
    try:
        signals = signals_from_record(record["signals"])
    except (TypeError, ValueError) as exc:
        raise EvalError(f"{where}: bad signals: {exc}") from None
    payload = record.get("input")
    if not isinstance(payload, dict) or signals.in_spam_folder != record.get("in_spam"):
        raise EvalError(f"{where}: its model input is malformed")
    return EvalEmail(
        id=str(record["id"]),
        expected=label,
        in_spam=signals.in_spam_folder,
        sender=str(record.get("sender") or ""),
        signals=signals,
        payload=payload,
        input_sha256=fingerprint(payload, record["signals"]),
        display_from=row.get("from") or "",
        display_subject=row.get("subject") or "",
    )
