"""What a shop knows beyond its catalog and policies: comparisons, buying guides, review findings.

One snapshot per site (`knowledge.json` in its data folder), built by `vagent-knowledge` from
reviewed files. A passage always says what kind of claim it is (`evidence`), so a maker's
specification, a reviewer's test, an opinion and the shop's own advice are never mixed up.
It never holds a price, stock or a policy: those have one source each (the shop, `policies.json`).
"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.catalog import Localized

KnowledgeKind = Literal["comparison", "guide", "review", "product_note"]
Evidence = Literal[
    "manufacturer_spec",
    "independent_test",
    "reviewer_opinion",
    "shop_advice",  # the shop's editorial judgement
    "general_expertise",  # true of the kind of product, not of one product
]
# The shared source kinds other facts use (turn records); passages keep the finer names above.
SOURCE_KIND: dict[Evidence, str] = {
    "manufacturer_spec": "manufacturer",
    "independent_test": "review",
    "reviewer_opinion": "review",
    "shop_advice": "advisor_inference",
    "general_expertise": "advisor_inference",
}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class KnowledgeSource(_Model):
    title: str = Field(max_length=300)
    url: str = Field(pattern=r"^https?://", max_length=600)
    date: str | None = None  # published, else retrieved


class Passage(_Model):
    id: str  # "<doc_id>#<n>"
    heading: Localized | None = None
    text: Localized
    evidence: Evidence
    product_ids: list[str] = []  # what this passage is about; empty: no single product
    sources: list[KnowledgeSource] = []
    relative_price: bool = False  # says cheaper or dearer: check live prices before repeating it


class KnowledgeDoc(_Model):
    tenant_id: str
    doc_id: str
    version: int = 1  # raised when the content changes
    kind: KnowledgeKind
    title: Localized
    keywords: list[str] = []  # how visitors ask for it; searched, never shown
    product_ids: list[str] = []
    public: bool = False  # published on the storefront; private research may be used, not linked
    source_file: str  # the reviewed file it was built from
    source_date: str | None = None
    limitations: str | None = None
    passages: list[Passage] = Field(min_length=1)
    content_hash: str


class KnowledgeBook(_Model):
    schema_version: Literal[1] = 1
    tenant_id: str
    revision: str  # hash of every document's id and content
    built_at: str
    embedding: str | None = None  # model and dimensions, when passages have vectors
    docs: list[KnowledgeDoc]


_PRICE = re.compile(
    r"(?:\bSAR\b|\bSR\b|﷼|ريال|\bUSD\b|[$€£]\s?\d|\d\s?(?:dollars|دولار))", re.IGNORECASE
)
_RELATIVE = re.compile(
    r"\b(?:cheaper|costs? (?:less|more)|price (?:gap|difference)|pricier|lower price|save money)\b"
    r"|أرخص|ارخص|أغلى|اغلى|فرق السعر|سعر أقل|يكلف أقل",
    re.IGNORECASE,
)


def states_price(text: str) -> bool:
    """Whether the text states an amount of money, which only the live shop may do."""
    return _PRICE.search(text) is not None


def compares_price(text: str) -> bool:
    return _RELATIVE.search(text) is not None
