"""Boundaries the application owns; adapters implement them.

The text model has real implementations per API protocol plus a deterministic fake.
Provider SDKs, HTTP details and error classes stay in the adapters; the application sees
only ModelResponse and ModelError. The session store is in memory now and moves to a
database later behind the same port.
"""

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from vagent.domain.page import PageState
from vagent.domain.sessions import Session, SessionMessage, SessionSummary
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage

# timeout: no complete answer in time. rate_limited: the provider refused for quota.
# unavailable: provider-side or network failure. rejected: the provider refused the request
# (auth, bad parameters, safety block): retrying will not help. malformed: a response we
# could not read, or no text.
ModelErrorKind = Literal["timeout", "rate_limited", "unavailable", "rejected", "malformed"]


class ModelError(Exception):
    def __init__(self, kind: ModelErrorKind, detail: str, *, status: int | None = None) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind: ModelErrorKind = kind
        self.detail = detail
        self.status = status  # provider HTTP status, when there was one


@dataclass(frozen=True)
class ModelResponse:
    text: str
    usage: Usage | None
    timing: ModelTiming
    reported_model: str | None = None
    finish_reason: str | None = None
    # Usage the provider sends only after the reply is complete (Live: after playback
    # time). The reply is not held for it: the caller awaits it after answering, and it
    # resolves to None if it does not come within the adapter's bound.
    late_usage: Awaitable[Usage | None] | None = None


class TextModelPort(Protocol):
    @property
    def info(self) -> ModelInfo: ...

    async def generate(self, system: str, messages: Sequence[Message]) -> ModelResponse:
        """Generate one reply. Raises ModelError; never retries on its own."""
        ...

    async def aclose(self) -> None: ...


class UnknownSession(Exception):
    """No such session for this site: never created, expired, or another site's."""


class SessionStore(Protocol):
    """Application sessions. The store creates session ids; callers never choose them."""

    async def create(self, site_id: str) -> Session: ...

    async def get(self, session_id: str) -> Session | None:
        """The session, or None if it does not exist or has expired."""
        ...

    async def append(self, session_id: str, messages: Sequence[SessionMessage]) -> None:
        """Add messages to the end. Raises UnknownSession."""
        ...

    async def set_summary(self, session_id: str, summary: SessionSummary, folded: int) -> None:
        """Replace the summary and drop the `folded` oldest messages it now covers.

        Raises UnknownSession.
        """
        ...

    async def set_page(self, session_id: str, page: PageState) -> None:
        """Remember the visitor's latest page state. Raises UnknownSession."""
        ...
