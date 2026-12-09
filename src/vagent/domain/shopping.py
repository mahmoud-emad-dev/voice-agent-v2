"""What a visit is about, kept by the application: the subject, what the visitor asked for,
and what the agent recommended for it, older subjects included.

Every write comes from code (validated tool calls and verified events), never from the
model's text or a summary. Live prices, stock, cart and order stay with the shop: this holds
product ids and references, and each is read again before anything is stated from it.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_SETS = 5
MAX_DISCUSSED = 20


class _State(BaseModel):
    # A field a newer release stored is ignored, so an older one can still open the session.
    model_config = ConfigDict(frozen=True, extra="ignore")


class Constraints(_State):
    """What the visitor asked for. A price is here only if they said that number."""

    category: str | None = None
    brands: tuple[str, ...] = ()
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    use_cases: tuple[str, ...] = ()


class TopicSet(_State):
    """Products recommended together, in the agent's order, with what they were chosen for."""

    set_id: str
    ordered_ids: tuple[str, ...] = Field(min_length=1, max_length=10)
    topic_id: str | None = None
    turn_id: str
    page_rev: int | None = None
    at_message: int = Field(ge=0)
    constraints: Constraints = Constraints()


class Discussed(_State):
    """A product whose details were read, and in which turn: a reference, not the facts."""

    product_id: str
    reason: str = Field(max_length=160)
    fact_refs: tuple[str, ...] = ()


class ShoppingState(_State):
    contract_version: Literal[1] = 1
    revision: int = Field(default=0, ge=0)  # one more on every change
    topic_id: str | None = None  # the main section being shopped
    constraints: Constraints = Constraints()  # of that topic
    recommendation_sets: tuple[TopicSet, ...] = Field(default=(), max_length=MAX_SETS)
    discussed: tuple[Discussed, ...] = Field(default=(), max_length=MAX_DISCUSSED)
