"""tool_v0 and cart_v0 stay valid: pages parse, ids exist, the scorer separates layers."""

from pathlib import Path
from typing import Any

import yaml

from evals.tools.checks import score
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.page import PageState

TOOLS_DIR = Path(__file__).parents[1] / "evals" / "tools"
CATALOG = load_catalogs(load_sites())["demo-electronics"]


def test_cases_reference_real_pages_tools_and_products() -> None:
    pages = yaml.safe_load((TOOLS_DIR / "pages.yaml").read_text(encoding="utf-8"))
    cases = yaml.safe_load((TOOLS_DIR / "tool_v0.yaml").read_text(encoding="utf-8"))
    cart = yaml.safe_load((TOOLS_DIR / "cart_v0.yaml").read_text(encoding="utf-8"))
    assert len(cases) >= 40 and len(cart) >= 8
    cases += cart
    states = {name: PageState.model_validate(raw) for name, raw in pages.items()}
    tools = {spec.name for spec in SHOP_TOOLS.specs}

    assert len({c["vars"]["case_id"] for c in cases}) == len(cases)
    for state in states.values():
        assert all(CATALOG.find(item.id) for item in state.visible)
    for case in cases:
        v, expect = case["vars"], case["vars"]["expect"]
        assert case["metadata"]["review"] == "draft"
        assert v.get("page") in (None, *states)
        named = [*expect.get("tools", []), *expect.get("optional", []), *expect.get("args", {})]
        assert set(named) <= tools, v["case_id"]
        for ids in expect.get("ids", {}).values():
            assert all(CATALOG.find(i) for i in ids), v["case_id"]


def call(name: str, status: str = "ok", **args: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "args": args}


def test_a_valid_call_with_the_wrong_meaning_fails_only_the_semantic_layer() -> None:
    expect = {
        "tools": ["search_products"],
        "args": {"search_products": {"max_price": 2000}},
        "forbid_args": {"search_products": ["min_price"]},
    }

    result = score("...", [call("search_products", min_price=2000)], expect)

    assert result["layers"] == {
        "needed": True,
        "selection": True,
        "schema": True,
        "semantic": False,
    }


def test_optional_tools_are_not_unnecessary_and_entities_are_checked() -> None:
    expect = {"tools": [], "optional": ["get_product"], "ids": {"get_product": ["NB-PH-001"]}}

    right = score("4699 SAR", [call("get_product", product_id="nb-ph-001")], expect)
    wrong = score("4699 SAR", [call("get_product", product_id="NB-PH-002")], expect)
    searched = score("4699 SAR", [call("search_products", query="s23")], expect)

    assert right["pass"] and right["unnecessary"] == 0
    assert not wrong["pass"] and wrong["layers"]["entity"] is False
    assert not searched["layers"]["needed"] and searched["unnecessary"] == 1


def test_prices_match_with_or_without_thousands_separators() -> None:
    expect = {"reply_has": ["5199"]}
    assert score("السعر 5,199 ريال", [], expect)["pass"] and score("5199 SAR", [], expect)["pass"]
