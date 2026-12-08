"""compare_products: exact SKUs end-to-end, facts only, unknown kept unknown."""

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from tests.test_tools import CATALOG, call, tools
from vagent.application.interaction import InteractionDispatcher
from vagent.application.services.comparison import resolve_comparison
from vagent.application.tools.comparison import COMPARISON_TOOLS
from vagent.domain.ui_commands import ShowComparison, UICommand

pytestmark = pytest.mark.anyio
SONY, BOSE, BOSE_2 = "NB-HP-002", "NB-SP-004", "NB-SP-003"


class Storefront:
    """KITRA's published JSON: a vs index and per-product spec rows [label, label_ar, value]."""

    def __init__(self, files: dict[str, Any]) -> None:
        self.files, self.paths = files, list[str]()

    async def json(self, path: str) -> Any:
        self.paths.append(path)
        return self.files.get(path)


async def resolve(ids: list[str], criteria: list[str], storefront: Any = None) -> Any:
    return await resolve_comparison(
        CATALOG, ids, criteria, "guided", comparison_id="CMP-1", lang="en",
        commerce=None, storefront=storefront,
    )  # fmt: skip


async def test_sony_vs_bose_keeps_both_exact_skus_in_order_on_every_layer() -> None:
    # Regression: a Sony vs Bose comparison once showed two Bose cards.
    t = tools(COMPARISON_TOOLS)
    args = {"product_ids": f"{SONY},{BOSE}", "criteria": "battery,price"}
    result = await call(t, "compare_products", args)
    assert result["product_ids"] == [SONY, BOSE]
    assert [p["product_id"] for p in result["products"]] == [SONY, BOSE]
    (command,) = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None).on_events(
        t.executions[-1].events
    )
    assert isinstance(command, ShowComparison)
    assert [p.product_id for p in command.products] == [SONY, BOSE]
    assert command.criteria == ["battery_life", "price"]  # alias "battery" made canonical


async def test_duplicate_or_unknown_skus_are_refused_without_a_ui_event() -> None:
    t = tools(COMPARISON_TOOLS)
    for ids in (f"{BOSE},{BOSE}", f"{SONY},nope", SONY):
        result = await call(t, "compare_products", {"product_ids": ids, "criteria": "price"})
        assert result["error"] == "unknown_product" and not t.executions[-1].events


async def test_specs_are_normalised_and_missing_values_stay_unknown() -> None:
    store = Storefront(
        {
            f"p/{BOSE}.json": {"specs": [["Weight", "الوزن", "540 Grams"], ["ANC", "", "N/A"]]},
            "vs/index.json": [{"skus": [BOSE, SONY], "slug": "bose-vs-sony"}],
        }
    )
    comparison = await resolve([SONY, BOSE], ["battery_life", "weight", "anc"], store)
    rows = {r.criterion: r.values for r in comparison.rows}
    assert rows["battery_life"] == ["30 h", "12 h"]
    assert rows["weight"] == [None, "540 g"]  # Sony has no weight: unknown, never invented
    assert rows["noise_cancellation"] == ["Yes", None]  # "N/A" is unknown, not "No"
    assert comparison.article_url == "#vs/bose-vs-sony"  # either SKU order finds the article
    assert comparison.native_url == f"#compare/{SONY},{BOSE}"
    assert await resolve([SONY, BOSE_2], ["price"]) is not None  # no storefront: still works


async def test_controls_need_the_open_comparison_id() -> None:
    t = tools(COMPARISON_TOOLS)
    result = await call(t, "focus_criterion", {"comparison_id": "CMP-x", "criterion": "price"})
    assert result["error"] == "unknown_section" and not t.executions[-1].events


def test_schema_refuses_cards_that_do_not_match_the_skus() -> None:
    adapter: TypeAdapter[UICommand] = TypeAdapter(UICommand)
    card = {"name": "x", "price": 1, "currency": "SAR", "image": None, "stock_status": None}
    base = {
        "type": "show_comparison", "comparison_id": "CMP-1", "product_ids": [SONY, BOSE],
        "criteria": ["price"], "presentation": "quick",
        "rows": [{"criterion": "price", "values": ["1", "1"]}],
    }  # fmt: skip
    good = [card | {"product_id": SONY}, card | {"product_id": BOSE}]
    assert adapter.validate_python(base | {"products": good})
    with pytest.raises(ValidationError):
        adapter.validate_python(base | {"products": [good[1], good[1]]})
