"""Finds the few knowledge passages that answer one question, for one site.

Exact before broad: with products named, only passages about them are considered, those covering
all of them first. If there are none the result says so; it never answers about another product.
Without products, word matching (BM25) over the site's passages, and nothing when too little of
the question is covered.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from vagent.application.retrieval.documents import SearchDoc
from vagent.application.retrieval.lexical import BM25Index
from vagent.application.retrieval.text import NormalizationProfile, tokens
from vagent.application.services.catalog import CatalogService
from vagent.domain.knowledge import KnowledgeBook, KnowledgeDoc, Passage

MAX_PASSAGES = 4
MAX_PER_DOC = 2
MAX_CHARS = 3200  # of text in the visitor's language: about 1,000 tokens
MIN_COVERAGE = 0.34  # share of the question a passage must hold, rare words counting more
# A passage scoring under this share of the best one shares a word or two with the question, not its
# subject (a camera article for "headphones for glasses wearers").
MIN_OF_BEST = 0.65

# Words Saudi visitors ask with, which say nothing about the subject (letters as `normalize`
# folds them); the shared stop words are mostly standard Arabic.
_ASKING = frozenset(
    """وش ايش ابي ابغي ابغا تبي احتاج عندي عندكم عندك اللي مره شي شيء بس لي لك ليه وين بين فرق
    وما اعرف ممكن لو سمحت افضل احسن زين حلو want need best good better between difference
    really please tell get""".split()  # noqa: SIM905
)
_NORMALIZATION = NormalizationProfile(name="knowledge_v1", stop_words="common_v1")


@dataclass(frozen=True)
class KnowledgeHit:
    doc: KnowledgeDoc
    passage: Passage
    score: float


@dataclass(frozen=True)
class KnowledgeResult:
    hits: list[KnowledgeHit]
    reason: str | None = None  # why there are none: "no_match" | "nothing_on_these_products"


class KnowledgeService:
    def __init__(self, book: KnowledgeBook) -> None:
        self.book = book
        self._units: dict[str, tuple[KnowledgeDoc, Passage]] = {}
        docs = []
        for doc in book.docs:
            for p in doc.passages:
                self._units[p.id] = (doc, p)
                heading = [p.heading.en, p.heading.ar] if p.heading else []
                text = [doc.title.en, doc.title.ar, *doc.keywords, *heading, p.text.en, p.text.ar]
                docs.append(
                    SearchDoc(
                        id=p.id, kind="docs_section", text="\n".join(text), title=doc.title.en,
                        source=doc.source_file, source_url=None, version=str(doc.version),
                    )
                )  # fmt: skip
        self._words = {d.id: set(tokens(d.text, _NORMALIZATION)) for d in docs}
        self._index = BM25Index(docs, _NORMALIZATION)

    def find(
        self,
        query: str,
        *,
        catalog: CatalogService | None = None,
        product_ids: Sequence[str] = (),
        lang: str = "en",
        limit: int = MAX_PASSAGES,
    ) -> KnowledgeResult:
        wanted = set(product_ids)
        allowed = [
            pid
            for pid, (_, p) in self._units.items()
            if self._sold(p, catalog) and (not wanted or wanted & set(p.product_ids))
        ]
        if not allowed:
            return KnowledgeResult([], "nothing_on_these_products" if wanted else "no_match")
        scores = {s.id: s.score for s in self._index.search(query, len(self._units), set(allowed))}
        if wanted:
            order = {pid: i for i, pid in enumerate(allowed)}
            ranked = sorted(allowed, key=lambda i: (-self._fit(i, wanted), -scores.get(i, 0.0),
                                                    order[i]))  # fmt: skip
        else:
            terms = set(tokens(query, _NORMALIZATION))
            ranked = [i for i in scores if len(terms & self._words[i]) >= MIN_COVERAGE * len(terms)]
            floor = MIN_OF_BEST * max((scores[i] for i in ranked), default=0.0)
            ranked = [i for i in ranked if scores[i] >= floor]
        hits = self._bounded(ranked, scores, lang, limit)
        return KnowledgeResult(hits, None if hits else "no_match")

    def _fit(self, passage_id: str, wanted: set[str]) -> int:
        """How many of the named products the passage's document covers."""
        return len(wanted & set(self._units[passage_id][0].product_ids))

    @staticmethod
    def _sold(passage: Passage, catalog: CatalogService | None) -> bool:
        """A passage naming a product the shop no longer lists is not offered: a comparison with
        one product gone would still recommend it."""
        if catalog is None or not passage.product_ids:
            return True
        return all(catalog.find(pid) is not None for pid in passage.product_ids)

    def _bounded(
        self, ranked: list[str], scores: dict[str, float], lang: str, limit: int
    ) -> list[KnowledgeHit]:
        hits: list[KnowledgeHit] = []
        used, per_doc = 0, dict.fromkeys((d.doc_id for d in self.book.docs), 0)
        for pid in ranked:
            doc, passage = self._units[pid]
            size = len(passage.text.get(lang))
            if per_doc[doc.doc_id] == MAX_PER_DOC or (hits and used + size > MAX_CHARS):
                continue
            hits.append(KnowledgeHit(doc, passage, round(scores.get(pid, 0.0), 3)))
            per_doc[doc.doc_id] += 1
            used += size
            if len(hits) == limit:
                break
        return hits
