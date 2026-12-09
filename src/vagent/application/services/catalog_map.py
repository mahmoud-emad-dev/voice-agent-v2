"""A short map of what a store sells, for the model to know before any search: the kinds of
product, what decides the choice of each, and what goes with it.

The kinds and the advice are the store's own file (catalog_map.toml in its data folder). The
counts, price ranges and brands come from the catalog in use, so they never go stale, and a
kind with no products is left out.
"""

import tomllib
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from vagent.application.services.catalog import CatalogService, ProductQuery
from vagent.domain.catalog import Product

_ALL = 10_000
_MAX_BRANDS = 4


class Kind(BaseModel):
    """One kind of product as visitors think of it: one shop category or several."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)  # category slugs, comma-separated
    ask: str | None = Field(default=None, max_length=160)  # what changes the choice
    goes_with: str | None = Field(default=None, max_length=160)


def load_kinds(path: Path) -> tuple[Kind, ...]:
    if not path.exists():
        return ()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return tuple(Kind.model_validate(entry) for entry in data["kind"])


def catalog_map(catalog: CatalogService, kinds: tuple[Kind, ...]) -> str:
    """The map as the model reads it; empty when no kind has a product."""
    held = set(catalog.category_slugs())
    rows, covered = list[str](), set[str]()
    for kind in kinds:
        slugs = [s for s in kind.category.split(",") if s in held]
        if not slugs:
            continue
        found = catalog.search(ProductQuery(category=",".join(slugs), limit=_ALL)).products
        covered |= {p.id for p in found}
        rows.append(_row(kind, slugs, found, catalog))
    if not rows:
        return ""
    rest = Counter(catalog.department(p) for p in catalog.catalog.products if p.id not in covered)
    if rest:
        names = {c.slug: c.name.en for c in catalog.catalog.categories}
        also = ", ".join(f"{names.get(s or '', s)} {n}" for s, n in rest.most_common())
        rows.append(f"- Others: {also}")
    return (
        "# What the store sells\n"
        "Each line: kind (`category` for a search): count, prices, main brands. Matters: what "
        "changes the choice, and so what is worth asking when they have not said it. With: goes "
        "with it, if they need it. Names and prices of products come only from a search.\n"
        + "\n".join(rows)
    )


def _row(kind: Kind, slugs: list[str], products: list[Product], catalog: CatalogService) -> str:
    low, high = min(p.price for p in products), max(p.price for p in products)
    price = f"{low:,.0f}" if low == high else f"{low:,.0f}-{high:,.0f}"
    names = {b.slug: b.name for b in catalog.catalog.brands}
    counted = Counter(p.brand for p in products if p.brand)
    # The largest brands, by name: the one with most products first read as the shop's favourite.
    brands = sorted(names.get(slug, slug) for slug, _ in counted.most_common(_MAX_BRANDS))
    if len(counted) > _MAX_BRANDS:
        brands.append(f"{len(counted) - _MAX_BRANDS} more")
    row = f"- {kind.name} ({', '.join(f'`{s}`' for s in slugs)}): {len(products)}, {price}"
    row += f"; {', '.join(brands)}" if brands else ""
    row += f". Matters: {kind.ask}" if kind.ask else ""
    return row + (f". With: {kind.goes_with}" if kind.goes_with else "")
