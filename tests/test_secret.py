import json
import logging
import pickle

import pytest

from hugo.secret import REDACTED, Secret

VALUE = "app-password-1234"


def test_every_text_form_is_redacted() -> None:
    secret = Secret(VALUE)
    for text in (str(secret), repr(secret), f"{secret}", f"{secret:>30}"):
        assert VALUE not in text
        assert REDACTED in text


def test_reveal_returns_the_value() -> None:
    assert Secret(VALUE).reveal() == VALUE


def test_logging_never_shows_the_value(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        logging.getLogger("hugo.test").info("signing in with %s", Secret(VALUE))
    assert VALUE not in caplog.text


def test_it_cannot_be_pickled_or_serialized() -> None:
    with pytest.raises(TypeError):
        pickle.dumps(Secret(VALUE))
    with pytest.raises(TypeError):
        json.dumps(Secret(VALUE))


def test_exceptions_that_mention_it_stay_redacted() -> None:
    error = RuntimeError(f"login failed for {Secret(VALUE)}")
    assert VALUE not in str(error)


@pytest.mark.parametrize("value", ["", None, 5])
def test_empty_or_non_text_values_are_refused(value: object) -> None:
    with pytest.raises(ValueError, match="non-empty string"):
        Secret(value)  # type: ignore[arg-type]
