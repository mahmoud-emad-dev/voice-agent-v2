"""One normalized answer to "what is known about this product": for ranking
and comparison alike.

Published specification rows name the same thing in many ways ("Refresh", "Max refresh",
"120Hz" inside the display row) and their units differ. Here each row becomes a field with a
number in one unit where it has one. Nothing is inferred: a row that cannot be read as a
number keeps its text, and a field with no row stays unknown.
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any, Literal

from vagent.domain.catalog import Localized, Product
from vagent.domain.facts import FactBook, ProductFact, ProductFacts

FactState = Literal["known", "unknown", "not_applicable"]

# Published label -> field. Labels not listed keep their own name as the field.
_FIELDS = {
    "battery_life": (
        "battery life", "runtime", "battery up to", "typical use up to", "smartwatch up to",
        "music up to", "anc on up to", "anc on", "aac with anc up to", "always on up to",
        "gps only up to", "anc off", "minimum per bud",
    ),
    "battery_life_with_case": ("with case up to", "with case anc on", "minimum case"),
    "battery_capacity": ("battery", "battery typical", "battery equivalent", "cell per earbud"),
    "charging": ("charging", "charging up to"),
    "camera": ("camera", "main", "rear"),
    "camera_ultrawide": ("ultrawide",),
    "camera_telephoto": ("telephoto",),
    "camera_front": ("front",),
    "noise_cancellation": ("anc",),
    "refresh_rate": ("refresh rate", "refresh", "max refresh", "panel rate"),
    "display": ("display", "screen", "inner display"),
    "screen_size": ("diagonal",),
    "chip": ("chip", "processor", "chipset"),
    "ram": ("ram", "memory", "unified memory"),
    "storage": ("storage", "ssd"),
    "graphics": ("graphics",),
    "weight": ("weight", "one earbud", "without strap", "earbud"),
    "water_resistance": ("water resistance", "water rating", "earbud protection"),
    "power_output": ("output", "max output", "maximum"),
    "microphone": ("microphone", "calls"),
    "lens_mount": ("mount", "lens mount"),
    "notes_top": ("top notes",),
    "notes_heart": ("heart notes", "middle notes"),
    "notes_base": ("base notes",),
    "volume": ("volume",),
}  # fmt: skip
_FIELD_OF = {label: field for field, labels in _FIELDS.items() for label in labels}
# What a request calls a field -> the fields that answer it, first known wins.
_ASKED = {
    "main_camera": ("camera",), "camera_system": ("camera",), "cameras": ("camera",),
    "camera_quality": ("camera",), "rear_camera": ("camera",), "photo": ("camera",),
    "telephoto": ("camera_telephoto", "camera"), "telephoto_lens": ("camera_telephoto", "camera"),
    "zoom": ("camera_telephoto", "camera"), "ultrawide": ("camera_ultrawide", "camera"),
    "ultra_wide": ("camera_ultrawide", "camera"),
    "ultra_wide_lens": ("camera_ultrawide", "camera"),
    "selfie_camera": ("camera_front",), "front_camera": ("camera_front",),
    "anc": ("noise_cancellation",), "active_noise_cancellation": ("noise_cancellation",),
    "noise_canceling": ("noise_cancellation",), "noise_cancelling": ("noise_cancellation",),
    "battery": ("battery_life", "battery_capacity"), "battery_h": ("battery_life",),
    "battery_life": ("battery_life", "battery_capacity"),
    "connection": ("connectivity", "connection", "bluetooth"),
    "connectivity": ("connectivity", "connection", "bluetooth"),
    "performance": ("chip",), "processor": ("chip",), "cpu": ("chip",), "gpu": ("graphics",),
    "memory": ("ram",), "screen": ("display", "size", "screen_size"), "display_size": ("display",),
    "waterproof": ("water_resistance",), "waterproofing": ("water_resistance",),
    "power": ("power_output", "power"), "wattage": ("power_output", "charging"),
    "fast_charging": ("charging",), "size": ("size", "volume", "screen_size"),
    "notes": ("notes_top", "notes_heart", "notes_base"),
    "scent_notes": ("notes_top", "notes_heart", "notes_base"),
    "fragrance_notes": ("notes_top", "notes_heart", "notes_base"),
    "scent_family": ("fragrance_family",), "family": ("fragrance_family",),
    "scent": ("fragrance_family", "notes_base"), "middle_notes": ("notes_heart",),
    "top_notes": ("notes_top",), "heart_notes": ("notes_heart",), "base_notes": ("notes_base",),
}  # fmt: skip

_NUMBER = r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*"
# Each field's number: the pattern, its unit and the factor to it, tried in order.
_UNITS: dict[str, tuple[tuple[str, str, float], ...]] = {
    "battery_life": (
        (r"(?:h|hours?|hrs?)\b", "h", 1),
        (r"days?\b", "h", 24),
        (r"min\b", "h", 1 / 60),
    ),
    "battery_capacity": ((r"mAh", "mAh", 1), (r"Wh\b", "Wh", 1)),
    "charging": ((r"W\b", "W", 1),),
    "power_output": ((r"W\b", "W", 1),),
    "camera": ((r"MP", "MP", 1),),
    "refresh_rate": ((r"Hz", "Hz", 1),),
    "screen_size": ((r"(?:in\b|-?inch|\")", "in", 1),),
    "display": ((r"(?:in\b|-?inch|\")", "in", 1),),
    "ram": ((r"GB", "GB", 1),),
    "storage": ((r"TB", "GB", 1024), (r"GB", "GB", 1)),
    "weight": ((r"kg\b", "g", 1000), (r"g\b", "g", 1)),
    "size": ((r"(?:ml|مل)", "ml", 1), (r"(?:in\b|-?inch|\")", "in", 1)),
    "volume": ((r"ml", "ml", 1),),
}  # fmt: skip
for _field, _like in (
    ("battery_life_with_case", "battery_life"), ("camera_ultrawide", "camera"),
    ("camera_telephoto", "camera"), ("camera_front", "camera"),
):  # fmt: skip
    _UNITS[_field] = _UNITS[_like]
_UP_TO = {"ram", "storage", "charging", "power_output"}  # several configurations: the largest

# The shop's own descriptions state a fragrance's notes under fixed headings, in either language.
_NOTE_HEADS = {
    "notes_top": r"(?:top notes?|المقدمة|مقدمة العطر|القمة العطرية|النوتات العليا)",
    "notes_heart": r"(?:middle notes?|heart notes?|قلب العطر|القلب العطري|النوتات الوسطى)",
    "notes_base": r"(?:base notes?|قاعدة العطر|القاعدة العطرية|النوتات الأساسية)",
}
_ANY_HEAD = "|".join(_NOTE_HEADS.values())
_NOTE_LABELS = {
    "notes_top": Localized(en="Top notes", ar="المقدمة"),
    "notes_heart": Localized(en="Heart notes", ar="القلب"),
    "notes_base": Localized(en="Base notes", ar="القاعدة"),
}
_MAX_NOTES = 90  # longer is prose about the scent, not its notes


@lru_cache(maxsize=2048)
def field_name(label: str) -> str:
    """The field a published label or a requested criterion names."""
    known = _FIELD_OF.get(label.strip().lower())
    return known or re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:64]


@lru_cache(maxsize=2048)
def _fields(asked: str) -> tuple[str, ...]:
    """The fields that answer a criterion, first known wins; the notes answer together."""
    key = re.sub(r"[^a-z0-9]+", "_", asked.lower()).strip("_")
    return _ASKED.get(key) or (field_name(asked),)


def read_page(raw: Mapping[str, Any]) -> ProductFacts | None:
    """The facts of one published product file (specs `[label_en, label_ar, value_en,
    value_ar]`); None when it states none."""
    facts = []
    for row in raw.get("specs") or []:
        if not (isinstance(row, list) and len(row) >= 3 and all(isinstance(c, str) for c in row)):
            continue
        en, ar, value = (cell.strip() for cell in row[:3])
        value_ar = row[3].strip() if len(row) > 3 else ""
        if en and value:
            facts += _read(Localized(en=en, ar=ar or en), Localized(en=value, ar=value_ar or value))
    if not facts:
        return None
    source = raw.get("spec_source") or (raw.get("source") or {}).get("en")
    suits = raw.get("for")
    return ProductFacts(
        source="manufacturer",
        source_url=source if isinstance(source, str) and source.startswith("https://") else None,
        content_hash=_digest([f.model_dump() for f in facts]),
        suits=Localized(en=suits[0], ar=suits[1])
        if isinstance(suits, list) and len(suits) == 2 and all(suits)
        else None,
        facts=facts,
    )


def read_record(product: Product) -> list[ProductFact]:
    """What the shop's own record states in a fixed form: a volume in the name ("100 ml"),
    its size options, and fragrance notes under their headings in the description."""
    text = " ".join(product.description.en.split())
    found = []
    if size := re.search(
        r"(\d+(?:\.\d+)?)\s*(?:ml|مل)(?!\w)", f"{product.name.en} {product.name.ar}", re.I
    ):
        ml = float(size[1])
        volume = Localized(en=f"{ml:g} ml", ar=f"{ml:g} مل")
        label = Localized(en="Volume", ar="الحجم")
        found.append(ProductFact(field="volume", label=label, text=volume, number=ml, unit="ml"))
    if sizes := product.options.get("size"):
        value = ", ".join(size.replace("-", " ") for size in sizes)
        label = Localized(en="Sizes", ar="الأحجام")
        found.append(ProductFact(field="size", label=label, text=Localized(en=value, ar=value)))
    for field, head in _NOTE_HEADS.items():
        stated = re.findall(rf"{head}\s*:\s*(.+?)(?=\s*(?:{_ANY_HEAD})\s*:|[\"“”]|$)", text, re.I)
        # A description may tell the notes in prose and then list them: the list is the fact.
        lists = [n for part in stated if 0 < len(n := part.strip(" .،,-")) <= _MAX_NOTES]
        if lists:
            notes = min(lists, key=len)
            found.append(
                ProductFact(
                    field=field, label=_NOTE_LABELS[field], text=Localized(en=notes, ar=notes)
                )
            )
    return found


def _read(label: Localized, text: Localized) -> list[ProductFact]:
    key = label.en.lower()
    field = field_name(label.en)
    if field == "battery_capacity" and not re.search(r"\d\s*(mAh|Wh)", text.en):
        field = "battery_life" if re.search(r"\d\s*(h|hours?|days?)\b", text.en) else field
    if field == "power_output" and _measure("refresh_rate", text.en)[0]:
        field = "refresh_rate"  # a monitor's "Maximum: 240 Hz"
    number, unit = _measure(field, text.en)
    qualified = field.startswith("battery_life") and key not in ("battery life", "runtime")
    facts = [
        ProductFact(
            field=field,
            label=label,
            text=text,
            number=number,
            unit=unit,
            conditions=label.en if qualified else _conditions(field, text.en),
        )
    ]
    if field == "display" and (hz := _measure("refresh_rate", text.en))[0]:
        rate = Localized(en=f"{hz[0]:g} Hz", ar=f"{hz[0]:g} هرتز")
        named = Localized(en="Refresh rate", ar="معدل التحديث")
        facts.append(
            ProductFact(field="refresh_rate", label=named, text=rate, number=hz[0], unit="Hz")
        )
    return facts


def _measure(field: str, text: str) -> tuple[float | None, str | None]:
    for pattern, unit, factor in _UNITS.get(field, ()):
        found = [
            float(n.replace(",", "")) * factor for n in re.findall(_NUMBER + pattern, text, re.I)
        ]
        if field == "storage":  # "512GB to 4TB": both units count
            found = [
                float(n.replace(",", "")) * (1024 if u.lower() == "tb" else 1)
                for n, u in re.findall(_NUMBER + r"(TB|GB)", text, re.I)
            ]
        if found:
            # A range or list of options is comparable by its largest; else the first stated.
            return round(
                max(found) if field in _UP_TO or field == "refresh_rate" else found[0], 2
            ), unit
    return None, None


def _conditions(field: str, text: str) -> str | None:
    if field != "battery_life":
        return None
    match = re.search(r"\(([^)]{2,40})\)|\b(ANC(?: on| off)?)\b", text)
    return (match[1] or match[2]) if match else None


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def build_book(
    site: str,
    pages: Iterable[Mapping[str, Any]],
    sold: set[str],
    types: Mapping[str, str] | None = None,
) -> FactBook:
    """The site's book from its published product files, for the products it lists only.
    `types`: what each product is ("perfume", "set"), where the site's data says so."""
    products = {}
    for raw in pages:
        pid = str(raw.get("sku", "")).upper()
        if pid in sold and (facts := read_page(raw)):
            products[pid] = facts
    for pid, kind in (types or {}).items():
        if pid not in sold:
            continue
        kind = kind.replace("_", " ")
        label = Localized(en="Product type", ar="نوع المنتج")
        fact = ProductFact(field="product_type", label=label, text=Localized(en=kind, ar=kind))
        page = products.get(pid) or ProductFacts(source="catalog", content_hash="", facts=[])
        products[pid] = page.model_copy(update={"facts": [*page.facts, fact]})
    ordered = dict(sorted(products.items()))
    revision = _digest({pid: f.model_dump() for pid, f in ordered.items()})
    return FactBook(site=site, revision=revision, products=ordered)


class FactService:
    """The facts of one catalog version: the site's book, and what the shop's records state."""

    def __init__(self, products: Iterable[Product], book: FactBook | None = None) -> None:
        self.revision = book.revision if book else None
        self._facts: dict[str, dict[str, list[ProductFact]]] = {}
        self._pages = book.products if book else {}
        self._category = {}
        self._in_category: dict[str, Counter[str]] = {}
        for product in products:
            page = self._pages.get(product.id)
            by_field: dict[str, list[ProductFact]] = {}
            for fact in page.facts if page else ():
                by_field.setdefault(fact.field, []).append(fact)
            for fact in read_record(product):
                by_field.setdefault(fact.field, [fact])  # the published page wins
            self._facts[product.id] = by_field
            self._category[product.id] = product.category
            self._in_category.setdefault(product.category, Counter()).update(by_field.keys())

    def of(self, product_id: str) -> list[ProductFact]:
        return [f for facts in self._facts.get(product_id, {}).values() for f in facts]

    def suits(self, product_id: str) -> Localized | None:
        page = self._pages.get(product_id)
        return page.suits if page else None

    def get(self, product_id: str, asked: str) -> list[ProductFact]:
        """What is known for a field or a criterion in the asker's words; empty: unknown."""
        known = self._facts.get(product_id, {})
        fields = _fields(asked)
        if len(fields) > 1 and fields == _ASKED["notes"]:
            return [f for field in fields for f in known.get(field, ())]
        return next((known[field] for field in fields if field in known), [])

    def state(self, product_id: str, asked: str) -> FactState:
        """Why there is no value: nobody states it for this product, or no product of its kind
        has such a property."""
        if self.get(product_id, asked):
            return "known"
        fields = _fields(asked)
        kind = self._in_category.get(self._category.get(product_id, ""), Counter())
        elsewhere = any(c[f] for c in self._in_category.values() for f in fields)
        here = any(kind[f] for f in fields)
        return "not_applicable" if elsewhere and kind and not here else "unknown"

    def coverage(self) -> dict[str, dict[str, int]]:
        """Per category, how many products state each field."""
        return {slug: dict(c.most_common()) for slug, c in sorted(self._in_category.items())}
