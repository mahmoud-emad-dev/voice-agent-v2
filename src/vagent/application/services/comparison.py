"""Resolve the chosen SKUs against catalog, live offers and the shop's published JSON."""

import asyncio
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from vagent.application import live
from vagent.application.ports import CommercePort, StorefrontDataPort
from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.domain.comparison import MAX_CRITERIA, Comparison, ComparisonProduct, ComparisonRow
from vagent.domain.comparison import Presentation as Presentation
from vagent.domain.facts import ProductFact
from vagent.domain.reviews import ReviewPair

_ALIASES = {
    "anc": "noise_cancellation",
    "active_noise_cancellation": "noise_cancellation",
    "noise_canceling": "noise_cancellation",
    "battery": "battery_life",
    "battery_h": "battery_life",
    "connection": "connectivity",
}
_UNIT = re.compile(
    r"(?<=\d)\s*(hours?|hrs?|h|kilograms?|kg|grams?|g|milliseconds?|ms|millimeters?|mm)\b",
    re.I,
)
_UNIT_NAMES = {
    "hour": "h", "hr": "h", "kilogram": "kg", "gram": "g", "millisecond": "ms",
    "millimeter": "mm",
}  # fmt: skip


def criterion_key(value: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:64]
    return _ALIASES.get(key, key)


def _value(text: str) -> str | None:
    cleaned = " ".join(unicodedata.normalize("NFKC", text).split())
    if cleaned.casefold() in {"", "-", "—", "n/a", "unknown", "not specified"}:
        return None

    def unit(match: re.Match[str]) -> str:
        raw = match[1].lower()
        return " " + _UNIT_NAMES.get(raw, _UNIT_NAMES.get(raw.removesuffix("s"), raw))

    return _UNIT.sub(unit, cleaned)


@dataclass(frozen=True)
class Spec:
    label: str
    label_ar: str | None
    value: str | None


def _specs(raw: Any, catalog_specs: dict[str, str], lang: str = "en") -> dict[str, Spec]:
    result = {
        key: Spec(label, None, _value(value))
        for label, value in catalog_specs.items()
        if (key := criterion_key(label))
    }
    if isinstance(raw, dict) and isinstance(raw.get("specs"), list):
        for row in raw["specs"]:
            if (
                isinstance(row, list)
                and len(row) >= 3
                and all(isinstance(s, str) for s in row[:3])
                and (key := criterion_key(row[0]))
                # rows are [label_en, label_ar, value_en, value_ar?]: the visitor's language
                and (value := _value(_localized(row, lang))) is not None
            ):
                result.setdefault(key, Spec(row[0], row[1], value))
    return result


def _stated(facts: list[ProductFact], lang: str) -> Spec:
    if len({f.field for f in facts}) == 1:
        fact = facts[0]
        return Spec(fact.label.en, fact.label.ar, _value(fact.text.get(lang)))
    parts = [f"{f.label.get(lang)}: {f.text.get(lang)}" for f in facts]
    return Spec("Notes", "النوتات", _value("; ".join(parts)))


def _localized(row: list[Any], lang: str) -> str:
    if lang == "ar" and len(row) > 3 and isinstance(row[3], str) and row[3].strip():
        return row[3]
    return str(row[2])


def _review_specs(review: tuple[ReviewPair, bool] | None, lang: str) -> dict[str, list[Spec]]:
    """Each reviewed criterion as one Spec per product, in the comparison's order."""
    if review is None:
        return {}
    pair, reversed_ = review
    found = {}
    for c in pair.criteria:
        values = [Spec(c.label.en, c.label.ar, _value(v.get(lang))) for v in c.values]
        found[criterion_key(c.key)] = values[::-1] if reversed_ else values
    return found


def _article(index: Any, ids: list[str]) -> str | None:
    if not isinstance(index, list) or len(ids) != 2:
        return None
    for row in index:
        if not isinstance(row, dict):
            continue
        skus, slug = row.get("skus"), row.get("slug")
        if (
            skus in (ids, ids[::-1])
            and isinstance(slug, str)
            and re.fullmatch(r"[a-z0-9-]{1,120}", slug)
        ):
            return f"#vs/{slug}"
    return None


async def resolve_comparison(
    catalog: CatalogService,
    ids: list[str],
    criteria: list[str],
    presentation: Presentation,
    *,
    comparison_id: str,
    lang: str,
    commerce: CommercePort | None,
    storefront: StorefrontDataPort | None,
    review: tuple[ReviewPair, bool] | None = None,
) -> Comparison:
    products = [catalog.get(pid) for pid in ids]
    ids = [p.id for p in products]
    if not 2 <= len(set(ids)) == len(ids) <= 4:
        raise CatalogError("unknown_product", "compare two to four distinct product SKUs")
    verified = None
    native: list[Any] = [None] * (1 + len(ids))

    async def storefront_data() -> list[Any]:
        if storefront is None:
            return native
        paths = ["vs/index.json", *(f"p/{pid}.json" for pid in ids)]
        return list(await asyncio.gather(*map(storefront.json, paths)))

    if commerce is None:
        native = await storefront_data()
    else:
        checked, native = await asyncio.gather(live.check(commerce, products), storefront_data())
        if checked.gone:
            raise CatalogError("no_longer_sold", "Shop no longer sells " + ", ".join(checked.gone))
        products, verified = checked.products, checked.verified

    specs = [_specs(raw, p.specs, lang) for raw, p in zip(native[1:], products, strict=True)]
    cards = [
        ComparisonProduct(
            product_id=p.id,
            name=p.name.get(lang),
            price=p.price if verified is not False else None,
            stock_status=p.stock_status if verified is not False else None,
            currency=catalog.catalog.currency,
            image=p.image,
        )
        for p in products
    ]
    reviewed = _review_specs(review, lang)
    ordered = list(dict.fromkeys(filter(None, map(criterion_key, criteria))))
    if presentation == "full":
        ordered = list(
            dict.fromkeys([*ordered, "price", "availability", *(k for s in specs for k in s)])
        )
    # A criterion no product page states (comfort, fit) takes the attributed review finding:
    # its label says it is a reviewer's, so it is never shown as a specification.
    for criterion, found in reviewed.items():
        if criterion in ordered and all(s.get(criterion) is None for s in specs):
            for spec, entry in zip(specs, found, strict=True):
                spec[criterion] = entry
    # What the product details already state answers the criterion under any of its names:
    # "main_camera" is the Camera row, and a perfume's "notes" are its three note rows.
    for criterion in ordered:
        for spec, product in zip(specs, products, strict=True):
            if criterion in spec or criterion in ("price", "availability"):
                continue
            if stated := catalog.facts.get(product.id, criterion):
                spec[criterion] = _stated(stated, lang)
    if not ordered:
        ordered = ["price", "availability"]
    ordered = ordered[:MAX_CRITERIA]
    rows = []
    for criterion in ordered:
        entries = [s.get(criterion) for s in specs]
        label = next((e for e in entries if e is not None), None)
        values: list[str | None]
        if criterion == "price":
            values = [None if p.price is None else f"{p.price:,g} {p.currency}" for p in cards]
        elif criterion == "availability":
            values = [p.stock_status for p in cards]
        else:
            values = [e.value if e else None for e in entries]
        rows.append(
            ComparisonRow(
                criterion=criterion,
                label=label.label if label else None,
                label_ar=label.label_ar if label else None,
                values=values,
            )
        )
    return Comparison(
        comparison_id=comparison_id,
        product_ids=ids,
        criteria=ordered,
        presentation=presentation,
        products=cards,
        rows=rows,
        article_url=_article(native[0], ids),
        native_url="#compare/" + ",".join(ids) if storefront and len(ids) <= 3 else None,
        terms_verified=verified,
    )
