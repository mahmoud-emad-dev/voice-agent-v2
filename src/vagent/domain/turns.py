"""The turn contract: one user message in, one assistant reply out.

Every channel ends at this contract (text now; cascade and realtime later). P1 history is
held by the client and sent with each request; nothing is stored on the server.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["user", "assistant"]

MAX_MESSAGE_CHARS = 2000
# Hard limits on what a client may send; the history policy then keeps a smaller window.
MAX_HISTORY_MESSAGES = 50
# Any message, including one the service builds for the model (user text plus fenced page
# context).
MAX_CONTENT_CHARS = 8000


class Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Tenant/site identity from the first turn: there is no default site.
    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    history: list[Message] = Field(default=[], max_length=MAX_HISTORY_MESSAGES)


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


class TurnResult(BaseModel):
    turn_id: str
    reply: str
    model: ModelInfo
    prompt_version: str
    history_used: int
    usage: Usage | None
    cost_usd: float | None  # None when the provider reported no usage
    timing: ModelTiming
