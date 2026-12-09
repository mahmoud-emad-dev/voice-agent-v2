"""The query contract and structured filters (ladder stage A).

A query keeps every form it takes, so a trace shows what each stage saw: the raw text, the
normalized lexical form, the semantic form that is embedded, the identifiers found in it,
and the filters, with where they came from.

Filters answer "what is allowed", not "what is relevant". They are evaluated on the live
catalog values at query time (price and storage on the same variant), never on index text.
They come from the model's tool arguments, or, when only text is given (evaluation, a
channel without tool arguments), from a deliberately small rule parser that extracts only
unambiguous constraints: a price bound with its number, a brand named exactly or by
one of its product lines ("Galaxy"), a color named exactly, a storage size. Anything vaguer
stays in the text for ranking.
"""

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from difflib import get_close_matches
from typing import Literal

from vagent.application.retrieval.text import (
    NormalizationProfile,
    is_identifier,
    normalize,
    tokens,
)
from vagent.application.services.catalog import CatalogService, size_gb
from vagent.domain.catalog import Product

FilterSource = Literal["none", "tool_args", "rules"]
_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[a-zA-Z]")
# A number, optionally "k"/"ألف" (thousands), and NOT followed by a unit word: "250 جرام",
# "65 واط" or "512 جيجا" are sizes, not prices.
_UNITS_AFTER_NUMBER = (
    "g|gr|gram|grams|kg|mah|w|gb|tb|mm|cm|in|hz|mp|h|hour|hours|"
    "جرام|غرام|كيلو|واط|جيجا|قيقا|جيقا|تيرا|ملي|مللي|انش|بوصه|هرتز|ساعه|ساعات|متر"
)
_UNIT_AFTER = rf"(?!\s*(?:{_UNITS_AFTER_NUMBER})\b)"
_NUMBER = r"(\d+(?:[.,]\d+)?)(?![\d.,])\s*(k|الف|آلاف|الاف)?" + _UNIT_AFTER
# Price bounds: "under 100", "تحت 4000", "أقل من ٢٠٠٠", "max 500", "over 300", "بين 100 و 200".
_MAX = re.compile(
    r"(?:under|below|less than|cheaper than|max(?:imum)?|up to|تحت|اقل من|بأقل من|باقل من|"
    r"ارخص من|مش اكتر من|ما يزيد عن|لحد|في حدود|بحدود)\s*" + _NUMBER
)
_MIN = re.compile(r"(?:over|above|more than|at least|فوق|اكثر من|اعلي من)\s*" + _NUMBER)
_BETWEEN = re.compile(
    r"(?:between|from|بين|من)\s*" + _NUMBER + r"\s*(?:and|to|و|الي|ل|-)\s*" + _NUMBER
)
_STORAGE = re.compile(r"\b(64|128|256|512|1024|1|2)\s*(gb|tb)\b")
# "بسعة 512" / "storage 256": a storage size named by the word, without a unit.
_CAPACITY = re.compile(r"(?:سعه|capacity|storage)\s*(64|128|256|512|1024)\b" + _UNIT_AFTER)
# Words that make the request about an accessory FOR a device: then the device's category and
# brand describe compatibility, not the product wanted ("Switch accessories", "جراب ايفون").
_ACCESSORY_CUES = {
    "accessories", "accessory", "for", "case", "cover", "charger", "cable", "stand",
    "اكسسوارات", "اكسسوار", "ل", "لل", "جراب", "كفر", "شاحن", "كابل", "حامل",
}  # fmt: skip
# "for" alone is a cue only when a device or brand follows it ("something for my laptop"),
# not for a use ("a laptop for study", "جوال للتصوير").
_BARE_FOR = {"for", "ل", "لل"}
_ACCESSORY_CATEGORIES = {
    "chargers", "power-banks", "batteries", "cables-adapters", "cases-sleeves",
    "stands-mounts", "hubs-docks", "gaming-accessories", "camera-accessories",
    "audio-accessories", "controllers",
}  # fmt: skip
# The store files cases and docks for a console under gaming accessories, not with laptop
# sleeves and USB hubs.
_FOR_CONSOLES = {"cases-sleeves": "gaming-accessories", "hubs-docks": "gaming-accessories"}


@dataclass(frozen=True)
class ProductFilters:
    """Hard constraints. Empty tuples / None mean "not constrained"."""

    brands: tuple[str, ...] = ()  # slugs
    categories: tuple[str, ...] = ()  # slugs; a parent includes its subcategories
    color: str | None = None  # slug or colour family word
    min_price: float | None = None
    max_price: float | None = None
    storage: str | None = None  # variant option value, e.g. "512"
    in_stock: bool | None = None
    # A brand the visitor named that the shop does not sell: retrieval says so instead of
    # offering the nearest other brand.
    unsold_brand: str | None = None
    unsold_category: str | None = None  # the same for a kind of product
    source: FilterSource = "none"

    def is_empty(self) -> bool:
        return self == ProductFilters(source=self.source)

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {}
        if self.brands:
            out["brand"] = list(self.brands)
        if self.categories:
            out["category"] = list(self.categories)
        for key, value in (
            ("color", self.color),
            ("price_min", self.min_price),
            ("price_max", self.max_price),
            ("in_stock", self.in_stock),
        ):
            if value is not None:
                out[key] = value
        if self.storage:
            out["options"] = {"storage": self.storage}
        if self.unsold_brand:
            out["unsold_brand"] = self.unsold_brand
        if self.unsold_category:
            out["unsold_category"] = self.unsold_category
        return out


@dataclass(frozen=True)
class RetrievalQuery:
    raw: str
    lexical: str  # normalized text the lexical leg sees
    semantic: str  # text the dense leg embeds (raw, trimmed; any task prefix is the adapter's)
    identifiers: tuple[str, ...]  # model numbers, sizes, SKUs found in the raw text
    lang: Literal["ar", "en", "mixed"]
    normalization: str  # profile name
    filters: ProductFilters = field(default_factory=ProductFilters)


def detect_lang(text: str) -> Literal["ar", "en", "mixed"]:
    arabic, latin = len(_ARABIC.findall(text)), len(_LATIN.findall(text))
    if arabic and latin:
        return (
            "mixed"
            if min(arabic, latin) / max(arabic, latin) > 0.15
            else ("ar" if arabic > latin else "en")
        )
    return "ar" if arabic else "en"


def parse_query(
    raw: str,
    profile: NormalizationProfile,
    filters: ProductFilters | None = None,
) -> RetrievalQuery:
    text = raw.strip()
    return RetrievalQuery(
        raw=raw,
        lexical=" ".join(tokens(text, profile)),
        semantic=text,
        identifiers=tuple(t for t in dict.fromkeys(tokens(text, profile)) if is_identifier(t)),
        lang=detect_lang(text),
        normalization=profile.name,
        filters=filters or ProductFilters(),
    )


def _amount(number: str, thousands: str | None) -> float:
    value = float(number.replace(",", ""))
    return value * 1000 if thousands else value


def _names_after(cue: str, text: str, catalog: CatalogService) -> bool:
    """Whether a category or brand is named after the word `cue` in the (normalized) text."""
    m = re.search(rf"(?:^|\s){cue}\s(.+)$", text)
    if not m:
        return False
    tail = m[1]
    words = set(re.findall(r"\w+(?:-\w+)*", tail))
    if _categories_named(tail, words, catalog):
        return True
    return any(
        _phrase_in(normalize(n), tail, words)
        for b in catalog.catalog.brands
        for n in (b.name, *b.aliases, *b.lines)
    )


def extract_filters(raw: str, catalog: CatalogService) -> ProductFilters:
    """The unambiguous constraints in a visitor's text (rule mode)."""
    text = normalize(raw)
    words = set(re.findall(r"\w+(?:-\w+)*", text))
    found = ProductFilters(source="rules")
    # "من"/"from" also opens a bound ("اقل من 4000 و 2 سنه ضمان"): a range counts only when
    # it is one (low <= high); otherwise the bounds are read on their own.
    m = _BETWEEN.search(text)
    if m and (low := _amount(m[1], m[2])) <= (high := _amount(m[3], m[4])):
        found = replace(found, min_price=low, max_price=high)
    else:
        if m := _MAX.search(text):
            found = replace(found, max_price=_amount(m[1], m[2]))
        if m := _MIN.search(text):
            found = replace(found, min_price=_amount(m[1], m[2]))
    brands = [
        b.slug
        for b in catalog.catalog.brands
        if any(_phrase_in(normalize(n), text, words) for n in (b.name, *b.aliases, *b.lines))
    ]
    # "Amazon" also names "Amazon Basics": keep the longer match only.
    if "amazon-basics" in brands and "amazon" in brands and "basics" in words:
        brands.remove("amazon")
    categories = _categories_named(text, words, catalog)
    accessory = (
        bool(words & (_ACCESSORY_CUES - _BARE_FOR))
        or any(_names_after(cue, text, catalog) for cue in words & _BARE_FOR)
        or any(c in _ACCESSORY_CATEGORIES for c in categories)
    )
    if accessory:
        # The device describes what the accessory is for, not what is wanted.
        devices = [c for c in categories if c not in _ACCESSORY_CATEGORIES]
        categories = [c for c in categories if c in _ACCESSORY_CATEGORIES]
        if "consoles" in devices:
            categories = [_FOR_CONSOLES.get(c, c) for c in categories] or ["gaming-accessories"]
            categories = list(dict.fromkeys(categories))
        # A brand that makes the accessory is the one wanted ("Anker charger"); a device's
        # brand only says what it is for ("Samsung case").
        kinds = set(categories) or _ACCESSORY_CATEGORIES
        brands = [
            b
            for b in brands
            if any(
                p.brand == b and not kinds.isdisjoint((p.category, *p.categories))
                for p in catalog.catalog.products
            )
        ]
    found = replace(found, brands=tuple(brands), categories=tuple(categories))
    if not brands:
        unsold = next(
            (n for n in catalog.catalog.other_brands if _phrase_in(normalize(n), text, words)),
            None,
        )
        found = replace(found, unsold_brand=unsold)
    if not categories:
        unsold = next(
            (n for n in catalog.catalog.other_categories if _phrase_in(normalize(n), text, words)),
            None,
        )
        found = replace(found, unsold_category=unsold)
    for color in catalog.catalog.colors:
        if any(_phrase_in(normalize(n), text, words) for n in (color.name.en, color.name.ar)):
            found = replace(found, color=color.slug)
            break
    if m := _STORAGE.search(" ".join(tokens(raw))):
        size = int(m[1]) * (1024 if m[2] == "tb" else 1)
        found = replace(found, storage=str(size))
    elif m := _CAPACITY.search(text):
        found = replace(found, storage=m[1])
    return found


def _categories_named(text: str, words: set[str], catalog: CatalogService) -> list[str]:
    """The leaf categories the text names (parent names are too broad to filter on). A word
    several categories share ("سماعه": headphones, earbuds, speakers) counts only when no
    category is named by a word of its own ("سماعه راس" is headphones only)."""
    names = {
        c.slug: {normalize(n) for n in (c.name.en, c.name.ar, *c.aliases)}
        for c in catalog.catalog.categories
        if c.parent
    }
    owners = Counter(n for ns in names.values() for n in ns)
    named = {slug: {n for n in ns if _phrase_in(n, text, words)} for slug, ns in names.items()}
    named = {slug: ns for slug, ns in named.items() if ns}
    specific = [slug for slug, ns in named.items() if any(owners[n] == 1 for n in ns)]
    return specific or list(named)


def _phrase_in(name: str, text: str, words: set[str]) -> bool:
    """A whole word or phrase of the text, also with the Arabic article or "و/ب/ل" before it."""
    if " " in name:
        return f" {name} " in f" {text} "
    return name in words or any(f"{p}{name}" in words for p in ("ال", "و", "ب", "ل", "وال", "بال"))


# A family followed by a model code ("EOS R1"), or a designation explicitly called
# "Model N". Bare numbers, specs and arbitrary out-of-vocabulary words are not evidence.
_MODEL_PAIR = re.compile(r"\b(\w+)\s+(([a-z]+)-?\d[a-z0-9]*(?:-[a-z0-9]+)*\+?)(?![\w+-])")
_NAMED_MODEL = re.compile(r"\bmodel\s+(\d+[a-z]?)\b")
_MODEL_DIGITS = re.compile(r"\d+")


def _product_names(catalog: CatalogService) -> list[str]:
    return [
        normalize(name)
        for p in catalog.catalog.products
        for name in (p.name.en, p.name.ar, *p.aliases)
    ]


def _brand_names(catalog: CatalogService) -> list[str]:
    return [
        normalize(name)
        for b in catalog.catalog.brands
        for name in (b.slug, b.name, *b.aliases, *b.lines)
    ]


def missing_brand(brand: str, catalog: CatalogService) -> bool:
    """An unresolved explicit brand, not a catalog name, alias or a plausible typo."""
    name = normalize(brand)
    if not name or get_close_matches(name, _brand_names(catalog), n=1, cutoff=0.8):
        return False
    return not any(_phrase_in(name, title, set(tokens(title))) for title in _product_names(catalog))


def missing_product_terms(raw: str, catalog: CatalogService) -> list[str]:
    """Conservative catalog evidence for the tool response; never used to filter or rank."""
    text = normalize(raw)
    words = set(re.findall(r"\w+(?:-\w+)*", text))
    if words & (_ACCESSORY_CUES - _BARE_FOR):
        return []  # the named device may only be a compatibility requirement
    brands = [
        brand for brand in catalog.catalog.other_brands if _phrase_in(normalize(brand), text, words)
    ]
    models = _MODEL_PAIR.findall(text)
    explicit = _NAMED_MODEL.findall(text)
    if not (brands or models or explicit):
        return catalog.unsold_codes(raw)  # a model as spoken: "اس ثلاثة وعشرين"
    names = _product_names(catalog)
    category_names = [
        name
        for c in catalog.catalog.categories
        for name in (c.slug, c.name.en, c.name.ar, *c.aliases)
    ]
    vocab = {t for name in [*names, *_brand_names(catalog), *category_names] for t in tokens(name)}
    for p in catalog.catalog.products:
        vocab.update(tokens(p.id))
        for v in p.variants:
            vocab.update(tokens(v.sku))
    missing = [brand for brand in brands if missing_brand(brand, catalog)]
    known_models = {number for name in names for number in _NAMED_MODEL.findall(name)}
    missing.extend(f"model {number}" for number in explicit if number not in known_models)
    known_pairs = {pair for name in names for pair in _MODEL_PAIR.findall(name)}
    for family, code, prefix in models:
        if code in vocab:
            continue
        peers = [c for f, c, p in known_pairs if f == family and p == prefix]
        # A misspelled code with the same digits remains a possible catalog match.
        digits = _MODEL_DIGITS.findall(code)
        if peers and not any(_MODEL_DIGITS.findall(c) == digits for c in peers):
            missing.append(code)
    return list(dict.fromkeys(missing)) or catalog.unsold_codes(raw)


def allowed(product: Product, filters: ProductFilters, catalog: CatalogService) -> bool:
    """Whether a product satisfies the filters, on live values; price and storage are checked
    on the same variant (a 512 GB variant that itself costs under the bound)."""
    if filters.brands and product.brand not in filters.brands:
        return False
    if filters.categories and not any(catalog.in_category(product, c) for c in filters.categories):
        return False
    if filters.color and not catalog.color_matches(product, filters.color):
        return False
    if filters.in_stock and not product.in_stock:
        return False
    wanted = size_gb(filters.storage) if filters.storage else None
    if wanted and catalog.one_price_storage(product, wanted):
        wanted = None  # a published size of a product sold at one price
    offers = [(v.price, v.options, v.stock_status) for v in product.variants] or [
        (product.price, {}, product.stock_status)
    ]
    for price, options, stock in offers:
        if filters.min_price is not None and price < filters.min_price:
            continue
        if filters.max_price is not None and price > filters.max_price:
            continue
        # By size, however the catalog spells it ("512" in a fixture, "512-gb" from a shop).
        if wanted and size_gb(options.get("storage", "")) != wanted:
            continue
        if filters.in_stock and stock == "outofstock":
            continue
        return True
    return False
