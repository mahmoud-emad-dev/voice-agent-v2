"""What a shop publishes about one product beyond its commerce record (`/data/p/<sku>.json`).

The commerce backend holds price, stock and a short description; the storefront's product page
also shows the manufacturer's specifications, who the product suits, its limits, what is in the
box and what it works with. The agent states only what one of the two holds, so a product
question is answered from the page the visitor can open, not from the model's memory.

The file is read best effort (StorefrontDataPort): anything missing or malformed is left out,
never guessed. Rows are bilingual: specs `[label_en, label_ar, value_en, value_ar]`, texts
`[en, ar]`.
"""

from dataclasses import dataclass, field
from typing import Any

from vagent.application.services.catalog import CatalogService

MAX_SPECS = 12
MAX_ITEMS = 6
MAX_TEXT = 300


@dataclass(frozen=True)
class ProductNotes:
    specs: dict[str, str] = field(default_factory=dict)
    suits: str | None = None
    strengths: list[str] = field(default_factory=list)
    limits: list[str] = field(default_factory=list)
    buying_note: str | None = None
    in_box: list[str] = field(default_factory=list)
    works_with: list[str] = field(default_factory=list)  # "<id> <name>" of products sold here
    specs_source: str | None = None  # the manufacturer page the specs were taken from


def _text(value: Any, lang: str) -> str | None:
    """One text in the visitor's language from `[en, ar]`, `{"en","ar"}` or a plain string."""
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value[:2]):
        value = value[1] if lang == "ar" and len(value) > 1 and value[1] else value[0]
    elif isinstance(value, dict):
        value = value.get(lang) or value.get("en")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:MAX_TEXT]


def _texts(rows: Any, lang: str) -> list[str]:
    if not isinstance(rows, list):
        return []
    return [t for row in rows[:MAX_ITEMS] if (t := _text(row, lang))]


def _specs(rows: Any, lang: str) -> dict[str, str]:
    specs: dict[str, str] = {}
    if not isinstance(rows, list):
        return specs
    for row in rows:
        if not (isinstance(row, list) and len(row) >= 3 and all(isinstance(s, str) for s in row)):
            continue
        ar = lang == "ar"
        label = (row[1] if ar and row[1] else row[0]).strip()
        value = (row[3] if ar and len(row) > 3 and row[3] else row[2]).strip()
        if label and value and len(specs) < MAX_SPECS:
            specs.setdefault(label, value[:MAX_TEXT])
    return specs


def _source(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith("https://") and len(value) <= MAX_TEXT:
        return value
    return None


def product_notes(raw: Any, lang: str, catalog: CatalogService) -> ProductNotes | None:
    """The published file's facts in the visitor's language; None when there is nothing usable."""
    if not isinstance(raw, dict):
        return None
    works_with = []
    for pid in raw.get("compatible_with") or []:
        if isinstance(pid, str) and (other := catalog.find(pid)) is not None:
            works_with.append(f"{other.id} {other.name.get(lang)}")
        if len(works_with) == MAX_ITEMS:
            break
    notes = ProductNotes(
        specs=_specs(raw.get("specs"), lang),
        suits=_text(raw.get("for"), lang),
        strengths=_texts(raw.get("strengths"), lang),
        limits=_texts(raw.get("limits"), lang),
        buying_note=_text(raw.get("insight"), lang),
        in_box=_texts(raw.get("in_box"), lang),
        works_with=works_with,
        specs_source=_source(raw.get("spec_source")),
    )
    return None if notes == ProductNotes() else notes
