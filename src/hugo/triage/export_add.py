"""`hugo mail export --add`: grow the labelling set with mail the newest-first export misses.

The first export takes the newest inbox and spam mail. That leaves out the mail that matters
most to measure: mail from people the owner writes to, first emails from new senders, archived
mail, and older mail. `--add` picks those from headers and signals only, never from what a
model thinks they are, and appends them to `emails.csv` and `emails.jsonl`:

- Existing rows are never rewritten. The one change to them is a `source` column, added once
  with the value `recent`, if the file does not have it yet. Labels never change.
- Both files are copied to a backup first, and both stay readable by their owner only.
- An email already in the set is skipped, by id and by Message-ID, so the same mail found in
  another folder is not added twice. So is an email in the held-out test set
  (`held_out_dir`), so the dev set never takes in mail it must not be tuned on.

Reading is read-only, as for the first export: EXAMINE and BODY.PEEK only.
"""

import csv
import io
import json
import os
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.parser import BytesParser
from email.policy import default
from email.utils import getaddresses
from pathlib import Path
from typing import IO, Any

from hugo.brain.store import Actor, Brain, LogKind
from hugo.mail.imap import Mailboxes, MailClient, MailError
from hugo.mail.message import MailMessage, parse_message
from hugo.triage.export import (
    ARCHIVE,
    CSV_NAME,
    CSV_SNIPPET_CHARS,
    FIRST_CONTACT,
    INPUTS_NAME,
    OLDER_INBOX,
    RECENT,
    SENT_CONTACT,
    ExportError,
)
from hugo.triage.pipeline import sender_histories
from hugo.triage.signals import Signals, model_input, signals_for, signals_record

PER_SENDER = 2  # at most this many emails from one person the owner wrote to


@dataclass(frozen=True)
class Quotas:
    sent_contact: int = 20
    first_contact: int = 15
    archive: int = 15
    older_inbox: int = 10
    scan: int = 200  # how many messages to read from each folder to choose from

    def check(self) -> None:
        if min(self.sent_contact, self.first_contact, self.archive, self.older_inbox) < 0:
            raise ExportError("the number of emails to add must be 0 or more")
        if self.scan < 1:
            raise ExportError("--scan must be 1 or more")


@dataclass(frozen=True)
class AddResult:
    csv_path: Path
    inputs_path: Path
    added: dict[str, int]  # per source
    wanted: dict[str, int]
    skipped_known: int  # candidates already in the set, by id or Message-ID
    backups: tuple[Path, Path] | None  # None when nothing was added and nothing written
    notes: tuple[str, ...]  # why a source came up short


@dataclass
class _Candidate:
    folder: str
    uidvalidity: int
    uid: int
    message: MailMessage
    recipients: tuple[str, ...]  # To and Cc addresses, lowercase
    signals: Signals | None = None

    @property
    def id(self) -> str:
        return f"yahoo:{self.folder}:{self.uidvalidity}:{self.uid}"


@dataclass
class _Picker:
    known_ids: frozenset[str]  # in the set before this run
    known_message_ids: frozenset[str]
    skipped: set[str] = field(default_factory=set)  # ids already in the set, each once
    picked: list[tuple[str, _Candidate]] = field(default_factory=list)
    _picked_ids: set[str] = field(default_factory=set)
    _picked_message_ids: set[str] = field(default_factory=set)

    def take(self, source: str, candidate: _Candidate) -> bool:
        """Pick `candidate` for `source`, unless it is in the set or was picked already."""
        message_id = candidate.message.message_id.strip()
        if candidate.id in self.known_ids or (message_id and message_id in self.known_message_ids):
            self.skipped.add(candidate.id)
            return False
        if candidate.id in self._picked_ids or (
            message_id and message_id in self._picked_message_ids
        ):
            return False
        self._picked_ids.add(candidate.id)
        if message_id:
            self._picked_message_ids.add(message_id)
        self.picked.append((source, candidate))
        return True


def add_to_export(
    brain: Brain,
    mail: MailClient,
    out_dir: Path,
    *,
    quotas: Quotas,
    history_days: int,
    held_out_dir: Path | None = None,
) -> AddResult:
    quotas.check()
    if mail.live:
        raise ExportError("an export only reads: open the mail client for a dry run")
    csv_path, inputs_path = out_dir / CSV_NAME, out_dir / INPUTS_NAME
    if not csv_path.exists() or not inputs_path.exists():
        raise ExportError(f"there is no export in {out_dir} to add to: run `hugo mail export`")
    csv_bytes, inputs_bytes = csv_path.read_bytes(), inputs_path.read_bytes()
    header, rows = read_csv(csv_bytes, csv_path)
    records = read_inputs(inputs_bytes, inputs_path)
    known_ids = {row[0] for row in rows} | {str(r.get("id")) for r in records}
    held_out = _held_out(held_out_dir)
    known_ids |= {str(r.get("id")) for r in held_out}
    notes: list[str] = []
    wanted = {
        SENT_CONTACT: quotas.sent_contact,
        FIRST_CONTACT: quotas.first_contact,
        ARCHIVE: quotas.archive,
        OLDER_INBOX: quotas.older_inbox,
    }

    with brain.run("mail-export-add", dry_run=True) as run:
        known_message_ids = {
            str(r["message_id"])
            for r in [*records, *held_out]
            if isinstance(r.get("message_id"), str)
        }
        known_message_ids |= message_ids_of(mail, [r for r in records if "message_id" not in r])
        known_message_ids.discard("")

        pool = _gather(mail, quotas=quotas, known_ids=known_ids, notes=notes)
        max_age = timedelta(days=history_days)
        picker = _Picker(frozenset(known_ids), frozenset(known_message_ids))
        _pick_sent_contacts(picker, pool.recipients, pool.received_from, quotas.sent_contact)
        # Sender histories cost three searches each, so only the mail that needs one gets one:
        # first-contact candidates, which headers alone cannot tell, and then every pick.
        maybe_first = [c for c in _newest(pool.older + pool.archived) if _not_a_list(c.message)]
        _add_signals(brain, mail, pool.boxes, maybe_first, max_age=max_age)
        _pick(picker, FIRST_CONTACT, maybe_first, quotas.first_contact, _first)
        _pick(picker, ARCHIVE, pool.archived, quotas.archive, lambda _: True)
        _pick(picker, OLDER_INBOX, pool.older, quotas.older_inbox, lambda _: True)
        _add_signals(brain, mail, pool.boxes, [c for _, c in picker.picked], max_age=max_age)
        unknown = sum(1 for _, c in picker.picked if c.signals and not _history_known(c.signals))
        if unknown:
            notes.append(f"{unknown} new emails have a sender history that could not be read")
        added = dict.fromkeys(wanted, 0)
        for source, _ in picker.picked:
            added[source] += 1
        for source, count in added.items():
            if count < wanted[source]:
                notes.append(f"{source}: found {count} of {wanted[source]}")

        if csv_path.read_bytes() != csv_bytes or inputs_path.read_bytes() != inputs_bytes:
            raise ExportError(f"{out_dir} changed while reading the mail; nothing was added")
        if not picker.picked:
            notes.append("nothing new was found, so the files were left as they were")
            backups = None
        else:
            backups = _backup(csv_path, inputs_path)
            _write(
                csv_path,
                inputs_path,
                header=header,
                rows=rows,
                inputs_bytes=inputs_bytes,
                picked=picker.picked,
                archive_name=pool.boxes.archive.name if pool.boxes.archive else None,
            )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            data={f"added_{source}": count for source, count in added.items()}
            | {"skipped_known": len(picker.skipped)},
        )
    return AddResult(
        csv_path, inputs_path, added, wanted, len(picker.skipped), backups, tuple(notes)
    )


@dataclass(frozen=True)
class _Pool:
    recipients: list[str]  # people the owner has written to, newest first
    received_from: dict[str, list[_Candidate]]  # their mail in the inbox and the Archive
    older: list[_Candidate]  # inbox mail from before the set, newest first
    archived: list[_Candidate]  # the Archive folder, newest first
    boxes: Mailboxes


def _gather(mail: MailClient, *, quotas: Quotas, known_ids: set[str], notes: list[str]) -> _Pool:
    """Every candidate, read once. Signals come later, only for the ones that need them."""
    boxes = mail.mailboxes()
    # Mail from people the owner has written to, newest correspondents first.
    owner_addresses: set[str] = set()
    recipients: list[str] = []
    if boxes.sent is None:
        notes.append("no Sent folder was found, so no sent_contact emails")
    else:
        # With no sent_contact emails wanted, a few sent emails still give the owner's address.
        sent = _fetch(mail, boxes.sent.name, quotas.scan if quotas.sent_contact else 20)
        owner_addresses = {c.message.sender_address for c in sent if c.message.sender_address}
        recipients = [
            address
            for address in dict.fromkeys(a for c in sent for a in c.recipients)
            if address not in owner_addresses
        ]
    received_from: dict[str, list[_Candidate]] = {}
    folders = [boxes.inbox.name] + ([boxes.archive.name] if boxes.archive else [])
    for folder in folders if quotas.sent_contact else []:
        hits = mail.search_each(folder, "FROM", recipients)
        uids = {uid for found in hits.values() for uid in (found or [])[: PER_SENDER + 2]}
        for candidate in _fetch_uids(mail, folder, sorted(uids, reverse=True)):
            received_from.setdefault(candidate.message.sender_address, []).append(candidate)

    # The inbox before the first export, and the Archive folder.
    inbox_uidvalidity = mail.open(boxes.inbox.name)
    oldest = _oldest_known_uid(known_ids, boxes.inbox.name, inbox_uidvalidity)
    older = _fetch(mail, boxes.inbox.name, quotas.scan, below=oldest)
    if oldest is None:
        notes.append("no inbox email of this folder version is in the set yet")
    archived = _fetch(mail, boxes.archive.name, quotas.scan) if boxes.archive else []
    if boxes.archive is None:
        notes.append("no Archive folder was found, so no archive emails")

    # Mail the owner sent to themselves is not theirs to label.
    older = [c for c in older if c.message.sender_address not in owner_addresses]
    archived = [c for c in archived if c.message.sender_address not in owner_addresses]
    return _Pool(recipients, received_from, older, archived, boxes)


def _add_signals(
    brain: Brain,
    mail: MailClient,
    boxes: Mailboxes,
    candidates: Sequence[_Candidate],
    *,
    max_age: timedelta,
) -> None:
    missing = [c for c in candidates if c.signals is None]
    histories = sender_histories(brain, mail, boxes, [c.message for c in missing], max_age=max_age)
    for candidate in missing:
        history = histories.get(candidate.message.sender_address)
        candidate.signals = signals_for(candidate.message, history, in_spam=False)


def _history_known(signals: Signals) -> bool:
    return signals.owner_wrote_to is not None and signals.received_before is not None


def _not_a_list(message: MailMessage) -> bool:
    """Headers say it was written to the owner, not sent to a list or by a machine."""
    return not message.bulk and not message.automatic_sender and not message.auto_submitted


def _first(candidate: _Candidate) -> bool:
    """A first email from a new sender, sent to the owner rather than to a list."""
    message, signals = candidate.message, candidate.signals
    return (
        signals is not None
        and signals.owner_wrote_to == 0
        and signals.received_before == 0
        and _not_a_list(message)
    )


def _pick_sent_contacts(
    picker: _Picker,
    recipients: Sequence[str],
    received_from: dict[str, list[_Candidate]],
    quota: int,
) -> None:
    """One email from each person in turn, newest correspondents first, then a second each."""
    queues = {a: _newest(received_from.get(a, [])) for a in recipients}
    taken = 0
    for _ in range(PER_SENDER):
        for address in recipients:
            queue = queues[address]
            while queue and taken < quota:
                if picker.take(SENT_CONTACT, queue.pop(0)):
                    taken += 1
                    break


def _pick(
    picker: _Picker,
    source: str,
    candidates: Iterable[_Candidate],
    quota: int,
    wanted: Callable[[_Candidate], bool],
) -> None:
    taken = 0
    for candidate in candidates:
        if taken >= quota:
            return
        if wanted(candidate) and picker.take(source, candidate):
            taken += 1


def _newest(candidates: Iterable[_Candidate]) -> list[_Candidate]:
    """Newest first by the Date header, with undated mail last."""
    return sorted(candidates, key=lambda c: c.message.date or "", reverse=True)


def _fetch(
    mail: MailClient, folder: str, limit: int, *, below: int | None = None
) -> list[_Candidate]:
    mail.open(folder)
    return _fetch_uids(mail, folder, mail.recent_uids(limit, below=below))


def _fetch_uids(mail: MailClient, folder: str, uids: Sequence[int]) -> list[_Candidate]:
    uidvalidity = mail.open(folder)
    found = []
    for item in mail.fetch(list(uids)):
        message = parse_message(item.raw)
        found.append(_Candidate(folder, uidvalidity, item.uid, message, _recipients(item.raw)))
    return found


def _recipients(raw: bytes) -> tuple[str, ...]:
    headers = BytesParser(policy=default).parsebytes(raw, headersonly=True)
    values = [str(v) for name in ("To", "Cc") for v in headers.get_all(name, [])]
    addresses = (address.strip().lower() for _, address in getaddresses(values))
    return tuple(dict.fromkeys(a for a in addresses if "@" in a))


def parse_id(item_id: str) -> tuple[str, int, int] | None:
    """The folder, UIDVALIDITY and UID of an id like `yahoo:INBOX:1717:105`."""
    parts = item_id.split(":")
    if len(parts) < 4 or parts[0] != "yahoo" or not parts[-1].isdigit() or not parts[-2].isdigit():
        return None
    return ":".join(parts[1:-2]), int(parts[-2]), int(parts[-1])


def message_ids_of(mail: MailClient, records: Sequence[dict[str, object]]) -> set[str]:
    """The Message-IDs of set emails exported before ids were recorded, read from the server.

    An email whose folder has changed its UIDVALIDITY since cannot be found, and is skipped:
    its id can no longer match a new one either.
    """
    by_folder: dict[str, tuple[int, list[int]]] = {}
    for record in records:
        parsed = parse_id(str(record.get("id") or ""))
        if parsed is None:
            continue
        folder, uidvalidity, uid = parsed
        by_folder.setdefault(folder, (uidvalidity, []))[1].append(uid)
    found: set[str] = set()
    for folder, (uidvalidity, uids) in by_folder.items():
        try:
            if mail.open(folder) != uidvalidity:
                continue
        except MailError:
            continue
        found |= {parse_message(item.raw).message_id.strip() for item in mail.fetch(uids)}
    return found


def _oldest_known_uid(known_ids: Iterable[str], folder: str, uidvalidity: int) -> int | None:
    uids = [
        parsed[2]
        for parsed in map(parse_id, known_ids)
        if parsed is not None and parsed[:2] == (folder, uidvalidity)
    ]
    return min(uids) if uids else None


def _held_out(held_out_dir: Path | None) -> list[dict[str, object]]:
    """The held-out test set's records, which the dev set must never take in."""
    if held_out_dir is None:
        return []
    path = held_out_dir / INPUTS_NAME
    return read_inputs(path.read_bytes(), path) if path.exists() else []


def read_csv(data: bytes, path: Path) -> tuple[list[str], list[list[str]]]:
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    if not rows or "id" not in rows[0] or "label" not in rows[0]:
        raise ExportError(f"{path} needs an id and a label column")
    header, body = rows[0], rows[1:]
    if header[0] != "id" or any(len(row) != len(header) for row in body):
        raise ExportError(f"{path} is not the shape `hugo mail export` writes; fix it first")
    if data.startswith(b"\xef\xbb\xbf"):
        raise ExportError(f"{path} starts with a byte order mark; save it as plain UTF-8")
    return header, body


def read_inputs(data: bytes, path: Path) -> list[dict[str, object]]:
    records = []
    for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            raise ExportError(f"{path.name} line {number} is not JSON") from None
        if not isinstance(record, dict):
            raise ExportError(f"{path.name} line {number} is not a JSON object")
        records.append(record)
    return records


def _backup(csv_path: Path, inputs_path: Path) -> tuple[Path, Path]:
    """Copies of both files, owner-only, before anything is written."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    attempt = 1
    while any(
        p.with_name(f"{p.name}.bak-{stamp}-add{attempt}").exists() for p in (csv_path, inputs_path)
    ):
        attempt += 1
    copies = []
    for path in (csv_path, inputs_path):
        copy = path.with_name(f"{path.name}.bak-{stamp}-add{attempt}")
        with path.open("rb") as source, _private(copy, "wb", exclusive=True) as target:
            shutil.copyfileobj(source, target)
        copies.append(copy)
    return copies[0], copies[1]


def _write(
    csv_path: Path,
    inputs_path: Path,
    *,
    header: list[str],
    rows: list[list[str]],
    inputs_bytes: bytes,
    picked: Sequence[tuple[str, _Candidate]],
    archive_name: str | None,
) -> None:
    """Old rows as they were, plus a `source` column if missing, then the new rows.

    The CSV goes through a temporary file and a rename, so a failure leaves the old one whole.
    The model inputs are only appended to.
    """
    if "source" not in header:
        header, rows = [*header, "source"], [[*row, RECENT] for row in rows]
    table = io.StringIO(newline="")
    writer = csv.writer(table)
    writer.writerow(header)
    writer.writerows(rows)
    lines: list[str] = []
    for source, candidate in picked:
        message, signals = candidate.message, candidate.signals
        assert signals is not None
        payload = model_input(message, signals)
        values = {
            "id": candidate.id,
            "found_in": "archive" if candidate.folder == archive_name else "inbox",
            "date": message.date,
            "from": payload["from"],
            "subject": payload["subject"],
            "snippet": payload["snippet"][:CSV_SNIPPET_CHARS],
            "label": "",
            "source": source,
        }
        writer.writerow([values.get(column, "") for column in header])
        record = {
            "id": candidate.id,
            "in_spam": False,
            "sender": message.sender_address,
            "signals": signals_record(signals),
            "input": payload,
            "source": source,
            "message_id": message.message_id.strip(),
        }
        lines.append(json.dumps(record, ensure_ascii=False) + "\n")
    temporary = csv_path.with_name(f".{csv_path.name}.tmp")
    with _private(temporary, "w", exclusive=False) as stream:
        stream.write(table.getvalue())
    os.replace(temporary, csv_path)
    prefix = "" if not inputs_bytes or inputs_bytes.endswith(b"\n") else "\n"
    with _private(inputs_path, "a", exclusive=False) as stream:
        stream.write(prefix + "".join(lines))
    for path in (csv_path, inputs_path):
        os.chmod(path, 0o600)


def _private(path: Path, mode: str, *, exclusive: bool) -> IO[Any]:
    flags = os.O_WRONLY | os.O_CREAT
    flags |= os.O_EXCL if exclusive else 0
    flags |= os.O_APPEND if mode == "a" else (os.O_TRUNC if not exclusive else 0)
    descriptor = os.open(path, flags, 0o600)
    if "b" in mode:
        return os.fdopen(descriptor, mode)
    return os.fdopen(descriptor, mode, encoding="utf-8", newline="")
