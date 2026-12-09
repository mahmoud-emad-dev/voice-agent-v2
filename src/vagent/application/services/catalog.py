"""CatalogService: product discovery and lookup over one site's catalog.

P3 search is deterministic: exact filters (category with its subcategories, brand, colour,
price range, storage size, stock, fixture tag) plus simple lexical matching for a free-text
query, with the same default order as the storefront ("featured": the store's showcase
rank). It is not the retrieval system: P4 replaces the internals of `search` behind the same call.

Filters mean what the storefront's own filters mean, so a search the agent runs can be
shown on the page with the page's filters and list the same products.
"""

import re
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Literal

from vagent.domain.catalog import Catalog, Product, Variant
from vagent.domain.events import MAX_CUE_ALIASES, ProductCue

Sort = Literal["featured", "relevance", "price_asc", "price_desc", "rating", "newest"]
CatalogErrorCode = Literal[
    "unknown_category",
    "unknown_brand",
    "unknown_color",
    "unknown_product",
    "unknown_topic",  # a policy topic the shop has no policy for
    "bad_price_range",
    "unknown_option",  # a variant option the product does not have
    "choose_option",  # the product has variants and the visitor has not chosen one
    "out_of_stock",
    "not_enough_stock",
    "no_longer_sold",  # the shop does not sell it now (deleted, hidden, not purchasable)
    "shop_unavailable",  # the shop could not be asked; an action needs its live terms
    "unknown_page",  # a help page the site does not have
    "unknown_section",  # a section the help page does not have
    "order_not_found",  # no order matches that number, key and email (one answer for all)
    "too_many_attempts",  # too many failed order lookups in this conversation
    "preview_not_open",  # an image/spec/tab/variant action with no quick view of it open
]


class CatalogError(Exception):
    """A request the shop's data cannot answer as asked; `hint` says how to fix it."""

    def __init__(self, code: CatalogErrorCode, hint: str) -> None:
        super().__init__(f"{code}: {hint}")
        self.code: CatalogErrorCode = code
        self.hint = hint


@dataclass(frozen=True)
class ProductQuery:
    query: str | None = None
    category: str | None = None  # a slug, or several joined by "," (a product in any)
    brand: str | None = None
    color: str | None = None
    min_price: float | None = None
    max_price: float | None = None
    in_stock: bool | None = None
    on_sale: bool | None = None
    storage_gb: int | None = None  # a variant option: price and stock are checked on it
    tag: str | None = None
    sort: Sort | None = None
    limit: int = 5


@dataclass(frozen=True)
class SearchOutcome:
    products: list[Product]  # the first `limit`, in order
    total: int
    query: ProductQuery  # as applied: brand and colour as slugs, the sort actually used
    relaxed: bool  # no product matched every query word; these match all but one


_DIACRITICS = re.compile("[\u064b-\u065f\u0670\u0640]")  # not the Arabic digits at U+0660
_NON_WORD = re.compile(r"[^\w+.]+")
# Words around a request that never narrow it.
_STOP = {
    "the", "a", "an", "for", "with", "and", "or", "of", "in", "to", "me", "show", "find",
    "في", "من", "عن", "على", "مع", "او", "و", "لي", "ابي", "ابغى", "عايز", "اريد",
}  # fmt: skip


def normalize(text: str) -> str:
    """Lower-case, no diacritics, one form of alef/yaa/taa marbuta, Latin digits."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = _DIACRITICS.sub("", text)
    text = re.sub("[أإآٱ]", "ا", text).replace("ة", "ه").replace("ى", "ي")  # noqa: RUF001
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    return _NON_WORD.sub(" ", text).strip()


def _strip_al(word: str) -> str:
    return word[2:] if len(word) > 4 and word.startswith("ال") else word


def _category_key(name: str) -> str:
    # Treat differences in articles and word boundaries as spelling, not product terms.
    return "".join(_strip_al(w) for w in re.findall(r"[^\W_]+", normalize(name)))


_SORTS: dict[str, Callable[[Product], tuple[float, ...]]] = {
    "featured": lambda p: (-p.rank, -p.featured, -p.rating_count),
    "price_asc": lambda p: (p.price,),
    "price_desc": lambda p: (-p.price,),
    "rating": lambda p: (-p.rating, -p.rating_count),
}


_CODE = re.compile(r"\d")
_LETTER = re.compile(r"[a-z]")
_UNIT = re.compile(r"\d+(gb|tb|mah|wh|w|hz|mm|cm|in|mp|k)")


class CatalogService:
    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._by_id = {p.id: p for p in catalog.products}
        self._children: dict[str, list[str]] = {}
        for category in catalog.categories:
            if category.parent:
                self._children.setdefault(category.parent, []).append(category.slug)
        self._categories = {c.slug: c for c in catalog.categories}
        # A category named as the shop or a shopper names it ("Laptops", "laptop", "جوالات"),
        # like brands below: models and visitors rarely use the slug itself.
        self._category_words = {
            normalize(word): c.slug
            for c in catalog.categories
            for word in (c.slug, c.slug.replace("-", " "), c.name.en, c.name.ar, *c.aliases)
        }
        self._category_spellings: dict[str, set[str]] = {}
        for word, slug in self._category_words.items():
            if key := _category_key(word):
                self._category_spellings.setdefault(key, set()).add(slug)
        self._brands = {
            normalize(name): b.slug for b in catalog.brands for name in (b.slug, b.name, *b.aliases)
        }
        self._colors = {c.slug: c for c in catalog.colors}
        self._text = {p.id: self._index_text(p) for p in catalog.products}
        # The names a visitor uses for a product: in either language, and without the brand
        # in front ("Galaxy S26 Ultra" for "Samsung Galaxy S26 Ultra"); two words at least.
        brand_names = {b.slug: normalize(b.name) for b in catalog.brands}
        self._names: dict[str, set[str]] = {}
        self._brandless: dict[str, set[str]] = {}  # the names above that dropped the brand
        for p in catalog.products:
            full = {normalize(p.name.en), normalize(p.name.ar)}
            brand = brand_names.get(p.brand, normalize(p.brand))
            names = full | {n.removeprefix(brand + " ") for n in full}
            self._names[p.id] = {n for n in names if len(n.split()) >= 2}
            self._brandless[p.id] = self._names[p.id] - full
        # A product whose name without its brand is one word ("Sony DualSense"): too loose to
        # mark a product as named in a reply, but a search for that word means it (search_named).
        self._one_word: dict[str, list[str]] = {}
        for p in catalog.products:
            brand = brand_names.get(p.brand, normalize(p.brand))
            rest = normalize(p.name.en).removeprefix(brand + " ")
            if (
                " " not in rest
                and len(rest) >= 4
                and rest.isalpha()
                and rest not in self._category_words
                and rest not in self._brands
            ):
                self._one_word.setdefault(rest, []).append(p.id)

    @property
    def catalog(self) -> Catalog:
        return self._catalog

    def get(self, product_id: str) -> Product:
        product = self._by_id.get(product_id.strip().upper())
        if product is None:
            raise CatalogError("unknown_product", "use an id from search results or the page")
        return product

    def find(self, product_id: str) -> Product | None:
        return self._by_id.get(product_id.strip().upper())

    def named_in(self, text: str) -> list[Product]:
        """The products whose full name (of at least two words, in either language, with or
        without the brand in front) the text contains: a visitor who names a product exactly
        means that product."""
        words = f" {normalize(text)} "
        said = {slug for name, slug in self._brands.items() if f" {name} " in words}
        # A name without its brand counts only when the text names no other brand: "RingConn
        # Gen 2" is "gen 2" alone, and "Bose Ultra Gen 2" meant Bose headphones, not the ring.
        return [
            p
            for p in self._catalog.products
            if any(
                f" {name} " in words
                and not (name in self._brandless[p.id] and said and p.brand not in said)
                for name in self._names[p.id]
            )
        ]

    def search_named(self, text: str, within: Collection[str]) -> list[Product]:
        """The products a search names: named_in, plus, among `within` (what its filters
        allow), a product whose name without its brand is one of the search's words
        ("DualSense PlayStation" names the Sony DualSense, which a ranking by word counts let
        PlayStation products crowd out)."""
        found = self.named_in(text)
        for word in normalize(text).split():
            found += [self._by_id[i] for i in self._one_word.get(word, ()) if i in within]
        return list({p.id: p for p in found}.values())

    def name_part(self, text: str) -> list[Product]:
        """The products whose name holds the whole text (two words at least, or one model
        code with letters and digits): "MacBook Air" is part of "Apple MacBook Air M5", and
        "QN70F" of "Samsung QN70F 55 2025", so the text means one of those products."""
        part = normalize(text)
        words = part.split()
        code = (
            len(words) == 1
            and len(part) >= 4
            and bool(_CODE.search(part) and _LETTER.search(part))
            and not _UNIT.fullmatch(part)  # "256gb", "65w": a size, not a model
        )
        if len(words) < 2 and not code:
            return []
        return [
            p
            for p in self._catalog.products
            if any(f" {part} " in f" {n} " for n in self._names[p.id])
        ]

    def category_slug(self, name: str) -> str | None:
        """The category a name stands for: its slug, its name in either language, an alias, or
        the singular of an English name ("laptop" for Laptops)."""
        word = normalize(name)
        return self._category_words.get(word) or self._category_words.get(word + "s")

    def category_slugs(self) -> list[str]:
        """The categories that hold products, directly or through a sub-category: a shop's
        empty ones (WooCommerce's default "uncategorized") are not offered to the model."""
        held: set[str] = set()
        for product in self._catalog.products:
            slug: str | None = product.category
            while slug and slug not in held:
                held.add(slug)
                category = self._categories.get(slug)
                slug = category.parent if category else None
        return [slug for slug in self._categories if slug in held]

    def department(self, product: Product) -> str | None:
        """The top category a product sits under (audio, cameras, phones...)."""
        slug, seen = product.category, set()
        while slug and slug not in seen:
            seen.add(slug)
            category = self._categories.get(slug)
            if category is None or not category.parent:
                return slug
            slug = category.parent
        return slug

    def category_query(self, query: str, category: str | None = None) -> str | None:
        """Resolve only a whole category alias, never a category word inside a model search."""
        words = normalize(query)
        bare = " ".join(_strip_al(word) for word in words.split())
        # Prefer the same alias with or without the Arabic article. A department's
        # display name can otherwise shadow a more specific alias ("الجوالات").
        if exact := self.category_slug(bare) or self.category_slug(words):
            return exact
        key = _category_key(query)
        if not key:
            return None
        matches = self._category_spellings.get(key) or self._category_spellings.get(key + "s")
        if (
            not matches
            and len(key) >= 5
            and not any(c.isdigit() for c in key)
            # A real model word such as "iPhone" is not a typo for "phone".
            and not any(key in name.split() for name, _ in self._text.values())
        ):
            matches = {
                slug
                for alias, slugs in self._category_spellings.items()
                if _one_edit(key, alias)
                for slug in slugs
            }
        if matches and category in matches:
            return category
        return next(iter(matches)) if matches and len(matches) == 1 else None

    def category_context(self) -> str:
        """Bilingual labels and aliases, once per site prompt (the tool enums keep the slugs)."""
        rows = []
        for slug in self.category_slugs():
            category = self._categories[slug]
            labels = dict.fromkeys((category.name.en, category.name.ar, *category.aliases))
            names = ",".join(label for label in labels if label and label != slug)
            rows.append(f"{slug}={names}")
        return "\nShop categories (slug=names/aliases):\n" + "\n".join(rows) if rows else ""

    def product_cue(self, product: Product) -> ProductCue:
        brand = self.brand_name(product.brand).strip() or product.brand
        name = product.name.en.strip()
        # Some catalogs have no separate model field: use the verified title minus its brand.
        model = next(
            (v.strip() for k, v in product.specs.items() if k.lower() == "model" and v.strip()), ""
        )
        if not model:
            model = (
                name[len(brand) :].strip() if name.lower().startswith(brand.lower() + " ") else name
            )
        info = next((b for b in self._catalog.brands if b.slug == product.brand), None)
        return ProductCue(
            product_id=product.id,
            name=name[:200],
            brand=brand[:200],
            model=model[:200],
            name_ar=product.name.ar.strip()[:200] or None,
            aliases=_line_aliases(info.lines if info else [], name, model)[:MAX_CUE_ALIASES],
            brand_aliases=tuple(
                dict.fromkeys(a.strip()[:200] for a in (info.aliases if info else []) if a.strip())
            )[:MAX_CUE_ALIASES],
        )

    def category_name(self, slug: str) -> str | None:
        """The shop's own (English) name for a category slug, or None for an unknown slug."""
        category = self._categories.get(slug)
        return category.name.en if category else None

    def brand_slug(self, name: str) -> str | None:
        """The brand a name, slug or alias stands for; None when it is no brand of the shop."""
        return self._brands.get(normalize(name))

    def brand_name(self, slug: str) -> str:
        return next((b.name for b in self._catalog.brands if b.slug == slug), slug)

    def color_name(self, slug: str, lang: str = "en") -> str:
        color = self._colors.get(slug)
        return color.name.get(lang) if color else slug

    def search(self, query: ProductQuery) -> SearchOutcome:
        applied = self._resolve(query)
        rows = [p for p in self._catalog.products if self._matches(p, applied)]
        relaxed = False
        scores: dict[str, float] = {}
        if applied.query:
            words = self._words(applied.query)
            scores = {p.id: self._score(p, words, len(words)) for p in rows}
            if words and not any(scores.values()) and len(words) > 1:
                scores = {p.id: self._score(p, words, len(words) - 1) for p in rows}
                relaxed = True
            rows = [p for p in rows if scores.get(p.id)]
        sort = applied.sort or ("relevance" if applied.query else "featured")
        if sort == "relevance" and not scores:
            sort = "featured"
        if sort == "relevance":
            rows.sort(key=lambda p: (-scores[p.id], *_SORTS["featured"](p)))
        elif sort == "newest":
            rows.sort(key=lambda p: p.date, reverse=True)
        else:
            rows.sort(key=_SORTS[sort])
        return SearchOutcome(
            products=rows[: applied.limit],
            total=len(rows),
            query=replace(applied, sort=sort),
            relaxed=relaxed,
        )

    def _resolve(self, query: ProductQuery) -> ProductQuery:
        """Brand and colour names to slugs; reject what the catalog does not know."""
        if query.category:  # one slug, or several joined by "," (any of them)
            slugs = []
            for name in query.category.split(","):
                slug = name if name in self._categories else self.category_slug(name)
                if slug is None:
                    known = ", ".join(self._categories)
                    raise CatalogError("unknown_category", "categories: " + known)
                slugs.append(slug)
            query = replace(query, category=",".join(dict.fromkeys(slugs)))
        brand = None
        if query.brand:
            brand = self._brands.get(normalize(query.brand))
            if brand is None:
                known = ", ".join(sorted({b.name for b in self._catalog.brands}))
                raise CatalogError("unknown_brand", f"the shop sells only: {known}")
        color = None
        if query.color:
            color = self._color_slug(query.color)
        if (
            query.min_price is not None
            and query.max_price is not None
            and query.min_price > query.max_price
        ):
            raise CatalogError("bad_price_range", "min_price must not exceed max_price")
        text = query.query.strip() if query.query else None
        return replace(query, brand=brand, color=color, query=text or None)

    def _color_slug(self, wanted: str) -> str:
        """A colour slug, or a colour family word ("green") as given if some colour has it."""
        key = normalize(wanted)
        for slug, color in self._colors.items():
            if key in (normalize(slug), normalize(color.name.en), normalize(color.name.ar)):
                return slug
        if any(
            key in normalize(c.name.en).split() or key in normalize(c.name.ar).split()
            for c in self._colors.values()
        ):
            return key
        raise CatalogError("unknown_color", "colours: " + ", ".join(self._colors))

    def in_category(self, product: Product, category: str) -> bool:
        """The product is in the category or one of its subcategories."""
        return product.category in (category, *self._children.get(category, []))

    def color_matches(self, product: Product, color: str) -> bool:
        """The product comes in the colour (slug) or a colour of that family ("green")."""
        return any(color in self.color_words(slug) for slug in product.colors)

    def color_words(self, slug: str) -> set[str]:
        """The slug and the words of its English and Arabic names: its colour families."""
        known = self._colors.get(slug)
        if known is None:
            return {slug}
        return {slug, *normalize(known.name.en).split(), *normalize(known.name.ar).split()}

    def storage_offers(self, p: Product, q: ProductQuery) -> list[Variant]:
        """The product's variants with the storage size asked for that themselves meet the
        price bounds and stock filter, cheapest first. Storage is checked on the same
        variant as the price: a 256 GB variant under budget does not make a 512 GB request
        true. Products without a storage option have none (as on the storefront's facet)."""
        if q.storage_gb is None:
            return []
        offers = [
            v
            for v in p.variants
            if size_gb(v.options.get("storage", "")) == q.storage_gb
            and (q.min_price is None or v.price >= q.min_price)
            and (q.max_price is None or v.price <= q.max_price)
            and not (q.in_stock and v.stock_status == "outofstock")
        ]
        return sorted(offers, key=lambda v: v.price)

    def matches(self, p: Product, q: ProductQuery) -> bool:
        """Whether a product (possibly on newer terms than the catalog's) meets the query's
        hard constraints; `q` as resolved by `search`."""
        return self._matches(p, q)

    def _matches(self, p: Product, q: ProductQuery) -> bool:
        if q.category and not any(self.in_category(p, c) for c in q.category.split(",")):
            return False
        if q.brand and p.brand != q.brand:
            return False
        if q.color and not self.color_matches(p, q.color):
            return False
        if q.storage_gb is not None:
            if not self.storage_offers(p, q):  # price checked on the matching variant
                return False
        else:
            if q.min_price is not None and p.price < q.min_price:
                return False
            if q.max_price is not None and p.price > q.max_price:
                return False
        if q.in_stock and not p.in_stock:
            return False
        if q.on_sale and not p.on_sale:
            return False
        return not (q.tag and q.tag not in p.fixture_tags and q.tag not in p.compat)

    def _index_text(self, p: Product) -> tuple[str, str]:
        category = self._categories.get(p.category)
        parent = self._categories.get(category.parent) if category and category.parent else None
        names = [p.name.en, p.name.ar]
        rest = [self.brand_name(p.brand), p.short.en, p.short.ar, *p.fixture_tags, *p.compat]
        for c in (category, parent):
            if c:
                rest += [c.name.en, c.name.ar]
        for slug in p.colors:
            rest += [slug, self.color_name(slug, "en"), self.color_name(slug, "ar")]
        return normalize(" ".join(names)), normalize(" ".join(rest))

    @staticmethod
    def _words(text: str) -> list[str]:
        return [w for w in normalize(text).split() if w not in _STOP]

    def _score(self, p: Product, words: list[str], min_hits: int) -> float:
        name, rest = self._text[p.id]
        hits, total = 0, 0.0
        for word in words:
            w = _strip_al(word)
            starts = re.compile(rf"(^|\s){re.escape(w)}")
            if starts.search(name):
                score = 4.0
            elif w in name:
                score = 2.0
            elif starts.search(rest):
                score = 1.5
            elif len(w) >= 3 and w in rest:
                score = 1.0
            else:
                continue
            hits += 1
            total += score
        return total + hits * 10 if hits >= min_hits and hits else 0.0


def size_gb(value: str) -> int | None:
    """A storage option's size in GB, however the catalog spells it: the fixture's "512",
    or a shop's option slug "512-gb" / "1-tb" (catalog sync). None: not a size."""
    match = re.fullmatch(r"(\d+)(?:-?(gb|tb))?", value.strip().lower())
    if not match:
        return None
    return int(match[1]) * (1024 if match[2] == "tb" else 1)


def _line_aliases(lines: list[str], name: str, model: str) -> tuple[str, ...]:
    """Other spellings of the product line its name contains, alone and inside the model.

    A brand's `lines` list each line's Latin name followed by its other spellings
    ("iphone", "ايفون", "آيفون", "ipad", ...).
    """
    groups: list[list[str]] = []
    for line in (w.strip() for w in lines):
        if re.search("[a-z]", line.lower()):
            groups.append([line])
        elif line and groups:
            groups[-1].append(line)
    aliases: list[str] = []
    for head, *spellings in groups:
        if f" {normalize(head)} " not in f" {normalize(name)} ":
            continue
        pattern = re.compile(rf"\b{re.escape(head)}\b", re.IGNORECASE)
        for spelling in spellings:
            aliases += [pattern.sub(spelling, model, count=1), spelling]
    # One per spelling as matched ("ايفون" and "آيفون" are the same word to the matcher).
    unique: dict[str, str] = {}
    for alias in aliases:
        if key := normalize(alias):
            unique.setdefault(key, alias.strip()[:200])
    return tuple(unique.values())


def _one_edit(a: str, b: str) -> bool:
    if len(a) == len(b):
        mismatches = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
        return len(mismatches) == 1 or (
            len(mismatches) == 2
            and mismatches[1] == mismatches[0] + 1
            and a[mismatches[0]] == b[mismatches[1]]
            and a[mismatches[1]] == b[mismatches[0]]
        )
    if len(b) < len(a):
        a, b = b, a
    if len(b) != len(a) + 1:
        return False
    at = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), len(a))
    return a[at:] == b[at + 1 :]
