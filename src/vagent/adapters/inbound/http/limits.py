"""Edge limits for a public deployment: who is asking, how often, and how much in a day.

Every turn may cost a model call on a shared quota, so turns are admitted per client IP
and per site (token buckets), and all turns together, and each site's, up to a daily cap
(UTC day). Turns running at once are bounded too (TurnSlots): past that the caller hears
"busy" at once instead of queueing for a database connection until it times out. All of it
is in process memory, like sessions (one worker; D-030): a restart refills the buckets.

The client IP is the direct peer, unless that peer is a configured trusted proxy (the
tunnel or edge in front); only then is the proxy's client-IP header believed. A header
from anyone else is ignored, so a visitor cannot pick their own rate-limit bucket.
"""

import ipaddress
import math
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import structlog
from fastapi import HTTPException, Request, status
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vagent.config import LimitSettings

logger = structlog.stdlib.get_logger("vagent.http")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
DAY_S = 86400
BUSY_RETRY_S = 3  # a turn lasts a few seconds
# Past this many tracked keys, buckets that have refilled completely are forgotten (they
# hold no state a new bucket would not), so memory stays bounded under many addresses.
_PRUNE_AT = 10_000


def client_ip(request: Request, trusted: Sequence[IPNetwork], header: str) -> str:
    """The client a request's limits count against: an IPv4 address, or an IPv6 /64."""
    peer = request.client.host if request.client else ""
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not any(peer_ip in network for network in trusted):
        return _subject(peer_ip)
    # A proxy that appends (X-Forwarded-For) puts the address it saw last.
    claimed = request.headers.get(header, "").rsplit(",", 1)[-1].strip()
    try:
        return _subject(ipaddress.ip_address(claimed))
    except ValueError:
        return _subject(peer_ip)


def _subject(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ipaddress.IPv6Network((address, 64), strict=False))


@dataclass
class _Bucket:
    per_minute: int
    tokens: float
    at: float

    def refill(self, now: float) -> float:
        return min(self.per_minute, self.tokens + (now - self.at) * self.per_minute / 60)


class LimitExceeded(Exception):
    def __init__(self, scope: str, retry_after_s: int) -> None:
        super().__init__(scope)
        self.scope = scope  # "ip", "site", "daily_cap" or "site_daily_cap"
        self.retry_after_s = retry_after_s


class TurnLimits:
    """Admit a turn or raise LimitExceeded. A refused turn takes nothing from any limit."""

    def __init__(self, settings: LimitSettings, clock: Callable[[], float] = time.time) -> None:
        self._settings = settings
        self._clock = clock
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._day = -1
        self._day_turns: Counter[str] = Counter()  # by site

    def admit_bootstrap(self, ip: str) -> None:
        """A bucket of its own: page loads must not use up the visitor's turns."""
        now = self._clock()
        per_minute = self._settings.bootstraps_per_minute_per_ip
        bucket = self._buckets.setdefault(("bootstrap", ip), _Bucket(per_minute, per_minute, now))
        bucket.tokens, bucket.at = bucket.refill(now), now
        if bucket.tokens < 1:
            raise LimitExceeded("ip", math.ceil((1 - bucket.tokens) * 60 / per_minute))
        bucket.tokens -= 1

    def admit(self, ip: str, site_id: str) -> None:
        now = self._clock()
        day = int(now // DAY_S)
        if day != self._day:
            self._day, self._day_turns = day, Counter()
        for scope, cap, used in (
            ("daily_cap", self._settings.daily_turn_cap, self._day_turns.total()),
            (
                "site_daily_cap",
                self._settings.daily_turn_cap_per_site,
                self._day_turns[site_id],
            ),
        ):
            if cap and used >= cap:
                raise LimitExceeded(scope, math.ceil((day + 1) * DAY_S - now))
        checks = (
            (("ip", ip), self._settings.turns_per_minute_per_ip),
            (("site", site_id), self._settings.turns_per_minute_per_site),
        )
        buckets = []
        for key, per_minute in checks:
            bucket = self._buckets.setdefault(key, _Bucket(per_minute, per_minute, now))
            bucket.tokens, bucket.at = bucket.refill(now), now
            if bucket.tokens < 1:
                raise LimitExceeded(key[0], math.ceil((1 - bucket.tokens) * 60 / per_minute))
            buckets.append(bucket)
        for bucket in buckets:
            bucket.tokens -= 1
        self._day_turns[site_id] += 1
        if len(self._buckets) > _PRUNE_AT:
            full = [key for key, b in self._buckets.items() if b.refill(now) >= b.per_minute]
            for key in full:
                del self._buckets[key]


class TurnSlots:
    """The turns running now, at most `limit`."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self.running = 0

    def take(self) -> None:
        """A slot for one turn (give it back with `free`), or raise the 503 to send."""
        if self.running >= self._limit:
            logger.warning("turn refused: busy", running=self.running)
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                {"code": "busy", "retry_after_s": BUSY_RETRY_S},
                headers={"Retry-After": str(BUSY_RETRY_S)},
            )
        self.running += 1

    def free(self) -> None:
        self.running -= 1


def limit_bootstrap(request: Request) -> None:
    """Admit a widget bootstrap (each may create a visitor), or raise a 429."""
    settings = request.app.state.settings
    ip = client_ip(request, settings.http.trusted_proxies, settings.http.client_ip_header)
    try:
        request.app.state.limits.admit_bootstrap(ip)
    except LimitExceeded as limit:
        logger.warning("bootstrap limited", retry_after_s=limit.retry_after_s)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            {"code": "rate_limited", "scope": limit.scope, "retry_after_s": limit.retry_after_s},
            headers={"Retry-After": str(limit.retry_after_s)},
        ) from limit


def limit_turn(request: Request, site_id: str) -> None:
    """Admit the turn, or raise the 429 to send instead (before any model call)."""
    settings = request.app.state.settings
    ip = client_ip(request, settings.http.trusted_proxies, settings.http.client_ip_header)
    try:
        request.app.state.limits.admit(ip, site_id)
    except LimitExceeded as limit:
        # No address in the log: the scope and site say which limit, and that is enough.
        logger.warning("turn limited", scope=limit.scope, site_id=site_id,
                       retry_after_s=limit.retry_after_s)  # fmt: skip
        code = "demo_resting" if limit.scope.endswith("daily_cap") else "rate_limited"
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            {"code": code, "scope": limit.scope, "retry_after_s": limit.retry_after_s},
            headers={"Retry-After": str(limit.retry_after_s)},
        ) from limit


class BodyTooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Refuse request bodies over `max_bytes`: 413 when the declared length is over it;
    a body sent without a length is cut off once it passes the limit (the endpoint cannot
    read it, and FastAPI answers 400)."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            too_large = JSONResponse({"detail": {"code": "body_too_large"}}, status_code=413)
            await too_large(scope, receive, send)
            return
        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise BodyTooLarge
            return message

        await self.app(scope, counted, send)
