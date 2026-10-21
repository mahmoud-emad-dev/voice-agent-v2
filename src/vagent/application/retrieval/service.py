"""The retrieval ladder: exact -> filters -> lexical -> dense -> fusion -> abstain -> top k.

Each stage is a separate step with its own timing and candidate list in the trace, so any
stage can be switched on or off by the profile and measured alone. Products and policies
run the same ladder over different units: products add structured filters and exact ids;
policies have neither.
"""

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from vagent.application.retrieval.documents import SearchDoc, policy_docs, product_docs
from vagent.application.retrieval.lexical import BM25Index, Scored
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.query import (
    ProductFilters,
    RetrievalQuery,
    allowed,
    extract_filters,
    parse_query,
)
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import PolicyBook

# A model number: letters and digits together ("s26", "1000xm4", "m2"), not a bare number.
_MODEL_NUMBER = re.compile(r"^(?=.*[a-z])(?=.*\d)[a-z0-9]+$")


@dataclass
class RetrievalTrace:
    """Everything needed to see which stage found or lost an item (no index payloads)."""

    profile: str
    corpus_version: str
    template: str
    raw_query: str
    lexical_query: str
    semantic_query: str
    identifiers: list[str]
    lang: str
    normalization: str
    filters: dict[str, object]
    filter_source: str
    allowed: int | None  # units left after filters (None: unfiltered)
    exact: list[str] = field(default_factory=list)
    lexical: list[tuple[str, float]] = field(default_factory=list)
    dense: list[tuple[str, float]] = field(default_factory=list)
    dense_model: str | None = None
    fusion: str = "none"
    fused: list[tuple[str, float]] = field(default_factory=list)
    reranked: list[str] | None = None
    abstained: bool = False
    abstain_reason: str | None = None
    selected: list[str] = field(default_factory=list)
    latency_ms: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class RetrievalResult:
    query: RetrievalQuery
    hits: list[Scored]  # final, best first; empty when abstained
    docs: dict[str, SearchDoc]  # the selected units, by id
    trace: RetrievalTrace


class _Clock:
    def __init__(self) -> None:
        self.start = self.last = time.perf_counter()
        self.ms: dict[str, float] = {}

    def lap(self, stage: str) -> None:
        now = time.perf_counter()
        self.ms[stage] = round((now - self.last) * 1000, 3)
        self.last = now

    def total(self) -> dict[str, float]:
        return {**self.ms, "total": round((time.perf_counter() - self.start) * 1000, 3)}


class Retriever:
    """One ladder over one set of units, configured by one profile."""

    def __init__(
        self,
        docs: Sequence[SearchDoc],
        profile: RetrievalProfile,
        *,
        corpus_version: str,
        allowed_ids: Callable[[ProductFilters], set[str]] | None = None,
        exact_ids: Callable[[Sequence[str]], list[str]] | None = None,
        extract_filters: Callable[[str], ProductFilters] | None = None,
    ) -> None:
        self.profile = profile
        self.corpus_version = corpus_version
        self._docs = {d.id: d for d in docs}
        self._allowed_ids = allowed_ids
        self._exact_ids = exact_ids
        self._extract_filters = extract_filters
        lexical = profile.lexical
        self._bm25 = BM25Index(docs, profile.normalization, k1=lexical.k1, b=lexical.b)

    async def retrieve(self, raw: str, filters: ProductFilters | None = None) -> RetrievalResult:
        """`filters` from tool arguments; without them, rule-mode profiles read the text."""
        p = self.profile
        clock = _Clock()
        query = parse_query(raw, p.normalization, filters)
        clock.lap("normalize")
        if filters is None and p.filter_extraction == "rules" and self._extract_filters:
            query = replace(query, filters=self._extract_filters(raw))
        clock.lap("filter_extraction")
        allowed: set[str] | None = None
        if self._allowed_ids and not query.filters.is_empty():
            allowed = self._allowed_ids(query.filters)
        clock.lap("filters")
        trace = RetrievalTrace(
            profile=p.label,
            corpus_version=self.corpus_version,
            template=p.template if p.unit == "product" else "sections_v1",
            raw_query=raw,
            lexical_query=query.lexical,
            semantic_query=query.semantic,
            identifiers=list(query.identifiers),
            lang=query.lang,
            normalization=query.normalization,
            filters=query.filters.as_dict(),
            filter_source=query.filters.source,
            allowed=None if allowed is None else len(allowed),
        )
        exact = self._exact_ids(query.identifiers) if self._exact_ids else []
        exact = [i for i in exact if allowed is None or i in allowed]
        trace.exact = exact
        clock.lap("exact")

        lexical: list[Scored] = []
        if p.lexical.enabled:
            lexical = self._bm25.search(query.lexical, p.lexical.depth, allowed)
            trace.lexical = [(h.id, round(h.score, 4)) for h in lexical]
        clock.lap("lexical")

        fused = lexical
        trace.fused = trace.lexical
        clock.lap("fusion")

        reason = self._abstain_reason(query, lexical, exact)
        ranked = [] if reason else _merge(exact, fused)
        hits = ranked[: p.top_k]
        trace.abstained, trace.abstain_reason = reason is not None, reason
        trace.selected = [h.id for h in hits]
        trace.latency_ms = clock.total()
        return RetrievalResult(
            query=query, hits=hits, docs={h.id: self._docs[h.id] for h in hits}, trace=trace
        )

    def _abstain_reason(
        self, query: RetrievalQuery, lexical: list[Scored], exact: list[str]
    ) -> str | None:
        if exact:
            return None
        rule = self.profile.abstain
        if query.filters.unsold_brand:
            return f"the shop does not sell {query.filters.unsold_brand}"
        if rule.unknown_identifier:
            unknown = [
                t for t in query.identifiers if _MODEL_NUMBER.match(t) and not self._bm25.known(t)
            ]
            if unknown:
                return f"unknown model number: {', '.join(unknown)}"
        if not lexical:
            return "no candidate"
        if rule.min_lexical_score is not None and lexical[0].score < rule.min_lexical_score:
            return f"best lexical score {lexical[0].score:.2f} < {rule.min_lexical_score}"
        return None


def _merge(exact: list[str], ranked: list[Scored]) -> list[Scored]:
    """Exact id matches first, then the ranked list without them."""
    top = max((h.score for h in ranked), default=1.0)
    head = [Scored(i, top) for i in exact]
    return head + [h for h in ranked if h.id not in exact]


def product_retriever(catalog: CatalogService, profile: RetrievalProfile) -> Retriever:
    if profile.unit != "product":
        raise ValueError(f"{profile.label} is not a product profile")
    products = catalog.catalog.products
    by_sku = {p.id.lower(): p.id for p in products} | {
        v.sku.lower(): p.id for p in products for v in p.variants
    }

    def allowed_ids(filters: ProductFilters) -> set[str]:
        # Read at query time from the catalog service, which stands for the shop's live
        # data: a price change after indexing applies to the next query.
        return {p.id for p in catalog.catalog.products if allowed(p, filters, catalog)}

    def exact_ids(identifiers: Sequence[str]) -> list[str]:
        return list(dict.fromkeys(by_sku[i] for i in identifiers if i in by_sku))

    return Retriever(
        product_docs(catalog, profile.template),
        profile,
        corpus_version=catalog.catalog.version,
        allowed_ids=allowed_ids,
        exact_ids=exact_ids,
        extract_filters=lambda raw: extract_filters(raw, catalog),
    )


def policy_retriever(book: PolicyBook, profile: RetrievalProfile) -> Retriever:
    if profile.unit != "policy":
        raise ValueError(f"{profile.label} is not a policy profile")
    return Retriever(policy_docs(book), profile, corpus_version=book.effective)
