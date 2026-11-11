"""A documentation website as the agent knows it: pages, each split into its own sections.

A section is the unit the agent answers from and points at: it keeps its page, its anchor
(the id the page gives it, so the site can scroll to it) and its heading. The library's
version is a digest of its content: retrieval and records say which version answered.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DocsSection(_Frozen):
    anchor: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    heading: str
    text: str


class DocsPage(_Frozen):
    path: str = Field(pattern=r"^/[A-Za-z0-9/._-]*$")  # where the site serves it
    lang: Literal["ar", "en"]
    title: str
    sections: tuple[DocsSection, ...]

    def section(self, anchor: str) -> DocsSection | None:
        return next((s for s in self.sections if s.anchor == anchor), None)


class DocsLibrary(_Frozen):
    source: str  # where the pages were read from (provenance in evidence)
    version: str
    pages: tuple[DocsPage, ...]

    def page(self, path: str) -> DocsPage | None:
        return next((p for p in self.pages if p.path == path), None)
