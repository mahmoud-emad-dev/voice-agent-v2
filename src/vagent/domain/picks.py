"""The store specialists' picks: which products lead their kind, and which suit a named use.

Prepared from published reviews and matched to what the store sells (its data folder's
`picks.toml`). A pick orders a search result and gives its reason; it never states a price or
stock, which stay the live catalog's.
"""

from pydantic import BaseModel, ConfigDict, Field


class Pick(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product: str  # id in the live catalog
    best: str = Field(min_length=1, max_length=80)  # "best overall", "best for sport"
    # What a visitor says who has this use, in any language; "gam*" also takes words that
    # begin so. Empty: a general pick, for a visitor who named no use we have picks for.
    uses: list[str] = []
    why: str = Field(min_length=1, max_length=260)
    goes_with: list[str] = Field(default=[], max_length=3)  # ids bought with it
    sources: list[str] = Field(min_length=1)  # for whoever maintains the file, never the model


class PickBook(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pick: list[Pick] = []  # in the order they are offered
