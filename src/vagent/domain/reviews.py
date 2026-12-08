"""Review-derived knowledge for product pairs: what reviewers found, kept apart from facts.

A shop may keep, next to its catalog, private research on popular comparisons (reviewer test
results, comfort and fit findings, when each product suits whom). It is opinion with a source
and a date, never a specification: a comparison row filled from it says so in its label, and
the assistant must present it as what a reviewer found. Its data folder's `reviews.json`.
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.catalog import Localized


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewSource(_Model):
    title: str = Field(max_length=200)
    url: str = Field(pattern=r"^https://", max_length=400)


class ReviewCriterion(_Model):
    key: str = Field(pattern=r"^[a-z0-9_]{1,64}$")  # comparison criterion key
    label: Localized  # names the basis, e.g. "Comfort · reviewer preference"
    values: list[Localized] = Field(min_length=2, max_length=2)  # in `skus` order


class ReviewAdvice(_Model):
    sku: str
    when: Localized
    tradeoff: Localized


class ReviewQA(_Model):
    q: Localized
    a: Localized


class ReviewPair(_Model):
    skus: tuple[str, str]
    researched: date
    sources: list[ReviewSource] = Field(min_length=1)
    criteria: list[ReviewCriterion] = []
    advice: list[ReviewAdvice] = []
    faq: list[ReviewQA] = []
    ask_first: Localized | None = None  # the question that decides between the two
    avoid: str | None = None  # a claim the research does not support


class ReviewBook(_Model):
    schema_version: int = 1
    pairs: list[ReviewPair] = []

    def pair(self, skus: list[str]) -> tuple[ReviewPair, bool] | None:
        """The research on exactly these two products, and whether its order is reversed."""
        if len(skus) != 2:
            return None
        for p in self.pairs:
            if list(p.skus) == skus:
                return p, False
            if list(p.skus) == skus[::-1]:
                return p, True
        return None

    def with_product(self, sku: str) -> list[tuple[ReviewPair, int]]:
        """The research pairs that include this product, with its column in each."""
        return [(p, p.skus.index(sku)) for p in self.pairs if sku in p.skus]
