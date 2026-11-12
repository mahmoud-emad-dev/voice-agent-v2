"""EvidencePack: what retrieval found for one query, provider-neutral and citable.

It is data, never instruction: the model reads a compact form of it as a tool result, and
the turn record keeps it whole with the retrieval trace. Each item says where its facts
come from (source, link, catalog or policy version), so any answer can be traced back to
the unit it rests on. It never carries a price or stock level: those are live facts the
catalog service supplies when the tool answers.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvidenceItem(_Frozen):
    id: str  # product id, "policy:<id>#<section>", "faq:<id>" or "<page path>#<anchor>"
    kind: Literal["product", "policy_section", "faq", "docs_section"]
    rank: int  # from 1
    score: float  # the ranking stage's score (fused, lexical or cosine): order only
    title: str
    source: str  # provenance: the export or document the unit was built from
    source_url: str | None = None
    version: str  # catalog version, policy effective date or docs library version


class EvidencePack(_Frozen):
    query: str  # as the tool received it
    profile: str  # retrieval profile name@version
    corpus_version: str
    items: list[EvidenceItem]  # best first; empty when abstained
    abstained: bool = False
    abstain_reason: str | None = None
    # "dense_unavailable": the dense leg failed and the ranking is the lexical leg's alone.
    degraded: str | None = None
