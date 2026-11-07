"""Visitor tokens: what the server signed is all a browser can claim."""

import base64
import json

import pytest

from vagent.application.identity import InvalidToken, VisitorTokens
from vagent.domain.sessions import Scope

SECRET = b"s" * 32
VISITOR = Scope(
    tenant_id="demo", site_id="demo-perfume", visitor_id="0f7c1a3e-1111-4222-8333-444455556666"
)


class Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_a_token_carries_back_the_scope_it_was_issued_for() -> None:
    tokens = VisitorTokens(SECRET, lifetime_s=60)

    assert tokens.verify(tokens.issue(VISITOR).token) == VISITOR


def test_a_token_from_another_secret_is_refused() -> None:
    forged = VisitorTokens(b"x" * 32, lifetime_s=60).issue(VISITOR).token

    with pytest.raises(InvalidToken):
        VisitorTokens(SECRET, lifetime_s=60).verify(forged)


def test_editing_the_claims_breaks_the_signature() -> None:
    # A visitor rewrites its token to speak for another site and keeps the signature.
    tokens = VisitorTokens(SECRET, lifetime_s=60)
    version, body, signature = tokens.issue(VISITOR).token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    claims["s"] = "demo-electronics"
    edited = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    with pytest.raises(InvalidToken):
        tokens.verify(f"{version}.{edited}.{signature}")


def test_a_token_ends_at_its_expiry() -> None:
    clock = Clock()
    tokens = VisitorTokens(SECRET, lifetime_s=60, clock=clock)
    token = tokens.issue(VISITOR).token
    clock.now += 60

    with pytest.raises(InvalidToken, match="expired"):
        tokens.verify(token)


@pytest.mark.parametrize("token", ["", "v1", "v1..", "v2.e30.AAAA", "v1.%%%.@@@", "v1.e30.AAAA"])
def test_malformed_tokens_are_refused(token: str) -> None:
    with pytest.raises(InvalidToken):
        VisitorTokens(SECRET, lifetime_s=60).verify(token)


def test_a_short_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        VisitorTokens(b"short", lifetime_s=60)
