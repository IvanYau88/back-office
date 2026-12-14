"""A read-only check against the real Yahoo mailbox. It needs `.env` and the network.

It skips itself when `.env` has no Yahoo account. It opens a dry-run (read-only) connection,
lists folders, and fetches the three newest inbox messages with BODY.PEEK, and it fails if any
command that could change the mailbox was even attempted.
"""

from pathlib import Path
from typing import Any

import pytest

from hugo.config import load_config
from hugo.mail import imap as imap_module
from hugo.mail.imap import connect
from hugo.mail.message import parse_message
from hugo.secrets_env import SecretsError, yahoo_account

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_yahoo_is_read_without_changing_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config(REPO_ROOT / "hugo.toml")
    try:
        account = yahoo_account(config.paths.env_file)
    except SecretsError as exc:
        pytest.skip(f"no Yahoo account configured: {exc}")
    sent: list[str] = []
    original = imap_module.GuardedIMAP._command

    def recording(self: Any, name: str, *args: Any) -> Any:
        sent.append(name if name != "UID" else f"UID {args[0]!s}")
        return original(self, name, *args)

    monkeypatch.setattr(imap_module.GuardedIMAP, "_command", recording)
    mail = connect(account, host=config.mail.host, live=False, timeout=config.mail.timeout_s)
    try:
        boxes = mail.mailboxes()
        mail.open(boxes.inbox.name)
        fetched = mail.fetch(mail.recent_uids(3))
    finally:
        mail.close()
    print(f"\nspam folder: {boxes.junk.name if boxes.junk else None} ({boxes.junk_found_by})")
    print(f"sent folder: {boxes.sent.name if boxes.sent else None}")
    print(f"MOVE offered: {mail.can_move}")
    for item in fetched:
        message = parse_message(item.raw)
        print(f"  uid {item.uid}: {len(message.snippet)} snippet chars, bulk={message.bulk}")
    assert fetched
    assert not [c for c in sent if c in ("SELECT", "CREATE", "UID MOVE") or "STORE" in c]
