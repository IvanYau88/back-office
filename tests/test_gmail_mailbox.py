"""The account label is part of the Gmail client, set only where the mailbox is proven.

Review finding: the label that decides whether mail may go to the cloud backend was passed
separately from the client that opened the mailbox, so a mismatched pair would label one
mailbox's mail as another account. These tests hold that a client opened on one account can
never yield content sourced as another.
"""

import copy
import dataclasses
import inspect
import pickle
from typing import Any

import pytest

from back_office.decide.source import MailSource
from back_office.gmail.client import FetchedMessage, GmailClient, connect
from back_office.gmail.content import message_content, message_headers, thread_content
from back_office.gmail.errors import AccountMismatchError
from back_office.gmail.http import GoogleHttp
from back_office.gmail.oauth import AccessToken
from back_office.gmail.policy import GMAIL_READONLY_SCOPE
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo, StoredToken
from tests.gmail_fakes import (
    CLIENT_ID,
    CLIENT_SECRET,
    EMAIL,
    NOW,
    WORK_EMAIL,
    WORK_REFRESH_TOKEN,
    FakeGoogle,
    message_resource,
    open_mailbox,
    two_accounts,
)

SCOPES = frozenset({GMAIL_READONLY_SCOPE})


def google_with_mail() -> FakeGoogle:
    return two_accounts(FakeGoogle()).add_messages(
        message_resource("m1", labels=("INBOX", "Label_7")),
        message_resource("m2", labels=("INBOX",)),
    )


def work_mailbox(google: FakeGoogle) -> GmailClient:
    return open_mailbox(google, "work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN)


def test_connect_binds_the_label_it_proved_and_every_fetch_carries_it() -> None:
    google = google_with_mail()
    personal, work = open_mailbox(google), work_mailbox(google)
    assert (personal.account, work.account) == ("personal", "work")
    for gmail in (personal, work):
        fetched = gmail.message("m1")
        assert fetched.account == gmail.account
        assert message_content(fetched).source == MailSource(
            gmail.account, frozenset({"INBOX", "Label_7"})
        )
        thread = thread_content([fetched, gmail.message("m2")])
        assert thread.source is not None
        assert thread.source.account == gmail.account
        assert message_headers(gmail.message("m1", headers_only=True))["Subject"] == "Hello"


def test_a_token_for_another_mailbox_never_becomes_a_client_for_this_label() -> None:
    # The `personal` label, but the refresh token is the one that opens the work mailbox.
    google = two_accounts(FakeGoogle())
    token = StoredToken("personal", EMAIL, Secret(WORK_REFRESH_TOKEN), SCOPES, NOW)
    client = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))
    with pytest.raises(AccountMismatchError):
        connect(GoogleHttp(google, lambda *args: None), client, token)
    assert [r.method for r in google.requests] == ["POST", "GET"]  # refresh, profile: no mail


@pytest.mark.parametrize("mint", [None, object(), "mint"])
def test_a_client_cannot_be_built_with_a_label_outside_connect(mint: Any) -> None:
    http = GoogleHttp(FakeGoogle(), lambda *args: None)
    token = AccessToken(Secret("t"), SCOPES)
    with pytest.raises(TypeError, match="connect"):
        GmailClient(http, token, "personal", _mint=mint)
    with pytest.raises(TypeError, match="connect"):
        GmailClient(http, token, "personal")


def test_the_label_on_a_client_cannot_be_changed() -> None:
    gmail = open_mailbox(FakeGoogle())
    for name in ("account", "_account", "_token", "_http"):
        with pytest.raises(AttributeError):
            setattr(gmail, name, "work")
        with pytest.raises(AttributeError):
            delattr(gmail, name)
    assert gmail.account == "personal"


def test_a_fetched_message_cannot_be_made_changed_or_relabelled() -> None:
    google = google_with_mail()
    fetched = open_mailbox(google).message("m1")
    for mint in (None, object()):
        with pytest.raises(TypeError, match=r"GmailClient\.message"):
            FetchedMessage("work", fetched.resource, _mint=mint)
    for name in ("account", "_account", "_resource"):
        with pytest.raises(AttributeError):
            setattr(fetched, name, "work")
    assert copy.copy(fetched) is fetched
    assert copy.deepcopy(fetched) is fetched
    with pytest.raises((AttributeError, TypeError, pickle.PicklingError)):
        pickle.loads(pickle.dumps(fetched))
    assert not dataclasses.is_dataclass(fetched)  # `asdict` would copy the mail into a log
    assert repr(fetched) == "FetchedMessage(account='personal')"


def test_editing_a_fetched_resource_cannot_change_the_source() -> None:
    fetched = open_mailbox(google_with_mail()).message("m1")
    resource = fetched.resource
    resource["labelIds"] = ["INBOX"]  # a caller drops the restricted label from its copy
    assert message_content(fetched).source == MailSource(
        "personal", frozenset({"INBOX", "Label_7"})
    )


def test_content_cannot_be_built_from_a_bare_label_string() -> None:
    """There is no label argument to get wrong: neither builder takes an account."""
    for builder in (message_content, thread_content):
        assert "account" not in inspect.signature(builder).parameters
        assert len(inspect.signature(builder).parameters) == 1
    resource = message_resource("m1")
    for bad in ("personal", resource, ("personal", resource)):
        with pytest.raises(TypeError, match="fetched"):
            message_content(bad)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="fetched"):
            thread_content([bad])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        message_content("personal", resource)  # type: ignore[call-arg, arg-type]


def test_a_look_alike_client_cannot_yield_sourced_content() -> None:
    class LookAlike:
        account = "personal"

        def message(self, message_id: str) -> dict[str, Any]:
            return message_resource(message_id)

    with pytest.raises(TypeError, match="fetched"):
        message_content(LookAlike().message("m1"))  # type: ignore[arg-type]
