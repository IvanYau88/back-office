import pytest

from hugo.brain.scopes import ScopeError, check_scope, domain_scope, sender_scope, skill_scope


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ("general", "general"),
        (" General ", "general"),
        ("skill:yahoo-triage", "skill:yahoo-triage"),
        ("sender:Lee@Clinic.Example", "sender:lee@clinic.example"),
        ("sender:o'brien+bills@mail.example.co", "sender:o'brien+bills@mail.example.co"),
        ("domain:school.example", "domain:school.example"),
    ],
)
def test_accepted_scopes_are_normalized(scope: str, expected: str) -> None:
    assert check_scope(scope) == expected


@pytest.mark.parametrize(
    "scope",
    [
        "",
        "everyone",
        "skill:",
        "skill:Yahoo Triage",
        "skill:../etc",
        "sender:lee",
        "sender:lee@localhost",
        "sender:a b@c.example",
        "domain:example",
        "domain:exa mple.com",
        "sender:lee@clinic.example\ngeneral",
    ],
)
def test_other_shapes_are_refused(scope: str) -> None:
    with pytest.raises(ScopeError):
        check_scope(scope)


def test_helpers_build_scopes() -> None:
    assert sender_scope("Lee@Clinic.Example") == "sender:lee@clinic.example"
    assert domain_scope("lee@clinic.example") == "domain:clinic.example"
    assert domain_scope("clinic.example") == "domain:clinic.example"
    assert skill_scope("yahoo-triage") == "skill:yahoo-triage"
