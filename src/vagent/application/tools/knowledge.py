"""get_knowledge: the shop's researched advice, comparisons and review findings.

Facts stay where they are: get_product for one product's data, get_policy for shop rules.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.knowledge import SOURCE_KIND

_LABELS = {
    "manufacturer_spec": "maker's specification",
    "independent_test": "a reviewer's test",
    "reviewer_opinion": "a reviewer's opinion",
    "shop_advice": "this shop's advice",
    "general_expertise": "general knowledge, not about one product",
}
MAX_PRODUCTS = 4


def _ids(value: str) -> list[str]:
    return [i.strip() for i in value.split(",") if i.strip()]


class GetKnowledgeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=2, max_length=200, description="What to find out, in the visitor's words."
    )
    product_ids: str | None = Field(
        default=None,
        max_length=200,
        description="Exact product ids it is about, comma-separated. Leave out if general.",
    )

    @field_validator("product_ids")
    @classmethod
    def _few_products(cls, value: str | None) -> str | None:
        if value and len(_ids(value)) > MAX_PRODUCTS:
            raise ValueError(f"at most {MAX_PRODUCTS} products")
        return value


class KnowledgePassage(BaseModel):
    id: str
    title: str
    text: str
    basis: str  # what kind of claim it is
    about: dict[str, str] | None = None  # product id -> name: what the passage describes
    # A guide's products only illustrate its topic. Under `about`, they were recommended as if
    # the guide had said they suit the visitor.
    related_not_recommended: dict[str, str] | None = None
    source: str | None = None
    date: str | None = None
    note: str | None = None


class GetKnowledgeResult(BaseModel):
    passages: list[KnowledgePassage]
    note: str | None = None


_NOTHING = {
    "nothing_on_these_products": (
        "No research on these products. Use get_product for their facts; say what is not known."
    ),
    "no_match": "Nothing researched on this. Say so, or answer from product facts only.",
}


_FOR_YOU = (
    "Notes for you, not a script: say what fits this visitor in your own words. "
    "'Ask the visitor' lines are questions for you to ask. Say a product suits a need only if "
    "a passage's text or the product's own facts say so."
)
_CHECK_PRICES = "Check live prices before saying which costs less."


def _note(relative_price: bool, limitations: str | None) -> str | None:
    parts = [_CHECK_PRICES] if relative_price else []
    if limitations:
        parts.append(f"Limits: {limitations[:240]}")
    return " ".join(parts) or None


async def get_knowledge(args: GetKnowledgeArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.knowledge is not None  # the runner checks `requires`
    ids = _ids(args.product_ids or "")
    if ctx.catalog:
        ids = [ctx.catalog.get(i).id for i in ids]  # an unknown id is the model's mistake
    found = ctx.knowledge.find(args.question, catalog=ctx.catalog, product_ids=ids, lang=ctx.lang)
    passages = []
    for hit in found.hits:
        p = hit.passage
        products = {
            i: product.name.get(ctx.lang)
            for i in p.product_ids[:MAX_PRODUCTS]
            if ctx.catalog and (product := ctx.catalog.find(i))
        }
        first = p.sources[0] if p.sources else None
        passages.append(
            KnowledgePassage(
                id=p.id,
                title=(p.heading or hit.doc.title).get(ctx.lang),
                text=p.text.get(ctx.lang),
                basis=_LABELS[p.evidence],
                about=(products or None) if hit.doc.kind != "guide" else None,
                related_not_recommended=(products or None) if hit.doc.kind == "guide" else None,
                source=first.title if first else None,
                date=(first.date if first else None) or hit.doc.source_date,
                note=_note(p.relative_price, hit.doc.limitations),
            )
        )
    trace = {
        "knowledge": {
            "revision": ctx.knowledge.book.revision,
            "product_ids": ids,
            "hits": [
                {"id": h.passage.id, "score": h.score, "kind": SOURCE_KIND[h.passage.evidence]}
                for h in found.hits
            ],
            "reason": found.reason,
        }
    }
    note = _NOTHING[found.reason] if found.reason else _FOR_YOU
    return ToolOutput(GetKnowledgeResult(passages=passages, note=note), trace=trace)


KNOWLEDGE_TOOLS = ToolRegistry(
    (
        ToolSpec(
            name="get_knowledge",
            description=(
                "This shop's researched advice. Call it before giving advice, a buying tip, a "
                "'which suits me' answer or a general how-to about the kind of products sold "
                "here (sizes, compatibility, comfort, travel, study), instead of answering from "
                "memory; also for what reviewers found on named products. Each passage says its "
                "basis: attribute opinions and tests, never present them as specifications. Not "
                "for prices, stock, one product's specs (get_product) or shop rules (get_policy)."
            ),
            args=GetKnowledgeArgs,
            authority="read",
            group="catalog",
            handler=get_knowledge,
            requires=frozenset({"knowledge"}),
        ),
    )
)
