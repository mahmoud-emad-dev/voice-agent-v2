"""RetrievalProfile: the real knobs of one retrieval ladder, and nothing else.

A profile is per retrieval unit kind (products, policies) and per site; values come from the
dev set, never from habit. Every evaluation run and every trace records the profile name and
version, so a number can always be traced back to the configuration that produced it.
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vagent.application.retrieval.documents import ProductTemplate
from vagent.application.retrieval.text import NormalizationProfile


class _Knobs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LexicalConfig(_Knobs):
    enabled: bool = True
    k1: float = Field(default=1.2, ge=0)
    b: float = Field(default=0.75, ge=0, le=1)
    depth: int = Field(default=20, ge=1, le=200)  # candidates handed to fusion


class DenseConfig(_Knobs):
    enabled: bool = False
    # The embedding model as `<route>/<model id>`, e.g. "gemini/gemini-embedding-2". Vectors
    # are stored per (model, dims, template, catalog version): changing any rebuilds them.
    model: str | None = None
    dims: int | None = Field(default=None, gt=0)
    depth: int = Field(default=20, ge=1, le=200)


class FusionConfig(_Knobs):
    method: Literal["none", "rrf", "dbsf"] = "none"
    # RRF k with Qdrant's semantics (fusion.py): small k lets the top ranks dominate, large k
    # flattens. Default = Qdrant's 2; the dev set ranked k 2 >= 5 > 20 ~ 61.
    rrf_k: float = Field(default=2, gt=0)
    lexical_weight: float = Field(default=1.0, ge=0)
    dense_weight: float = Field(default=1.0, ge=0)


class RerankConfig(_Knobs):
    enabled: bool = False
    model: str | None = None
    top_n: int = Field(default=20, ge=1)


class AbstainConfig(_Knobs):
    """When to answer "we don't have it" instead of the nearest items.

    `min_lexical_score`: BM25 score of the best candidate below which the lexical leg counts
    as no match. `min_dense_score`: same for cosine. Both are read off dev-set curves for the
    profile's exact model, template and normalization; None disables that test.
    `unknown_identifier`: a model number in the query ("S26", "5090") that no indexed unit
    contains means the asked product is not sold here.
    """

    min_lexical_score: float | None = None
    min_dense_score: float | None = None
    unknown_identifier: bool = False


class RetrievalProfile(_Knobs):
    name: str
    version: str
    unit: Literal["product", "policy", "docs"]
    template: ProductTemplate = "short_v1"  # products only
    normalization: NormalizationProfile = NormalizationProfile()
    filter_extraction: Literal["tool_args", "rules"] = "tool_args"
    lexical: LexicalConfig = LexicalConfig()
    dense: DenseConfig = DenseConfig()
    fusion: FusionConfig = FusionConfig()
    rerank: RerankConfig = RerankConfig()
    abstain: AbstainConfig = AbstainConfig()
    top_k: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if not (self.lexical.enabled or self.dense.enabled):
            raise ValueError("a profile needs the lexical or the dense leg")
        if self.dense.enabled and not (self.dense.model and self.dense.dims):
            raise ValueError("dense.enabled needs dense.model and dense.dims")
        both = self.lexical.enabled and self.dense.enabled
        if both and self.fusion.method == "none":
            raise ValueError("two legs need a fusion method")
        if not both and self.fusion.method != "none":
            raise ValueError("fusion needs both legs")
        return self

    @property
    def label(self) -> str:
        return f"{self.name}@{self.version}"
