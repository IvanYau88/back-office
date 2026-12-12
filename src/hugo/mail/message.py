"""Turn the first part of a raw email into the few fields triage needs, cleaned and capped.

The model never sees a raw email. It sees the sender, the subject, and a short snippet of
visible text, and code builds them like this:

- HTML becomes plain text, and text a reader cannot see is dropped: scripts, styles, the
  head, HTML comments, and elements hidden with `hidden`, `display:none`, `visibility:hidden`,
  or a zero font size. Instructions hidden there are a common way to steer a model.
- Zero-width and direction-control characters are removed, and whitespace is collapsed.
- The snippet is cut to `SNIPPET_CHARS` characters.

Header facts that need no model are read here too: list and bulk headers, and whether the
sender looks like an automatic address.
"""

import email
import email.policy
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

SNIPPET_CHARS = 600
SUBJECT_CHARS = 200

# Written as escape codes so the source shows exactly which characters are removed: soft hyphen,
# zero-width and joiner characters, direction controls, and other characters that render as
# nothing. The regex module reads the escapes itself, so this stays a raw string.
_INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u2064\u2066-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]"
)
_SKIP_TAGS = frozenset({"script", "style", "head", "title", "template", "noscript", "svg"})
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)
_BLOCK_TAGS = frozenset({"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "td", "table"})
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])|"
    r"max-height\s*:\s*0(?![.\d]*[1-9])|opacity\s*:\s*0(?![.\d]*[1-9])",
    re.IGNORECASE,
)
_AUTOMATIC_SENDER = re.compile(
    r"^(no-?reply|do-?not-?reply|notifications?|notify|alerts?|mailer-daemon|bounces?|info|"
    r"newsletters?|news|updates|marketing|hello)([+.\-_].*)?@",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MailMessage:
    sender_address: str  # lowercase, "" if the From header has no address
    sender_name: str
    subject: str
    date: str  # ISO 8601, or "" if missing or unreadable
    message_id: str
    in_reply_to: str
    snippet: str
    list_unsubscribe: bool
    list_id: bool
    bulk_precedence: bool  # Precedence: bulk, list, or junk
    auto_submitted: bool
    automatic_sender: bool  # noreply@, notifications@ and similar

    @property
    def bulk(self) -> bool:
        """Any sign the mail was sent to a list rather than to Zoe alone."""
        return self.list_unsubscribe or self.list_id or self.bulk_precedence

    @property
    def sender_domain(self) -> str:
        return self.sender_address.rsplit("@", 1)[-1] if "@" in self.sender_address else ""


def parse_message(raw: bytes) -> MailMessage:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(message, EmailMessage)
    name, address = _sender(message)
    precedence = _header(message, "Precedence").lower()
    auto = _header(message, "Auto-Submitted").lower()
    return MailMessage(
        sender_address=address,
        sender_name=clean_text(name)[:100],
        subject=clean_text(_header(message, "Subject"))[:SUBJECT_CHARS],
        date=_date(message),
        message_id=_header(message, "Message-ID")[:300],
        in_reply_to=_header(message, "In-Reply-To")[:300],
        snippet=clean_text(_body_text(message))[:SNIPPET_CHARS],
        list_unsubscribe=bool(_header(message, "List-Unsubscribe")),
        list_id=bool(_header(message, "List-Id")),
        bulk_precedence=precedence in ("bulk", "list", "junk"),
        auto_submitted=bool(auto) and auto != "no",
        automatic_sender=bool(address) and _AUTOMATIC_SENDER.match(address) is not None,
    )


def clean_text(text: str) -> str:
    """`text` without invisible characters, with whitespace collapsed."""
    return " ".join(_INVISIBLE.sub("", text).split())


def html_to_text(html: str) -> str:
    """The text a reader of `html` would see."""
    parser = _VisibleText()
    try:
        parser.feed(html)
        parser.close()
    except AssertionError, ValueError:
        pass  # keep what was read before a malformed part
    return "".join(parser.parts)


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden: list[str] = []  # open tags whose content is not shown

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            if tag == "br" and not self._hidden:
                self.parts.append("\n")
            return
        values = dict(attrs)
        hidden = (
            tag in _SKIP_TAGS
            or "hidden" in values
            or (values.get("aria-hidden") or "").lower() == "true"
            or _HIDDEN_STYLE.search(values.get("style") or "") is not None
        )
        if self._hidden or hidden:
            self._hidden.append(tag)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br" and not self._hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag in self._hidden:
                while self._hidden and self._hidden.pop() != tag:
                    pass
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)

    def handle_comment(self, data: str) -> None:
        pass  # comments are never shown


def _body_text(message: EmailMessage) -> str:
    """The plain text part if it has any text, otherwise the visible text of the HTML part.

    Many emails carry an empty or near-empty plain part next to the real HTML, so an empty
    plain part must not hide the HTML.
    """
    plain = _part_text(message, "plain")
    if clean_text(plain):
        return plain
    return html_to_text(_part_text(message, "html"))


def _part_text(message: EmailMessage, subtype: str) -> str:
    try:
        part = message.get_body(preferencelist=(subtype,))
    except KeyError, LookupError:
        return ""
    if part is None:
        return ""
    try:
        content = part.get_content()
    except KeyError, LookupError, UnicodeError, ValueError:
        return ""
    return content if isinstance(content, str) else ""


def _sender(message: EmailMessage) -> tuple[str, str]:
    raw = _header(message, "From")
    pairs = getaddresses([raw]) if raw else []
    for name, address in pairs:
        if "@" in address:
            return name, address.strip().lower()
    return (pairs[0][0] if pairs else ""), ""


def _header(message: EmailMessage, name: str) -> str:
    try:
        value = message.get(name)
    except IndexError, TypeError, ValueError:
        return ""
    return str(value).strip() if value is not None else ""


def _date(message: EmailMessage) -> str:
    raw = _header(message, "Date")
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).isoformat()
    except TypeError, ValueError, IndexError:
        return ""
