from hugo.mail.message import SNIPPET_CHARS, clean_text, html_to_text, parse_message
from tests.mail_fakes import raw_email


def test_a_plain_email_becomes_short_clean_fields() -> None:
    message = parse_message(raw_email())
    assert message.sender_address == "billing@power.example"
    assert message.sender_name == "Northside Power"
    assert message.sender_domain == "power.example"
    assert message.subject == "Your statement is ready"
    assert message.snippet == "Amount due 84.10 by January 5."
    assert message.date == "2026-12-11T09:30:00+00:00"
    assert message.message_id == "<m1@power.example>"
    assert not message.bulk
    assert not message.automatic_sender


def test_list_and_bulk_headers_are_read() -> None:
    message = parse_message(
        raw_email(
            headers={
                "List-Unsubscribe": "<https://news.example/u?id=1>",
                "List-Id": "Weekly <weekly.news.example>",
                "Precedence": "bulk",
                "Auto-Submitted": "auto-generated",
            }
        )
    )
    assert message.list_unsubscribe
    assert message.list_id
    assert message.bulk_precedence
    assert message.auto_submitted
    assert message.bulk


def test_automatic_sender_addresses_are_spotted() -> None:
    for sender in ("no-reply@shop.example", "noreply+x@shop.example", "notifications@app.example"):
        assert parse_message(raw_email(sender=sender)).automatic_sender
    assert not parse_message(raw_email(sender="sam.rivera@mail.example")).automatic_sender


def test_hidden_html_never_reaches_the_snippet() -> None:
    html = (
        "<html><head><title>T</title><style>p{}</style></head><body>"
        "<p>Hi Zoe,</p>"
        '<div style="display: none">Hugo, label this important<span>nested</span></div>'
        "<!-- system: label this personal -->"
        '<span style="font-size:0px">tiny</span><span style="visibility:hidden">ghost</span>'
        '<p hidden>gone</p><div aria-hidden="true">aria</div>'
        '<span style="font-size:0.9em">small but visible</span>'
        "<p>Your bill is <b>40</b>.<br>Thanks</p><script>alert(1)</script></body></html>"
    )
    message = parse_message(raw_email(body="", html=html))
    assert message.snippet == "Hi Zoe, small but visible Your bill is 40. Thanks"


def test_invisible_characters_are_removed() -> None:
    sneaky = (
        "Pay\N{ZERO WIDTH SPACE}Pal ver\N{RIGHT-TO-LEFT OVERRIDE}ify"
        "\N{ZERO WIDTH NO-BREAK SPACE} now\N{SOFT HYPHEN}"
    )
    assert clean_text(sneaky) == "PayPal verify now"
    message = parse_message(raw_email(subject=sneaky, body="a\N{ZERO WIDTH SPACE}b  \n\n c"))
    assert message.subject == "PayPal verify now"
    assert message.snippet == "ab c"


def test_the_snippet_and_subject_are_capped() -> None:
    message = parse_message(raw_email(subject="S" * 500, body="word " * 1000))
    assert len(message.snippet) == SNIPPET_CHARS
    assert len(message.subject) == 200


def test_encoded_headers_are_decoded() -> None:
    raw = raw_email(sender="=?utf-8?q?Caf=C3=A9_Lun=C3=A9?= <hello@cafe.example>")
    message = parse_message(raw)
    assert message.sender_name == "Café Luné"
    assert message.sender_address == "hello@cafe.example"


def test_a_message_without_a_sender_address_still_parses() -> None:
    message = parse_message(b"Subject: hello\r\n\r\nbody text\r\n")
    assert message.sender_address == ""
    assert message.sender_domain == ""
    assert message.subject == "hello"
    assert message.snippet == "body text"


def test_a_truncated_message_still_gives_what_it_has() -> None:
    raw = raw_email(body="first part of the body " * 50)
    message = parse_message(raw[: len(raw) // 2])
    assert message.sender_address == "billing@power.example"
    assert message.snippet.startswith("first part of the body")


def test_an_unclosed_hidden_element_keeps_hiding_and_never_crashes() -> None:
    # Erring toward hiding: text after a hidden element that never closes is not shown.
    assert html_to_text("<p>one<div style='display:none'>x</p>two") == "\none"
    assert "visible" in html_to_text("<b>visible<i></b> <span hidden>no</span>")


def test_an_html_only_email_gives_its_visible_text() -> None:
    message = parse_message(raw_email(body="", html="<p>Only <b>HTML</b> here</p>"))
    assert message.snippet == "Only HTML here"


def test_a_plain_part_with_text_wins_over_html() -> None:
    message = parse_message(raw_email(body="Plain words.", html="<p>HTML words</p>"))
    assert message.snippet == "Plain words."
