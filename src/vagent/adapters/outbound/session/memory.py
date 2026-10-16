"""In-memory session store: one process, bounded, sessions expire when idle.

Good enough while the service runs as one process. A restart or a second worker loses or
splits sessions; a database-backed store replaces this one behind the same port.

Bounds: sessions expire after `idle_ttl_s` without a turn, and past `max_sessions` the
least recently used session is evicted, so memory cannot grow without limit. Session ids
are 128-bit random tokens made here; a client cannot choose one.
"""

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from vagent.application.ports import UnknownSession
from vagent.domain.page import PageState
from vagent.domain.sessions import Session, SessionMessage, SessionSummary


class InMemorySessionStore:
    def __init__(
        self,
        *,
        idle_ttl_s: float,
        max_sessions: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_ttl_s = idle_ttl_s
        self._max_sessions = max_sessions
        self._clock = clock
        # session id -> (session, last used); oldest use first.
        self._sessions: OrderedDict[str, tuple[Session, float]] = OrderedDict()

    async def create(self, site_id: str) -> Session:
        self._expire()
        while len(self._sessions) >= self._max_sessions:
            self._sessions.popitem(last=False)
        session = Session(
            session_id=secrets.token_urlsafe(16), site_id=site_id, created_at=datetime.now(UTC)
        )
        self._put(session)
        return session

    async def get(self, session_id: str) -> Session | None:
        self._expire()
        entry = self._sessions.get(session_id)
        return entry[0] if entry else None

    async def append(self, session_id: str, messages: Sequence[SessionMessage]) -> None:
        session = self._live(session_id)
        self._put(session.model_copy(update={"messages": (*session.messages, *messages)}))

    async def set_summary(self, session_id: str, summary: SessionSummary, folded: int) -> None:
        session = self._live(session_id)
        if not 0 <= folded <= len(session.messages):
            raise ValueError(f"cannot fold {folded} of {len(session.messages)} messages")
        update = {"summary": summary, "messages": session.messages[folded:]}
        self._put(session.model_copy(update=update))

    async def set_page(self, session_id: str, page: PageState) -> None:
        session = self._live(session_id)
        self._put(session.model_copy(update={"page": page}))

    async def update(self, session_id: str, change: Callable[[Session], Session]) -> Session:
        # No await between read and write: in one event loop nothing else runs in between.
        session = change(self._live(session_id))
        self._put(session)
        return session

    def _live(self, session_id: str) -> Session:
        self._expire()
        entry = self._sessions.get(session_id)
        if entry is None:
            raise UnknownSession(session_id)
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
