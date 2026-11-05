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

Schema 2 adds what retrieval needs: the full description, where each product's facts come
from (provenance), Arabic spellings of brand and model names (aliases: shoppers write
"سامسونج" and "ايفون" while the store writes Samsung and iPhone even in Arabic names), a
catalog version that changes whenever any product does, and the store's FAQ.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = 2
# Store tags that already name an intent a shopper says, mapped to the fixture vocabulary.
TAG_ALIASES = {"value": "budget", "flagship": "premium", "creator": "creator"}
KEEP_TAGS = {"gaming", "gift", "portable", "student", "compact", "kids", "sport", "home", "smart"}
KEY_SPECS = 3
# Arabic spellings shoppers use for brand names and for model words in product names. Hand
# written from common usage; a model word gets its aliases wherever it appears in a name.
BRAND_ALIASES = {
    "amazon": ["امازون"], "amazon-basics": ["امازون بيسكس", "امازون"], "anker": ["انكر"],
    "apple": ["ابل", "آبل"], "bose": ["بوز"], "dji": ["دي جي اي"], "google": ["جوجل", "قوقل"],
    "gopro": ["جوبرو", "قوبرو"], "jbl": ["جي بي ال"], "kobo": ["كوبو"], "logitech": ["لوجيتك"],
    "meta": ["ميتا"], "microsoft": ["مايكروسوفت"], "nintendo": ["نينتندو"],
    "nothing": ["ناثنج"], "philips-hue": ["فيليبس هيو", "فيلبس"], "fairphone": ["فيرفون"],
    "raspberry-pi": ["راسبيري باي"], "samsung": ["سامسونج", "سامسونغ"], "sonos": ["سونوس"],
    "sony": ["سوني"],
}  # fmt: skip
# Product lines that name their brand, for reading filters from a shopper's words. Kept apart
# from BRAND_ALIASES because those are part of every product's indexed text.
BRAND_LINES = {
    "amazon": ["kindle", "كيندل"],
    "apple": ["iphone", "ايفون", "ipad", "ايباد", "macbook", "ماك بوك", "ماكبوك", "airpods",
              "ايربودز", "اير بودز"],
    "google": ["pixel", "بكسل", "بيكسل", "chromecast", "كروم كاست"],
    "meta": ["quest", "كويست"],
    "microsoft": ["xbox", "اكس بوكس", "surface", "سيرفس"],
    "nintendo": ["nintendo switch", "switch lite", "switch oled", "سويتش"],
    "philips-hue": ["hue", "هيو"],
    "samsung": ["galaxy", "جالكسي", "جالاكسي", "قالكسي", "جلاكسي"],
    "sony": ["playstation", "بلايستيشن", "بلاي ستيشن", "ps5", "dualsense", "دول سنس"],
}  # fmt: skip
NAME_ALIASES = {
    "iphone": ["ايفون", "آيفون"], "ipad": ["ايباد", "آيباد"], "macbook": ["ماك بوك", "ماكبوك"],
    "airpods": ["ايربودز", "اير بودز"], "galaxy": ["جالكسي", "جالاكسي", "قالكسي"],
    "pixel": ["بكسل", "بيكسل"], "playstation": ["بلايستيشن", "بلاي ستيشن"], "xbox": ["اكس بوكس"],
    "switch": ["سويتش"], "quest": ["كويست"], "kindle": ["كيندل"], "watch": ["ساعة"],
    "surface": ["سيرفس"], "echo": ["ايكو"], "chromecast": ["كروم كاست"], "hue": ["هيو"],
    "dualsense": ["دول سنس"], "buds": ["بودز"], "pro": ["برو"], "ultra": ["الترا"],
    "max": ["ماكس"], "mini": ["ميني"],
}  # fmt: skip
# Words shoppers use for each category (EN, MSA, Gulf, Egyptian), beyond its own names. A
# word may name several categories ("سماعة" is a headphone or a speaker).
CATEGORY_ALIASES = {
    "smartphones": ["phone", "phones", "smartphone", "mobile", "cellphone", "جوال", "جوالات",
                    "موبايل", "موبايلات", "تليفون", "تلفون", "هاتف", "هواتف"],
    "tablets": ["tablet", "tablets", "ipad", "e-reader", "ereader", "تابلت",
                "ايباد", "لوحي", "قارئ"],
    "smartwatches": ["smartwatch", "watch", "watches", "ساعه", "ساعات"],
    "laptops": ["laptop", "laptops", "notebook", "لابتوب", "لاب توب", "لابتوبات", "حاسوب محمول",
                "كمبيوتر محمول"],
    "keyboards-mice": ["keyboard", "keyboards", "mouse", "mice", "كيبورد", "لوحه مفاتيح",
                       "ماوس", "فاره"],
    "hubs-docks": ["hub", "dock", "docking", "هب", "موزع", "هارد", "drive"],
    "stands-mounts": ["stand", "stands", "mount", "holder", "ستاند", "حامل", "قاعده"],
    "headphones": ["headphone", "headphones", "headset", "سماعه", "سماعات", "هيدفون", "سماعه راس",
                   "سماعات راس", "over-ear", "over ear", "on-ear", "on ear"],
    "earbuds": ["earbuds", "earphones", "earbud", "headphones", "headphone", "سماعه", "سماعات",
                "ايربودز", "سماعه اذن", "سماعات اذن", "في الاذن", "buds", "بودز", "in-ear",
                "in ear"],
    "speakers": ["speaker", "speakers", "سماعه", "سماعات", "مكبر صوت", "سبيكر"],
    "microphones": ["microphone", "mic", "mics", "مايك", "مايكروفون", "ميكروفون"],
    "smart-speakers": ["smart speaker", "smart display", "سماعه ذكيه", "شاشه ذكيه"],
    "smart-lighting": ["bulb", "bulbs", "lights", "lighting", "لمبه", "لمبات", "اضاءه"],
    "tvs-streaming": ["tv", "television", "streaming", "تلفزيون", "تلفاز", "شاشه تلفزيون"],
    "consoles": ["console", "consoles", "بلايستيشن", "اكس بوكس", "جهاز العاب", "playstation", "ps5",
                 "xbox", "nintendo switch", "switch lite", "switch oled", "سويتش"],
    "controllers": ["controller", "gamepad", "يد تحكم", "دراع", "جوستيك"],
    "vr": ["vr", "headset vr", "نظاره واقع افتراضي"],
    "cameras": ["camera", "cameras", "كاميرا", "كاميرات"],
    "drones": ["drone", "drones", "درون", "درونز", "طائره"],
    "chargers": ["charger", "chargers", "شاحن", "شواحن"],
    "power-banks": ["power bank", "powerbank", "باور بانك", "باوربانك", "شاحن متنقل"],
    "batteries": ["battery", "batteries", "بطاريه", "بطاريات", "حجارة"],
    "cables-adapters": ["cable", "cables", "adapter", "adapters", "كابل", "كيبل", "سلك", "وصله",
                        "محول"],
    "cases-sleeves": ["case", "cases", "sleeve", "cover", "bag", "جراب", "كفر", "شنطه", "حقيبه"],
}  # fmt: skip
# Well-known electronics brands this shop does not sell, with Arabic spellings: a visitor
# asking for one gets "we don't carry it", not the nearest other brand.
OTHER_BRANDS = [
    "Lenovo", "لينوفو", "Xiaomi", "شاومي", "شاومى", "Redmi", "ريدمي", "Huawei", "هواوي",
    "Honor", "هونر", "Oppo", "اوبو", "Vivo", "فيفو", "Realme", "ريلمي", "OnePlus", "ون بلس",
    "Motorola", "موتورولا", "Nokia", "نوكيا", "Dell", "ديل", "HP", "اتش بي", "Asus", "اسوس",
    "Acer", "ايسر", "MSI", "Razer", "ريزر", "LG", "ال جي", "Hisense", "هايسنس", "TCL",
    "Panasonic", "باناسونيك", "Canon", "كانون", "Nikon", "نيكون", "Fujifilm", "فوجي",
    "Garmin", "جارمن", "Fitbit", "فيتبيت", "Beats", "بيتس", "Sennheiser", "سنهايزر",
    "Marshall", "مارشال", "Belkin", "بيلكن", "Ugreen", "يوجرين", "Baseus", "باسيوس",
    "Nvidia", "انفيديا", "AMD", "Intel", "انتل", "Tecno", "تكنو", "Infinix", "انفنكس",
    "GeForce", "RTX", "Radeon", "Ryzen",
]  # fmt: skip
# Kinds of product people ask an electronics shop for that it does not sell: the answer is
# "we don't carry them", not the nearest gadget. Only words that never name a sold category.
OTHER_CATEGORIES = [
    "refrigerator", "refrigerators", "fridge", "fridges", "ثلاجه", "ثلاجات", "تلاجه", "تلاجات",
    "washing machine", "washing machines", "غساله", "غسالات",
    "air conditioner", "air conditioners", "مكيف", "مكيفات", "تكييف",
    "microwave", "ميكروويف", "مايكرويف", "oven", "فرن",
    "vacuum cleaner", "مكنسه كهربائيه", "printer", "printers", "طابعه", "طابعات",
    "graphics card", "graphics cards", "كرت شاشه", "كارت شاشه", "كروت شاشه",
    "router", "راوتر", "projector", "بروجكتور", "بروجكتر",
    "perfume", "perfumes", "عطر", "عطور", "furniture", "اثاث", "clothes", "ملابس",
]  # fmt: skip
# Per source: what the record's key and link are, and the licence of reused data and photos.
SOURCES = {
    "curated": ("wikipedia", "wiki", "CC BY-SA 4.0"),
    "amazon-berkeley-objects": ("amazon-berkeley-objects", "abo", "CC BY 4.0"),
}
ABO_INDEX = "https://amazon-berkeley-objects.s3.amazonaws.com/index.html"


def _price(variant_or_product: dict[str, Any]) -> tuple[float, float]:
    regular = variant_or_product["regular_price"]
    return (variant_or_product["sale_price"] or regular, regular)


def _spec_text(spec: dict[str, Any], labels: dict[str, Any]) -> str:
    unit = labels.get(spec["key"], {}).get("unit", {}).get("en", "")
    value = spec["value"]
    if isinstance(value, bool):
        value = "yes" if value else "no"
    return f"{value} {unit}".strip() if unit else str(value)


def _aliases(name: str) -> list[str]:
    words = name.lower().replace("(", " ").replace(")", " ").split()
    return [alias for word in words for alias in NAME_ALIASES.get(word, [])]


def _provenance(p: dict[str, Any]) -> dict[str, Any]:
    source, key, licence = SOURCES[p["source"]]
    link = p["spec_source"].get(key)
    return {
        "source": source,
        "source_id": p["source_key"],
        "source_url": link if source == "wikipedia" else ABO_INDEX,
        "licence": licence,
    }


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
        "description": p["description"],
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
        "aliases": _aliases(p["name"]["en"]),
        "provenance": _provenance(p),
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
    version = hashlib.sha256(
        json.dumps(products, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:12]
    fixture = {
        "schema": SCHEMA,
        "source": f"{catalog['store']} catalog export, schema {catalog['schema_version']}",
        "snapshot": snapshot,
        "version": version,
        "currency": catalog["currency"],
        "prices_include_vat": catalog["prices_include_vat"],
        "notice": "Demo data: real product names and specifications, demo prices and stock.",
        "categories": [
            {
                "slug": c["slug"],
                "parent": c["parent"],
                "name": c["name"],
                "aliases": CATEGORY_ALIASES.get(c["slug"], []),
            }
            for c in catalog["categories"]
        ],
        "brands": [
            {
                "slug": b["slug"],
                "name": b["name"]["en"],
                "aliases": BRAND_ALIASES.get(b["slug"], []),
                "lines": BRAND_LINES.get(b["slug"], []),
            }
            for b in catalog["brands"]
        ],
        "colors": [{"slug": c["slug"], "name": c["name"]} for c in catalog["colors"]],
        "other_brands": OTHER_BRANDS,
        "other_categories": OTHER_CATEGORIES,
        "products": products,
    }
    policies = {
        "schema": SCHEMA,
        "source": f"{catalog['store']} store texts, schema {store['schema_version']}",
        "effective": snapshot,
        "policies": [
            {"id": p["id"], "title": p["title"], "summary": p["summary"], "sections": p["sections"]}
            for p in store["policies"]
        ],
        "faq": [
            {"id": f"faq-{i:02d}", "topic": f["topic"], "q": f["q"], "a": f["a"]}
            for i, f in enumerate(store["faq"], 1)
        ],
    }
    return fixture, policies


def _dump(data: dict[str, Any], *rows: str) -> str:
    """JSON with one row per line in the `rows` lists: small diffs when one product changes."""

    def value(key: str) -> str:
        if key not in rows:
            return json.dumps(data[key], ensure_ascii=False)
        items = ",\n".join(f"  {json.dumps(r, ensure_ascii=False)}" for r in data[key])
        return f"[\n{items}\n ]"

    return "{\n" + ",\n".join(f" {json.dumps(k)}: {value(k)}" for k in data) + "\n}\n"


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
    for name, text in (
        ("catalog.json", _dump(fixture, "products")),
        ("policies.json", _dump(policies, "policies", "faq")),
    ):
        (args.out / name).write_text(text, encoding="utf-8")
    counts = f"{len(fixture['products'])} products, {len(policies['policies'])} policies"
    print(f"{counts} -> {args.out}")


if __name__ == "__main__":
    main()
