"""Turn the first part of a raw email into the few fields triage needs, cleaned and capped.

The model never sees a raw email. It sees the sender, the subject, and a short snippet of
visible text, and code builds them like this:

- HTML becomes plain text, and text a reader cannot see is dropped: scripts, styles, the
  head, HTML comments, and elements hidden with `hidden`, `display:none`, `visibility:hidden`,
  or a zero font size. Instructions hidden there are a common way to steer a model.
- Encoded words (RFC 2047) left inside a header, even glued into the middle of a word where
  the standard parser leaves them alone, are decoded.
- Characters that render as nothing are removed: every format (Cf) and unassigned (Cn)
  character, all of plane 14 (tags and variation selectors), the BMP variation selectors, and
  the few letters and marks that draw nothing. The narrowest spaces, such as the hair space,
  are removed between two visible characters, because spam uses them only to split words.
  Hangul fillers, which draw a blank gap, become spaces. Then whitespace is collapsed.
- The snippet is cut to `SNIPPET_CHARS` characters.

Header facts that need no model are read here too: list and bulk headers, whether the
sender looks like an automatic address, and whether the receiving server saw SPF or DKIM pass
for the sender's domain.
"""

import email
import email.policy
import re
import unicodedata
from dataclasses import dataclass
from email.errors import HeaderParseError
from email.header import decode_header
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

SNIPPET_CHARS = 600
SUBJECT_CHARS = 200

# Code points are written as escapes, never as literal characters, so the source shows exactly
# what is matched. The regex module reads the escapes itself, so these stay raw strings.
# Plane 14 (tags, variation selectors, unassigned), the BMP variation selectors, and marks
# and letters that draw nothing: the combining grapheme joiner, the Khmer inherent vowels, and
# the Hangul choseong and jungseong fillers. Format (Cf) and unassigned (Cn) characters are
# removed by category.
_DRAWS_NOTHING = re.compile(r"[\U000E0000-\U000E0FFF\uFE00-\uFE0F\u034F\u17B4\u17B5\u115F\u1160]")
# The narrowest spaces. Spam puts them inside words and numbers, as in "Fa<hair space>rmers"
# and "$10<medium mathematical space>00", to slip past filters, so between two visible
# characters they are removed. Wider odd spaces are used as real word gaps and stay spaces.
_SPLITTER = re.compile(r"(?<=\S)[\u2006\u2008\u2009\u200A\u205F]+(?=\S)")
# Direction marks and isolates that keep mixed-direction text in order. Senders such as
# Amazon wrap product names in an isolate pair, so they are removed but are no sign of spam.
# The overrides, which reverse how text is shown, are not here: they still count as hidden.
_DIRECTION_FORMATTING = frozenset(
    "\N{LEFT-TO-RIGHT MARK}\N{RIGHT-TO-LEFT MARK}\N{ARABIC LETTER MARK}"
    "\N{LEFT-TO-RIGHT ISOLATE}\N{RIGHT-TO-LEFT ISOLATE}\N{FIRST STRONG ISOLATE}"
    "\N{POP DIRECTIONAL ISOLATE}"
)
# Hangul fillers draw as a blank gap, and spam uses them in place of spaces.
_BLANK_LETTERS = re.compile(r"[\u3164\uFFA0]")
# Emoji need two of the characters removed above to draw right, so they stay where an emoji
# uses them: the text and emoji presentation selectors after a symbol or in a keycap, as in a
# red heart, and the zero width joiner between two symbols, as in a family emoji.
_EMOJI_SELECTORS = "\N{VARIATION SELECTOR-15}\N{VARIATION SELECTOR-16}"
_KEYCAP_BASES = "0123456789#*"
_KEYCAP = "\N{COMBINING ENCLOSING KEYCAP}"
# One or more encoded words, with the whitespace between them, which RFC 2047 says to drop.
_ENCODED_WORDS = re.compile(r"=\?[^?\s]+\?[QqBb]\?[^?\s]*\?=(?:\s+=\?[^?\s]+\?[QqBb]\?[^?\s]*\?=)*")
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
    hidden_characters: bool  # the subject or sender name carried characters a reader cannot see
    authenticated: bool = False  # the receiving server saw SPF or DKIM pass for sender_domain
    references: tuple[str, ...] = ()  # the References header's Message-IDs, newest last

    @property
    def bulk(self) -> bool:
        """Any sign the mail was sent to a list rather than to the owner alone."""
        return self.list_unsubscribe or self.list_id or self.bulk_precedence

    @property
    def sender_domain(self) -> str:
        return self.sender_address.rsplit("@", 1)[-1] if "@" in self.sender_address else ""


def parse_message(raw: bytes) -> MailMessage:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(message, EmailMessage)
    name, address = _sender(message)
    sender_name, hidden_in_name = strip_hidden(decode_words(name))
    subject, hidden_in_subject = strip_hidden(decode_words(_header(message, "Subject")))
    precedence = _header(message, "Precedence").lower()
    auto = _header(message, "Auto-Submitted").lower()
    return MailMessage(
        sender_address=address,
        sender_name=sender_name[:100],
        subject=subject[:SUBJECT_CHARS],
        date=_date(message),
        message_id=_header(message, "Message-ID")[:300],
        in_reply_to=_header(message, "In-Reply-To")[:300],
        snippet=clean_text(decode_words(_body_text(message)))[:SNIPPET_CHARS],
        list_unsubscribe=bool(_header(message, "List-Unsubscribe")),
        list_id=bool(_header(message, "List-Id")),
        bulk_precedence=precedence in ("bulk", "list", "junk"),
        auto_submitted=bool(auto) and auto != "no",
        automatic_sender=bool(address) and _AUTOMATIC_SENDER.match(address) is not None,
        hidden_characters=hidden_in_name + hidden_in_subject > 0,
        authenticated=sender_authenticated(message, address),
        references=_references(_header(message, "References")),
    )


MAX_REFERENCES = 20
_MESSAGE_ID = re.compile(r"<[^<>\s]{1,298}>")


def _references(raw: str) -> tuple[str, ...]:
    """The last `MAX_REFERENCES` Message-IDs of a References header."""
    return tuple(_MESSAGE_ID.findall(raw)[-MAX_REFERENCES:])


# The authserv-id Yahoo's receiving servers put on the Authentication-Results header they add.
# Anyone can write that header into a message, so only the topmost one, which the receiving
# server prepends, is read, and only when it carries this id.
TRUSTED_AUTHSERV_IDS = frozenset({"mta.yahoo.com"})
_AUTH_PASS = re.compile(r"^(spf|dkim)\s*=\s*pass\b")
_AUTH_DOMAIN = re.compile(r"\b(?:smtp\.mailfrom|header\.d|header\.i)\s*=\s*\"?([^\s\";]+)")


def sender_authenticated(message: EmailMessage, address: str) -> bool:
    """Whether the receiving server saw SPF or DKIM pass for the domain of `address`.

    The domain that passed must be the sender's own domain, a subdomain of it, or a parent
    of it with at least two labels, as with mail from `orders@shop.example` whose bounces go
    through `mail.shop.example`. Anything else, or a missing or untrusted header, is False.
    """
    domain = address.rsplit("@", 1)[-1].lower() if "@" in address else ""
    if not domain:
        return False
    try:
        headers = message.get_all("Authentication-Results") or []
    except HeaderParseError, ValueError:
        return False
    if not headers:
        return False
    authserv, _, results = str(headers[0]).partition(";")
    if authserv.strip().lower() not in TRUSTED_AUTHSERV_IDS:
        return False
    for part in results.split(";"):
        clause = part.strip().lower()
        if _AUTH_PASS.match(clause) is None:
            continue
        for passed in _AUTH_DOMAIN.findall(clause):
            if _aligned(passed.rsplit("@", 1)[-1].strip("."), domain):
                return True
    return False


def _aligned(passed: str, domain: str) -> bool:
    if "." not in passed:
        return False
    return passed == domain or domain.endswith("." + passed) or passed.endswith("." + domain)


def clean_text(text: str) -> str:
    """`text` without invisible characters, with whitespace collapsed."""
    return strip_hidden(text)[0]


def strip_hidden(text: str) -> tuple[str, int]:
    """`text` without characters a reader cannot see, whitespace collapsed, and how many went.

    Direction marks and isolates are removed but not counted: they order text, never hide it.
    """
    unsplit = _BLANK_LETTERS.sub(" ", _SPLITTER.sub("", text))
    kept: list[str] = []
    for index, ch in enumerate(unsplit):
        after = unsplit[index + 1] if index + 1 < len(unsplit) else ""
        if _visible(ch, kept[-1] if kept else "", after):
            kept.append(ch)
    removed = len(text) - len(kept) + len(_BLANK_LETTERS.findall(text))
    removed -= sum(1 for ch in text if ch in _DIRECTION_FORMATTING)
    return " ".join("".join(kept).split()), removed


def _visible(ch: str, before: str, after: str) -> bool:
    """Whether `ch`, between the kept `before` and the next `after`, draws or shapes anything."""
    symbol_before = bool(before) and unicodedata.category(before) in ("So", "Sk")
    if ch in _EMOJI_SELECTORS:
        keycap = bool(before) and before in _KEYCAP_BASES and after == _KEYCAP
        return symbol_before or keycap
    if ch == "\N{ZERO WIDTH JOINER}":
        joins = symbol_before or (bool(before) and before in _EMOJI_SELECTORS)
        return joins and bool(after) and unicodedata.category(after) == "So"
    return not _DRAWS_NOTHING.match(ch) and unicodedata.category(ch) not in ("Cf", "Cn")


def decode_words(text: str) -> str:
    """`text` with every RFC 2047 encoded word decoded, wherever it sits.

    The standard header parser decodes only encoded words that stand alone, so one glued into
    a word, such as `Fa=?UTF-8?Q?=E2=80=8A?=rmers`, would reach the model raw.
    """
    return _ENCODED_WORDS.sub(_decode_run, text) if "=?" in text else text


def _decode_run(match: re.Match[str]) -> str:
    try:
        parts = decode_header(match.group(0))
    except HeaderParseError, ValueError:
        return match.group(0)
    decoded: list[str] = []
    for value, charset in parts:
        if isinstance(value, str):
            decoded.append(value)
            continue
        try:
            decoded.append(value.decode(charset or "ascii", errors="replace"))
        except LookupError:  # an unknown charset
            decoded.append(value.decode("utf-8", errors="replace"))
    return "".join(decoded)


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
