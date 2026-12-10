"""The shop's tools: argument models, model-facing descriptions, compact results, handlers.

Descriptions are prompt text: they say when to use a tool, when not to, and what tricky
arguments mean. They are versioned with the registry hash and tuned only from tool_v0
failures (evals/tools).

Results are small typed objects: enough to answer, cite and refer to the products returned,
nothing the page or the database needs (no image paths, slugs, ranks or descriptions).

Free-text search goes through the site's retrieval ladder when it has one: the catalog
service first decides what is allowed (the filters, on live data), the ladder ranks inside
that set, and every price and stock level in the result is read from the catalog service
again, never from the index. The evidence pack and the retrieval trace go to the turn
record, not to the model.

On a commerce site the catalog is a synchronized copy: every product a tool returns is
re-priced from the shop's live offers first (application/live.py); what the shop no longer
sells is dropped, and the hard constraints are applied again to the live terms. When the
shop cannot be asked the result says the terms are unverified.

Hard constraints (category, brand, storage, price bounds) are filters over every product
returned and over the page listing, never a ranking signal. One the model left out of its
arguments is still applied when the visitor's own words state it unambiguously (the rule
parser of retrieval/query.py): a model that searches "Galaxy S Pen" for "Galaxy phone with
S Pen under 3500" must not list watches and earbuds as matches.
"""

import asyncio
import contextlib
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, Field

from vagent.application import live
from vagent.application.cart import MAX_QUANTITY, mirror_cart, options_in, resolve_line
from vagent.application.checkout import CheckoutShop
from vagent.application.interaction import recommended_in
from vagent.application.retrieval.documents import policy_doc_id
from vagent.application.retrieval.query import (
    missing_brand,
)
from vagent.application.retrieval.service import RetrievalResult, evidence
from vagent.application.services.catalog import (
    CatalogError,
    CatalogService,
    ProductQuery,
    normalize,
    size_gb,
)
from vagent.application.services.discovery import Discovery, discover, read_request
from vagent.application.services.needs import Fit, NeedRanking, for_someone_else, needs_in
from vagent.application.services.product_notes import ProductNotes, product_notes
from vagent.application.store_profile import says
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.cart import CartLine, CartProposal
from vagent.domain.catalog import PolicyBook, Product
from vagent.domain.checkout import PLACE_ORDER_S, CheckoutLine, CheckoutView
from vagent.domain.commerce import (
    CommerceError,
    EffectOutcomeUnknown,
    ItemRef,
    OrderProof,
    ReturnReason,
)
from vagent.domain.events import (
    CartEdited,
    CartLineProposed,
    CartViewed,
    CheckoutFilled,
    CheckoutStepShown,
    OrderPlaced,
    OrderReviewRequested,
    PageRequested,
    PolicyViewed,
    ProductsFound,
    ProductViewed,
    ReturnProposed,
    SearchFilters,
    SearchPurpose,
    ShopPage,
)
from vagent.domain.page import CheckoutStep
from vagent.domain.picks import TIERS, Pick
from vagent.domain.sessions import Scope, SessionMessage
from vagent.domain.spoken_confirmation import ReadOut, check_reply, classify, misheard
from vagent.domain.workflows import ReturnRequest

Sort = Literal["featured", "price_asc", "price_desc", "rating", "newest"]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- search_products ------------------------------------------------------------------


class SearchProductsArgs(_Args):
    query: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Other words about the product: type, model name or feature, e.g. "
            '"noise cancelling", "iPhone 15", "mechanical keyboard". Always with what they want '
            "it for, even said earlier: after 'to photograph my children', 'my limit is 4000' is "
            'query "camera", max_price 4000. Leave out words already given as category, brand, '
            "color, price or use."
        ),
    )
    category: str | None = Field(
        default=None,
        json_schema_extra={"vocab": "category"},
        description=(
            "The shop's category for the kind of product the visitor names (laptops, "
            "headphones, gaming...), whatever language they use; the page then shows it."
        ),
    )
    category_2: str | None = Field(
        default=None,
        json_schema_extra={"vocab": "category"},
        description=(
            "A second category, only when the visitor asks for two kinds at once "
            "(headphones and phones); the page lists both."
        ),
    )
    brand: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "One brand name, the maker of the products wanted; a product line names its brand "
            "(Galaxy: Samsung). Accessories for a device are often made by others: for them "
            "name the device in the query, not its brand here."
        ),
    )
    color: str | None = Field(default=None, max_length=30, description="One color, in English.")
    min_price: float | None = Field(
        default=None, ge=0, description="Lowest price in the shop currency (for 'over X')."
    )
    max_price: float | None = Field(
        default=None, ge=0, description="Highest price in the shop currency (for 'under X')."
    )
    use: str | None = Field(
        default=None,
        json_schema_extra={"vocab": "use"},
        description="An intended use or style the visitor named (shop's own labels).",
    )
    storage_gb: int | None = Field(
        default=None,
        ge=1,
        le=8192,
        description="Storage size the visitor asked for, in GB (1 TB = 1024).",
    )
    in_stock: bool | None = Field(default=None, description="true only if they ask for it.")
    on_sale: bool | None = Field(
        default=None, description="true only for deals: discounted, on sale, offers."
    )
    sort: Sort | None = Field(
        default=None,
        description="Only when the visitor asks for an order (cheapest first, newest...).",
        json_schema_extra={"vocab": "sort"},
    )
    limit: int = Field(default=5, ge=1, le=10, description="Products to return.")
    purpose: SearchPurpose | None = Field(
        default=None,
        json_schema_extra={"ask": True},
        description=(
            "Why you search. inform: they only want to know something (a price, whether it is "
            "sold, a fact) or you need facts to ask better; their page stays. recommend: they "
            "want help choosing or buying; their page then lists the products your reply names, "
            "in that order. show: they asked to see or browse products; all results are listed."
        ),
    )


class ProductBrief(BaseModel):
    """One product in a result list: what is needed to name, compare and refer to it."""

    id: str
    name: str
    name_ar: str | None = None  # Arabic replies only: the shop's Arabic name, said as is
    price: float
    was: float | None = None  # regular price when on sale
    colors: list[str] | None = None
    key: str | None = None  # two short identifying specs
    must_know: str | None = None  # tell the visitor whenever this product is named
    stock: Literal["out_of_stock", "backorder"] | None = None  # only when not in stock
    # With a storage size asked: the variant the price and stock are for.
    variant: dict[str, str] | None = None
    # With a need asked (camera, travel...): the published facts that speak for this product,
    # and those nobody states for it.
    why: list[str] | None = None
    unknown: list[str] | None = None
    # The store specialists' choice, from published reviews: what it is best for and why.
    pick: str | None = None
    evidence: str | None = None  # whose word the pick's reason is
    # Where the selection comes from: only the first may be told as the brand's own list.
    selection_kind: Literal["official_collection", "demo_selection", "editorial"] | None = None
    gives_up: str | None = None
    not_for: str | None = None
    needs: str | None = None  # what it only works with
    goes_with: list[str] | None = None  # names of products bought with it


class SearchProductsResult(BaseModel):
    applied: dict[str, str | float | bool]  # the filters and order actually used
    total: int  # with query words: the products whose text has all of them
    listing_total: int | None = None  # with query words: every product the filters allow
    returned: int = 0  # how many are listed here
    products: list[ProductBrief]  # the first `limit`, in this order
    not_found: list[str] | None = None  # returned products are alternatives to these terms
    note: str | None = None
    # Commerce sites: false when the shop could not confirm prices and stock just now.
    terms_verified: bool | None = None


# "I only want to know", "don't open the page": then nothing moves, whatever the model chose.
_ONLY_TO_KNOW = re.compile(
    r"\b(?:just (?:asking|curious|want to know|tell me)|only (?:asking|want (?:the |to )?"
    r"(?:info\w*|know))|do ?n.?t (?:open|show|move)"
    r"|بس (?:ابي|ابغي|عايز|ودي) اعرف|(?:ابي|ابغي|عايز|ودي) (?:بس اعرف|اعرف بس)"
    r"|لا (?:تفتح|تعرض|توريني)\w*|بس (?:اسال|سؤال|استفسر)|مجرد (?:سؤال|استفسار))\b"
)


def _purpose(args: SearchProductsArgs, ctx: ToolContext) -> SearchPurpose:
    return "inform" if _ONLY_TO_KNOW.search(normalize(ctx.message)) else args.purpose or "show"


async def search_products(args: SearchProductsArgs, ctx: ToolContext) -> ToolOutput:
    catalog = _catalog(ctx)
    if args.brand and missing_brand(args.brand, catalog):
        return ToolOutput(
            SearchProductsResult(applied={}, total=0, products=[], not_found=[args.brand])
        )
    # Two kinds asked together are one listing over both (the storefront's own filters).
    kinds = list(dict.fromkeys(c for c in (args.category, args.category_2) if c))
    request = ProductQuery(
        query=args.query,
        category=",".join(kinds) or None,
        brand=args.brand,
        color=args.color,
        min_price=args.min_price,
        max_price=args.max_price,
        in_stock=args.in_stock,
        on_sale=args.on_sale,
        storage_gb=args.storage_gb,
        tag=args.use,
        sort=args.sort,
        limit=args.limit,
    )
    request = _with_turn_budget(read_request(request, ctx.message, catalog), ctx)
    if not request.category and not request.brand:
        request = replace(request, category=_section_said(request.query, ctx, catalog))
    found = await discover(
        request,
        catalog,
        ctx.retrieval.products if ctx.retrieval else None,
        message=ctx.message,
    )
    q = found.query
    picks = _picks(found, catalog, ctx)
    listed = _picks_first(picks, found.products, q, catalog)
    led = listed is not found.products
    products, total, verified = await _live(ctx, listed, found.total, q)
    filters = {
        "category": q.category,
        "brand": q.brand,
        "color": q.color,
        "min_price": q.min_price,
        "max_price": q.max_price,
        "storage_gb": q.storage_gb,
        "use": q.tag,
        "in_stock": q.in_stock,
        "on_sale": q.on_sale,
    }
    applied = {
        k: v for k, v in {"query": q.query, **filters, "sort": q.sort}.items() if v is not None
    }
    # Category browse (no highlights) is one section; two kinds asked together is shopping.
    alone = {k for k, v in filters.items() if v is not None} == {"category"}
    browse = bool(
        alone
        and "," not in str(q.category)
        and not q.query
        and not args.sort
        and q.sort != "price_asc"
    )
    event = _search_event(
        ctx,
        applied,
        products,
        len(products) if found.ranked or found.needs else total,
        browse=browse,
        by_query=bool(q.query),
    ).model_copy(update={"purpose": _purpose(args, ctx)})
    return ToolOutput(
        SearchProductsResult(
            applied=applied,
            total=total,
            listing_total=found.listing_total,
            returned=len(products),
            products=[
                _with_pick(_brief(p, catalog, q, ctx.lang, found.fit(p.id)), picks, ctx)
                for p in products
            ],
            not_found=list(found.unsold) or None,
            note=_with_unverified(
                _with_prices(_picks_note(picks, found.note) if led else found.note, products),
                verified,
            ),
            terms_verified=verified,
        ),
        (event,),
        trace=retrieval_trace(found.ranked) if found.ranked else needs_trace(found.needs),
    )


_BEST = {normalize(w) for w in ("best", "top", "good", "great", "أفضل", "أحسن", "ممتاز", "زين")}


def _section_said(query: str | None, ctx: ToolContext, catalog: CatalogService) -> str | None:
    """The one section the visitor's words name, for a search that names none: "a perfume for
    work" searched as nothing, or as "daily", went over the whole shop and found diffusers and
    a bag. Only when the query is no more than a use our picks know: "case" beside "phone" is
    not a search of phones."""
    said = normalize(ctx.message).split()
    slugs = {catalog.category_slug(w) or catalog.category_slug(w.removeprefix("ال")) for w in said}
    if len(slugs := slugs - {None}) != 1:
        return None
    section = slugs.pop()
    uses = {
        word
        for pick in (ctx.picks.pick if ctx.picks else ())
        if (p := catalog.find(pick.product)) and section and catalog.in_category(p, section)
        for word in pick.uses
    }
    words = normalize(query or "").split()
    return section if all(any(says(w, use) for use in uses) for w in words) else None


def _picks(found: Discovery, catalog: CatalogService, ctx: ToolContext) -> dict[str, Pick]:
    """The specialists' picks for this search, by product, in the order they are offered: those
    for the use the visitor named, else the general ones. Only of the kind asked for (or the
    kinds the search found), and only products that pass the request's filters."""
    q = found.query
    kind = q.category or ",".join(dict.fromkeys(p.category for p in found.products))
    if ctx.picks is None:
        return {}
    said = normalize(f"{ctx.message} {q.query or ''}")
    if not q.category and any(
        pick.type == "collection" and any(says(said, word) for word in pick.uses)
        for pick in ctx.picks.pick
    ):
        kind = (
            ""  # "what is most requested here?" asks across the shop, not in what its words found
        )
    elif not kind:
        return {}
    kinds = replace(q, category=kind or None)
    fitting = [
        pick
        for pick in ctx.picks.pick
        if (p := catalog.find(pick.product))
        and p.in_stock
        and catalog.matches(p, kinds)
        and not any(says(said, word) for word in pick.avoid)
    ]
    # A list for both ("most requested") holds women's perfumes too: not for "a men's one".
    others = for_someone_else(said, [catalog.get(pick.product) for pick in fitting], catalog)
    fitting = [pick for pick in fitting if pick.product not in others]
    # More of the visitor's own words first ("woody, for work"), then the file's order.
    fit = [(sum(says(said, word) for word in pick.uses), pick) for pick in fitting]
    chosen = [pick for n, pick in sorted(fit, key=lambda f: -f[0]) if n]
    # "A cheap phone for games" is for games first: cheap alone also names slow phones.
    chosen = [pick for pick in chosen if pick.type not in TIERS] or chosen
    needs = set(found.needs.needs if found.needs else ())
    if not chosen:  # said in a form no pick lists («يصور زين» for a camera): the need read from it
        asked = {n.name for n in needs_in(f"{ctx.message} {q.query or ''}")}
        uses = asked - {"low_price", "top_model"}
        chosen = [pick for pick in fitting if uses & {n.name for n in needs_in(_use_text(pick))}]
    if chosen and "low_price" in needs:
        chosen.sort(key=lambda pick: catalog.get(pick.product).price)
    # A need the facts speak for and no pick covers keeps their order: general picks put the
    # dearest phone first for "a cheap phone". "The best phone" asks for the general ones.
    if not chosen and needs <= {"top_model"}:
        chosen = [pick for pick in fitting if not pick.uses]
        # "tv with a camera" says more than its kind: a general pick must be among its finds.
        words = normalize(q.query or "").split()
        if any(word not in _BEST and not catalog.category_slug(word) for word in words):
            ids = {p.id for p in found.products}
            chosen = [pick for pick in chosen if pick.product in ids]
    first: dict[str, Pick] = {}
    for pick in chosen:
        first.setdefault(pick.product, pick)
    return first


def _use_text(pick: Pick) -> str:
    return " ".join(pick.uses).replace("*", "")


def _picks_first(
    picks: dict[str, Pick], found: list[Product], q: ProductQuery, catalog: CatalogService
) -> list[Product]:
    """Picks lead a listing nobody asked an order of; a product the visitor named leads its own."""
    named = q.query and (catalog.named_in(q.query) or catalog.spoken(q.query))
    if not picks or named or q.sort not in (None, "relevance", "featured"):
        return found
    lead = [catalog.get(product_id) for product_id in picks]
    return [*lead, *(p for p in found if p.id not in picks)][: q.limit]


def _goes_with(product_id: str, ctx: ToolContext) -> list[str] | None:
    """What the specialists pair with a product: those in stock and not in the cart."""
    if ctx.picks is None:
        return None
    held = {product_id, *(line.product_id for line in ctx.session.cart.lines)}
    catalog = _catalog(ctx)
    paired = dict.fromkeys(
        i for pick in ctx.picks.pick if pick.product == product_id for i in pick.goes_with
    )
    names = [
        p.name.en for i in paired if (p := catalog.find(i)) and p.in_stock and p.id not in held
    ]
    return names[:3] or None


def _picks_note(picks: dict[str, Pick], note: str | None) -> str:
    first = (
        "those with 'pick' come first: candidates for what each says, not a ranking. Choose by "
        "what this visitor needs and can spend"
    )
    sources = {pick.evidence for pick in picks.values() if pick.type == "collection"}
    if "store" in sources:
        first += "; the collection is the one the store publishes: it gives no order or numbers"
    if "merchandising" in sources:
        first += "; the selection is the shop's own choice, not sales figures: offer it as ours"
    return f"{first}; the others: {note}" if note else first


_SELECTION = {
    ("collection", "store"): "official_collection",
    ("collection", "merchandising"): "demo_selection",
}


def _works_only_with(product_id: str, ctx: ToolContext) -> str | None:
    """Said when its pick does not lead too: a dock was refused to a visitor whose Mac it fits."""
    known = ctx.picks.pick if ctx.picks else ()
    return next((p.needs for p in known if p.product == product_id and p.needs), None)


def _with_pick(brief: ProductBrief, picks: dict[str, Pick], ctx: ToolContext) -> ProductBrief:
    if not (pick := picks.get(brief.id)):
        return brief.model_copy(update={"needs": _works_only_with(brief.id, ctx)})
    catalog = _catalog(ctx)
    others = [p.name.en for i in pick.goes_with if (p := catalog.find(i)) and p.in_stock]
    return brief.model_copy(
        update={
            "pick": f"{pick.best}: {pick.why}",
            "evidence": pick.evidence,
            "selection_kind": _SELECTION.get((pick.type, pick.evidence), "editorial"),
            "gives_up": pick.trade_off,
            "not_for": pick.not_for,
            "needs": pick.needs,
            "goes_with": others or None,
        }
    )


def needs_trace(ranking: NeedRanking | None) -> dict[str, Any] | None:
    """Why products were ordered as they were, for the turn record: never sent to the model."""
    if ranking is None:
        return None
    return {
        "needs": list(ranking.needs),
        "considered": ranking.considered,
        "without_evidence": ranking.considered - len(ranking.fits),
        "ranked": [
            {"id": f.product.id, "score": f.score, "why": list(f.reasons)}
            for f in ranking.fits[:20]
        ],
    }


def _search_event(
    ctx: ToolContext,
    applied: dict[str, str | float | bool],
    products: list[Product],
    total: int,
    *,
    browse: bool = False,
    by_query: bool = False,
) -> ProductsFound:
    catalog = _catalog(ctx)
    search = SearchFilters.model_validate(applied)
    # A browse's products too: the reply may name some of them, which are then pointed at.
    cues = [catalog.product_cue(p) for p in products]
    if search.query:
        # Retrieval can interpret model paraphrases, but a storefront's literal q field
        # must contain only terms grounded in the visitor's words or returned products.
        grounded = set(normalize(ctx.message).split())
        for cue, p in zip(cues, products, strict=True):
            facts = [cue.product_id, cue.name, cue.name_ar or "", cue.brand, cue.model, *p.aliases]
            grounded.update(normalize(" ".join(facts)).split())
        words = set(normalize(search.query).split())
        if not words or not words <= grounded:
            search = search.model_copy(update={"query": None})
    return ProductsFound(
        search=search,
        product_ids=[p.id for p in products],
        total=total,
        browse=browse,
        products=cues,
        by_query=by_query,
    )


async def _live(
    ctx: ToolContext, products: list[Product], total: int, q: ProductQuery
) -> tuple[list[Product], int, bool | None]:
    """The products on the shop's live terms, still meeting the query's hard constraints;
    the total less those that no longer do. Unchanged on a site without a shop backend."""
    if ctx.commerce is None:
        return _in_stock_first(products, q.query, q, ctx), total, None
    checked = await live.check(ctx.commerce, products)
    if not checked.verified:
        return _in_stock_first(products, q.query, q, ctx), total, False
    catalog = _catalog(ctx)
    # One listed although it misses a filter is the product the visitor named (the note says
    # what it misses): taking it out here told them the shop does not sell it.
    named = {p.id for p in products if not catalog.matches(p, q)}
    kept = [p for p in checked.products if p.id in named or catalog.matches(p, q)]
    return (
        _in_stock_first(kept, q.query, q, ctx),
        max(total - (len(products) - len(kept)), len(kept)),
        True,
    )


def _in_stock_first(
    products: list[Product], words: str | None, q: ProductQuery, ctx: ToolContext
) -> list[Product]:
    """Products that can be bought now ahead of the others, each group in its own order:
    the first few become the chat cards and the recommendation. An order the visitor asked
    for (cheapest first...), or a product they named, is kept as it is."""
    catalog = _catalog(ctx)
    named = words and (catalog.named_in(words) or catalog.name_part(words) or catalog.spoken(words))
    if named or q.sort not in (None, "relevance", "featured"):
        return products
    return sorted(products, key=lambda p: p.stock_status != "instock")


def _with_prices(note: str | None, products: list[Product]) -> str | None:
    """Said with every search: with only the last of three saying it, the reply had no price."""
    return "; ".join(filter(None, [note, _SAY_PRICE])) if products else note


_SAY_PRICE = "say the price of each product you name"


def _with_unverified(note: str | None, verified: bool | None) -> str | None:
    if verified is not False:
        return note
    return f"{note}; {live.UNVERIFIED_NOTE}" if note else live.UNVERIFIED_NOTE


def retrieval_trace(result: RetrievalResult) -> dict[str, Any]:
    t = result.trace
    return {
        "evidence": evidence(result).model_dump(mode="json", exclude_none=True),
        "lexical_query": t.lexical_query,
        "semantic_query": t.semantic_query,
        "identifiers": t.identifiers,
        "lang": t.lang,
        "filters": t.filters,
        "filter_source": t.filter_source,
        "allowed": t.allowed,
        "exact": t.exact,
        "lexical": t.lexical,
        "dense": t.dense,
        "dense_model": t.dense_model,
        "query_tokens": t.query_tokens,
        "dense_status": t.dense_status,
        "dense_error": t.dense_error,
        "embed_attempts": t.embed_attempts,
        "embed_wait_ms": t.embed_wait_ms,
        "degraded": t.degraded,
        "fusion": t.fusion,
        "fused": t.fused[:20],
        "reranked": t.reranked,
        "latency_ms": t.latency_ms,
    }


def _has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def _brief(
    p: Product,
    catalog: CatalogService,
    query: ProductQuery,
    lang: str = "en",
    fit: Fit | None = None,
) -> ProductBrief:
    # An Arabic reply names a product by its Arabic name when the shop gives one: read from
    # the English name, Arabic replies spelled names in Latin.
    arabic = (
        p.name.ar if lang == "ar" and p.name.ar != p.name.en and _has_arabic(p.name.ar) else None
    )
    brief = ProductBrief(
        id=p.id,
        name=p.name.en,
        name_ar=arabic,
        price=p.price,
        was=p.regular_price if p.on_sale else None,
        colors=[catalog.color_name(c) for c in p.colors[:4]] or None,
        key=", ".join(p.key_specs[:2]) or None,
        must_know=p.must_know,
        stock=_stock(p.stock_status),
        why=list(fit.reasons) or None if fit else None,
        unknown=list(fit.unknown) or None if fit else None,
    )
    # The product's own price is its cheapest variant's: for "512 GB" quote the 512 GB one.
    offers = catalog.storage_offers(p, query)
    if not offers:
        return brief
    v = offers[0]
    return brief.model_copy(
        update={
            "price": v.price,
            "was": v.regular_price if v.regular_price > v.price else None,
            "stock": _stock(v.stock_status),
            "variant": v.options,
        }
    )


def _with_turn_budget(request: ProductQuery, ctx: ToolContext) -> ProductQuery:
    """Keep a budget across the searches of one turn: a model that searched "phones up to
    4000" and then "phones, best camera" still means up to 4000 (measured: the second
    search's unfiltered list was what the visitor saw). A new price replaces it; another
    category does not inherit it; the next turn starts without it."""
    kinds = (request.category or "").split(",")
    if request.min_price is not None or request.max_price is not None:
        # Kinds asked together ("phones and tablets up to 4000") each keep the budget.
        ctx.budgets.update(dict.fromkeys(kinds, (request.min_price, request.max_price)))
        return request
    kept = {ctx.budgets.get(kind) for kind in kinds}
    if len(kept) == 1 and (budget := kept.pop()):
        return replace(request, min_price=budget[0], max_price=budget[1])
    return request


Unavailable = Literal["out_of_stock", "backorder"]
_UNAVAILABLE: dict[str, Unavailable] = {"outofstock": "out_of_stock", "onbackorder": "backorder"}


def _stock(status: str) -> Unavailable | None:
    return _UNAVAILABLE.get(status)


# ---- get_product ----------------------------------------------------------------------


class ProductReview(BaseModel):
    basis: str = "reviewer findings (say who found it), not shop specifications"
    against: str  # "<id> <name>" of the product it was researched against
    findings: list[str]  # "criterion: this product (other: the alternative's)"
    advice: list[str] = []  # when this product suits whom, and its trade-off
    faq: list[str] = []  # "question → answer" the research answers for this pair
    sources: list[str]
    avoid: str | None = None


def _reviews(p: Product, ctx: ToolContext) -> list[ProductReview] | None:
    if ctx.reviews is None:
        return None
    out = []
    for pair, col in ctx.reviews.with_product(p.id):
        other = pair.skus[1 - col]
        found = ctx.catalog.find(other) if ctx.catalog else None
        out.append(
            ProductReview(
                against=f"{other} {found.name.en}" if found else other,
                findings=[
                    f"{c.label.get(ctx.lang)}: {c.values[col].get(ctx.lang)} "
                    f"(other: {c.values[1 - col].get(ctx.lang)})"
                    for c in pair.criteria
                ],
                advice=[
                    f"{a.when.get(ctx.lang)} — {a.tradeoff.get(ctx.lang)}"
                    for a in pair.advice
                    if a.sku == p.id
                ],
                faq=[f"{qa.q.get(ctx.lang)} → {qa.a.get(ctx.lang)}" for qa in pair.faq],
                sources=[src.title for src in pair.sources],
                avoid=pair.avoid,
            )
        )
    return out or None


class GetProductArgs(_Args):
    product_id: str = Field(
        min_length=1,
        max_length=40,
        description="The product id from search results or the page context, e.g. NB-PH-001.",
    )


class VariantBrief(BaseModel):
    sku: str
    options: dict[str, str]
    price: float
    stock: Literal["out_of_stock", "backorder"] | None = None


class ProductDetails(BaseModel):
    id: str
    name: str
    brand: str
    category: str
    price: float
    price_max: float | None = None  # when variants differ in price
    was: float | None = None
    stock: Literal["in_stock", "out_of_stock", "backorder"]
    colors: list[str] | None = None
    options: dict[str, list[str]] | None = None
    variants: list[VariantBrief] | None = None
    summary: str
    features: list[str]
    specs: dict[str, str]
    warranty_months: int
    rating: float
    rating_count: int
    terms_verified: bool | None = None  # commerce sites: see SearchProductsResult
    note: str | None = None
    # From the shop's published product page (product_notes.py), when it has one.
    suits: str | None = None
    strengths: list[str] | None = None
    limits: list[str] | None = None
    buying_note: str | None = None
    in_box: list[str] | None = None
    works_with: list[str] | None = None
    goes_with: list[str] | None = None  # what the store's specialists pair with it
    gives_up: str | None = None  # the specialists' word on what it gives up, and for whom
    not_for: str | None = None
    needs: str | None = None  # what it only works with
    specs_source: str | None = None
    # Attributed review research on this product against a close alternative: opinion and
    # test results with their source, never specifications of the product.
    reviews: list[ProductReview] | None = None


async def get_product(args: GetProductArgs, ctx: ToolContext) -> ToolOutput:
    catalog = _catalog(ctx)
    p = catalog.get(args.product_id)
    verified = None

    async def page() -> Any:
        return await ctx.storefront.json(f"p/{p.id}.json") if ctx.storefront else None

    if ctx.commerce is None:
        raw = await page()
    else:
        checked, raw = await asyncio.gather(live.check(ctx.commerce, [p]), page())
        if checked.gone:
            raise CatalogError("no_longer_sold", "the shop no longer sells this product")
        p, verified = checked.products[0], checked.verified
    notes = product_notes(raw, ctx.lang, catalog) or ProductNotes()
    pick = next((k for k in (ctx.picks.pick if ctx.picks else ()) if k.product == p.id), None)
    specs = notes.specs | p.specs  # the commerce record wins a label both name
    return ToolOutput(
        ProductDetails(
            id=p.id,
            name=p.name.en,
            brand=catalog.brand_name(p.brand),
            category=p.category,
            price=p.price,
            price_max=p.price_max if p.price_max != p.price else None,
            was=p.regular_price if p.on_sale else None,
            stock=_stock(p.stock_status) or "in_stock",
            colors=[catalog.color_name(c) for c in p.colors] or None,
            options=p.options or None,
            variants=[
                VariantBrief(
                    sku=v.sku, options=v.options, price=v.price, stock=_stock(v.stock_status)
                )
                for v in p.variants[:12]
            ]
            or None,
            summary=p.short.get(ctx.lang),
            features=p.features[:6],
            specs=specs,
            warranty_months=p.warranty_months,
            rating=p.rating,
            rating_count=p.rating_count,
            terms_verified=verified,
            note=_with_unverified(None, verified),
            suits=notes.suits,
            strengths=notes.strengths or None,
            limits=notes.limits or None,
            buying_note=notes.buying_note,
            in_box=notes.in_box or None,
            works_with=notes.works_with or None,
            goes_with=_goes_with(p.id, ctx),
            gives_up=pick.trade_off if pick else None,
            not_for=pick.not_for if pick else None,
            needs=_works_only_with(p.id, ctx),
            specs_source=notes.specs_source,
            reviews=_reviews(p, ctx),
        ),
        (ProductViewed(product_id=p.id, product=catalog.product_cue(p)),),
    )


# ---- get_policy -----------------------------------------------------------------------


class GetPolicyArgs(_Args):
    topic: str = Field(json_schema_extra={"vocab": "policy"}, max_length=40)
    question: str | None = Field(
        default=None,
        max_length=150,
        description="The visitor's question in their words, to find the exact passages.",
    )
    show_page: bool = Field(
        default=False,
        description=(
            "True only when they ask to see or open the policy page itself ('show me the "
            "policy', 'وريني السياسة'); a question is answered without leaving their page."
        ),
    )


class PolicyPassage(BaseModel):
    id: str  # "policy:<topic>#<section>" or "faq:<id>"
    title: str
    text: str


class PolicyResult(BaseModel):
    topic: str
    title: str
    summary: str
    sections: dict[str, str]  # heading -> text
    # With a question: the passages that answer it best, from any policy or the FAQ.
    passages: list[PolicyPassage] | None = None


async def get_policy(args: GetPolicyArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.policies is not None  # the runner checks `requires`
    policy = ctx.policies.get(args.topic)
    if policy is None:
        topics = ", ".join(p.id for p in ctx.policies.policies)
        raise CatalogError("unknown_topic", f"topics: {topics}")
    lang = ctx.lang
    passages, trace = None, None
    # Without a question, the visitor's own words: a topic picked too narrowly ("delivery" for
    # "is this a real shop?") still brings the passage that answers, from any page or the FAQ.
    question = args.question or ctx.message[:150]
    if question and ctx.retrieval and ctx.retrieval.policies:
        result = await ctx.retrieval.policies.retrieve(question, limit=3)
        passages = [_passage(ctx.policies, h.id, lang) for h in result.hits]
        trace = retrieval_trace(result)
    return ToolOutput(
        PolicyResult(
            topic=policy.id,
            title=policy.title.get(lang),
            summary=policy.summary.get(lang),
            sections={s.h.get(lang): s.p.get(lang) for s in policy.sections},
            passages=passages,
        ),
        (PolicyViewed(topic=policy.id, show_page=args.show_page),),
        trace=trace,
    )


def _passage(book: PolicyBook, unit_id: str, lang: Literal["ar", "en"]) -> PolicyPassage:
    """A policy unit's text in the visitor's language (ids as in retrieval/documents.py)."""
    if unit_id.startswith("faq:"):
        entry = next(e for e in book.faq if f"faq:{e.id}" == unit_id)
        return PolicyPassage(id=unit_id, title=entry.q.get(lang), text=entry.a.get(lang))
    policy_id = unit_id.removeprefix("policy:").partition("#")[0]
    policy = next(p for p in book.policies if p.id == policy_id)
    section = next(s for s in policy.sections if policy_doc_id(policy.id, s.h.en) == unit_id)
    title = f"{policy.title.get(lang)} > {section.h.get(lang)}"
    return PolicyPassage(id=unit_id, title=title, text=section.p.get(lang))


# ---- get_cart -------------------------------------------------------------------------


class GetCartArgs(_Args):
    pass


class CartLineBrief(BaseModel):
    product_id: str
    name: str
    options: dict[str, str] | None = None
    quantity: int
    unit_price: float


class CartResult(BaseModel):
    items: list[CartLineBrief]
    count: int
    subtotal: float
    note: str | None = None


async def get_cart(args: GetCartArgs, ctx: ToolContext) -> ToolOutput:
    cart, note = ctx.session.cart, None
    if ctx.commerce is not None:
        # The shop owns the cart: read the one this browser has (the shopper may have changed
        # it on the storefront); the session's copy only when the shop cannot be asked.
        try:
            if ctx.shop_cart is None:
                raise CommerceError("rejected", "no shop cart was sent")
            cart = mirror_cart(await ctx.commerce.read_cart(ctx.shop_cart), _catalog(ctx))
        except CommerceError:
            note = "the shop cart could not be read just now: this is the last copy we saw"
    return ToolOutput(
        CartResult(
            items=[
                CartLineBrief(
                    product_id=line.product_id,
                    name=line.name,
                    options=line.options or None,
                    quantity=line.quantity,
                    unit_price=line.unit_price,
                )
                for line in cart.lines
            ],
            count=cart.count,
            subtotal=cart.subtotal,
            note=note,
        ),
        (CartViewed(count=cart.count),),
    )


# A cart tool reads or writes the shop's own cart: the live offer, the add and the cart read
# after it each wait for the shop (up to the adapter's 3 s a request). The default 2 s cut an
# add the shop then made (the line was in the cart, the visitor told it failed).
CART_SHOP_S = 6.0


# ---- propose_add_to_cart ----------------------------------------------------------------


class ProposeAddToCartArgs(_Args):
    product_id: str = Field(min_length=1, max_length=40, description="The product id.")
    quantity: int = Field(default=1, ge=1, le=MAX_QUANTITY)
    variant: str | None = Field(
        default=None,
        max_length=60,
        description=(
            'The option values the visitor chose, from get_product options, e.g. "512" or '
            '"black 256". Leave out what they have not chosen.'
        ),
    )


class ProposalResult(BaseModel):
    proposal_id: str
    name: str
    options: dict[str, str] | None = None
    quantity: int
    unit_price: float
    status: Literal["awaiting_visitor_confirmation"] = "awaiting_visitor_confirmation"
    # Said in plain words as well: a model asked again after "yes, confirm" read the status
    # alone as success and told the visitor the item was added.
    added_to_cart: Literal[False] = False
    # A new offer for a product already offered (say "make it three" before it was added):
    # still nothing in the cart, whatever the visitor's words suggest.
    replaces_earlier_offer: bool | None = None
    ask: str | None = None
    note: str = (
        "NOT added to the cart yet. Your reply is only the `ask` question with the price, once, "
        'and does not begin with "I added" (أضفت); when they say yes '
        "in their next turn call confirm_add_to_cart. An answer that is neither yes nor no "
        '("لحظة", "وش؟", "wait") gets one short question back, such as "تقصد أضيفها؟". '
        "They can also press Add on the card. "
        "Never say it was added before a result says added_to_cart: true."
    )


async def propose_add_to_cart(args: ProposeAddToCartArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.cart is not None  # the runner checks `requires`
    # A visitor answering "yes" to an earlier offer of this product often makes the model
    # offer it again; a fresh offer could never be confirmed in its own turn, so the yes was
    # lost while the reply said "added". Their yes confirms the earlier offer instead.
    # The yes is to the product the question named, whichever one the model passes now.
    about = _asked_about(ctx)
    if (earlier := _answered_offer(about.id if about else args.product_id, ctx)) is not None:
        return await confirm_add_to_cart(ConfirmAddArgs(proposal_id=earlier), ctx)
    # Their yes answers a question the model asked only in words last turn: offering now
    # would wait for yet another yes. That question was the offer.
    asked = await _offer_asked_in_words(ctx, args.product_id, args.quantity, args.variant)
    if asked is not None:
        return await _add_offer(asked, ctx)
    # "Add Halden Aqua, 120?" "Yes, add it", and the model offered the other product.
    if about is not None and about.id != _catalog(ctx).get(args.product_id).id:
        raise CatalogError(
            "other_product",
            f"their yes answers your last question, which was about {about.name.en} "
            f"({about.id}): call propose_add_to_cart for that product, not another one",
        )
    # The same offer still waiting from an earlier turn: asked to check out, the model offered
    # it once more and the checkout never opened. No second card; it is told to act instead.
    if (same := _pending_offer(args, ctx)) is not None:
        line = same.line
        why = _not_a_yes(same, ctx)
        # Only a yes is asked again; "check out" is done, not answered with the offer.
        agrees = classify(ctx.message, ctx.asr_confidence, offer="cart", fixed=True) != "unclear"
        ask = await _ask_again(same, why, ctx) if why and agrees else None
        return ToolOutput(
            ProposalResult(
                proposal_id=same.proposal_id,
                name=line.name,
                options=line.options or None,
                quantity=line.quantity,
                unit_price=line.unit_price,
                ask=ask,
                note="Still only offered, not added. Say only `ask`; their next yes adds it."
                if ask
                else "Already offered and still waiting; do not offer it again. Do what their "
                "message asks now (to check out: review_order); the Add button stays on its card.",
            )
        )
    # Already a line of their cart: "make the charger three" was offered as 3 more and a yes
    # left 4. No new offer; the model sets the line to the total they asked for.
    if (held := await _in_cart(args, ctx)) is not None:
        return ToolOutput(
            InCartResult(
                product_id=held.product_id,
                name=held.name,
                options=held.options or None,
                quantity_in_cart=held.quantity,
            )
        )
    proposal = await ctx.cart.propose(
        _catalog(ctx),
        ctx.session.key,
        args.product_id,
        args.quantity,
        args.variant,
        ctx.commerce,
        asked_in=ctx.message,
    )
    line = proposal.line
    ctx.cart_changed.add(line.product_id)
    # The whole question, ready to say: told only to ask, the voice said "I added it, confirm?"
    # over an empty cart.
    ask = _offer_question(line, ctx)
    replaced = any(
        o.line.product_id == line.product_id and not o.confirmed_with and o is not proposal
        for o in ctx.session.proposals
    )
    return ToolOutput(
        ProposalResult(
            replaces_earlier_offer=replaced or None,
            proposal_id=proposal.proposal_id,
            name=line.name,
            options=line.options or None,
            quantity=line.quantity,
            unit_price=line.unit_price,
            ask=ask,
        ),
        (
            CartLineProposed(
                proposal_id=proposal.proposal_id,
                product_id=line.product_id,
                sku=line.sku,
                options=line.options,
                quantity=line.quantity,
                unit_price=line.unit_price,
            ),
        ),
    )


# ---- confirm_add_to_cart ----------------------------------------------------------------


class ConfirmAddArgs(_Args):
    proposal_id: str = Field(
        pattern=r"^[A-Za-z0-9_-]{8,32}$", description="The proposal_id propose_add_to_cart gave."
    )


class ConfirmAddResult(BaseModel):
    added_to_cart: bool
    name: str | None = None
    quantity: int | None = None
    cart_count: int | None = None
    reason: str | None = None
    goes_with: list[str] | None = None  # what the store's specialists pair with it
    ask: str | None = None
    note: str


class InCartResult(BaseModel):
    product_id: str
    name: str
    options: dict[str, str] | None = None
    quantity_in_cart: int
    added_to_cart: Literal[False] = False
    note: str = (
        "Already in their cart: nothing was offered or added. To change how many, call "
        'edit_cart set_quantity with the total they want ("make it three" = 3; "one more" '
        "= the quantity in the cart + 1)."
    )


async def _in_cart(args: ProposeAddToCartArgs, ctx: ToolContext) -> CartLine | None:
    """The visitor's cart line of exactly this product (and its chosen options), if any."""
    catalog = _catalog(ctx)
    product = catalog.find(args.product_id)
    if product is None:
        return None
    cart = ctx.session.cart
    if ctx.commerce is not None and ctx.shop_cart is not None:
        # The shop owns the cart; the session's copy when it cannot be read.
        with contextlib.suppress(CommerceError):
            cart = mirror_cart(await ctx.commerce.read_cart(ctx.shop_cart), catalog)
    options = options_in(product, args.variant or "", catalog) if args.variant else None
    return next(
        (
            line
            for line in cart.lines
            if line.product_id == product.id and (options is None or line.options == options)
        ),
        None,
    )


def _pending_offer(args: ProposeAddToCartArgs, ctx: ToolContext) -> CartProposal | None:
    """An unconfirmed offer of exactly this line made in an earlier turn of the visitor."""
    catalog = _catalog(ctx)
    product = catalog.find(args.product_id)
    if product is None:
        return None
    options = options_in(product, args.variant or "", catalog)
    for offer in reversed(ctx.session.proposals):
        line = offer.line
        if (line.product_id, line.quantity, line.options) == (product.id, args.quantity, options):
            later = any(m.role == "user" and m.at > offer.created_at for m in ctx.session.messages)
            return offer if not offer.confirmed_with and later else None
    return None


def _answered_offer(product_id: str, ctx: ToolContext) -> str | None:
    """The latest unconfirmed offer of this product from an earlier turn, when the visitor's
    words now are a yes to it (the same check confirm_add_to_cart makes)."""
    found = ctx.catalog.find(product_id) if ctx.catalog else None
    for offer in reversed(ctx.session.proposals):
        if found is None or offer.line.product_id != found.id or offer.confirmed_with:
            continue
        return offer.proposal_id if _not_a_yes(offer, ctx) is None else None
    return None


def _not_a_yes(offer: CartProposal, ctx: ToolContext) -> str | None:
    """None when the visitor's words now are a yes to `offer`; else why not. One turn may come
    in between ("how much is it?") when the yes itself says to add ("yes, add it") and that turn
    brought up no other product; a bare yes may be the answer to whatever was asked there."""
    product = _catalog(ctx).find(offer.line.product_id)
    if any(p.id != offer.line.product_id for p in _catalog(ctx).named_in(ctx.message)):
        return "another_product"
    if _which_offer(offer, ctx):
        return "which_one"
    name = f"{product.name.en} {product.name.ar}" if product else offer.line.name
    fixed = product is not None and not product.variants
    since = [m for m in ctx.session.messages if m.at > offer.created_at]
    asked_at, asked_in = offer.created_at, offer.asked_in
    before = [m.content for m in since if m.role == "user"]
    if asked_in in before:
        # The turn that asked is over: the same words now ("ضيفه", "ضيفه") are an answer.
        before.remove(asked_in)
        asked_in = ""
    if before and (again := _offered_again_at(offer, since, ctx)) is not None:
        asked_at, asked_in, before = again, "", []
    # A word that made no sense ("Addison") is no turn of its own.
    later = [said for said in before if not misheard(said)]
    if (
        before
        and len(later) <= 1
        and not offer.confirmed_with
        and classify(ctx.message, ctx.asr_confidence, offer="cart", name=name, fixed=fixed)
        == "explicit"
        and not _another_product(offer, since, ctx)
    ):
        before = []
    return check_reply(
        asked_at,
        asked_in,
        ctx.message,
        ctx.asr_confidence,
        datetime.now(UTC),
        before,
        offer="cart",
        name=name,
        fixed=fixed,
    )


_ADDS = re.compile(r"\b(?:add|ا?ضيف\w*|اضاف\w*|نضيف\w*)\b")  # noqa: RUF001


def _offered_again_at(
    offer: CartProposal, since: list[SessionMessage], ctx: ToolContext
) -> datetime | None:
    """When the agent's last reply asked once more to add exactly the offered product: the
    visitor's words now answer that question, whatever was misheard before it."""
    last = since[-1] if since else None
    product = _catalog(ctx).find(offer.line.product_id)
    if last is None or last.role != "assistant" or product is None:
        return None
    asks = re.search("[?؟]", last.content) and _ADDS.search(normalize(last.content))
    if not asks or not recommended_in(last.content, [product], _catalog(ctx), ""):
        return None
    return None if _another_product(offer, since, ctx) else last.at


async def _ask_again(offer: CartProposal, why: str, ctx: ToolContext) -> str | None:
    """The offer's question, asked in this turn once more, so that the next yes counts. None
    where asking the same again is wrong: a refusal, a question of theirs, another product."""
    product = _catalog(ctx).find(offer.line.product_id)
    since = [m for m in ctx.session.messages if m.at > offer.created_at]
    agrees = classify(ctx.message, ctx.asr_confidence, offer="cart", fixed=True) != "unclear"
    if (
        why not in {"unclear", "late", "not_next_turn"}
        or product is None
        or not (agrees or misheard(ctx.message))
        or _another_product(offer, since, ctx)
    ):
        return None
    assert ctx.cart is not None  # the runner checks `requires`
    await ctx.cart.ask_again(ctx.session.key, offer.proposal_id, ctx.message)
    return _offer_question(offer.line, ctx)


def _offer_question(line: CartLine, ctx: ToolContext) -> str:
    many = f"{line.quantity} x " if line.quantity > 1 else ""
    if ctx.lang == "ar":
        return f"أضيف لك {many}{line.name} للسلة؟"
    return f"Shall I add {many}{line.name} to your cart?"


def _which_offer(offer: CartProposal, ctx: ToolContext) -> bool:
    """Whether "yes, add it" could as well mean another product offered in the same turn."""
    words = set(re.findall(r"\w+", normalize(ctx.message)))
    if words & {"both", "them", "ضيفهم", "ضفهم", "اضفهم", "حطهم"}:
        return False
    return any(
        o.asked_in == offer.asked_in
        and not o.confirmed_with
        and o.line.product_id != offer.line.product_id
        and abs((o.created_at - offer.created_at).total_seconds()) < 60
        for o in ctx.session.proposals
    )


def _another_product(offer: CartProposal, since: list[SessionMessage], ctx: ToolContext) -> bool:
    """Whether the last turn named, showed or offered a product other than the offered one."""
    this = {offer.line.product_id}
    named = {p.id for m in since for p in _catalog(ctx).named_in(m.content)}
    shown = ctx.session.recommendation
    if shown is not None and shown.at_message == ctx.session.message_count:
        named |= set(shown.product_ids)
    return bool(named - this) or ctx.session.proposals[-1].proposal_id != offer.proposal_id


_ID_IN_TEXT = re.compile(r"[A-Za-z]{2}(?:-[A-Za-z]{2})?-\d+")
_TO_LATIN = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789", ",٬")


def _asked_the_option(
    question: str, product: Product, variant: str | None, catalog: CatalogService
) -> bool:
    """The question named the option the model now adds, and no other. "It comes in black,
    silver and blue. Which one?" offered nothing: "yes, add it" was taken for black."""
    choices = {axis: values for axis, values in product.options.items() if len(values) > 1}
    if not choices:
        return not product.variants or variant is not None
    if variant is None:
        return False
    chosen = options_in(product, variant, catalog)
    said = set(re.sub(r"[^\w]+", " ", normalize(question)).split())
    said |= {re.sub("^(?:بال|وال|ال|لل)", "", word) for word in said}

    def named(value: str) -> bool:
        words = {w for name in catalog.color_words(value) for w in re.split(r"[\W_]+", name)}
        size = size_gb(value)
        words |= {re.sub("^ال", "", w) for w in words} | ({str(size)} if size else set())
        return bool(words & said)

    return all(
        [v for v in values if named(v)] == [chosen.get(axis)] for axis, values in choices.items()
    )


def _asked_about(ctx: ToolContext) -> Product | None:
    """The one product the agent's last question was about, when the visitor now says a clear
    yes to add it and names no product themselves. Known by the offer waiting from that turn,
    else by the name or the price the question said."""
    catalog = _catalog(ctx)
    msgs = ctx.session.messages
    if not msgs or msgs[-1].role != "assistant" or not re.search("[?؟]", msgs[-1].content):
        return None
    said_yes = classify(ctx.message, ctx.asr_confidence, offer="cart") == "explicit"
    if not said_yes or catalog.named_in(ctx.message):
        return None
    question = msgs[-1].content
    offered = [
        o.line.product_id
        for o in ctx.session.proposals
        if not o.confirmed_with and len(msgs) > 1 and o.asked_in == msgs[-2].content
    ]
    shopping = ctx.session.shopping
    known = [
        *offered,
        *(ctx.session.recommendation.product_ids if ctx.session.recommendation else ()),
        *(i for s in (shopping.recommendation_sets if shopping else ()) for i in s.ordered_ids),
    ]
    products = [p for i in dict.fromkeys(known) if (p := catalog.find(i))]
    about = list(dict.fromkeys(offered)) or recommended_in(question, products, catalog, "")
    return catalog.find(about[0]) if len(about) == 1 else None


async def _offer_asked_in_words(
    ctx: ToolContext, product_id: str | None, quantity: int = 1, variant: str | None = None
) -> CartProposal | None:
    """The offer the model made only in words in the previous turn ("…159 ريال، أضيفه
    للسلة؟") without calling propose_add_to_cart, when the visitor's words now are a clear yes
    to it (the yes was lost and they were told to tap Add). The server then makes
    that offer itself, asked in that turn. Only when that reply was a question naming or
    pricing exactly this product (a product with options needs its option), or, when it named
    no other product, a question of the turn that showed this product (a voice
    reply says the name and price as words, "Anker Nano Two ... one hundred fifty-nine", so
    neither matched and the yes was lost); never a guess."""
    msgs = ctx.session.messages
    if len(msgs) < 2 or msgs[-1].role != "assistant" or msgs[-2].role != "user":
        return None
    asked, question = msgs[-2], msgs[-1]
    if "?" not in question.content and "؟" not in question.content:
        return None
    catalog = _catalog(ctx)
    named = catalog.named_in(question.content)
    about = _asked_about(ctx)
    if about is not None and catalog.find(product_id or "") is not about:
        product_id, variant = about.id, None  # their yes is to that question's product
    found = catalog.find(product_id) if product_id else (named[0] if len(named) == 1 else None)
    if found is None or not _asked_the_option(question.content, found, variant, catalog):
        return None
    priced = re.search(rf"(?<![\d.]){found.price:g}(?![\d])", question.content.translate(_TO_LATIN))
    shown = ctx.session.recommendation
    shown_then = (
        shown is not None
        and shown.at_message == ctx.session.message_count  # set by the question's own turn
        and found.id in shown.product_ids
        and not named
    )
    if found not in named and priced is None and not shown_then and found is not about:
        return None
    yes = check_reply(
        question.at, asked.content, ctx.message, ctx.asr_confidence, datetime.now(UTC),
        [], offer="cart",
    )  # fmt: skip
    if yes is not None:
        return None
    assert ctx.cart is not None  # the runner checks `requires`
    return await ctx.cart.propose(
        catalog,
        ctx.session.key,
        found.id,
        quantity,
        variant,
        ctx.commerce,
        asked_in=asked.content,
    )


def _latest_open_offer(ctx: ToolContext) -> CartProposal | None:
    """The newest offer not yet added, made in an earlier turn (not by this very message)."""
    for offer in reversed(ctx.session.proposals):
        if not offer.confirmed_with:
            return offer if offer.asked_in != ctx.message else None
    return None


async def confirm_add_to_cart(args: ConfirmAddArgs, ctx: ToolContext) -> ToolOutput:
    """Add an offered line when the visitor's own next turn says yes to it (voice
    adds with one short confirmation). The server decides from their words, as for an order
    (domain/spoken_confirmation.py); then the same confirmation as the card's Add click:
    revalidated, sent to the shop's cart once, and "added" only when the shop's cart shows it."""
    assert ctx.cart is not None  # the runner checks `requires`
    offer = next((p for p in ctx.session.proposals if p.proposal_id == args.proposal_id), None)
    if offer is None and (latest := _latest_open_offer(ctx)) is not None:
        # A made-up or mistyped id ("propose_add_to_cart_KT-220_1_", seen in voice): the
        # visitor's yes is about the offer still open from an earlier turn, if any; the yes
        # itself is checked below as always.
        offer = latest
    if offer is not None:
        # "Make it two" replaced it: the yes answers the newest offer of this product.
        offer = next(
            p for p in reversed(ctx.session.proposals) if p.line.product_id == offer.line.product_id
        )
    if offer is None:
        # No offer at all: the question was asked in words only. The id the model made up may
        # still carry the product's ("prop-KT-220").
        ids = _ID_IN_TEXT.findall(args.proposal_id)
        offer = await _offer_asked_in_words(ctx, ids[-1] if ids else None)
    if offer is None:
        why: str | None = "no_offer"
    else:
        why = _not_a_yes(offer, ctx)
    if why is not None:
        ask = await _ask_again(offer, why, ctx) if offer is not None else None
        if ask is not None:
            return ToolOutput(
                ConfirmAddResult(
                    added_to_cart=False,
                    reason=why,
                    ask=ask,
                    note="NOT added yet. Say only `ask`; their next yes adds it.",
                )
            )
        return ToolOutput(
            ConfirmAddResult(
                added_to_cart=False,
                reason=why,
                note="NOT added yet: their words were not a clear yes to this offer. Ask one short "
                "question about what is unclear (add it, or which one?); their next yes adds it. "
                "The Add button on the card works too.",
            )
        )
    assert offer is not None  # why is None only for a found offer
    return await _add_offer(offer, ctx)


async def _add_offer(offer: CartProposal, ctx: ToolContext) -> ToolOutput:
    """The add itself, once the visitor's yes to `offer` was checked."""
    assert ctx.cart is not None  # the runner checks `requires`
    # One key per offer: a repeated yes (or a click after it) is the same effect.
    done = await ctx.cart.confirm(
        _catalog(ctx),
        ctx.session.key,
        offer.proposal_id,
        f"spoken-{offer.proposal_id}",
        ctx.commerce,
        ctx.shop_cart,
    )
    if done.status in ("added", "already_added") and done.line is not None:
        ctx.cart_changed.add(done.line.product_id)
        return ToolOutput(
            ConfirmAddResult(
                added_to_cart=True,
                name=done.line.name,
                quantity=done.line.quantity,
                cart_count=done.cart.count if done.cart else None,
                goes_with=_goes_with(done.line.product_id, ctx),
                note="The shop's cart has it now. Say so briefly.",
            ),
            (
                CartEdited(
                    action="add",
                    name=done.line.name,
                    quantity=done.line.quantity,
                    product_id=done.line.product_id,
                ),
            ),
        )
    return ToolOutput(
        ConfirmAddResult(
            added_to_cart=False,
            reason=done.status,
            note="NOT added: tell them what the reason means (price or stock changed, the shop "
            "refused, or not confirmed yet: check the cart); never say it was added.",
        )
    )


# ---- open_page ----------------------------------------------------------------------


# The model's names for pages: "cart" is the shop's side cart ("open the cart" is
# the drawer, the full page only when asked for), "cart_page" the full page.
OpenablePage = Literal[
    "product", "quick_view", "category", "cart", "cart_page", "checkout", "guided_checkout", "home"
]


class OpenPageArgs(_Args):
    page: OpenablePage = Field(
        description=(
            "product: the product's own page, when they ask to open the product or its page; "
            "quick_view: the product in a window over the page they are on, for its details, "
            "specs, colours or pictures, also when they say open ('open the details of the "
            "Sony', 'افتح تفاصيل الأولى'); category: a category listing; cart: the shop's "
            "side cart over the page ('open/show my cart'); cart_page: the full cart page, "
            "only when they ask for the cart page itself; checkout: the shop's own "
            "checkout page; guided_checkout: the checkout in the assistant, where they "
            "review the cart, details, delivery and payment and place the order themselves; "
            "home."
        )
    )
    product_id: str | None = Field(
        default=None, max_length=40, description="For product and quick_view: the product id."
    )
    variant: str | None = Field(
        default=None,
        max_length=60,
        description=(
            'For product: the option values to select on its page, e.g. "black 256" '
            "(from get_product options). Leave out what they have not chosen."
        ),
    )
    category: str | None = Field(
        default=None,
        json_schema_extra={"vocab": "category"},
        description="For category: the shop's category for the section they name (any language).",
    )


class PageResult(BaseModel):
    shown: ShopPage
    product: str | None = None
    options: dict[str, str] | None = None
    category: str | None = None
    note: str = "Shown on the visitor's screen now. Nothing was added or bought."


async def open_page(args: OpenPageArgs, ctx: ToolContext) -> ToolOutput:
    """Checks what the page names against the catalog; the browser does the showing."""
    if args.page == "cart" and ctx.cart is not None:
        return await get_cart(GetCartArgs(), ctx)  # the side cart, with what it holds
    page: ShopPage = "cart" if args.page == "cart_page" else args.page
    catalog = _catalog(ctx)
    product, options, category = None, {}, None
    if args.page in ("product", "quick_view"):
        if not args.product_id:
            raise CatalogError("unknown_product", "give the id of the product to open")
        product = catalog.get(args.product_id)
        if args.page == "product" and args.variant:
            options = options_in(product, args.variant, catalog)
    elif args.page == "category":
        category = catalog.category_slug(args.category or "")
        if category not in catalog.category_slugs():
            raise CatalogError("unknown_category", "use one of the shop's categories")
    return ToolOutput(
        PageResult(
            shown=page,
            product=product.name.en if product else None,
            options=options or None,
            category=category,
        ),
        (
            PageRequested(
                page=page,
                product_id=product.id if product else None,
                options=options,
                category=category,
            ),
        ),
    )


# ---- edit_cart / review_order ---------------------------------------------------------


class EditCartArgs(_Args):
    action: Literal["set_quantity", "remove", "swap_variant", "apply_coupon"]
    line: str = Field(
        default="",
        max_length=80,
        description=(
            'The cart line: its number in the cart ("1", "2") or words of its product name '
            "(from get_cart). Not for apply_coupon."
        ),
    )
    quantity: int | None = Field(
        default=None, ge=1, le=99, description="For set_quantity: the new quantity."
    )
    variant: str | None = Field(
        default=None,
        max_length=60,
        description='For swap_variant: the option values wanted, e.g. "white" or "512".',
    )
    code: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{1,40}$",
        description="For apply_coupon: the discount code exactly as the visitor gave it.",
    )


class CartLineNow(BaseModel):
    name: str
    options: dict[str, str] | None = None
    quantity: int
    line_total: float


class EditCartResult(BaseModel):
    lines: list[CartLineNow]
    discount: float = 0
    total: float
    currency: str | None
    note: str = "Changed in the visitor's cart; their checkout shows it now. Nothing was ordered."


def _shop(ctx: ToolContext) -> tuple[CheckoutShop, str]:
    if ctx.shop_cart is None:
        raise CatalogError("shop_unavailable", "the visitor's shop cart was not sent")
    # The shop backend (WooCommerce) serves the checkout too; a shop without it cannot edit.
    if not hasattr(ctx.commerce, "change_cart"):
        raise CatalogError("shop_unavailable", "this shop's cart cannot be edited here")
    return cast(CheckoutShop, ctx.commerce), ctx.shop_cart


def _pick(lines: Sequence[CheckoutLine], wanted: str) -> CheckoutLine:
    """One line by its number or by the words of its name; anything else is asked back."""
    text = wanted.strip().lower()
    if text.isdigit() and 1 <= int(text) <= len(lines):
        return lines[int(text) - 1]
    words = text.split()
    found = [ln for ln in lines if all(w in ln.name.lower() for w in words)]
    if len(found) == 1:
        return found[0]
    names = "; ".join(f"{i}. {ln.name}" for i, ln in enumerate(lines, 1)) or "the cart is empty"
    raise CatalogError("unknown_product", f"ask which line they mean: {names}")


def _swap_ref(line: CheckoutLine, variant: str, catalog: CatalogService) -> ItemRef:
    """The shop item of the same product with the options asked for, if it is sold now."""
    for product in catalog.catalog.products:
        ids = {product.external_id, *(v.external_id for v in product.variants)}
        if line.product_id in {str(i) for i in ids if i is not None}:
            wanted = resolve_line(
                catalog, product.id, line.quantity, options_in(product, variant, catalog)
            )
            chosen = next(v for v in product.variants if v.options == wanted.options)
            ref = live.ref_for(product, chosen)
            if ref is not None:
                return ref
    raise CatalogError("unknown_option", "this line has no such option to switch to")


async def edit_cart(args: EditCartArgs, ctx: ToolContext) -> ToolOutput:
    """A routine, reversible edit of the visitor's own shop cart (no confirmation needed:
    no dialog on reversible changes); the shop's cart after it is the result."""
    shop, token = _shop(ctx)
    if args.action == "apply_coupon":
        return await _apply_coupon(shop, token, args.code)
    try:
        line = _pick((await shop.checkout_view(token)).lines, args.line)
        if args.action == "set_quantity":
            if args.quantity is None:
                raise CatalogError("unknown_option", "say the new quantity")
            view = await shop.change_cart(token, "set_quantity", line.key, args.quantity)
        elif args.action == "remove":
            view = await shop.change_cart(token, "remove", line.key)
        else:
            ref = _swap_ref(line, args.variant or "", _catalog(ctx))
            assert ctx.commerce is not None
            await ctx.commerce.add_to_cart(token, ref, line.quantity)
            view = await shop.change_cart(token, "remove", line.key)
    except (CommerceError, EffectOutcomeUnknown) as error:
        raise CatalogError("shop_unavailable", "the shop did not take the change") from error
    quantity = 0 if args.action == "remove" else (args.quantity or line.quantity)
    ctx.cart_changed.add(line.key)
    return ToolOutput(
        _cart_now(view),
        (
            # line.product_id is the shop's own id, not a catalog product: the name says it.
            CartEdited(action=args.action, name=line.name, quantity=quantity),
        ),
    )


async def _apply_coupon(shop: CheckoutShop, token: str, code: str | None) -> ToolOutput:
    """The visitor's own discount code, sent to the shop as the checkout's coupon field
    sends it: the shop alone decides whether it is eligible."""
    if not code:
        raise CatalogError("unknown_option", "ask for the discount code")
    try:
        view = await shop.change_cart(token, "apply_coupon", code)
    except (CommerceError, EffectOutcomeUnknown) as error:
        raise CatalogError("unknown_option", "the shop did not accept this code") from error
    return ToolOutput(_cart_now(view), (CartEdited(action="apply_coupon", name=code, quantity=0),))


def _cart_now(view: CheckoutView) -> EditCartResult:
    return EditCartResult(
        lines=[
            CartLineNow(
                name=ln.name,
                options=ln.options or None,
                quantity=ln.quantity,
                line_total=ln.line_total,
            )
            for ln in view.lines
        ],
        discount=view.totals.discount,
        total=view.totals.total,
        currency=view.totals.currency,
    )


class ReviewOrderArgs(_Args):
    pass


class ReviewResult(BaseModel):
    lines: list[CartLineNow]
    discount: float
    delivery: float | None
    payment_method: str | None
    total: float
    currency: str | None
    placed: Literal[False] = False
    # Set when the order can be placed: the one question to ask, word for word.
    ask: str | None = None
    # What still keeps it from being placed, as the checkout sees it now.
    missing: list[Literal["items", "details", "payment"]] | None = None
    step: CheckoutStep | None = None  # where the guided checkout stands after this call
    details_missing: list[str] | None = None  # field names only, never what was typed
    note: str


_PAYMENT_WORDS = {
    "cheque": ("دفع إلكتروني", "online payment"),
    "cod": ("الدفع عند الاستلام", "cash on delivery"),
    "bacs": ("تحويل بنكي", "bank transfer"),
}


def _payment_said(method: str, lang: str) -> str:
    """What the agent calls it. The checkout sends every online choice of the demonstration
    as "cheque" (web/widget/checkout.js), a word the visitor never saw."""
    ar, en = _PAYMENT_WORDS.get(method, (method, method))
    return ar if lang == "ar" else en


_DETAILS = ("first_name", "last_name", "phone", "email", "city", "address_1")


def _details_missing(view: CheckoutView) -> list[str]:
    wanted = (*_DETAILS, *(("postcode",) if view.needs_postcode else ()))
    return [name for name in wanted if not getattr(view.address, name).strip()]


def _step_now(
    view: CheckoutView, token: str, ctx: ToolContext
) -> Literal["cart", "shipping", "payment"] | None:
    """The step of the guided checkout to show and ask about now; None: the order's review.
    The products come first, then the visitor's details, then the payment. Each step
    is asked about in a turn of its own, so one answer moves one step, and only the review's
    question can place the order."""
    page = ctx.session.page
    seen = page.checkout if page else None
    if ctx.checkout is None or seen is None or not view.lines:
        return None  # no guided checkout in this widget, or nothing to walk through
    if ctx.cart_changed:  # changed in the open checkout: its products again; else not opened
        return "cart" if seen.open and seen.step != "placed" else None
    turn = ctx.session.message_count
    shown, asked = ctx.checkout.shown(token) or (None, -1)
    if seen.open and seen.step != "placed":
        at: CheckoutStep = seen.step or "cart"
        if asked == turn and shown is not None:
            at = shown  # moved in this very turn: the page has not told us yet
    elif shown is not None and turn - asked <= 4:
        at = shown  # asked a moment ago, and the page did not report it open
    else:
        return "cart"
    if at == "cart" and asked != turn:
        return "shipping"
    if at in ("cart", "shipping"):
        # Just shown, just filled in or not complete: still a question about this step.
        if asked == turn or _details_missing(view) or _no_delivery(view):
            return "cart" if at == "cart" else "shipping"
        at = "payment"
    if ctx.checkout.payment(token) not in view.payment_methods:
        return "shipping" if _details_missing(view) else "payment"
    return "shipping" if _details_missing(view) else None


def _no_delivery(view: CheckoutView) -> bool:
    rates = view.shipping_rates
    return view.needs_shipping and bool(rates) and not any(r.selected for r in rates)


def _earlier_step(
    step: Literal["cart", "shipping", "payment"],
    view: CheckoutView,
    lines: list[CartLineNow],
    token: str,
    ctx: ToolContext,
) -> ToolOutput:
    """A step before the review: what to say and the one question to ask."""
    assert ctx.checkout is not None
    ar = ctx.lang == "ar"
    before = ctx.checkout.shown(token)
    missing = _details_missing(view)
    if step == "cart":
        ask = "كل شيء تمام ونكمل؟" if ar else "Is everything right, shall we go on?"
        note = (
            "The checkout is open at their products. Say what they have: each product with its "
            "option and quantity, and the total. Then ask `ask`. When they agree, call "
            "review_order again; if they want a change, make it first."
        )
    elif step == "shipping" and missing:
        if before is not None and before[0] == "shipping":  # they already chose who fills it in
            ask = None
            note = (
                "The details are not complete: `details_missing` names what is still empty. "
                "Ask only for that, or tell them which box is empty on the screen. If they give "
                "it to you, send it with fill_checkout."
            )
        else:
            ask = (
                "تحب تدخل بياناتك بنفسك ولا أدخلها لك؟"
                if ar
                else "Would you like to fill in your details yourself, or shall I do it for you?"
            )
            note = (
                "The checkout is at their details. Ask `ask`. If they do it themselves, wait; "
                "when they say they finished, call review_order. If you do it, ask for what "
                "`details_missing` names in one or two short questions, then fill_checkout."
            )
    elif step == "shipping" and _no_delivery(view):
        ask = "أي توصيل يناسبك؟" if ar else "Which delivery option suits you?"
        note = "The details are complete; they choose a delivery option on the screen."
    elif step == "shipping":
        ask = (
            "بياناتك قدامك على الشاشة، صحيحة؟"
            if ar
            else "Your details are on the screen. Are they right?"
        )
        note = (
            "Their details are filled in already. You do not see the values: do not read them "
            "out. Ask only `ask`. When they agree, call review_order again."
        )
    else:
        ask = "كيف تحب تدفع؟" if ar else "How would you like to pay?"
        note = (
            "The checkout is at the payment. Ask `ask`. They tap a method, or name it and you "
            "send it with fill_checkout. Never ask for card details."
        )
    ctx.checkout.show(token, step, ctx.session.message_count)
    return ToolOutput(
        ReviewResult(
            lines=lines if step == "cart" else [],
            discount=view.totals.discount,
            delivery=view.totals.shipping,
            payment_method=None,
            total=view.totals.total,
            currency=view.totals.currency,
            ask=ask,
            step=step,
            details_missing=missing if step == "shipping" and missing else None,
            note=f"NOT placed, and this question does not place it. {note}",
        ),
        (CheckoutStepShown(step=step),),
    )


# What a visitor may call a payment, and the shop's own method for it. The demonstration shops
# take every online choice as their offline method (web/widget/checkout.js).
_PAY_METHODS = {"cash_on_delivery": "cod", "bank_transfer": "bacs"}
_ONLINE = {"mada": "mada", "card": "card", "apple_pay": "applepay", "tabby": "tabby"}
_ONLINE |= {"tamara": "tamara"}
_LONG_NUMBER = re.compile(r"(?:\d[ -]?){13,19}")


class FillCheckoutArgs(_Args):
    first_name: str | None = Field(default=None, max_length=80)
    last_name: str | None = Field(default=None, max_length=80, description="Family name.")
    phone: str | None = Field(default=None, max_length=40, description="Digits, as they said it.")
    email: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, max_length=80)
    address_1: str | None = Field(default=None, max_length=160, description="District and street.")
    postcode: str | None = Field(default=None, max_length=20)
    payment: (
        Literal["cash_on_delivery", "mada", "card", "apple_pay", "tabby", "tamara", "bank_transfer"]
        | None
    ) = Field(default=None, description="The way to pay they named.")


class FillCheckoutResult(BaseModel):
    filled: list[str]
    details_missing: list[str] | None = None
    payment: str | None = None
    ask: str | None = None
    note: str


async def fill_checkout(args: FillCheckoutArgs, ctx: ToolContext) -> ToolOutput:
    """Enter what the visitor told the agent in the guided checkout. It places nothing, and the
    values go to the shop's cart only: not to records, nor back to the model."""
    shop, token = _shop(ctx)
    if ctx.checkout is None:
        raise CatalogError("shop_unavailable", "this shop's checkout cannot be filled here")
    given = {
        name: value.strip().translate(_TO_LATIN) if name in ("phone", "postcode") else value.strip()
        for name, value in args.model_dump(exclude={"payment"}, exclude_none=True).items()
        if value.strip()
    }
    if not given and args.payment is None:
        raise CatalogError("unknown_option", "nothing to enter: ask for a detail or the payment")
    if any(_LONG_NUMBER.search(value.translate(_TO_LATIN)) for value in given.values()):
        raise CatalogError(
            "unknown_option",
            "that looks like a card number: enter nothing, tell them card details are never "
            "needed here",
        )
    if "phone" in given:
        given["phone"] = re.sub(r"[\s()-]", "", given["phone"])
        if not re.fullmatch(r"\+?\d{8,12}", given["phone"]):
            raise CatalogError("unknown_option", "the phone number is not complete: ask again")
    if "email" in given and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@.]{2,}", given["email"]):
        raise CatalogError("unknown_option", "the email is not complete: ask them to spell it")
    try:
        view = await ctx.checkout.view(shop, token)
        if not view.lines:
            raise CatalogError(
                "unknown_option", "nothing is in the cart yet: add the product first"
            )
        if given:
            view = await ctx.checkout.fill(shop, token, view, given)
    except (CommerceError, EffectOutcomeUnknown) as error:
        raise CatalogError("shop_unavailable", "the shop did not take these details") from error
    pay_as = None
    if args.payment is not None:
        method = _PAY_METHODS.get(args.payment, "cheque")
        if method not in view.payment_methods:
            raise CatalogError(
                "unknown_option", "this shop does not offer that payment: they choose on the screen"
            )
        ctx.checkout.note_payment(token, method)
        pay_as = _ONLINE.get(args.payment)
    missing, ar, ask = _details_missing(view), ctx.lang == "ar", None
    if given:
        # One turn for the visitor to look at what was entered, before anything goes on.
        ctx.checkout.show(token, "shipping", ctx.session.message_count)
        if missing:
            note = "Entered. Ask only for what `details_missing` names."
        else:
            ask = "كتبتها لك، شوفها قدامك، صحيحة؟" if ar else "I have entered them. Are they right?"
            note = "Entered. Ask `ask`, without reading the values. When they agree, review_order."
    else:
        note = "The payment is chosen. Call review_order now, in this turn."
    return ToolOutput(
        FillCheckoutResult(
            filled=[*given, *(["payment"] if args.payment else [])],
            details_missing=missing or None,
            payment=args.payment,
            ask=ask,
            note=f"No order is placed. {note}",
        ),
        (CheckoutFilled(fields=tuple(given), payment=args.payment is not None, pay_as=pay_as),),
    )


async def review_order(args: ReviewOrderArgs, ctx: ToolContext) -> ToolOutput:
    """The order as it stands, for the agent to read back; the checkout opens at its review.
    When it is complete, the read-out is recorded: the visitor's next turn may confirm it."""
    shop, token = _shop(ctx)
    try:
        view = await (ctx.checkout.view(shop, token) if ctx.checkout else shop.checkout_view(token))
    except CommerceError as error:
        raise CatalogError("shop_unavailable", "the shop cart could not be read") from error
    lines = [
        CartLineNow(
            name=ln.name, options=ln.options or None, quantity=ln.quantity, line_total=ln.line_total
        )
        for ln in view.lines
    ]
    totals = view.totals
    if (step := _step_now(view, token, ctx)) is not None:
        return _earlier_step(step, view, lines, token, ctx)
    readout = ctx.checkout.read_out(token, view, ctx.message) if ctx.checkout else None
    missing = None
    if readout is None:
        # Exactly what is missing: told only "details, delivery or payment", the model asked
        # a visitor who had finished details and delivery for all of them again.
        payment = ctx.checkout.payment(token) if ctx.checkout else None
        missing = [
            *(["items"] if not view.lines else []),
            *(["details"] if not view.takes(view.address) else []),
            *(["payment"] if payment not in view.payment_methods else []),
        ]
        ask, note = (
            None,
            "NOT placed and not ready to place. Read the summary briefly and ask only for what "
            "`missing` names (details: name, address, phone and, where the shop needs it, the "
            "postcode; payment: choose a payment "
            "method in the checkout); never ask again for anything not listed there.",
        )
    elif readout.heard:
        ask = "تقصد أأكد الطلب؟" if ctx.lang == "ar" else "Did you mean I should place the order?"
        note = (
            "NOT placed. They already heard this order and it has not changed: do not read its "
            "items or total again unless they ask, or were not told the total. If their words "
            "came through wrong, say so in a few words; if they asked something, answer it "
            "first. Then ask `ask`, and not in the same sentence as last time. When they answer, "
            "call confirm_order; the Place order button also works."
        )
    else:
        money = f"{totals.total:g} {'ريال' if ctx.lang == 'ar' else totals.currency or ''}"
        pay = _payment_said(readout.payment_method, ctx.lang)  # it may be one chosen earlier
        ask = (
            f"أأكد الطلب بإجمالي {money}، {pay}؟"
            if ctx.lang == "ar"
            else f"Shall I place the order for {money.strip()}, {pay}?"
        )
        note = (
            "NOT placed. Read the items with quantities, delivery, payment method and the "
            "total, then ask exactly `ask`. If their next message answers it, call "
            "confirm_order; the Place order button also works."
        )
    return ToolOutput(
        ReviewResult(
            missing=missing or None,
            lines=lines,
            discount=totals.discount,
            delivery=totals.shipping,
            payment_method=_payment_said(readout.payment_method, ctx.lang) if readout else None,
            total=totals.total,
            currency=totals.currency,
            ask=ask,
            step=None if ctx.cart_changed else "review",
            note=note
            + (
                " The checkout was NOT opened: the cart changed in this turn. If their message "
                "also asks to check out, open it with open_page guided_checkout; otherwise "
                "answer about the change."
                if ctx.cart_changed
                else ""
            ),
        ),
        () if ctx.cart_changed else (OrderReviewRequested(),),
    )


class ConfirmOrderArgs(_Args):
    pass


class ConfirmOrderResult(BaseModel):
    placed: bool
    order_id: str | None = None
    total: float | None = None
    currency: str | None = None
    reason: str | None = None
    ask: str | None = None
    note: str


# The agent's own words asking to place the order, on normalized text.
_ASKS_TO_PLACE = re.compile(
    r"\b(?:[انت]?اكد|تاكيد|[انت]?عتمد|اعتماد|اتمام|[انت]تم) (?:لك |لي )?(?:ال)?طلب(?:ك|يتك)?\b"
    r"|\b(?:plac|confirm|submitt?)(?:e|ing)? (?:the|your|this) order\b"
)


def _asked_again_at(asked: ReadOut | None, ctx: ToolContext) -> datetime | None:
    """When the agent last asked to place this same order, if it did so by itself after a word
    it did not catch, or after answering a question: their next words answer that question
    ("deact", "sorry, shall I place it?", "yes" was refused as not the next turn). After a
    question of theirs only words that say to place it count. The order and its total are
    still compared with the ones read out (CheckoutService.place)."""
    msgs = ctx.session.messages
    if asked is None or not msgs or msgs[-1].role != "assistant" or msgs[-1].at < asked.asked_at:
        return None
    question = msgs[-1].content
    if not re.search("[?؟]", question) or not _ASKS_TO_PLACE.search(normalize(question)):
        return None
    known = {asked.asked_in, *asked.asked_again_in}
    between = [m.content for m in msgs if m.role == "user" and m.at > asked.asked_at]
    explicit = classify(ctx.message, ctx.asr_confidence) == "explicit"
    if not explicit and re.search(r"\b(?:ولا|او|or)\b", normalize(question)):
        return None  # "place it, or change something?": a bare yes answers neither
    for said in between:
        their_question = explicit and re.search("[?؟]", said)
        if said not in known and not misheard(said) and not their_question:
            return None
    return msgs[-1].at


async def confirm_order(args: ConfirmOrderArgs, ctx: ToolContext) -> ToolOutput:
    """Place the order read out by review_order, only if the visitor's own words of this turn
    confirm it (domain/spoken_confirmation.py decides; the model's call is not the consent)."""
    shop, token = _shop(ctx)
    if ctx.checkout is None:
        raise CatalogError("shop_unavailable", "this shop cannot take a spoken confirmation")
    asked = ctx.checkout.readout(token)
    later = [
        m.content
        for m in ctx.session.messages
        if m.role == "user" and asked is not None and m.at > asked.asked_at
    ]
    again_at = _asked_again_at(asked, ctx)
    try:
        done = await ctx.checkout.place_spoken(
            shop,
            token,
            scope=Scope(
                tenant_id=ctx.session.tenant_id,
                site_id=ctx.session.site_id,
                visitor_id=ctx.session.visitor_id,
            ),
            words=ctx.message,
            asr_confidence=ctx.asr_confidence,
            later_visitor_turns=[] if again_at else later,
            asked_again_at=again_at,
        )
    except CommerceError as error:
        raise CatalogError("shop_unavailable", "the shop did not take the order") from error
    if done.status == "placed" and done.order is not None and done.order.order_id:
        order = done.order
        return ToolOutput(
            ConfirmOrderResult(
                placed=True,
                order_id=order.order_id,
                total=order.total,
                currency=order.currency,
                note="The shop confirmed this order. Tell them its number and the total, exactly.",
            ),
            (OrderPlaced(order_id=order.order_id),),
        )
    ask = None
    if done.detail == "no_question":
        # Their yes answered an earlier step ("is everything right?"), or nothing at all.
        return ToolOutput(
            ConfirmOrderResult(
                placed=False,
                reason="no_question",
                note="NOT placed: they were not asked to place the order yet. If they agreed to "
                "go on, call review_order for the next step.",
            )
        )
    if done.detail == "misheard":
        open_question = ctx.checkout.readout(token)
        if open_question is not None and len(open_question.asked_again_in) > 1:  # not in a loop
            ask = (
                "الصوت مو واضح عندي. قل «أكّد الطلب»، أو اضغط زر تأكيد الطلب قدامك."
                if ctx.lang == "ar"
                else 'I can\'t hear you clearly. Say "place the order", or press the button.'
            )
        elif ctx.lang == "ar":
            ask = "ما سمعتك زين، تقصد أأكد الطلب؟"
        else:
            ask = "Sorry, I didn't catch that. Shall I place the order?"
        note = (
            "NOT placed: what they said was not understood, perhaps misheard. Say only `ask`. "
            "Do not call review_order and do not repeat the items or the total. When they "
            "answer, call confirm_order."
        )
    elif done.status in ("unknown", "in_progress"):
        note = "Not confirmed by the shop yet: never say it was placed; ask them to check email."
    else:
        note = (
            "NOT placed: their words were not a clear yes to this order. If they refused or want "
            "a change, follow that. If they were misheard or unclear, call review_order and ask "
            "what its `ask` says; do not repeat the summary or the total. They can also press "
            "Place order."
        )
    return ToolOutput(
        ConfirmOrderResult(placed=False, reason=done.detail or done.status, ask=ask, note=note),
        (OrderReviewRequested(),),  # the Place order button, focused: the manual path
    )


# ---- lookup_order -----------------------------------------------------------------------

# Failed lookups a conversation may make: the proof is not guessable, but a model talked
# into trying many keys or emails should stop early (per process; bounded).
MAX_FAILED_LOOKUPS = 5
_failed_lookups: dict[str, int] = {}


class LookupOrderArgs(_Args):
    order_id: int = Field(ge=1, le=10**12, description="The order number the visitor gave.")
    order_key: str = Field(
        pattern=r"^wc_order_[A-Za-z0-9]{6,40}$",
        description=(
            "The order key from the visitor's confirmation email or order-received link "
            '(starts with "wc_order_"), exactly as they gave it.'
        ),
    )
    email: str = Field(
        min_length=3, max_length=200, description="The billing email of the order, as given."
    )


class OrderLine(BaseModel):
    name: str
    quantity: int


class OrderResult(BaseModel):
    order_id: int
    status: str  # the shop's status: pending, processing, on-hold, completed, cancelled...
    items: list[OrderLine]
    total: float
    currency: str | None = None


async def lookup_order(args: LookupOrderArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.commerce is not None  # the runner checks `requires`
    session = ctx.session.session_id
    if _failed_lookups.get(session, 0) >= MAX_FAILED_LOOKUPS:
        raise CatalogError("too_many_attempts", "ask the visitor to contact the shop instead")
    proof = OrderProof(order_id=args.order_id, order_key=args.order_key, email=args.email)
    try:
        view = await ctx.commerce.order(proof)
    except CommerceError as error:
        raise CatalogError("shop_unavailable", "the shop could not be asked just now") from error
    if view is None:
        if len(_failed_lookups) > 10_000:
            _failed_lookups.clear()
        _failed_lookups[session] = _failed_lookups.get(session, 0) + 1
        # One answer for a wrong number, key or email: nothing to tell them apart by.
        raise CatalogError("order_not_found", "no order matches that number, key and email")
    return ToolOutput(
        OrderResult(
            order_id=view.order_id,
            status=view.status,
            items=[OrderLine(name=i.name, quantity=i.quantity) for i in view.items],
            total=view.total,
            currency=view.currency,
        ),
        (),
    )


# ---- check_return -------------------------------------------------------------------------


class CheckReturnArgs(LookupOrderArgs):
    item: str = Field(
        min_length=1,
        max_length=200,
        description="The item's name exactly as lookup_order lists it.",
    )
    quantity: int = Field(default=1, ge=1, le=20)
    reason: ReturnReason = Field(default="other", description="Why, if they said it.")


class ReturnCheck(BaseModel):
    order_id: int
    item: str
    quantity: int
    shop_accepts: bool
    reason: str | None = None  # why not: not_completed, window_passed, too_many, ...
    note: str = (
        "Checked only: no return was requested. A yes covers the order, the dates and the "
        "quantity; the shop has not seen the product, so the policy's conditions (opened, "
        "used, incomplete, excluded kinds) still decide."
    )


async def check_return(args: CheckReturnArgs, ctx: ToolContext) -> ToolOutput:
    """Ask the shop's rules about a return without preparing one."""
    assert ctx.returns is not None  # the runner checks `requires`
    session = ctx.session
    if _failed_lookups.get(session.session_id, 0) >= MAX_FAILED_LOOKUPS:
        raise CatalogError("too_many_attempts", "ask the visitor to contact the shop instead")
    request = ReturnRequest(
        proof=OrderProof(order_id=args.order_id, order_key=args.order_key, email=args.email),
        item=args.item,
        quantity=args.quantity,
        reason=args.reason,
    )
    found = await ctx.returns.check(session.key.scope, request)
    if found == "shop_unavailable":
        raise CatalogError("shop_unavailable", "the shop could not be asked just now")
    if found == "order_not_found":
        _failed_lookups[session.session_id] = _failed_lookups.get(session.session_id, 0) + 1
        raise CatalogError("order_not_found", "no order matches that number, key and email")
    refused = found if isinstance(found, str) else None
    return ToolOutput(
        ReturnCheck(
            order_id=args.order_id,
            item=args.item,
            quantity=args.quantity,
            shop_accepts=refused is None,
            reason=refused,
        )
    )


# ---- request_return ----------------------------------------------------------------------


class RequestReturnArgs(LookupOrderArgs):
    item: str = Field(
        min_length=1,
        max_length=200,
        description="The item's name exactly as lookup_order lists it.",
    )
    quantity: int = Field(default=1, ge=1, le=20)
    reason: ReturnReason = Field(description="Why, in the visitor's words mapped to one value.")


class ReturnProposalResult(BaseModel):
    workflow_id: str
    order_id: int
    item: str
    quantity: int
    status: Literal["awaiting_visitor_confirmation"] = "awaiting_visitor_confirmation"
    note: str = (
        "NOT requested yet. Only the visitor's click on the card's button sends the return. "
        "Tell them to confirm on the card; never say the return was made."
    )


class ReturnRefused(BaseModel):
    status: Literal["refused"] = "refused"
    reason: str  # order_not_found, not_completed, window_passed, item_not_in_order, ...


async def request_return(args: RequestReturnArgs, ctx: ToolContext) -> ToolOutput:
    """Propose a return: the workflow checks it with the shop and waits for the click."""
    assert ctx.returns is not None  # the runner checks `requires`
    session = ctx.session
    if _failed_lookups.get(session.session_id, 0) >= MAX_FAILED_LOOKUPS:
        raise CatalogError("too_many_attempts", "ask the visitor to contact the shop instead")
    request = ReturnRequest(
        proof=OrderProof(order_id=args.order_id, order_key=args.order_key, email=args.email),
        item=args.item,
        quantity=args.quantity,
        reason=args.reason,
    )
    scope = Scope(
        tenant_id=session.tenant_id, site_id=session.site_id, visitor_id=session.visitor_id
    )
    state = await ctx.returns.start(scope, session.session_id, request)
    if state.case is None:
        if state.reason == "order_not_found":
            _failed_lookups[session.session_id] = _failed_lookups.get(session.session_id, 0) + 1
        return ToolOutput(ReturnRefused(reason=state.reason or "refused"), ())
    case = state.case
    return ToolOutput(
        ReturnProposalResult(
            workflow_id=state.workflow_id,
            order_id=case.order_id,
            item=case.item,
            quantity=case.quantity,
        ),
        (
            ReturnProposed(
                workflow_id=state.workflow_id,
                order_id=case.order_id,
                item=case.item,
                quantity=case.quantity,
                reason=case.reason,
            ),
        ),
    )


def _catalog(ctx: ToolContext) -> CatalogService:
    assert ctx.catalog is not None  # the runner checks `requires`
    return ctx.catalog


SHOP_TOOLS = ToolRegistry(
    (
        ToolSpec(
            name="search_products",
            description=(
                "Find products in this shop's catalog: discovering, filtering, comparing or "
                "ranking them by what the visitor asks for (type, brand, color, price range, "
                "use, order). Returns matching products with ids and prices. Set only the "
                "fields the visitor actually gave; leave the rest out. Do not use it when "
                "the product is already identified (by id on the page or in an earlier "
                "result) and only its details are needed: use get_product."
            ),
            args=SearchProductsArgs,
            authority="read",
            group="catalog",
            handler=search_products,
            requires=frozenset({"catalog"}),
        ),
        ToolSpec(
            name="get_product",
            description=(
                "Full facts about one product the visitor means: price per variant, stock, "
                "colors, options, specs, features, warranty. Use the id from the page "
                'context or an earlier result ("the second one" is the second visible '
                "product). Do not use it to search."
            ),
            args=GetProductArgs,
            authority="read",
            group="catalog",
            handler=get_product,
            requires=frozenset({"catalog"}),
        ),
        ToolSpec(
            name="get_policy",
            description=(
                "The shop's own policy and FAQ on one topic: delivery and fees, returns, "
                "warranty, payment methods and discount codes, orders, privacy; the FAQ also "
                "answers common product questions (e.g. laptop keyboards). Use it before "
                "stating any policy fact or saying the shop has none."
            ),
            args=GetPolicyArgs,
            authority="read",
            group="policy",
            handler=get_policy,
            requires=frozenset({"policies"}),
        ),
        ToolSpec(
            name="get_cart",
            description=(
                "What is in the visitor's cart now (items, quantities, subtotal). Use it "
                "when they ask about their cart."
            ),
            args=GetCartArgs,
            authority="read",
            group="cart",
            handler=get_cart,
            requires=frozenset({"catalog"}),  # no shop data, no cart
        ),
        ToolSpec(
            name="propose_add_to_cart",
            description=(
                "Offer the visitor an exact cart line to confirm: shows them a card with the "
                "product, option, quantity and price and an Add button. It does not add "
                "anything: only their click on the card does. Call it whenever they ask to "
                "add or buy a specific product; the card exists only if you call it, so never "
                "mention a card without calling it. For the product open on their page, use "
                "the options selected there. If it has options they have not chosen, ask "
                "first. After it, ask once whether to add it; a yes in their next turn goes to "
                "confirm_add_to_cart. Never say it was added before a tool confirms it."
            ),
            args=ProposeAddToCartArgs,
            authority="proposal",
            group="cart",
            handler=propose_add_to_cart,
            requires=frozenset({"catalog", "cart"}),
            shop_timeout_s=CART_SHOP_S,
        ),
        ToolSpec(
            name="edit_cart",
            description=(
                "Change a line already in the visitor's cart: set its quantity ('make it "
                "three'), remove it, or switch it to another option of the same product "
                "(swap_variant). Name the line by its number or product name. A quantity for "
                "something not named ('make it three', 'I want 3 of those'), when this "
                "conversation holds nothing it could mean, is about their cart: call get_cart "
                "before you answer; one line, set it; several, ask which. apply_coupon "
                "sends a discount code the visitor gave; the shop decides if it applies. "
                "It changes their "
                "cart now (routine, reversible) and shows them the checkout cart; it never "
                "orders. To add a new product use propose_add_to_cart."
            ),
            args=EditCartArgs,
            authority="edit",
            group="cart",
            handler=edit_cart,
            requires=frozenset({"catalog", "shop"}),
            shop_timeout_s=CART_SHOP_S,
        ),
        ToolSpec(
            name="review_order",
            description=(
                "When the visitor wants to finish the order, and again each time they agree to "
                "go on: opens the checkout one step at a time (their products, their details, "
                "the payment, the review) and gives the one question to ask, `ask`. It never "
                "places the order. At the review read the summary first; call it again after "
                "any change, and after an answer that was misheard."
            ),
            args=ReviewOrderArgs,
            authority="read",
            group="cart",
            handler=review_order,
            requires=frozenset({"shop", "orders"}),
            shop_timeout_s=CART_SHOP_S,
        ),
        ToolSpec(
            name="fill_checkout",
            description=(
                "Enter in the open checkout the delivery details the visitor asked you to enter "
                "for them, or the payment they named. Only what they said in this conversation, "
                "never a guess. Never card details. It never places the order."
            ),
            args=FillCheckoutArgs,
            authority="edit",
            group="cart",
            handler=fill_checkout,
            requires=frozenset({"shop", "orders"}),
            shop_timeout_s=CART_SHOP_S,
        ),
        ToolSpec(
            name="confirm_order",
            description=(
                "Call only in the visitor's turn right after review_order asked its question, "
                "when they answer it. The server checks their own words: an explicit "
                "confirmation places the order; anything unclear, late or changed does not. "
                "Say the order is placed only when the result says placed: true."
            ),
            args=ConfirmOrderArgs,
            authority="edit",
            group="cart",
            handler=confirm_order,
            requires=frozenset({"shop", "orders"}),
            # A shop takes 2-6 s to place an order (payment, stock and email hooks). The
            # default 2 s cancelled the send midway; this outlasts the adapter's own checkout
            # limit, so a slow shop ends as its "unknown", never as a cut-off send.
            shop_timeout_s=PLACE_ORDER_S + 5,
        ),
        ToolSpec(
            name="confirm_add_to_cart",
            description=(
                "Call in the visitor's turn right after you asked whether to add an offered "
                "product (propose_add_to_cart), when they answer. The server checks their own "
                "words: a clear yes or 'add it' adds it to the shop's cart; anything else does "
                "not. Say it was added only when the result says added_to_cart: true."
            ),
            args=ConfirmAddArgs,
            authority="edit",
            group="cart",
            handler=confirm_add_to_cart,
            requires=frozenset({"catalog", "cart"}),
            shop_timeout_s=CART_SHOP_S,
        ),
        ToolSpec(
            name="open_page",
            description=(
                "Show the visitor a page of this shop in their browser: a product's page "
                "(with the options they chose selected), a quick view of a product, a "
                "category, the cart, the checkout (the shop's own, or guided_checkout in the "
                "assistant when they want help checking out) or the home page. Use it when "
                "they ask to open, go to or see one ('open it', 'take me to the cart', "
                "'show me the headphones section'). To list, filter or sort products use "
                "search_products: the page follows a search by itself. It only shows a page: "
                "nothing is added, bought or paid."
            ),
            args=OpenPageArgs,
            authority="read",
            group="catalog",
            handler=open_page,
            requires=frozenset({"catalog"}),
        ),
        ToolSpec(
            name="lookup_order",
            description=(
                "The status and items of one of the visitor's own orders, read from the shop. "
                "Needs all three from the visitor: the order number, the order key from their "
                "confirmation email or order-received page, and the billing email. Never guess "
                "or reuse them from another order; if one is missing, ask for it. It only reads: "
                "it cannot change, cancel or pay for an order."
            ),
            args=LookupOrderArgs,
            authority="read",
            group="cart",
            handler=lookup_order,
            requires=frozenset({"shop"}),
            timeout_s=4.0,
        ),
        ToolSpec(
            name="check_return",
            description=(
                "Ask the shop whether it would take back one item of one of the visitor's own "
                "orders (delivered, within the return window, item in the order, no return open), "
                "without requesting anything. Use it when they ask if something can be returned; "
                "use request_return only when they want the return made. Needs the same order "
                "proof as lookup_order."
            ),
            args=CheckReturnArgs,
            authority="read",
            group="cart",
            handler=check_return,
            requires=frozenset({"returns"}),
            timeout_s=6.0,
        ),
        ToolSpec(
            name="request_return",
            description=(
                "Prepare a return of one item from one of the visitor's own delivered orders: "
                "the shop checks it (delivered, within the return window, item in the order, "
                "no return open) and, if allowed, the visitor sees a card to confirm. It does "
                "not send anything: only their click on the card does. Needs the order number, "
                "order key and billing email as for lookup_order, the item as the order lists "
                "it, and the reason. If it is refused, tell them why in plain words."
            ),
            args=RequestReturnArgs,
            authority="proposal",
            group="cart",
            handler=request_return,
            requires=frozenset({"returns"}),
            timeout_s=6.0,
        ),
    )
)


def site_vocab(
    catalog: CatalogService | None, policies: PolicyBook | None
) -> dict[str, Sequence[str]]:
    """The site's own values for enum arguments (categories, uses, policy topics)."""
    vocab: dict[str, Sequence[str]] = {}
    if catalog:
        vocab["category"] = catalog.category_slugs()
        vocab["use"] = sorted({t for p in catalog.catalog.products for t in p.fixture_tags})
        # An order by ratings nobody gave was told to visitors as "top-rated".
        rated = any(p.rating_count for p in catalog.catalog.products)
        vocab["sort"] = [s for s in get_args(Sort) if rated or s != "rating"]
    if policies:
        vocab["policy"] = [p.id for p in policies.policies]
    return vocab
