"""A help site's pages and their retrieval: the only source of product facts on a docs site.

Search ranks sections in the visitor's language first (each language is its own pages);
when that language has no pages, the other's are searched. A section is shown only if the
imported pages have it, so a page move never comes from the model's own words.
"""

from dataclasses import dataclass
from typing import Literal

from vagent.application.retrieval.documents import docs_unit_id
from vagent.application.retrieval.service import RetrievalResult, Retriever
from vagent.application.services.catalog import CatalogError
from vagent.domain.docs import DocsLibrary, DocsPage, DocsSection


@dataclass(frozen=True)
class DocsHit:
    page: DocsPage
    section: DocsSection
    score: float


class DocsService:
    def __init__(self, library: DocsLibrary, retriever: Retriever) -> None:
        self.library = library
        self._retriever = retriever
        self._units: dict[str, tuple[DocsPage, DocsSection]] = {
            docs_unit_id(p.path, s.anchor): (p, s) for p in library.pages for s in p.sections
        }
        self._by_lang: dict[str, set[str]] = {}
        for unit_id, (page, _) in self._units.items():
            self._by_lang.setdefault(page.lang, set()).add(unit_id)

    async def search(
        self, query: str, lang: Literal["ar", "en"], limit: int = 3
    ) -> tuple[list[DocsHit], RetrievalResult]:
        within = self._by_lang.get(lang) or set(self._units)
        result = await self._retriever.retrieve(query, within=within, limit=limit)
        hits = [DocsHit(*self._units[h.id], score=h.score) for h in result.hits]
        return hits, result

    def locate(self, path: str, section: str | None) -> tuple[DocsPage, DocsSection | None]:
        page = self.library.page(path)
        if page is None:
            raise CatalogError("unknown_page", "use a page path from search_docs")
        if section is None:
            return page, None
        found = page.section(section)
        if found is None:
            anchors = ", ".join(s.anchor for s in page.sections)
            raise CatalogError("unknown_section", f"sections of {path}: {anchors}")
        return page, found
