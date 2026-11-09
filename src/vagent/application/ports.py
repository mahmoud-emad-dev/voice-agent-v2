"""Boundaries the application owns; adapters implement them.

The text model has real implementations per API protocol plus a deterministic fake.
Provider SDKs, HTTP details and error classes stay in the adapters; the application sees
only ModelResponse, ModelError and the provider-neutral tool types (ToolDeclaration,
ToolCall, ToolReply). The session store has a PostgreSQL implementation for every
deployment and an in-memory one for development and fast tests.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from vagent.domain.commerce import ItemRef, LiveOffer, OrderProof, OrderView, ProviderCart
from vagent.domain.memory import Preference, PreferenceKey
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, Session, SessionKey, SessionMessage, SessionSummary
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage

# timeout: no complete answer in time. rate_limited: the provider refused for quota.
# unavailable: provider-side or network failure. rejected: the provider refused the request
# (auth, bad parameters, safety block): retrying will not help. malformed: a response we
# could not read, or no text.
ModelErrorKind = Literal["timeout", "rate_limited", "unavailable", "rejected", "malformed"]


class ModelError(Exception):
    def __init__(
        self,
        kind: ModelErrorKind,
        detail: str,
        *,
        status: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind: ModelErrorKind = kind
        self.detail = detail
        self.status = status  # provider HTTP status, when there was one
        self.retry_after_s = retry_after_s  # the provider's own "try again in", when given


@dataclass(frozen=True)
class ModelResponse:
    text: str
    usage: Usage | None
    timing: ModelTiming
    reported_model: str | None = None
    finish_reason: str | None = None
    model_calls: int = 1  # provider requests this reply took (more with tool rounds)
    # Usage the provider sends only after the reply is complete (Live: after playback
    # time). The reply is not held for it: the caller awaits it after answering, and it
    # resolves to None if it does not come within the adapter's bound.
    late_usage: Awaitable[Usage | None] | None = None


@dataclass(frozen=True)
class ToolDeclaration:
    """A tool as the model sees it. `parameters` is a flat JSON Schema object the
    application owns; adapters translate it to their provider's format."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """A tool call as the provider sent it, before any validation."""

    id: str  # the provider's call id (made up by the adapter if the provider sends none)
    name: str
    arguments: Mapping[str, Any] | str  # a JSON string when the provider sends one


@dataclass(frozen=True)
class ToolReply:
    """What goes back to the model for one call: a compact JSON object."""

    call_id: str
    name: str
    content: Mapping[str, Any]


class ToolHandler(Protocol):
    """The tools of one turn. The adapter calls it for each batch of calls the model makes
    and sends the replies back the way its protocol does (a new request, or the same
    socket). Bounds, validation and execution are the handler's, not the adapter's."""

    @property
    def declarations(self) -> Sequence[ToolDeclaration]: ...

    @property
    def exhausted(self) -> bool:
        """True once the tool round limit is reached: adapters that can, stop offering
        tools; any further call is answered with a limit error."""
        ...

    async def __call__(self, calls: Sequence[ToolCall]) -> Sequence[ToolReply]: ...


# Receives the visible reply text as it streams.
TextSink = Callable[[str], None]


class TextModelPort(Protocol):
    @property
    def info(self) -> ModelInfo: ...

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        """Generate one reply, calling `tools` as often as the model asks for them.

        `on_text` receives the visible reply as it streams. Raises ModelError and never
        retries on its own; exceptions raised by `tools` propagate unchanged.
        """
        ...

    async def aclose(self) -> None: ...


EmbedTask = Literal["query", "document"]


@dataclass(frozen=True)
class EmbeddingInfo:
    route: str  # who serves it: "gemini", "openrouter", a local server...
    model_id: str
    dims: int
    price_per_m: float = 0.0  # list price per million input tokens

    @property
    def key(self) -> str:
        """Identity of the vector space: vectors from different keys are not comparable."""
        return f"{self.route}/{self.model_id}@{self.dims}"


@dataclass(frozen=True)
class Embeddings:
    vectors: list[list[float]]  # one per input text, in order, unit length
    tokens: int | None  # input tokens the provider counted, when it reports them


class EmbeddingPort(Protocol):
    """Text -> vectors. Queries and documents may be embedded differently (task types or
    prefixes); the adapter owns that provider detail, callers say only which one it is.
    Raises ModelError (same kinds as the text model) and never retries on its own."""

    @property
    def info(self) -> EmbeddingInfo: ...

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings: ...

    async def aclose(self) -> None: ...


class UnknownSession(Exception):
    """No such session in this scope: never created, expired, or another tenant's, site's or
    visitor's (all answered alike, so a caller learns nothing about other scopes)."""


class StateUnavailable(Exception):
    """The state store cannot answer now (down, restarting, overloaded). Nothing was
    changed by the failed call; the caller may try again shortly."""


class LeaseLost(Exception):
    """A turn's lease ended (it ran past the lease time and another turn claimed the session):
    its writes are refused, so two turns can never both append."""


class PreferenceStore(Protocol):
    """A visitor's stored preferences on one site. Every call is scoped to the visitor."""

    async def current(self, scope: Scope) -> list[Preference]:
        """The visitor's preferences that have not expired, newest first."""
        ...

    async def put(self, scope: Scope, preference: Preference) -> bool:
        """Store it, replacing the visitor's value for that key; an inferred preference never
        replaces an explicit one that is still valid (False then)."""
        ...

    async def forget(self, scope: Scope, key: PreferenceKey) -> bool:
        """Delete the visitor's preference for `key`; False when there was none."""
        ...


class UnknownVisitor(Exception):
    """The visitor a valid token names no longer exists (deleted, or past retention): the
    widget asks for a new token."""


class VisitorStore(Protocol):
    """Anonymous visitors of a site: the stable identity before any login."""

    async def create(self, tenant_id: str, site_id: str) -> Scope:
        """A new visitor of the site; the scope names it."""
        ...

    async def touch(self, scope: Scope) -> bool:
        """Record that the visitor is back; False if it no longer exists."""
        ...

    async def delete(self, scope: Scope) -> bool:
        """Delete the visitor and everything it owns (sessions, messages, preferences);
        False if it did not exist."""
        ...


class SessionStore(Protocol):
    """Application sessions, always addressed within a server-resolved Scope.

    The store creates session ids; callers never choose them. Every write is its own short
    transaction and moves the session's idle expiry; no model call ever runs inside one.
    """

    async def create(self, scope: Scope) -> Session:
        """A new session in the scope. Raises UnknownVisitor if its visitor is gone."""
        ...

    async def get(self, scope: Scope, session_id: str) -> Session | None:
        """The session, or None if it does not exist in this scope or has expired."""
        ...

    async def append(
        self, key: SessionKey, messages: Sequence[SessionMessage], *, lease: str | None = None
    ) -> None:
        """Add messages to the end, in order. A turn passes its lease: the write happens only
        while the session still holds it (LeaseLost otherwise). Raises UnknownSession."""
        ...

    async def set_summary(
        self, key: SessionKey, summary: SessionSummary, folded: int, *, lease: str | None = None
    ) -> None:
        """Replace the summary and drop the `folded` oldest messages it now covers, together.

        Fenced by `lease` like append. Raises UnknownSession, LeaseLost, or ValueError when
        fewer messages are stored.
        """
        ...

    async def set_page(self, key: SessionKey, page: PageState) -> None:
        """Remember the visitor's latest page state. Raises UnknownSession."""
        ...

    async def update(self, key: SessionKey, change: Callable[[Session], Session]) -> Session:
        """Replace the session state (page, cart, offers) with `change(session)` atomically: no
        other write lands in between, so check-then-write effects (a cart confirmation)
        happen once. `change` must not block and must leave messages and summary alone
        (ValueError otherwise). Returns the new session. Raises UnknownSession.
        """
        ...

    async def claim_turn(self, key: SessionKey) -> str | None:
        """Start a turn: a lease token, or None while another turn of the session holds one.

        One turn at a time per session, across processes. A lease ends at release_turn, or
        by itself after the store's lease time (a crashed process cannot block a session for
        longer); a turn's own writes name its lease, so a turn that outlived it cannot write.
        Claiming is activity: it moves the idle expiry. Raises UnknownSession.
        """
        ...

    async def release_turn(self, key: SessionKey, token: str) -> None:
        """End the turn holding `token` (nothing happens if its lease has already gone)."""
        ...


class CommercePort(Protocol):
    """A site's commerce backend: the authority for volatile shop facts and the shopper's cart.

    Kept to what the application does: read live terms, add a confirmed line to the
    shopper's cart and read that cart back, and read an order the shopper proves is theirs.
    Two implementations: WooCommerce, and the fixture adapter (tests, offline evaluation).
    Reads may be retried inside the adapter within its time budget; an effect never is.
    """

    async def live_offers(self, refs: Sequence[ItemRef]) -> dict[ItemRef, LiveOffer]:
        """Current terms of each item. An item the backend no longer sells (deleted,
        unpublished, unknown) is absent. Raises CommerceError when the backend cannot answer."""
        ...

    async def read_cart(self, handle: str | None) -> ProviderCart:
        """The cart `handle` names; a new empty cart (with its new handle) when None, or when
        the backend no longer knows the handle. Raises CommerceError."""
        ...

    async def add_to_cart(self, handle: str, ref: ItemRef, quantity: int) -> ProviderCart:
        """Add `quantity` of the item to the cart and return the cart as the backend now
        holds it. Raises CommerceError when the backend refused (nothing changed), and
        EffectOutcomeUnknown when the request may have reached it without an answer."""
        ...

    async def order(self, proof: OrderProof) -> OrderView | None:
        """The order, if the proof matches it; None otherwise (wrong number, key or email are
        indistinguishable). Raises CommerceError when the backend cannot answer."""
        ...

    async def aclose(self) -> None: ...
