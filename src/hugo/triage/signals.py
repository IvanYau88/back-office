"""Cheap, deterministic facts about one email, and the decisions code can make alone.

Order, as the Stage 0 survey set out:

1. A promoted rule lesson for the sender or their domain settles the label. No model call.
2. A known newsletter platform with an unsubscribe link and no mail from the owner to the
   sender
   settles `newsletter`. No model call.
3. Anything else goes to the model, with these facts beside the email, and code checks the
   answer against them:
   - `cold_outreach` is only for a first contact: the owner has never written to the sender and
     nothing earlier came from them. If the history could not be read, it counts as known
     contact, because blocking a real person costs more than letting a pitch through.
   - Mail from someone the owner has written to is never `spam` or `cold_outreach`.

Facts that cannot be read are reported as unknown, never guessed.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.mailstate import SenderHistory
from hugo.brain.retrieval import Recall
from hugo.brain.store import Lesson
from hugo.mail.message import MailMessage
from hugo.model.client import Check

LABELS = (
    "important",
    "personal",
    "receipts_bills",
    "newsletter",
    "notification",
    "social",
    "promo",
    "cold_outreach",
    "spam",
)
UNSURE = "unsure"

NEWSLETTER_PLATFORMS = ("substack.com", "beehiiv.com", "ghost.io", "buttondown.email")
RECEIPT_WORDS = (
    "receipt",
    "invoice",
    "order confirmation",
    "your order",
    "payment received",
    "payment confirmation",
    "statement is ready",
    "bill is ready",
    "your bill",
    "amount due",
    "auto-pay",
    "autopay",
)


@dataclass(frozen=True)
class Signals:
    in_spam_folder: bool
    owner_wrote_to: int | None
    received_before: int | None
    list_unsubscribe: bool
    sent_to_a_list: bool
    automatic_sender: bool
    newsletter_platform: bool
    receipt_words: bool

    @property
    def known_contact(self) -> bool:
        """The owner has written to the sender, or the history could not be read (fail safe)."""
        return self.owner_wrote_to is None or self.owner_wrote_to > 0

    @property
    def first_contact(self) -> bool:
        """Known for sure: no mail either way before this one."""
        return self.owner_wrote_to == 0 and self.received_before == 0


@dataclass(frozen=True)
class Settled:
    label: str
    reason: str
    lessons: tuple[int, ...] = ()


def signals_record(signals: Signals) -> dict[str, Any]:
    """`signals` as plain JSON values, for the eval export."""
    return dict(signals.__dict__)


def signals_from_record(record: Mapping[str, Any]) -> Signals:
    """The `Signals` that `signals_record` wrote. Raises ValueError on a missing or bad field."""
    fields = Signals.__dataclass_fields__
    if set(record) != set(fields):
        missing, extra = sorted(set(fields) - set(record)), sorted(set(record) - set(fields))
        raise ValueError(f"signals fields differ: missing {missing}, unexpected {extra}")
    for name in ("owner_wrote_to", "received_before"):
        value = record[name]
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"signals {name} must be a count or null, not {value!r}")
    for name in set(fields) - {"owner_wrote_to", "received_before"}:
        if type(record[name]) is not bool:
            raise ValueError(f"signals {name} must be true or false, not {record[name]!r}")
    return Signals(**record)


def on_newsletter_platform(domain: str) -> bool:
    return any(
        domain == platform or domain.endswith("." + platform) for platform in NEWSLETTER_PLATFORMS
    )


def signals_for(message: MailMessage, history: SenderHistory | None, *, in_spam: bool) -> Signals:
    domain = message.sender_domain
    text = f"{message.subject} {message.snippet[:200]}".lower()
    received = None if history is None else history.received
    return Signals(
        in_spam_folder=in_spam,
        owner_wrote_to=None if history is None else history.owner_wrote_to,
        # The count is of inbox mail, which includes this email unless it is in the spam folder.
        received_before=None if received is None else max(received - (0 if in_spam else 1), 0),
        list_unsubscribe=message.list_unsubscribe,
        sent_to_a_list=message.bulk,
        automatic_sender=message.automatic_sender,
        newsletter_platform=on_newsletter_platform(domain),
        receipt_words=any(word in text for word in RECEIPT_WORDS),
    )


def settle(signals: Signals, recall: Recall | None) -> Settled | None:
    """The label code can decide alone, or None when the model must judge."""
    if recall is not None:
        for lesson in _sender_rules(recall.rules):
            label = str((lesson.rule or {}).get("label"))
            return Settled(label, f"promoted lesson {lesson.id}", (lesson.id,))
    if (
        signals.newsletter_platform
        and signals.list_unsubscribe
        and signals.owner_wrote_to == 0
        and not signals.in_spam_folder
    ):
        return Settled("newsletter", "a newsletter platform with an unsubscribe link")
    return None


def label_checks(signals: Signals) -> list[Check]:
    """Code checks on the model's answer, from facts it cannot argue with."""

    def first_contact_only(output: Mapping[str, Any]) -> list[str]:
        if output.get("label") != "cold_outreach" or signals.first_contact:
            return []
        if signals.owner_wrote_to is None or signals.received_before is None:
            why = "the sender's history could not be read, so it counts as known contact"
        else:
            why = (
                f"the owner has written to this sender {signals.owner_wrote_to} time(s) and "
                f"{signals.received_before} earlier email(s) came from them"
            )
        return [f"cold_outreach is only for a first contact, but {why}"]

    def not_junk_from_a_contact(output: Mapping[str, Any]) -> list[str]:
        if output.get("label") == "spam" and (signals.owner_wrote_to or 0) > 0:
            return [
                f"The owner has written to this sender {signals.owner_wrote_to} time(s), "
                "so it is not spam"
            ]
        return []

    return [first_contact_only, not_junk_from_a_contact]


def model_input(message: MailMessage, signals: Signals) -> dict[str, Any]:
    """What the model sees for one email: short fields and the facts code found."""
    sender = message.sender_address or "(no address)"
    if message.sender_name:
        sender = f"{message.sender_name} <{sender}>"
    return {
        "found_in": "the spam folder" if signals.in_spam_folder else "the inbox",
        "from": sender,
        "subject": message.subject,
        "snippet": message.snippet,
        "facts": {
            "owner_has_written_to_sender": _known(signals.owner_wrote_to, lambda n: n > 0),
            "earlier_emails_from_sender": _known(signals.received_before, lambda n: n),
            "has_unsubscribe_link": signals.list_unsubscribe,
            "sent_to_a_mailing_list": signals.sent_to_a_list,
            "automatic_sender_address": signals.automatic_sender,
            "receipt_or_bill_words": signals.receipt_words,
            "hidden_characters": message.hidden_characters,
        },
    }


def _sender_rules(rules: Sequence[Lesson]) -> list[Lesson]:
    """Promoted `sender_label` rules, the sender's own before its domain's."""
    usable = [
        lesson
        for lesson in rules
        if (lesson.rule or {}).get("type") == "sender_label"
        and (lesson.rule or {}).get("label") in (*LABELS, UNSURE)
    ]
    return sorted(usable, key=lambda lesson: (not lesson.scope.startswith("sender:"), lesson.id))


def _known(value: int | None, shape: Any) -> Any:
    return "unknown" if value is None else shape(value)
