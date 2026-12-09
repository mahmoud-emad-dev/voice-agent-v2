"""The retrieval ladder: exact -> filters -> lexical -> dense -> fusion -> abstain -> top k.

Each stage is a separate step with its own timing and candidate list in the trace, so any
stage can be switched on or off by the profile and measured alone. Products and policies
run the same ladder over different units: products add structured filters and exact ids;
policies have neither.
"""

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace

import structlog

from vagent.application.ports import EmbeddingPort, Embeddings, ModelError
from vagent.application.retrieval.dense import VectorIndex
from vagent.application.retrieval.documents import (
    SearchDoc,
    docs_units,
    policy_docs,
    product_docs,
)
from vagent.application.retrieval.fusion import dbsf, rrf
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
from vagent.domain.docs import DocsLibrary
from vagent.domain.evidence import EvidenceItem, EvidencePack

logger = structlog.stdlib.get_logger("vagent.retrieval")

# A model number: letters and digits together ("s26", "1000xm4", "m2"), not a bare number.
_MODEL_NUMBER = re.compile(r"^(?=.*[a-z])(?=.*\d)[a-z0-9]+$")
# Query vectors kept per process: a visitor who rephrases back, or many asking the same
# thing, costs no second embedding call. Small: a vector at 768 dims is ~6 KB.
QUERY_CACHE_SIZE = 512


@dataclass(frozen=True)
class DenseLeg:
    """A built vector index and the embedder for queries in the same vector space."""

    index: VectorIndex
    embedder: EmbeddingPort

    def __post_init__(self) -> None:
        if self.index.model_key != self.embedder.info.key:
            raise ValueError(f"index {self.index.model_key} != embedder {self.embedder.info.key}")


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
    matched: int = 0  # units holding every query word, however many are returned
    lexical: list[tuple[str, float]] = field(default_factory=list)
    dense: list[tuple[str, float]] = field(default_factory=list)
    dense_model: str | None = None
    query_tokens: int | None = None  # embedding input tokens for this query
    # "off" (no dense leg), "ok", "cached" (vector from the per-process cache) or "failed".
    dense_status: str = "off"
    dense_error: str | None = None  # the provider error kind when it failed
    embed_attempts: int = 0  # query embedding calls made (retries included)
    embed_wait_ms: float = 0.0  # time spent waiting before retries
    # Set when the result is not what the profile promises: "dense_unavailable" means the
    # dense leg failed and the ranking is the lexical leg's alone. Never hidden: it is in
    # the trace, the evidence pack, the log and every evaluation row.
    degraded: str | None = None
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
        dense: DenseLeg | None = None,
        embed_retry_budget_s: float = 1.0,
    ) -> None:
        """`embed_retry_budget_s`: the most a query may wait for retries after a rate
        limit (the provider's own retry delay, if it fits); then the dense leg fails."""
        self.profile = profile
        self.embed_retry_budget_s = embed_retry_budget_s
        self.corpus_version = corpus_version
        self._docs = {d.id: d for d in docs}
        self._allowed_ids = allowed_ids
        self._exact_ids = exact_ids
        self._extract_filters = extract_filters
        if profile.dense.enabled:
            if dense is None and not profile.lexical.enabled:
                raise ValueError(f"{profile.label} needs a dense index")
            expected = f"{profile.dense.model}@{profile.dense.dims}"
            if dense is not None and dense.index.model_key != expected:
                raise ValueError(f"{profile.label} wants {expected}, got {dense.index.model_key}")
        self._dense = dense if profile.dense.enabled else None
        lexical = profile.lexical
        self._bm25 = BM25Index(docs, profile.normalization, k1=lexical.k1, b=lexical.b)
        self._query_vectors: OrderedDict[str, list[float]] = OrderedDict()

    async def retrieve(
        self,
        raw: str,
        filters: ProductFilters | None = None,
        *,
        within: Collection[str] | None = None,
        limit: int | None = None,
    ) -> RetrievalResult:
        """`filters` from tool arguments; without them, rule-mode profiles read the text.

        `within`: the units the caller's authoritative service already allows (it applied
        the filters on live data); the ladder then ranks inside that set only. `limit`
        overrides the profile's top_k for this call.
        """
        p = self.profile
        clock = _Clock()
        query = parse_query(raw, p.normalization, filters)
        clock.lap("normalize")
        if self._extract_filters:
            read = self._extract_filters(raw)
            if filters is None and p.filter_extraction == "rules":
                query = replace(query, filters=read)
            else:
                # Tool arguments carry what is wanted; a brand or kind of product the shop
                # does not sell can only show in the words, so it is still read from them.
                given = query.filters
                query = replace(
                    query,
                    filters=replace(
                        given,
                        unsold_brand=None if given.brands else read.unsold_brand,
                        unsold_category=None if given.categories else read.unsold_category,
                    ),
                )
        clock.lap("filter_extraction")
        allowed: set[str] | None = None
        if within is not None:
            allowed = set(within)
        elif self._allowed_ids and not query.filters.is_empty():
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
            lexical = self._bm25.search(query.lexical, max(p.lexical.depth, limit or 0), allowed)
            trace.matched = self._bm25.count_all(query.lexical, allowed)
            trace.lexical = [(h.id, round(h.score, 4)) for h in lexical]
        clock.lap("lexical")

        dense: list[Scored] = []
        if p.dense.enabled and self._dense is None:
            # The index could not be built at startup: the lexical leg answers alone.
            trace.dense_status, trace.degraded = "failed", "dense_unavailable"
        if self._dense:
            trace.dense_model = self._dense.index.model_key
            vector = await self._query_vector(query.semantic, trace)
            clock.lap("embed_query")
            if vector is not None:
                dense = self._dense.index.search(vector, p.dense.depth, allowed)
                trace.dense = [(h.id, round(h.score, 4)) for h in dense]
        clock.lap("dense")

        trace.fusion = p.fusion.method
        legs = [(lexical, p.fusion.lexical_weight), (dense, p.fusion.dense_weight)]
        if p.fusion.method == "rrf":
            fused = rrf(legs, p.fusion.rrf_k)
        elif p.fusion.method == "dbsf":
            fused = dbsf(legs)
        else:
            fused = lexical or dense
        trace.fused = [(h.id, round(h.score, 6)) for h in fused]
        clock.lap("fusion")

        reason = self._abstain_reason(query, lexical, dense, exact)
        ranked = [] if reason else _merge(exact, fused)
        hits = ranked[: limit or p.top_k]
        trace.abstained, trace.abstain_reason = reason is not None, reason
        trace.selected = [h.id for h in hits]
        trace.latency_ms = clock.total()
        return RetrievalResult(
            query=query, hits=hits, docs={h.id: self._docs[h.id] for h in hits}, trace=trace
        )

    async def _query_vector(self, text: str, trace: RetrievalTrace) -> list[float] | None:
        assert self._dense is not None
        cached = self._query_vectors.get(text)
        if cached is not None:
            self._query_vectors.move_to_end(text)
            trace.dense_status = "cached"
            return cached
        try:
            embedded = await self._embed_query(text, trace)
        except ModelError as error:
            trace.dense_status, trace.dense_error = "failed", error.kind
            logger.warning("dense leg failed", profile=self.profile.label, error=error.kind,
                           attempts=trace.embed_attempts, detail=error.detail[:200])  # fmt: skip
            if not self.profile.lexical.enabled:
                raise
            # A visible degrade: the lexical leg answers alone (0.89 hit@5 on dev).
            trace.degraded = "dense_unavailable"
            return None
        trace.dense_status = "ok"
        trace.query_tokens = embedded.tokens
        self._query_vectors[text] = embedded.vectors[0]
        if len(self._query_vectors) > QUERY_CACHE_SIZE:
            self._query_vectors.popitem(last=False)
        return embedded.vectors[0]

    async def _embed_query(self, text: str, trace: RetrievalTrace) -> Embeddings:
        """One call, plus retries after a rate limit while the provider's delay (or a short
        backoff) fits the budget. Each attempt and wait is in the trace."""
        assert self._dense is not None
        waited, backoff = 0.0, 0.2
        while True:
            trace.embed_attempts += 1
            try:
                return await self._dense.embedder.embed([text], "query")
            except ModelError as error:
                delay = error.retry_after_s if error.retry_after_s is not None else backoff
                if error.kind != "rate_limited" or waited + delay > self.embed_retry_budget_s:
                    raise
                await asyncio.sleep(delay)
                waited += delay
                backoff *= 2
                trace.embed_wait_ms = round(waited * 1000, 1)

    def _abstain_reason(
        self,
        query: RetrievalQuery,
        lexical: list[Scored],
        dense: list[Scored],
        exact: list[str],
    ) -> str | None:
        if exact:
            return None
        rule = self.profile.abstain
        if query.filters.unsold_brand:
            return f"the shop does not sell {query.filters.unsold_brand}"
        if query.filters.unsold_category:
            return f"the shop does not sell {query.filters.unsold_category}"
        if rule.unknown_identifier:
            unknown = [
                t for t in query.identifiers if _MODEL_NUMBER.match(t) and not self._bm25.known(t)
            ]
            if unknown:
                return f"unknown model number: {', '.join(unknown)}"
        if not (lexical or dense):
            return "no candidate"
        # Each leg that has a threshold votes "no match" when its best score is below it;
        # the ladder abstains only when every thresholded leg agrees.
        weak = []
        if rule.min_lexical_score is not None:
            best = lexical[0].score if lexical else 0.0
            weak.append(best < rule.min_lexical_score)
        if rule.min_dense_score is not None and self._dense and dense:
            best = dense[0].score if dense else 0.0
            weak.append(best < rule.min_dense_score)
        if weak and all(weak):
            return "best scores below the abstain thresholds"
        return None


def evidence(result: RetrievalResult) -> EvidencePack:
    """The provider-neutral pack for one retrieval: ranked units with their provenance."""
    t = result.trace
    return EvidencePack(
        query=t.raw_query,
        profile=t.profile,
        corpus_version=t.corpus_version,
        items=[
            EvidenceItem(
                id=h.id,
                kind=result.docs[h.id].kind,
                rank=rank,
                score=round(h.score, 6),
                title=result.docs[h.id].title,
                source=result.docs[h.id].source,
                source_url=result.docs[h.id].source_url,
                version=result.docs[h.id].version,
            )
            for rank, h in enumerate(result.hits, 1)
        ],
        abstained=t.abstained,
        abstain_reason=t.abstain_reason,
        degraded=t.degraded,
    )


@dataclass(frozen=True)
class SiteRetrieval:
    """A site's retrievers, built once at startup (dense vectors loaded or embedded then)."""

    products: Retriever
    policies: Retriever | None = None


def _merge(exact: list[str], ranked: list[Scored]) -> list[Scored]:
    """Exact id matches first, then the ranked list without them."""
    top = max((h.score for h in ranked), default=1.0)
    head = [Scored(i, top) for i in exact]
    return head + [h for h in ranked if h.id not in exact]


def product_retriever(
    catalog: CatalogService,
    profile: RetrievalProfile,
    dense: DenseLeg | None = None,
    *,
    embed_retry_budget_s: float = 1.0,
) -> Retriever:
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
        dense=dense,
        embed_retry_budget_s=embed_retry_budget_s,
    )


def policy_retriever(
    book: PolicyBook,
    profile: RetrievalProfile,
    dense: DenseLeg | None = None,
    *,
    embed_retry_budget_s: float = 1.0,
) -> Retriever:
    if profile.unit != "policy":
        raise ValueError(f"{profile.label} is not a policy profile")
    return Retriever(
        policy_docs(book),
        profile,
        corpus_version=book.effective,
        dense=dense,
        embed_retry_budget_s=embed_retry_budget_s,
    )


def docs_retriever(library: DocsLibrary, profile: RetrievalProfile) -> Retriever:
    """Help-page sections (lexical: a docs profile with a dense leg is not built yet)."""
    if profile.unit != "docs" or profile.dense.enabled:
        raise ValueError(f"{profile.label} is not a lexical docs profile")
    return Retriever(docs_units(library), profile, corpus_version=library.version)
