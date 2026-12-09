"""Finding products for a request: what the words mean, which products qualify, in what order.

The tool layer declares the arguments, checks the shop's live terms and words the answer; the
decisions are here, on the catalog snapshot alone, so every channel searches the same way.
"""

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from vagent.application.retrieval.query import (
    ProductFilters,
    extract_filters,
    missing_product_terms,
)
from vagent.application.retrieval.service import RetrievalResult, Retriever
from vagent.application.retrieval.text import normalize
from vagent.application.services.catalog import CatalogError, CatalogService, ProductQuery
from vagent.application.services.needs import (
    Fit,
    Need,
    NeedRanking,
    for_someone_else,
    needs_in,
    rank,
    refused_in,
    with_scents,
    without,
)
from vagent.domain.catalog import Product

_ALL = 10_000  # "every allowed product" for the filter stage
# Fewer query matches than this in a category: the listing the filters allow fills the rest.
_FILL_BELOW = 3
# Words that name a product only to look past it: "cheaper than the XM6", "غير الـ XM6".
_BESIDE = re.compile(
    r"\b(?:than|other|instead|besides|unlike|not|don't|without"
    r"|(?<!would )(?<!'d )(?<!i d )(?<!i )like"  # "I'd like the XM6" asks for it
    r"|غير|بدل|بديل|مثل|زي|بدون|مابي|مو|ما ابي|ما ابغي"
    # "من" only after a comparative: "ارخص من", not "عندكم من سوني"
    r"|(?:ارخص|اغلي|افضل|احسن|اصغر|اكبر|اخف|اقوي|اقل|اكثر|اعلي)(?: \w+)? من)\b"
)
# "Too expensive, anything cheaper?" about a camera phone was answered with the shop's cheapest.
_CHEAPEST = (
    "the cheapest here, judged for no use: if the visitor has a use or a feature in mind, "
    "search again with it as the query and a max_price below the product they found dear"
)
_THE_CHEAPEST = re.compile(
    r"(?<!not )(?<!not the )\b(?:cheapest|lowest priced?)\b|(?<!مو )\bارخص\b"  # noqa: RUF001
)
# Two things weighed against each other, on normalized text.
_COMPARED = re.compile(
    r"\b(?:compare[ds]?|comparison|versus|vs|or|between|difference)\b"
    r"|\b[ول]?(?:قارن|مقارن\w*|بين\w*|الفرق|محتار\w*|ولا|او)\b"
)
_UNRATED = (
    "no product here has a customer rating, so this is not a rating order: say there are no "
    "ratings yet, and call nothing top-rated, best-selling or popular"
)
# What follows comes with the thing asked for: "a tablet with a pen" asks for a tablet.
_WITH = re.compile(r"\s(?:with|مع)\s")
_OWNED = re.compile(r"\b(?:i have|ive got|i own|i use|my|عندي|معي|لدي|استخدم)\b")
_JOINED = re.compile(r"\s[بل](?=[^\W\d_]{4,})")


@dataclass(frozen=True)
class Discovery:
    query: ProductQuery  # as applied: slugs, and the order used
    products: list[Product]  # the first `limit`, in order
    total: int  # with query words: the products whose text has all of them
    # With query words inside filters: every product the filters allow, so a few word matches
    # never read as all the shop has.
    listing_total: int | None = None
    unsold: tuple[str, ...] = ()  # models or brands asked for that the shop does not have
    note: str | None = None  # what the model must know to say this truthfully
    ranked: RetrievalResult | None = None  # the text ranking, when one was made
    needs: NeedRanking | None = None  # the judged needs, when they decided the order
    next_cursor: str | None = None  # where "show me more" goes on; None: nothing is left

    def fit(self, product_id: str) -> Fit | None:
        """The published evidence that placed a product, when needs decided the order."""
        fits = self.needs.fits if self.needs else []
        return next((f for f in fits if f.product.id == product_id), None)


def read_request(request: ProductQuery, message: str, catalog: CatalogService) -> ProductQuery:
    """The request with its words read: a category or brand among them becomes the filter, and
    hard constraints the arguments leave out are filled from what the words state."""
    request = _category_words(request, catalog)
    # In a category, "Samsung" as the words (with or without brand=samsung) is the brand
    # filter; ranked as free text it kept the few best text matches and hid the top models.
    # Without a category the ranking stays: a brand's featured mix of every kind hid its phones.
    if (
        request.query
        and request.category
        and (named := catalog.brand_slug(request.query))
        and (not request.brand or catalog.brand_slug(request.brand) == named)
    ):
        request = replace(request, brand=named, query=None)
    request = _stated_constraints(request, message, catalog)
    if request.query and _only_filters(request, catalog):
        # "Sony headphones" says no more than its two filters. Ranked as text, the products
        # repeating those words came first and hid the shop's main model.
        request = replace(request, query=None)
    return request


async def discover(
    request: ProductQuery,
    catalog: CatalogService,
    ranker: Retriever | None,
    *,
    message: str = "",
    cursor: str | None = None,
) -> Discovery:
    """The products for a read request, `limit` at a time. A named product comes first; a
    need published facts speak for is ranked by them; other free text by relevance; a listing
    by filters alone, or in an order the visitor asked for, is the storefront's own filter and
    sort. `cursor`: a previous result's `next_cursor`, valid while the catalog is the same."""
    start = _start(cursor, catalog)
    unrated = request.sort == "rating" and not any(
        p.rating_count
        for p in catalog.search(replace(request, query=None, sort=None, limit=_ALL)).products
    )
    if unrated:  # an order by ratings nobody gave was told to visitors as "top-rated"
        request = replace(request, sort=None)
    asked = {need.name for need in needs_in(request.query or "")}
    # The model often leaves the order out, and "the cheapest" began with a dear one.
    said = normalize(f"{message} {request.query or ''}")
    by_price = request.sort == "price_asc" or (not request.sort and _THE_CHEAPEST.search(said))
    if by_price and (cheapest := _cheapest_of_scent(request, message, catalog)):
        end = request.limit
        return replace(
            cheapest,
            query=replace(cheapest.query, limit=end),
            products=cheapest.products[:end],
        )
    if request.sort == "price_asc" and asked - {"low_price"}:
        # "gaming", cheapest first, matched nothing as words and the model went on to the shop's
        # cheapest phones: the use decides, and among products made for it the cheaper lead.
        request = replace(request, sort=None, query=f"{request.query} cheap")
    whole = replace(request, limit=_ALL)
    if request.sort is None and (fitted := _fitting(whole, message, catalog)):
        found = fitted
    elif ranker and request.query and request.sort is None:
        # Exactly to this page's end: what fills a short page is counted in its note.
        page = replace(request, limit=start + request.limit)
        found = await _ranked(page, message, catalog, ranker)
    else:
        found = _listed(whole, catalog)
    if meant := _named_in_message(whole, message, catalog):
        ids = {p.id for p in meant}
        others = [p for p in found.products if p.id not in ids]
        note = "the visitor named the first product(s) listed: the shop sells them"
        found = replace(
            found,
            products=[*meant, *others],
            total=max(found.total, len(meant)),
            note="; ".join(filter(None, [note, found.note])),
        )
    end = start + request.limit
    left = len(found.products) > end or (found.ranked and len(found.products) == end)
    more = left and end < max(found.total, len(found.products))
    if unrated:
        found = replace(found, note="; ".join(filter(None, [_UNRATED, found.note])))
    if request.sort == "price_asc" and not request.query and found.total > request.limit:
        found = replace(found, note="; ".join(filter(None, [_CHEAPEST, found.note])))
    return replace(
        found,
        query=replace(found.query, limit=request.limit),
        products=found.products[start:end],
        next_cursor=f"{catalog.catalog.version}:{end}" if more else None,
    )


def _cheapest_of_scent(
    request: ProductQuery, message: str, catalog: CatalogService
) -> Discovery | None:
    """ "The cheapest oud perfume": a scent is there or it is not, so only the products that
    publish it are listed, by price. The section alone would begin with other kinds."""
    text = f"{message} {request.query or ''}"
    words = normalize(message).split()
    pairs = [catalog.category_slug(f"{a} {b}") for a, b in itertools.pairwise(words)]
    # A section of two words ("oud perfume") before the kinds its single words name.
    kind = ",".join(dict.fromkeys(filter(None, pairs))) or ",".join(_kinds_said(message, catalog))
    if kind and request.category:  # "oud" is also a shelf: burners are no answer to "a perfume"
        shelf = catalog.search(replace(request, query=None, limit=_ALL)).products
        said = catalog.search(ProductQuery(category=kind, limit=_ALL)).products
        inside = {p.id for p in said} <= {p.id for p in shelf}
        kind = kind if inside else f"{kind},{request.category}"
    whole = replace(
        request, query=None, category=kind or request.category, sort="price_asc", limit=_ALL
    )
    allowed = catalog.search(whole)
    scents, found = with_scents(text, allowed.products, catalog)
    others = for_someone_else(text, found, catalog)
    found = [p for p in found if p.id not in others]
    if not found:
        return None
    return Discovery(
        query=allowed.query,
        products=found,
        total=len(found),
        listing_total=allowed.total,
        note=f"cheapest first, only products whose name or notes have {', '.join(scents)}",
    )


def _named_in_message(
    request: ProductQuery, message: str, catalog: CatalogService
) -> list[Product]:
    """The products the visitor named when the search kept only their brand: asked for the
    "Sony XM6", a search for "Sony" returned five others, and the visitor heard that the shop
    has no XM6. Not when they are named as what to compare with or avoid."""
    if not message or request.sort or _BESIDE.search(normalize(message)):
        return []
    words = normalize(request.query or "").split()
    brands = {catalog.brand_slug(w) for w in words} - {None}
    if not (request.brand or brands) or any(
        not catalog.brand_slug(w) and not catalog.category_slug(w) for w in words
    ):
        return []  # the search says more than a brand and a kind: it is taken at its word
    asked = catalog.search(replace(request, query=None, brand=request.brand or brands.pop()))
    allowed = {p.id for p in asked.products}
    return [p for p in catalog.spoken(message) if p.id in allowed]


def _start(cursor: str | None, catalog: CatalogService) -> int:
    if cursor is None:
        return 0
    revision, _, at = cursor.rpartition(":")
    if revision != catalog.catalog.version or not at.isdecimal():
        raise CatalogError("stale_cursor", "the catalog changed: search again from the start")
    return int(at)


def _fitting(request: ProductQuery, message: str, catalog: CatalogService) -> Discovery | None:
    """A category's products by how far published facts speak for what the visitor needs; None
    when no need is stated, a product is named, or no product has evidence."""
    if not request.category and catalog.named_in(request.query or ""):
        return None  # a name with a scent in it is that product
    category = request.category or _kind_needed(request.query or "", catalog)
    if not category:
        return None
    request = replace(request, category=category)
    kinds = {catalog.category_slug(c) or c for c in category.split(",")}

    def needed(text: str) -> tuple[Need, ...]:
        # "وريني العود" for the oud shelf, "best laptop" in laptops: the category's own name
        # is not a need of it.
        words = [w for w in text.split() if catalog.category_query(w) not in kinds]
        return needs_in(" ".join(words))

    needs = needed(request.query or "")
    if message and (needs or not request.query):
        # The model may leave the need out, or send half of it ("rose" of "a rose perfume for
        # girls"); the visitor's words count when they are about this kind of product only.
        said = extract_filters(message, catalog).categories
        if set(said) <= kinds:
            both = dict.fromkeys([*needs, *needed(message)])
            needs = tuple(n for n in both if not n.alone or len(both) == 1)
    refused = refused_in(message)  # the model may search the very word they turned down
    needs = tuple(n for n in needs if n.name not in refused)
    if _unsold(request.query, catalog):
        return None
    if not needs:
        return _avoiding(request, refused | refused_in(request.query or ""), catalog)
    allowed = catalog.search(replace(request, query=None))
    if refused:  # "a perfume for men, no oud" was answered with an oud one that is for men
        kept, _ = without(refused, allowed.products, catalog)
        allowed = replace(allowed, products=kept, total=len(kept))
    here = {p.id for p in allowed.products}
    # "MacBook Pro" in chargers names what it is for; a product of this listing is the answer.
    if request.query and any(p.id in here for p in catalog.search_named(request.query, here)):
        return None
    judged = rank(needs, allowed.products, catalog)
    if not judged.fits:
        return None
    first = [f.product for f in judged.fits]
    have = {p.id for p in first}
    rest = [p for p in allowed.products if p.id not in have]
    note = (
        f"ordered by published facts for {', '.join(judged.needs)}: 'why' says which. That is "
        "evidence of fit, not a test result or a rating: never call one the best on it alone"
    )
    if rest:
        note += f". Nothing published speaks for {len(rest)} other products here: unknown, not no"
    return Discovery(
        query=replace(allowed.query, query=request.query, sort="relevance"),
        products=[*first, *rest],
        total=len(first),
        listing_total=allowed.total,
        note=note,
        needs=judged,
    )


def _avoiding(
    request: ProductQuery, refused: frozenset[str], catalog: CatalogService
) -> Discovery | None:
    """A listing without the scents the visitor turned down. Word search for "a perfume
    without oud" found the oud perfumes. None when no scent is turned down."""
    allowed = catalog.search(replace(request, query=None))
    kept, silent = without(refused, allowed.products, catalog)
    if len(kept) == len(allowed.products):
        return None
    note = (
        f"without the products whose name, text or notes have {', '.join(sorted(refused))}; "
        "in the shop's display order, which is not a ranking"
    )
    if silent:
        note += f". {silent} listed last publish no notes: unknown, not free of it"
    return Discovery(
        query=replace(allowed.query, query=request.query, sort="relevance"),
        products=kept,
        total=len(kept),
        listing_total=allowed.total,
        note=note,
    )


def _kind_needed(query: str, catalog: CatalogService) -> str | None:
    """The one kind of product a query without a category names beside what it is needed for:
    chargers in "a laptop charger", phones in "phone with a good camera"."""
    if not needs_in(query):
        return None
    words = [w for w in normalize(query).split() if not needs_in(w)]
    # A word for several kinds ("سماعة": earbuds, headphones, speakers) asks for all of them.
    said = [extract_filters(w, catalog).categories or (catalog.category_query(w),) for w in words]
    kinds = {",".join(filter(None, slugs)) for slugs in said} - {""}
    if not kinds:  # a kind of two words: "power bank"
        kinds = {",".join(extract_filters(" ".join(words), catalog).categories)} - {""}
    return kinds.pop() if len(kinds) == 1 else None


def _unsold(query: str | None, catalog: CatalogService) -> tuple[str, ...]:
    """What the query names that the shop does not sell."""
    return tuple(missing_product_terms(query, catalog)) if query else ()


def _listed(request: ProductQuery, catalog: CatalogService) -> Discovery:
    found = catalog.search(request)
    note = None
    if found.relaxed:
        note = "no product matched every word of the query; these match all but one"
    elif not found.total:
        note = "nothing matches: say so; do not suggest products that were not returned"
    elif found.query.sort == "featured" and found.total > 1:
        note = "in the shop's display order, which is not a ranking: call none best or popular"
    return Discovery(
        query=found.query,
        products=found.products,
        total=found.total,
        unsold=_unsold(found.query.query, catalog),
        note=note,
    )


async def _ranked(
    request: ProductQuery, message: str, catalog: CatalogService, ranker: Retriever
) -> Discovery:
    assert request.query
    # First what is allowed, by the authority on it (raises on unknown values).
    valid = catalog.search(replace(request, query=None, sort=None, limit=_ALL))
    q = valid.query
    filters = ProductFilters(
        brands=(q.brand,) if q.brand else (),
        categories=tuple(q.category.split(",")) if q.category else (),
        color=q.color,
        min_price=q.min_price,
        max_price=q.max_price,
        storage=None if q.storage_gb is None else str(q.storage_gb),
        in_stock=q.in_stock,
        source="tool_args",
    )
    allowed = [p.id for p in valid.products]
    others = for_someone_else(f"{request.query} {message}", valid.products, catalog)
    suitable = [i for i in allowed if i not in others] or allowed
    # The brand is a filter already: as a word too, it matched the maker's every other product.
    words = normalize(request.query).split()
    bare = " ".join(w for w in words if not q.brand or catalog.brand_slug(w) != q.brand)
    result = await ranker.retrieve(
        bare or request.query, filters, within=suitable, limit=request.limit
    )
    if not result.hits and bare:
        result = await ranker.retrieve(request.query, filters, within=suitable, limit=request.limit)
    # A product named in full comes first even when a guessed category or brand left it out
    # ("Sports In-Ear Headphones" filed under earbuds, not headphones).
    named = catalog.search_named(request.query, set(allowed))
    size_note = None
    if q.storage_gb is not None:
        # A product they named never disappears for its size: the shop sells it, and whether
        # in that size is said apart.
        wider = catalog.search(replace(q, query=None, storage_gb=None, sort=None, limit=_ALL))
        named = named or catalog.search_named(request.query, {p.id for p in wider.products})
        if named and named[0].id not in allowed:
            size_note = (
                f"the shop sells what they named, but {q.storage_gb} GB is not among its listed "
                "options at these terms: say both"
            )
        elif named and catalog.one_price_storage(named[0], q.storage_gb):
            size_note = "the shop lists one price for it, not a price per storage size: say so"
    # Several products fit the name equally: those are the answer to choose from, not the rest.
    several = len(named) > 1 and not catalog.named_in(request.query)
    ranked = [] if several else [catalog.get(h.id) for h in result.hits]
    unsold = _unsold(request.query, catalog)
    if unsold and not named:  # "S23 Ultra": the other Galaxy S phones, before a Galaxy Tab
        ranked = [p for p in catalog.nearest_models(request.query) if p.id in allowed] + ranked
    products = list({p.id: p for p in [*named, *ranked]}.values())[: request.limit]
    # A word the product texts never use ("bluetooth" on headphones under 1000 SAR, none of
    # which says it) matched 0-1 products, and the model told the visitor none existed. In a
    # category, when the query names no product the shop lacks, the rest of the listing the
    # filters allow follows in the shop's own order, and the note says these were not matched
    # by the words, so nothing is claimed about them unchecked.
    filled = 0
    short = len(products) < min(_FILL_BELOW, len(valid.products))
    if q.category and short and not unsold and not several:
        have = {p.id for p in products}
        rest = [p for p in valid.products if p.id not in have and p.id in suitable]
        extra = rest[: request.limit - len(products)]
        products, filled = [*products, *extra], len(extra)
    note = size_note
    if several:
        note = "several products fit that name equally: ask which one is meant"
    elif filled:
        note = (
            f"only {len(products) - filled} product text(s) mention «{request.query}»; the last "
            f"{filled} are the rest of this listing in the shop's order, not matched by those "
            "words: never say the shop has none, and check a property with get_product before "
            "stating it"
        )
    elif result.trace.abstained and not named:
        reason = result.trace.abstain_reason
        note = f"{reason}: say so; do not suggest products that were not returned"
    # What shares words with a model the shop lacks is an alternative to it, not a match.
    matched = 0 if unsold and not named else max(result.trace.matched, len(named))
    filtered = replace(q, limit=0, sort=None) != ProductQuery(limit=0)
    return Discovery(
        query=replace(q, query=request.query, sort="relevance", limit=request.limit),
        products=products,
        total=matched or (0 if unsold else len(products) - filled),
        listing_total=len(valid.products) if filtered else None,
        unsold=unsold,
        note=note,
        ranked=result,
    )


def _kinds_said(message: str, catalog: CatalogService) -> tuple[str, ...]:
    """The kinds of product the visitor names, also with a preposition written onto the word
    ("بمكبر صوت"); what it should come with is not one, unless nothing else is named."""
    if (main := _WITH.split(message, maxsplit=1)[0]) != message and (
        said := _kinds_said(main, catalog)
    ):
        return said
    said = extract_filters(message, catalog).categories
    return said or extract_filters(_JOINED.sub(" ", f" {message}"), catalog).categories


def _category_words(request: ProductQuery, catalog: CatalogService) -> ProductQuery:
    """Query words that are only a category's name become the category filter. Beside another
    category they are what the visitor needs of it ("camera" in phones, "laptop" in chargers),
    so they stay the query."""
    asked = request.category.split(",") if request.category else []
    first = asked[0] if asked else None
    if not request.query or not (named := catalog.category_query(request.query, first)):
        return request
    if not asked:
        return replace(request, category=catalog.same_named(request.query, named), query=None)
    for i, name in enumerate(asked):
        slug = catalog.category_slug(name)
        if slug and (narrower := catalog.related(slug, named)):
            kinds = ",".join([*asked[:i], narrower, *asked[i + 1 :]])
            return replace(request, category=kinds, query=None)
    return request


def _only_filters(request: ProductQuery, catalog: CatalogService) -> bool:
    """Every query word is the applied brand or one applied category, by any of its names."""
    if not (request.brand and request.category):
        return False
    brand = catalog.brand_slug(request.brand)
    kinds = {catalog.category_slug(c) for c in request.category.split(",")}
    words = normalize(request.query or "").split()
    return all(catalog.brand_slug(w) == brand or catalog.category_slug(w) in kinds for w in words)


def _stated_constraints(
    request: ProductQuery, message: str, catalog: CatalogService
) -> ProductQuery:
    """Fill hard constraints the arguments leave out from what the words state unambiguously:
    first the model's own query words, then the visitor's message when it is about this
    search's kind of product (it names no category, or this one). A price comes from the
    query words only: models send the visitor's budget themselves (every case in the tool
    evals), while a budget read from the message may belong to another product in it ("a
    phone over 2000 and a cheap charger"). Only a single category or brand counts, and the
    rule parser already drops a device's category and brand when the request is for an
    accessory for it."""
    readings = [extract_filters(request.query, catalog)] if request.query else []
    if request.query and request.category:
        # "MacBook Pro" in chargers is what the charger is for: Apple is not its brand.
        named = catalog.named_in(request.query) or catalog.name_part(request.query)
        asked = request.category.split(",")
        if named and not any(
            catalog.in_category(p, catalog.category_slug(k) or k) for p in named for k in asked
        ):
            readings = [replace(readings[0], brands=(), storage=None)]

    def one(values: tuple[str, ...]) -> str | None:
        return values[0] if len(values) == 1 else None

    def first(get: Callable[[ProductFilters], object]) -> object:
        return next((v for r in readings if (v := get(r)) is not None), None)

    if message:
        said = extract_filters(message, catalog)
        if _OWNED.search(normalize(message)):
            # "I have a MacBook, which hub?": Apple as a filter found no hub.
            said = replace(said, brands=())
            # The model's own words may carry it too ("hub 4K MacBook"), where Apple sells none.
            if readings and request.category and (maker := one(readings[0].brands)):
                theirs = ProductQuery(category=request.category, brand=maker, limit=1)
                if not catalog.search(theirs).total:
                    readings = [replace(readings[0], brands=())]
        category = request.category or first(lambda r: one(r.categories))
        if said.categories in ((), (category,)) or (category is None and one(said.categories)):
            if category is None and request.query and (inferred := one(said.categories)):
                # "Compare [named phones] on camera" names a feature, not a camera listing.
                named = catalog.named_in(request.query) or catalog.name_part(request.query)
                if named and not any(catalog.in_category(p, inferred) for p in named):
                    said = replace(said, categories=())
            readings.append(said)
    compared = _COMPARED.search(normalize(f"{message} {request.query or ''}"))
    maker = next((b for r in readings if (b := one(r.brands))), None)
    if compared and request.query and maker and catalog.names_another_make(request.query, maker):
        # "Halden Aqua or Nimbus by Acme?": Acme made one of them. As a filter it took the other
        # out, and as a word it filled the page with Acme's watches.
        words = [w for w in request.query.split() if catalog.brand_slug(w) != maker]
        if len(extract_filters(request.query, catalog).brands) == 1:  # "Samsung ... iPhone": both
            request = replace(request, query=" ".join(words))
        maker = None
    fill: dict[str, object] = {}
    if request.category is None:
        fill["category"] = first(lambda r: one(r.categories))
    elif message and "," not in request.category:
        # "A tablet with a strong battery" searched in all of computing: the kind said is the
        # narrower one, and laptops are no answer to it.
        given = catalog.category_slug(request.category) or request.category
        kinds = _kinds_said(message, catalog)
        if kinds and all(k != given and catalog.related(given, k) == k for k in kinds):
            fill["category"] = ",".join(kinds)
    if request.brand is None:
        fill["brand"] = maker
    if request.storage_gb is None:
        fill["storage_gb"] = first(lambda r: int(r.storage) if r.storage else None)
    if request.min_price is None and request.max_price is None and request.query:
        own = readings[0]  # the query words' own reading
        fill["min_price"], fill["max_price"] = own.min_price, own.max_price
    return replace(request, **{k: v for k, v in fill.items() if v is not None})  # type: ignore[arg-type]
