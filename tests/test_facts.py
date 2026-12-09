"""Product facts: one field, unit and source for what shops publish in many ways."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from vagent.adapters.outbound.fact_files import FactFiles
from vagent.application.services.catalog import CatalogService
from vagent.application.services.comparison import resolve_comparison
from vagent.application.services.facts import build_book, read_page
from vagent.bootstrap import load_catalogs, load_sites

CATALOG = load_catalogs(load_sites())["demo-electronics"].catalog
PHONE, OTHER, PADS = "NB-PH-001", "NB-PH-002", "NB-HP-002"


def page(sku: str, *rows: tuple[str, str]) -> dict[str, Any]:
    return {"sku": sku, "specs": [[label, "", value, ""] for label, value in rows]}


def service(*pages: dict[str, Any]) -> CatalogService:
    return CatalogService(CATALOG, build_book("demo", pages, {p.id for p in CATALOG.products}))


@pytest.mark.parametrize(
    ("label", "value", "field", "number", "unit"),
    [
        ("Battery life", "Up to 30 h (ANC on)", "battery_life", 30, "h"),
        ("Battery", "Up to 8 days", "battery_life", 192, "h"),
        ("Battery", "5,000 mAh", "battery_capacity", 5000, "mAh"),
        ("Main", "50 MP OIS", "camera", 50, "MP"),
        ("Storage", "512GB to 4TB", "storage", 4096, "GB"),
        ("Weight", "Approx. 1.2 kg", "weight", 1200, "g"),
        ("Maximum", "240 Hz", "refresh_rate", 240, "Hz"),
        ("Max refresh", "120 Hz", "refresh_rate", 120, "Hz"),
        ("ANC", "Yes, with Transparency", "noise_cancellation", None, None),
        ("Keycaps", "PBT", "keycaps", None, None),
    ],
)
def test_a_row_becomes_a_field_with_a_comparable_number(
    label: str, value: str, field: str, number: float | None, unit: str | None
) -> None:
    facts = read_page(page(PHONE, (label, value)))
    assert facts is not None
    fact = facts.facts[0]
    assert (fact.field, fact.number, fact.unit, fact.text.en) == (field, number, unit, value)


def test_a_display_row_also_states_its_refresh_rate() -> None:
    facts = service(page(PHONE, ("Display", "6.7-inch OLED, 1-120Hz"))).facts
    assert [f.number for f in facts.get(PHONE, "refresh_rate")] == [120]


def test_unknown_not_applicable_and_known_are_told_apart() -> None:
    facts = service(
        page(PHONE, ("Camera", "50MP main")), page(PADS, ("Battery life", "30 h"))
    ).facts
    assert facts.state(PHONE, "main_camera") == "known"
    assert facts.state(OTHER, "camera") == "unknown"  # other phones state it
    assert facts.state(PADS, "camera") == "not_applicable"
    assert facts.state(PHONE, "smell") == "unknown"


def test_notes_and_volume_are_read_from_the_shops_own_record() -> None:
    text = (
        "القمة العطرية : تفتتح الرائحة بلمسة حمضية خفيفة من الليمون مع القرفة الدافئة"
        ' لبداية نهار هادئة " القمة العطرية : ليمون قرفة '
        "القلب العطري : ياسمين خزامى القاعدة العطرية : صندل مسك"
    )
    first = CATALOG.products[0]
    scent = first.model_copy(
        update={
            "name": first.name.model_copy(update={"en": "Nocturne", "ar": "نوكتيرن 100 مل"}),
            "description": first.description.model_copy(update={"en": text}),
        }
    )
    facts = CatalogService(CATALOG.model_copy(update={"products": [scent]})).facts
    notes = {f.field: f.text.en for f in facts.get(scent.id, "notes")}
    assert notes == {
        "notes_top": "ليمون قرفة",
        "notes_heart": "ياسمين خزامى",
        "notes_base": "صندل مسك",
    }
    assert facts.get(scent.id, "size")[0].number == 100


@pytest.mark.anyio
async def test_a_comparison_answers_a_criterion_under_the_name_it_was_asked_by() -> None:
    catalog = service(page(PHONE, ("Camera", "200MP main")), page(OTHER, ("Main", "50 MP")))
    shown = await resolve_comparison(
        catalog, [PHONE, OTHER], ["main_camera", "comfort"], "guided",
        comparison_id="CMP-1", lang="en", commerce=None, storefront=None,
    )  # fmt: skip
    rows = {r.criterion: r.values for r in shown.rows}
    assert rows == {"main_camera": ["200MP main", "50 MP"], "comfort": [None, None]}


def test_a_book_holds_listed_products_only_and_changes_revision_with_its_facts() -> None:
    rows = [page(PHONE, ("RAM", "8GB")), page("NOT-SOLD", ("RAM", "8GB"))]
    book = build_book("demo", rows, {PHONE})
    assert list(book.products) == [PHONE]
    assert build_book("demo", rows, {PHONE}).revision == book.revision
    assert build_book("demo", [page(PHONE, ("RAM", "12GB"))], {PHONE}).revision != book.revision


def test_a_changed_malformed_or_foreign_book_file(tmp_path: Path) -> None:
    path = tmp_path / "facts.json"
    files = FactFiles({"shop": path, "other": path})
    assert files.stamp("shop") is None and files.read("shop") is None
    path.write_text(build_book("shop", [page(PHONE, ("RAM", "8GB"))], {PHONE}).model_dump_json())
    os.utime(path, ns=(1, 1))
    before = files.stamp("shop")
    assert files.read("shop") is not None
    assert files.read("other") is None  # one shop's facts never serve another
    path.write_text(json.dumps({"site": "shop"}))
    assert files.stamp("shop") != before and files.read("shop") is None
