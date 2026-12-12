"""What Hugo may do to a mailbox, as one allow-list checked on every IMAP command.

`check_command` sees every command `mail/imap.py` sends, at the lowest level of `imaplib`, so
nothing in Hugo can reach the server without passing it. The rules:

- Connect only to an allow-listed host, on port 993, over verified TLS.
- Read without side effects: folders are opened with EXAMINE in a dry run, and messages are
  fetched with BODY.PEEK, which never marks them read.
- The only change Hugo can make is UID MOVE into a folder under `Hugo/`, and CREATE of such a
  folder, and only in a live run on a server that offers MOVE.
- Everything else is refused, including STORE (flags such as \\Deleted), EXPUNGE, CLOSE
  (which expunges), COPY, APPEND, DELETE, and RENAME. Hugo never deletes, sends, replies, or
  unsubscribes.
"""

import re
from collections.abc import Sequence

ALLOWED_HOSTS = frozenset({"imap.mail.yahoo.com"})
IMAP_PORT = 993
HUGO_ROOT = "Hugo"

# Commands that read, or manage the session, and change nothing in the mailbox.
_SESSION = frozenset({"CAPABILITY", "LOGIN", "LOGOUT", "NOOP", "LIST", "EXAMINE", "UNSELECT"})
_READ_UID = frozenset({"SEARCH", "FETCH"})
# FETCH items that never set \Seen. Anything else, such as BODY[...] or RFC822, is refused.
_FETCH_ITEM = re.compile(
    r"UID|FLAGS|INTERNALDATE|RFC822\.SIZE|RFC822\.HEADER|ENVELOPE|BODYSTRUCTURE"
    r"|BODY\.PEEK\[[^\]]*\](<\d+\.\d+>)?"
)
_HUGO_FOLDER = re.compile(rf"{HUGO_ROOT}(/[A-Za-z0-9_-]{{1,40}})?")


class MailPolicyError(Exception):
    """A mail command was refused by Hugo's allow-list. Nothing was sent."""


def check_host(host: str, port: int) -> None:
    if host not in ALLOWED_HOSTS:
        raise MailPolicyError(f"{host} is not an allowed mail host")
    if port != IMAP_PORT:
        raise MailPolicyError(f"mail must use port {IMAP_PORT} with TLS, not {port}")


def is_hugo_folder(name: str) -> bool:
    return _HUGO_FOLDER.fullmatch(name) is not None


def check_command(name: str, args: Sequence[object], *, live: bool) -> None:
    """Refuse `name args` unless the allow-list permits it. `live` allows moves."""
    command = name.upper()
    words = [_text(arg) for arg in args if arg is not None]
    if command in _SESSION:
        return
    if command == "SELECT":
        if not live:
            raise MailPolicyError("a dry run opens folders read-only (EXAMINE), never SELECT")
        return
    if command == "CREATE":
        _require_live(live, "create a folder")
        folder = _unquote(words[0]) if words else ""
        if not is_hugo_folder(folder):
            raise MailPolicyError(f"Hugo may only create folders under {HUGO_ROOT}/")
        return
    if command == "UID" and words:
        sub = words[0].upper()
        if sub in _READ_UID:
            if sub == "FETCH":
                _check_fetch_items(" ".join(words[2:]))
            return
        if sub == "MOVE":
            _require_live(live, "move mail")
            folder = _unquote(words[-1]) if len(words) >= 3 else ""
            if not is_hugo_folder(folder) or folder == HUGO_ROOT:
                raise MailPolicyError(f"Hugo may only move mail into folders under {HUGO_ROOT}/")
            return
        raise MailPolicyError(f"UID {sub} is not allowed")
    raise MailPolicyError(f"{command} is not allowed")


def _check_fetch_items(items: str) -> None:
    inner = items.strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1]
    tokens = re.findall(r"BODY\.PEEK\[[^\]]*\](?:<\d+\.\d+>)?|\S+", inner.upper())
    for token in tokens:
        if _FETCH_ITEM.fullmatch(token) is None:
            raise MailPolicyError(f"FETCH {token} could mark mail as read and is not allowed")


def _require_live(live: bool, what: str) -> None:
    if not live:
        raise MailPolicyError(f"a dry run may not {what}")


def _text(arg: object) -> str:
    if isinstance(arg, bytes):
        return arg.decode("utf-8", "replace")
    return str(arg)


def _unquote(word: str) -> str:
    if len(word) >= 2 and word[0] == word[-1] == '"':
        return word[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return word
