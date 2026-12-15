"""`hugo mail export --set test`: the held-out test set, from mail newer than the dev and test sets.

Skills, prompts, examples and code rules are tuned on the dev set in `data/eval/`, so its score
is optimistic. The test set in `data/eval/test/` is mail Hugo was never tuned on, and nothing in
it may overlap the dev set. A new test set, made with `--force` once the owner has seen how Hugo
does on the old one, must not reuse the old one's mail either. So an email is taken only when, in
its folder:

- the folder's UIDVALIDITY is the one the dev set and any test set recorded, so UIDs still mean
  arrival order;
- its UID is higher than every dev and test email's UID there: it arrived after the newest;
- its Message-ID is not a dev or test email's, which catches an email moved to another folder,
  where it gets a new UID.

A folder the dev set has no email from, or whose UIDVALIDITY changed, cannot prove that, so the
export refuses. So it does when fewer than `minimum` new emails have arrived, before writing
anything, so the owner can decide whether to wait for more mail.

The files have the dev set's layout, plus the empty `topic` column the dev set has. Reading is
read-only, as for every export, and an existing test set is never replaced unless asked.
"""

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from hugo.brain.store import Actor, Brain, LogKind
from hugo.mail.imap import MailClient
from hugo.mail.message import parse_message
from hugo.triage.export import (
    CSV_COLUMNS,
    CSV_NAME,
    INPUTS_NAME,
    ExportError,
    ExportResult,
    Row,
    backup_export,
    write_rows,
)
from hugo.triage.export_add import message_ids_of, parse_id, read_csv, read_inputs
from hugo.triage.pipeline import sender_histories

TEST_COLUMNS = (*CSV_COLUMNS, "topic")


@dataclass(frozen=True)
class KnownMail:
    """What the dev and test sets hold, for telling new mail from it."""

    ids: frozenset[str]
    message_ids: frozenset[str]
    newest: dict[str, tuple[int, int]]  # folder: (UIDVALIDITY, its highest known UID)


class TooFewNewEmails(ExportError):
    """Fewer new emails than the minimum came after the dev and test sets; nothing was written."""

    def __init__(self, inbox: int, spam: int, minimum: int) -> None:
        self.inbox, self.spam, self.minimum = inbox, spam, minimum
        super().__init__(
            f"only {inbox + spam} new emails since the dev and test sets "
            f"({inbox} inbox, {spam} spam), fewer than the minimum of {minimum}: "
            "nothing was written"
        )


def export_held_out(
    brain: Brain,
    mail: MailClient,
    dev_dir: Path,
    out_dir: Path,
    *,
    inbox_count: int,
    spam_count: int,
    minimum: int,
    history_days: int,
    force: bool,
) -> ExportResult:
    if mail.live:
        raise ExportError("an export only reads: open the mail client for a dry run")
    if min(inbox_count, spam_count, minimum) < 0:
        raise ExportError("--inbox, --spam and --min must be 0 or more")
    csv_path, inputs_path = out_dir / CSV_NAME, out_dir / INPUTS_NAME
    if csv_path.exists() and not force:
        raise ExportError(
            f"{csv_path} already exists and may hold your labels: use --force to replace it "
            "(the old file is kept as a backup)"
        )
    with brain.run("mail-export-test", dry_run=True) as run:
        dev = read_known_mail(mail, dev_dir, out_dir)
        boxes = mail.mailboxes()
        batches = [(boxes.inbox.name, inbox_count, False)]
        if spam_count > 0:
            if boxes.junk is None:
                raise ExportError("no spam folder was found, so no spam can be exported")
            batches.append((boxes.junk.name, spam_count, True))
        new: dict[str, tuple[int, list[int]]] = {}
        for folder, _, _ in batches:
            new[folder] = _new_uids(mail, folder, dev)
        counts = [len(new[folder][1]) for folder, _, _ in batches]
        _check_minimum(counts, minimum)

        rows: list[Row] = []
        for folder, count, in_spam in batches:
            uidvalidity, uids = new[folder]
            rows += _newest_not_in_dev(
                mail, folder, uidvalidity, uids, count=count, in_spam=in_spam, dev=dev
            )
        _check_minimum([sum(1 for r in rows if not r[1]), sum(1 for r in rows if r[1])], minimum)

        histories = sender_histories(
            brain, mail, boxes, [row[4] for row in rows], max_age=timedelta(days=history_days)
        )
        backup = backup_export(csv_path, inputs_path) if csv_path.exists() else None
        out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        inbox = write_rows(rows, histories, csv_path, inputs_path, columns=TEST_COLUMNS)
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            data={"exported_inbox": inbox, "exported_spam": len(rows) - inbox},
        )
    return ExportResult(csv_path, inputs_path, inbox, len(rows) - inbox, backup)


def read_known_mail(mail: MailClient, dev_dir: Path, test_dir: Path) -> KnownMail:
    """Every email in the dev set and in any test set, by id, Message-ID, and newest UID."""
    csv_path, inputs_path = dev_dir / CSV_NAME, dev_dir / INPUTS_NAME
    if not csv_path.exists() or not inputs_path.exists():
        raise ExportError(f"there is no dev set in {dev_dir}: export and label it first")
    known = read_set(mail, dev_dir, "dev")
    if not (test_dir / CSV_NAME).exists() and not (test_dir / INPUTS_NAME).exists():
        return known
    test = read_set(mail, test_dir, "test")
    newest = dict(known.newest)
    for folder, (uidvalidity, uid) in test.newest.items():
        seen = newest.get(folder)
        if seen is not None and seen[0] != uidvalidity:
            raise ExportError(
                f"the dev and test sets have different UIDVALIDITY values for {folder}"
            )
        newest[folder] = (uidvalidity, max(uid, seen[1] if seen else uid))
    return KnownMail(known.ids | test.ids, known.message_ids | test.message_ids, newest)


def read_set(mail: MailClient, set_dir: Path, name: str) -> KnownMail:
    """Every email in one set, labelled or not, by id, Message-ID, and newest UID."""
    csv_path, inputs_path = set_dir / CSV_NAME, set_dir / INPUTS_NAME
    if not csv_path.exists() or not inputs_path.exists():
        raise ExportError(f"the {name} set in {set_dir} is missing {CSV_NAME} or {INPUTS_NAME}")
    _, rows = read_csv(csv_path.read_bytes(), csv_path)
    records = read_inputs(inputs_path.read_bytes(), inputs_path)
    ids = {row[0] for row in rows} | {str(r.get("id")) for r in records}
    message_ids = {str(r["message_id"]) for r in records if isinstance(r.get("message_id"), str)}
    message_ids |= message_ids_of(mail, [r for r in records if "message_id" not in r])
    message_ids.discard("")
    newest: dict[str, tuple[int, int]] = {}
    for item_id in sorted(ids):
        parsed = parse_id(item_id)
        if parsed is None:
            raise ExportError(f"{name} set id {item_id!r} has no folder, UIDVALIDITY and UID")
        folder, uidvalidity, uid = parsed
        seen = newest.get(folder)
        if seen is not None and seen[0] != uidvalidity:
            raise ExportError(f"the {name} set has two UIDVALIDITY values for {folder}")
        newest[folder] = (uidvalidity, max(uid, seen[1] if seen else uid))
    return KnownMail(frozenset(ids), frozenset(message_ids), newest)


def _new_uids(mail: MailClient, folder: str, dev: KnownMail) -> tuple[int, list[int]]:
    """The folder's UIDVALIDITY and every UID that arrived after the dev and test sets."""
    if folder not in dev.newest:
        raise ExportError(
            f"the dev set has no email from {folder}, so new mail there cannot be told apart"
        )
    dev_uidvalidity, dev_newest = dev.newest[folder]
    uidvalidity = mail.open(folder)
    if uidvalidity != dev_uidvalidity:
        raise ExportError(
            f"{folder} changed its UIDVALIDITY since the dev and test sets "
            f"({dev_uidvalidity} then, {uidvalidity} now), so its UIDs no longer tell what is new"
        )
    return uidvalidity, mail.recent_uids(None, above=dev_newest)


def _newest_not_in_dev(
    mail: MailClient,
    folder: str,
    uidvalidity: int,
    uids: list[int],
    *,
    count: int,
    in_spam: bool,
    dev: KnownMail,
) -> list[Row]:
    """Up to `count` of the newest `uids` whose id and Message-ID are in neither set."""
    if mail.open(folder) != uidvalidity:
        raise ExportError(f"{folder} changed its UIDVALIDITY while reading")
    rows: list[Row] = []
    start = 0
    while len(rows) < count and start < len(uids):
        chunk = uids[start : start + count - len(rows)]
        start += len(chunk)
        for item in mail.fetch(chunk):
            message = parse_message(item.raw)
            item_id = f"yahoo:{folder}:{uidvalidity}:{item.uid}"
            message_id = message.message_id.strip()
            if item_id in dev.ids or (message_id and message_id in dev.message_ids):
                continue
            rows.append((folder, in_spam, uidvalidity, item.uid, message))
    rows.sort(key=lambda row: row[3], reverse=True)
    return rows


def _check_minimum(counts: list[int], minimum: int) -> None:
    inbox, spam = counts[0], sum(counts[1:])
    if inbox + spam < minimum:
        raise TooFewNewEmails(inbox, spam, minimum)
