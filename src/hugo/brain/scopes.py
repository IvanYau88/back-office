"""Scopes: the one shape memory is filed and looked up under.

A scope is one of:

- `general`: true for every job.
- `skill:<name>`: true for one skill, such as `skill:yahoo-triage`.
- `sender:<address>`: about one email address, in lowercase.
- `domain:<domain>`: about one sender domain, in lowercase.

Lookups match scopes exactly, so what the retrieval gate finds is predictable and testable.
"""

import re

SCOPE_KINDS = ("general", "skill", "sender", "domain")

_SKILL = re.compile(r"skill:[a-z0-9][a-z0-9-]{0,63}")
_SENDER = re.compile(r"sender:[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)+")
_DOMAIN = re.compile(r"domain:[a-z0-9-]+(\.[a-z0-9-]+)+")


class ScopeError(ValueError):
    """A scope that does not have one of the fixed shapes."""


def check_scope(scope: str) -> str:
    """`scope` in its one accepted form, or `ScopeError`."""
    if not isinstance(scope, str):
        raise ScopeError("a scope must be text")
    normalized = scope.strip().lower()
    if normalized == "general" or any(
        pattern.fullmatch(normalized) for pattern in (_SKILL, _SENDER, _DOMAIN)
    ):
        return normalized
    raise ScopeError(
        f"{scope!r} is not a scope: use general, skill:<name>, sender:<address>, or domain:<domain>"
    )


def sender_scope(address: str) -> str:
    return check_scope(f"sender:{address}")


def domain_scope(address_or_domain: str) -> str:
    domain = address_or_domain.rsplit("@", 1)[-1]
    return check_scope(f"domain:{domain}")


def skill_scope(name: str) -> str:
    return check_scope(f"skill:{name}")
