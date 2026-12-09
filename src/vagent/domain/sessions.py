"""The application session: our canonical conversation state for one visitor on one site.

It is not a provider session (a Live session or its resume token) and not a transport
connection (an HTTP request, later a WebSocket or WebRTC peer). Those can drop, expire or
change model; the application session is what a turn's context is rebuilt from.

It is working memory: it lives while the visitor talks and expires when idle; a restart
does not end it (it is stored in PostgreSQL). Every session belongs to a tenant and a site,
and to a visitor when the turn came through the widget.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.cart import Cart, CartProposal
from vagent.domain.page import PageState
from vagent.domain.roles import RoleName
from vagent.domain.shopping import ShoppingState
from vagent.domain.turns import Message

# Every turn becomes the same record, whatever channel it came from: one conversation. A
# spoken turn is stored as its finished transcripts; no audio is stored.
Channel = Literal["text", "voice"]


class SessionMessage(Message):
    channel: Channel = "text"
    at: datetime


class SessionSummary(BaseModel):
    """A model-written compression of older messages: conversation state, never shop facts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1)
    covers_messages: int = Field(ge=1)  # all messages folded into it so far
    source: str  # summary prompt version and the model that wrote it
    at: datetime


class Scope(BaseModel):
    """Who a state access acts for, resolved by the server (never taken from a request body):
    the tenant, the site, and the visitor when there is one. Every store call carries it, and
    the store answers only with state of that scope."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    site_id: str
    # None: a trusted in-process caller (an evaluation) without a visitor.
    visitor_id: str | None = None


class SessionKey(BaseModel):
    """A session as the store addresses it: its id within its scope."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: Scope
    session_id: str


class RecommendationSet(BaseModel):
    """The products the agent last recommended, in its own order: what an unqualified "the
    second one" means. It comes from verified results (the turn's page commands), never from
    the browser, and it is kept apart from the page's order (PageState.visible)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    set_id: str = Field(min_length=1, max_length=40)
    product_ids: tuple[str, ...] = Field(min_length=1, max_length=10)
    turn_id: str = Field(min_length=1, max_length=40)
    page_rev: int | None = None  # the page (context revision) it was planned against
    at_message: int = Field(ge=0)  # session messages before it: how long ago it was made


class Session(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str
    tenant_id: str
    site_id: str
    visitor_id: str | None = None
    created_at: datetime
    # Messages not yet folded into the summary, oldest first.
    messages: tuple[SessionMessage, ...] = ()
    summary: SessionSummary | None = None
    # The last page state the widget sent: it sends a new one only when the page changed.
    page: PageState | None = None
    # The fake shop cart of this visit (P3): changed only by confirmed effects.
    cart: Cart = Cart()
    # Cart lines the agent offered in this visit, newest last (bounded by the cart service).
    proposals: tuple[CartProposal, ...] = ()
    # The role that answered the last routed turn: a short follow-up continues it.
    role: RoleName | None = None
    recommendation: RecommendationSet | None = None
    # What the visit is about (context.shopping_state); None: nothing kept yet, or off.
    shopping: ShoppingState | None = None

    @property
    def message_count(self) -> int:
        """Messages of the conversation so far, those folded into its summary included."""
        return (self.summary.covers_messages if self.summary else 0) + len(self.messages)

    @property
    def key(self) -> SessionKey:
        scope = Scope(tenant_id=self.tenant_id, site_id=self.site_id, visitor_id=self.visitor_id)
        return SessionKey(scope=scope, session_id=self.session_id)
