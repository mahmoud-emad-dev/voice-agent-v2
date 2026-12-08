"""In-memory session store, for development without a database and for fast tests.

One process, bounded, lost on restart: deployments use the PostgreSQL store (settings refuse
a deployment without a database). Same contract as that store: every access is scoped, a
session of another scope is answered like a missing one, and one turn at a time holds a
session's lease.

Bounds: sessions expire after `idle_ttl_s` without a write, and past `max_sessions` the
least recently used session is evicted, so memory cannot grow without limit. Session ids
are 128-bit random tokens made here; a client cannot choose one.
"""

import secrets
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from vagent.application.ports import LeaseLost, UnknownSession
from vagent.domain.memory import Preference, PreferenceKey
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, Session, SessionKey, SessionMessage, SessionSummary


class InMemorySessionStore:
    def __init__(
        self,
        *,
        idle_ttl_s: float,
        max_sessions: int,
        lease_ttl_s: float = 120,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_ttl_s = idle_ttl_s
        self._max_sessions = max_sessions
        self._lease_ttl_s = lease_ttl_s
        self._clock = clock
        # session id -> (session, last used); oldest use first.
        self._sessions: OrderedDict[str, tuple[Session, float]] = OrderedDict()
        self._leases: dict[str, tuple[str, float]] = {}  # session id -> (token, until)

    async def create(self, scope: Scope) -> Session:
        self._expire()
        while len(self._sessions) >= self._max_sessions:
            self._sessions.popitem(last=False)
        session = Session(
            session_id=secrets.token_urlsafe(16),
            tenant_id=scope.tenant_id,
            site_id=scope.site_id,
            visitor_id=scope.visitor_id,
            created_at=datetime.now(UTC),
        )
        self._put(session)
        return session

    async def get(self, scope: Scope, session_id: str) -> Session | None:
        self._expire()
        entry = self._sessions.get(session_id)
        if entry is None or entry[0].key.scope != scope:
            return None
        return entry[0]

    async def append(
        self, key: SessionKey, messages: Sequence[SessionMessage], *, lease: str | None = None
    ) -> None:
        session = self._live(key)
        self._fence(key, lease)
        self._put(session.model_copy(update={"messages": (*session.messages, *messages)}))

    async def set_summary(
        self, key: SessionKey, summary: SessionSummary, folded: int, *, lease: str | None = None
    ) -> None:
        session = self._live(key)
        self._fence(key, lease)
        if not 0 <= folded <= len(session.messages):
            raise ValueError(f"cannot fold {folded} of {len(session.messages)} messages")
        update = {"summary": summary, "messages": session.messages[folded:]}
        self._put(session.model_copy(update=update))

    async def set_page(self, key: SessionKey, page: PageState) -> None:
        session = self._live(key)
        self._put(session.model_copy(update={"page": page}))

    async def update(self, key: SessionKey, change: Callable[[Session], Session]) -> Session:
        # No await between read and write: in one event loop nothing else runs in between.
        current = self._live(key)
        session = change(current)
        if (session.messages, session.summary) != (current.messages, current.summary):
            raise ValueError("update changes page, cart, offers, role and recommendation only")
        self._put(session)
        return session

    async def claim_turn(self, key: SessionKey) -> str | None:
        session = self._live(key)
        held = self._leases.get(key.session_id)
        if held and held[1] > self._clock():
            return None
        self._put(session)  # activity: moves the idle expiry
        token = secrets.token_urlsafe(12)
        self._leases[key.session_id] = (token, self._clock() + self._lease_ttl_s)
        return token

    async def release_turn(self, key: SessionKey, token: str) -> None:
        held = self._leases.get(key.session_id)
        if held and held[0] == token:
            del self._leases[key.session_id]

    def _fence(self, key: SessionKey, lease: str | None) -> None:
        held = self._leases.get(key.session_id)
        if lease is not None and (held is None or held[0] != lease):
            raise LeaseLost(key.session_id)

    def _live(self, key: SessionKey) -> Session:
        self._expire()
        entry = self._sessions.get(key.session_id)
        if entry is None or entry[0].key.scope != key.scope:
            raise UnknownSession(key.session_id)
        return entry[0]

    def _put(self, session: Session) -> None:
        # Sessions are frozen: a caller holding one can never change what the store holds.
        self._sessions[session.session_id] = (session, self._clock())
        self._sessions.move_to_end(session.session_id)

    def _expire(self) -> None:
        cutoff = self._clock() - self._idle_ttl_s
        while self._sessions:
            session_id, (_, used) = next(iter(self._sessions.items()))
            if used > cutoff:
                break
            del self._sessions[session_id]
            self._leases.pop(session_id, None)


class InMemoryVisitorStore:
    """Visitors of one process (development without a database); lost on restart."""

    def __init__(self) -> None:
        self._visitors: set[tuple[str, str, str]] = set()

    async def create(self, tenant_id: str, site_id: str) -> Scope:
        scope = Scope(tenant_id=tenant_id, site_id=site_id, visitor_id=str(uuid.uuid4()))
        self._visitors.add((tenant_id, site_id, str(scope.visitor_id)))
        return scope

    async def touch(self, scope: Scope) -> bool:
        return (scope.tenant_id, scope.site_id, str(scope.visitor_id)) in self._visitors

    async def delete(self, scope: Scope) -> bool:
        # Development only: the id is forgotten, so its token stops working; its sessions
        # and preferences in this process's memory are unreachable and go with the process.
        found = (scope.tenant_id, scope.site_id, str(scope.visitor_id))
        if found not in self._visitors:
            return False
        self._visitors.discard(found)
        return True


class InMemoryPreferenceStore:
    """Preferences of one process (development without a database); lost on restart."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._prefs: dict[tuple[str, str, str], dict[str, Preference]] = {}
        self._clock = clock

    def _of(self, scope: Scope) -> dict[str, Preference]:
        return self._prefs.setdefault((scope.tenant_id, scope.site_id, str(scope.visitor_id)), {})

    async def current(self, scope: Scope) -> list[Preference]:
        now = self._clock()
        live = [p for p in self._of(scope).values() if p.expires_at > now]
        return sorted(live, key=lambda p: p.updated_at, reverse=True)

    async def put(self, scope: Scope, preference: Preference) -> bool:
        prefs = self._of(scope)
        held = prefs.get(preference.key)
        if (
            held is not None
            and held.kind == "explicit"
            and preference.kind == "inferred"
            and held.expires_at > self._clock()
        ):
            return False
        prefs[preference.key] = preference
        return True

    async def forget(self, scope: Scope, key: PreferenceKey) -> bool:
        return self._of(scope).pop(key, None) is not None


class InMemoryVoiceUsage:
    """Voice seconds per visitor and UTC day, in this process (development and tests)."""

    def __init__(self) -> None:
        self._seconds: dict[tuple[str, str, str, str], int] = {}

    async def add(self, scope: Scope, seconds: int) -> None:
        if scope.visitor_id is None or seconds <= 0:
            return
        key = (_today(), scope.tenant_id, scope.site_id, scope.visitor_id)
        self._seconds[key] = self._seconds.get(key, 0) + seconds

    async def today(self, scope: Scope) -> tuple[int, int]:
        day, mine, site = _today(), 0, 0
        for (d, tenant, site_id, visitor), seconds in self._seconds.items():
            if (d, tenant, site_id) == (day, scope.tenant_id, scope.site_id):
                site += seconds
                mine += seconds if visitor == scope.visitor_id else 0
        return mine, site


def _today() -> str:
    return datetime.now(UTC).date().isoformat()
