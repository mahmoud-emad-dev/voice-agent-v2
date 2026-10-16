"""The application session: our canonical conversation state for one visitor on one site.

It is not a provider session (a Live session or its resume token) and not a transport
connection (an HTTP request, later a WebSocket or WebRTC peer). Those can drop, expire or
change model; the application session is what a turn's context is rebuilt from.

It is working memory only: it lives while the visitor talks and expires when idle. No
durable preferences, no permanent transcripts.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.cart import Cart, CartProposal
from vagent.domain.page import PageState
from vagent.domain.turns import Message

# Every turn becomes the same record, whatever channel it came from; voice transcripts get
# their own channel values when the voice channels arrive. No audio is stored.
Channel = Literal["text"]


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


class Session(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str
    site_id: str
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
