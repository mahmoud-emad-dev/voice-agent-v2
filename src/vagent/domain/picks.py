"""The store specialists' picks: which products lead their kind, and which suit a named use.

Prepared from published reviews and stated facts, and matched to what the store sells (its data
folder's `picks.toml`). A pick is a candidate for the visitor it describes, not a ranking: it
orders a search result, gives its reason and says what speaks against it. It never states a
price or stock, which stay the live catalog's.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PickType = Literal[
    # where it stands in its kind; one naming a use is offered to a visitor who said so
    "general", "value", "budget", "mid_range", "premium", "flagship",
    # who or what it is for
    "workload", "use_case", "ecosystem", "taste", "occasion", "gift", "first_time", "layering",
    # the store's own list (most requested, new, featured), for a visitor who asks for it
    "collection",
]  # fmt: skip
TIERS: frozenset[PickType] = frozenset(
    {"general", "value", "budget", "mid_range", "premium", "flagship"}
)


class Pick(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product: str  # id in the live catalog, which also holds its category
    type: PickType = "general"
    best: str = Field(min_length=1, max_length=80)  # "best overall", "best for sport"
    # What a visitor says who has this use, in any language; "gam*" also takes words that
    # begin so. Empty: a general pick, for a visitor who named no use we have picks for.
    uses: list[str] = []
    # Words that rule it out whatever else they say: "autocad" for a laptop that cannot run it.
    avoid: list[str] = []
    why: str = Field(min_length=1, max_length=260)
    trade_off: str | None = Field(default=None, max_length=160)  # what they give up
    not_for: str | None = Field(default=None, max_length=120)  # who should not get it
    needs: str | None = Field(default=None, max_length=120)  # what it only works with
    goes_with: list[str] = Field(default=[], max_length=3)  # ids bought with it
    # Whose word `why` is: told to the model, so an opinion is not said as a measured fact.
    evidence: Literal[
        "maker", "store", "reviewer", "customers", "editorial", "merchandising"
    ] = "editorial"  # fmt: skip
    # For whoever maintains the file, never the model.
    sources: list[str] = Field(min_length=1)
    limits: str | None = None  # what could not be confirmed
    alternatives: list[str] = []  # ids to weigh it against


class PickBook(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pick: list[Pick] = []  # in the order they are offered
