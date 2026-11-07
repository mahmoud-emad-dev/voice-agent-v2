"""Visitor tokens: the server's signed statement of who a widget speaks for.

At bootstrap the server resolves the site from its own registry (the tenant comes with it)
and the anonymous visitor (a new one, or the one an earlier valid token names), and signs
that Scope with HMAC-SHA256. Every later call takes its scope from the token: a browser
cannot pick another tenant, site or visitor by editing a request, because it cannot sign.

The token is a bearer credential for its visitor, kept in the site's local storage. It
proves integrity, not who the person is (no login here): anyone holding it acts as that
anonymous visitor, as anyone holding a session id acts in that session.

Format: v1.<base64url JSON claims>.<base64url signature>, claims t (tenant), s (site),
v (visitor), exp (unix seconds).
"""

import base64
import binascii
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from vagent.domain.sessions import Scope


class InvalidToken(Exception):
    """Malformed, forged, expired, or for a site this server does not have."""


@dataclass(frozen=True)
class IssuedToken:
    token: str
    expires_at: int  # unix seconds


class VisitorTokens:
    def __init__(
        self, secret: bytes, *, lifetime_s: int, clock: Callable[[], float] = time.time
    ) -> None:
        if len(secret) < 32:
            raise ValueError("the token secret needs at least 32 bytes")
        self._secret = secret
        self._lifetime_s = lifetime_s
        self._clock = clock

    def issue(self, scope: Scope) -> IssuedToken:
        if scope.visitor_id is None:
            raise ValueError("a visitor token names a visitor")
        expires_at = int(self._clock()) + self._lifetime_s
        claims = {"t": scope.tenant_id, "s": scope.site_id, "v": scope.visitor_id}
        body = _b64(json.dumps({**claims, "exp": expires_at}, separators=(",", ":")).encode())
        return IssuedToken(f"v1.{body}.{_b64(self._sign(body))}", expires_at)

    def verify(self, token: str) -> Scope:
        """The scope the token was issued for. Raises InvalidToken."""
        version, _, rest = token.partition(".")
        body, _, signature = rest.partition(".")
        if version != "v1" or not body or not signature:
            raise InvalidToken("malformed")
        try:
            given = _unb64(signature)
            claims = json.loads(_unb64(body))
        except (ValueError, binascii.Error) as error:
            raise InvalidToken("malformed") from error
        # Compare signatures in constant time before trusting any claim.
        if not hmac.compare_digest(given, self._sign(body)):
            raise InvalidToken("bad signature")
        if not isinstance(claims, dict) or not isinstance(claims.get("exp"), int):
            raise InvalidToken("malformed")
        if claims["exp"] <= self._clock():
            raise InvalidToken("expired")
        try:
            return Scope(tenant_id=claims["t"], site_id=claims["s"], visitor_id=claims["v"])
        except (KeyError, ValueError) as error:
            raise InvalidToken("malformed") from error

    def _sign(self, body: str) -> bytes:
        return hmac.new(self._secret, f"v1.{body}".encode(), hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
