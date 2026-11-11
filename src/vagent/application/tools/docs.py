"""The help site's tools: search its pages, show the section that answers.

search_docs returns passages (page, section, heading, text) in the visitor's language;
show_docs_section is the page effect: it is checked against the imported pages and emits
DocsSectionShown, which the InteractionDispatcher turns into go_to_page or
highlight_section. These tools need a docs library, so a shop never sees them and a help
site never sees the shop's.
"""

from pydantic import BaseModel, ConfigDict, Field

from vagent.application.services.docs import DocsService
from vagent.application.tools.shop import retrieval_trace
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.events import DocsSectionShown


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _docs(ctx: ToolContext) -> DocsService:
    assert ctx.docs is not None  # the runner checks `requires`
    return ctx.docs


class SearchDocsArgs(_Args):
    query: str = Field(min_length=2, max_length=200, description="the question, in a few words")


class DocsPassage(BaseModel):
    page: str  # the page path: pass it to show_docs_section
    section: str  # the section anchor: pass it to show_docs_section
    title: str  # "<page title> > <section heading>"
    text: str


class SearchDocsResult(BaseModel):
    passages: list[DocsPassage]
    note: str | None = None


async def search_docs(args: SearchDocsArgs, ctx: ToolContext) -> ToolOutput:
    hits, result = await _docs(ctx).search(args.query, ctx.lang)
    passages = [
        DocsPassage(
            page=h.page.path,
            section=h.section.anchor,
            title=f"{h.page.title} > {h.section.heading}",
            text=h.section.text,
        )
        for h in hits
    ]
    note = None if passages else "the help pages have nothing on this"
    return ToolOutput(SearchDocsResult(passages=passages, note=note), trace=retrieval_trace(result))


class ShowDocsSectionArgs(_Args):
    page: str = Field(max_length=200, description="the page path from search_docs")
    section: str | None = Field(
        default=None, max_length=80, description="the section from search_docs; omit for the page"
    )


class ShownResult(BaseModel):
    shown: str


async def show_docs_section(args: ShowDocsSectionArgs, ctx: ToolContext) -> ToolOutput:
    page, section = _docs(ctx).locate(args.page, args.section)
    shown = page.title + (f" > {section.heading}" if section else "")
    event = DocsSectionShown(path=page.path, section=section.anchor if section else None)
    return ToolOutput(ShownResult(shown=shown), (event,))


DOCS_TOOLS = ToolRegistry(
    (
        ToolSpec(
            name="search_docs",
            description=(
                "Search the website's help pages. Use it for any question about the product "
                "(setup, connecting, lights, errors, warranty) before answering; answer only "
                "from the passages it returns."
            ),
            args=SearchDocsArgs,
            authority="read",
            group="docs",
            handler=search_docs,
            requires=frozenset({"docs"}),
        ),
        ToolSpec(
            name="show_docs_section",
            description=(
                "Show the visitor the help section that answers them: opens its page and "
                "frames the section. Use it once a passage from search_docs answers the "
                "question; not when nothing did."
            ),
            args=ShowDocsSectionArgs,
            authority="ui",
            group="docs",
            handler=show_docs_section,
            requires=frozenset({"docs"}),
        ),
    )
)
