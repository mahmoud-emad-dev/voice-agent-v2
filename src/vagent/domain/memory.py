"""What the agent may remember about a visitor across conversations: a few structured
preferences, each with where it came from and how long it lasts.

Not a memory bucket: a preference has one of a fixed set of keys and a short value. Two kinds
carry different weight:
- explicit: the visitor said it (the tool's quote was found in the visitor's own message);
- inferred: the model concluded it. Weaker evidence: stored only when the deployment allows
  it, with a confidence, for a shorter time, and never over an explicit one.
Shop facts (prices, stock, orders) are never memory: they are looked up live.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PreferenceKey = Literal["brand", "avoid", "budget", "category", "style", "size", "language"]
PreferenceKind = Literal["explicit", "inferred"]

# One line, no markup: a value is rendered into the model's context as data.
VALUE_PATTERN = r"^[^\n\r<>]{1,80}$"


class Preference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: PreferenceKey
    value: str = Field(pattern=VALUE_PATTERN)
    kind: PreferenceKind
    # explicit: 1.0. inferred: what the model claimed, checked against the policy's floor.
    confidence: float = Field(ge=0, le=1)
    session_id: str | None = None  # the conversation it came from (provenance)
    updated_at: datetime
    expires_at: datetime
