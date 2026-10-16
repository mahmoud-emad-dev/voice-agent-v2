"""Build the demo catalog fixture from a storefront's catalog export.

    python scripts/build_fixture.py <catalog.json> <store.json> <out-dir>

The storefront's `catalog.json` (schema 1) stays the source of truth; the fixture is a dated
snapshot of the fields the agent's services need: identity, names, brand, category, prices
(SAR, demo), options and variants, availability, a few key specs, tags and one image path
relative to the storefront. Long descriptions, reviews and photos are left out. Re-run it
when the store's catalogue changes.

`fixture_tags` are curated fixture metadata for intent words ("budget", "premium",
"gaming"...): the store's own tags plus a price band within the product's category. They let
B3 test intent mapping without semantic retrieval and are not a retrieval system.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = 1
# Store tags that already name an intent a shopper says, mapped to the fixture vocabulary.
TAG_ALIASES = {"value": "budget", "flagship": "premium", "creator": "creator"}
KEEP_TAGS = {"gaming", "gift", "portable", "student", "compact", "kids", "sport", "home", "smart"}
KEY_SPECS = 3


def _price(variant_or_product: dict[str, Any]) -> tuple[float, float]:
    regular = variant_or_product["regular_price"]
    return (variant_or_product["sale_price"] or regular, regular)


def _spec_text(spec: dict[str, Any], labels: dict[str, Any]) -> str:
    unit = labels.get(spec["key"], {}).get("unit", {}).get("en", "")
    value = spec["value"]
    if isinstance(value, bool):
        value = "yes" if value else "no"
    return f"{value} {unit}".strip() if unit else str(value)


def _product(p: dict[str, Any], labels: dict[str, Any]) -> dict[str, Any]:
    variants = [
        {
            "sku": v["sku"],
            "options": v["attributes"],
            "price": _price(v)[0],
            "regular_price": v["regular_price"],
            "stock_status": v["stock_status"],
            "stock_quantity": v["stock_quantity"],
        }
        for v in p["variations"]
    ]
    prices = [_price(v) for v in p["variations"]] or [_price(p)]
    options = {a["name"]: [str(o) for o in a["options"]] for a in p["attributes"]}
    colors = options.get("color") or ([p["color"]] if p["color"] else [])
    tags = {TAG_ALIASES.get(t, t) for t in p["tags"] if t in TAG_ALIASES or t in KEEP_TAGS}
    return {
        "id": p["sku"],
        "slug": p["slug"],
        "name": p["name"],
        "brand": p["brand"],
        "category": p["category"],
        "price": min(x[0] for x in prices),
        "price_max": max(x[0] for x in prices),
        "regular_price": min(x[1] for x in prices),
        "stock_status": p["stock_status"],
        "stock_quantity": p["stock_quantity"],
        "colors": colors,
        "options": options,
        "variants": variants,
        "short": p["short_description"],
        "features": [f["en"] for f in p["features"]][:5],
        "key_specs": [_spec_text(s, labels) for s in p["specs"][:KEY_SPECS]],
        "specs": {s["key"]: _spec_text(s, labels) for s in p["specs"]},
        "compat": p["compatibility"],
        "fixture_tags": sorted(tags),
        "rating": p["rating"]["average"],
        "rating_count": p["rating"]["count"],
        "rank": p["showcase_rank"],
        "featured": p["featured"],
        "date": p["date_created"],
        "warranty_months": p["warranty_months"],
        "shipping_class": p["shipping_class"],
        "image": p["images"][0]["src"] if p["images"] else None,
    }


def _price_bands(products: list[dict[str, Any]]) -> None:
    """Tag the cheapest third of each category 'budget' and the dearest third 'premium'."""
    by_category: dict[str, list[dict[str, Any]]] = {}
    for p in products:
        by_category.setdefault(p["category"], []).append(p)
    for group in by_category.values():
        if len(group) < 3:
            continue
        ordered = sorted(group, key=lambda p: p["price"])
        third = len(ordered) // 3
        for p in ordered[:third]:
            p["fixture_tags"] = sorted({*p["fixture_tags"], "budget"})
        for p in ordered[-third:]:
            p["fixture_tags"] = sorted({*p["fixture_tags"], "premium"})


def build(
    catalog: dict[str, Any], store: dict[str, Any], snapshot: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    labels = catalog["spec_labels"]
    products = [_product(p, labels) for p in catalog["products"]]
    _price_bands(products)
    fixture = {
        "schema": SCHEMA,
        "snapshot": snapshot,
        "currency": catalog["currency"],
        "prices_include_vat": catalog["prices_include_vat"],
        "notice": "Demo data: real product names and specifications, demo prices and stock.",
        "categories": [
            {"slug": c["slug"], "parent": c["parent"], "name": c["name"]}
            for c in catalog["categories"]
        ],
        "brands": [{"slug": b["slug"], "name": b["name"]["en"]} for b in catalog["brands"]],
        "colors": [{"slug": c["slug"], "name": c["name"]} for c in catalog["colors"]],
        "products": products,
    }
    policies = {
        "schema": SCHEMA,
        "policies": [
            {"id": p["id"], "title": p["title"], "summary": p["summary"], "sections": p["sections"]}
            for p in store["policies"]
        ],
    }
    return fixture, policies


def _dump(data: dict[str, Any], rows: str) -> str:
    """JSON with one row per line: small diffs when the store changes one product."""
    head = {k: v for k, v in data.items() if k != rows}
    lines = [f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}," for k, v in head.items()]
    items = ",\n".join(f"  {json.dumps(r, ensure_ascii=False)}" for r in data[rows])
    return "{\n" + "\n".join(lines) + f"\n {json.dumps(rows)}: [\n{items}\n ]\n}}\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("catalog", type=Path)
    parser.add_argument("store", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--snapshot", help="date of the store export (default: today)")
    args = parser.parse_args()
    fixture, policies = build(
        json.loads(args.catalog.read_text(encoding="utf-8")),
        json.loads(args.store.read_text(encoding="utf-8")),
        args.snapshot or datetime.now(UTC).date().isoformat(),
    )
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data, rows in (
        ("catalog.json", fixture, "products"),
        ("policies.json", policies, "policies"),
    ):
        (args.out / name).write_text(_dump(data, rows), encoding="utf-8")
    counts = f"{len(fixture['products'])} products, {len(policies['policies'])} policies"
    print(f"{counts} -> {args.out}")


if __name__ == "__main__":
    main()
