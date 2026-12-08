"""The turn contract: one user message in, one assistant reply out.

Every channel ends at this contract (text now; cascade and realtime later). The server
holds the conversation (an application session); the client sends only the session id it
was given and the new message.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.page import PageState
from vagent.domain.ui_commands import UICommand

Role = Literal["user", "assistant"]

MAX_MESSAGE_CHARS = 2000
# Any message, including one the service builds for the model (user text plus fenced page
# context).
MAX_CONTENT_CHARS = 8000


class Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The site, resolved by the server (from the visitor token over HTTP): no default site.
    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    # The anonymous visitor, set by the server from the verified visitor token (HTTP bodies
    # cannot carry it). None: a trusted in-process caller (evaluations).
    visitor_id: str | None = None
    # Absent on the first turn: the server creates the session and returns its id.
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    # What the visitor sees, when it changed since the last turn; otherwise the session's
    # last page state is used. Untrusted description (see domain/page.py).
    page: PageState | None = None
    # Commerce sites: the shopper's cart token in the shop (see CartConfirmRequest); lets
    # get_cart read the cart the shopper really has. Never logged, traced or stored.
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)


class Usage(BaseModel):
    """Tokens as reported by the provider. Never estimated."""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)


class ModelTiming(BaseModel):
    """Latency of one model call, measured on the streaming path."""

    model_config = ConfigDict(frozen=True)

    ttft_ms: float | None  # None when no text arrived
    generation_ms: float | None  # first to last output
    total_ms: float
    connect_ms: float | None = None  # session setup, for session-based protocols (Live)


class ModelInfo(BaseModel):
    """Which model answered, from which provider, through which protocol."""

    model_config = ConfigDict(frozen=True)

    route: str
    protocol: str
    model_id: str
    # text: a text model; live: a realtime voice model answering a text turn.
    lane: Literal["text", "live"] = "text"
    reported_model: str | None = None  # what the provider says answered (it may reroute)


class ToolUse(BaseModel):
    """A tool the turn used and how it ended (see application/tools/runner.py)."""

    name: str
    status: str


class TurnResult(BaseModel):
    turn_id: str
    session_id: str
    reply: str
    model: ModelInfo
    prompt_version: str
    recent_messages: int  # conversation messages sent verbatim with this turn
    summary_used: bool
    usage: Usage | None
    cost_usd: float | None  # None when the provider reported no usage
    timing: ModelTiming
    tools: list[ToolUse] = []
    # Allow-listed page commands derived from this turn's verified events, in order.
    ui: list[UICommand] = []


# ---- streamed turn events (SSE) -------------------------------------------------------
# A turn can be followed while it runs: these are the events a client receives, in order.
# Small and typed; the widget ignores event types it does not know and rejects unknown
# UI command types.


class _TurnEvent(BaseModel):
    model_config = ConfigDict(frozen=True)


class TurnStarted(_TurnEvent):
    type: Literal["turn_started"] = "turn_started"
    turn_id: str
    session_id: str


class ToolStarted(_TurnEvent):
    """A tool call began ("Searching..."). No arguments: the visitor sees activity only."""

    type: Literal["tool_started"] = "tool_started"
    name: str
    call_id: str


class ToolFinished(_TurnEvent):
    type: Literal["tool_finished"] = "tool_finished"
    name: str
    call_id: str
    status: str


class UICommands(_TurnEvent):
    """Page commands; `seq` numbers the first one (the next ones follow) for acks."""

    type: Literal["ui_commands"] = "ui_commands"
    seq: int
    commands: list[UICommand]


class TextDelta(_TurnEvent):
    type: Literal["assistant_text_delta"] = "assistant_text_delta"
    text: str


class TurnDone(_TurnEvent):
    type: Literal["assistant_done"] = "assistant_done"
    result: TurnResult


class TurnFailed(_TurnEvent):
    type: Literal["error"] = "error"
    code: str
    retryable: bool


TurnEvent = (
    TurnStarted | ToolStarted | ToolFinished | UICommands | TextDelta | TurnDone | TurnFailed
)


class UIAck(BaseModel):
    """What the widget did with one page command (by its `seq` in the turn)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0, le=100)
    type: str = Field(max_length=40)
    # done: executed; failed: the host could not (e.g. product not on the page);
    # rejected: unknown type or invalid; stale: no longer applies (a newer turn started, the
    # visitor moved the page, or the products were never listed by the host).
    status: Literal["done", "failed", "rejected", "stale"]
    detail: str | None = Field(default=None, max_length=120)
    ms: float | None = Field(default=None, ge=0)  # from receipt to done, in the browser


class UIAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    # The anonymous visitor, set by the server from the verified visitor token (HTTP bodies
    # cannot carry it). None: a trusted in-process caller (evaluations).
    visitor_id: str | None = None
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")
    acks: list[UIAck] = Field(min_length=1, max_length=20)


class CartConfirmRequest(BaseModel):
    """The visitor's click on a cart proposal's confirm button.

    `idempotency_key` is made by the widget once per click and reused by its retries;
    the proposal itself is applied at most once whatever the keys.
    """

    model_config = ConfigDict(extra="forbid")

    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    # The anonymous visitor, set by the server from the verified visitor token (HTTP bodies
    # cannot carry it). None: a trusted in-process caller (evaluations).
    visitor_id: str | None = None
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    # Commerce sites: the shopper's cart in the shop, as the storefront in this browser names
    # it (WooCommerce: the Store API Cart-Token). A bearer credential for that one cart:
    # never logged, traced or stored.
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)
