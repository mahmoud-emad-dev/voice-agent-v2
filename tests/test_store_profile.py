"""The permanent context of the layered policy: abilities, store sections, guides, budget."""

from pathlib import Path

import pytest

from vagent.application.context import ContextBudget, ContextSection, assemble, estimate_tokens
from vagent.application.prompts import PromptRegistry
from vagent.application.services.catalog import ProductQuery
from vagent.application.store_profile import (
    MAX_INDEX_TOKENS,
    Guide,
    StoreGuide,
    abilities,
    department_index,
)
from vagent.bootstrap import PROMPT_DIR, check_permanent_context, load_catalogs, load_sites

SHOP = {"search_products", "compare_products", "get_policy", "confirm_add_to_cart", "edit_cart"}


def test_the_profile_never_denies_what_the_offered_tools_do() -> None:
    can, cannot = abilities({*SHOP, "confirm_order", "lookup_order"})
    assert any("place it after their explicit confirmation" in line for line in can)
    assert not any("place orders" in line or "add to the cart" in line for line in cannot)

    can, cannot = abilities(SHOP)  # a store that checks out on its own page
    assert not any("review the order" in line for line in can)
    assert any("place orders" in line for line in cannot)
    assert any("payment" in line for line in cannot)  # never, whatever is offered


def test_site_v3_replaces_the_hand_written_limits_and_adds_the_store_profile() -> None:
    site = load_sites()["demo-electronics"]
    prompts = PromptRegistry(PROMPT_DIR, core="base_v6", site="site_v3", tools="tools_v1")

    text = prompts.render_site(
        site, tools=True, offered={*SHOP, "confirm_order"}, profile="Our aim: fit first."
    )

    assert "cannot place orders" not in text and "$" not in text
    assert "place it after their explicit confirmation" in text and "Our aim: fit first." in text


def test_the_sections_index_counts_every_product_and_bounds_itself() -> None:
    catalog = load_catalogs(load_sites())["demo-electronics"]
    text = department_index(catalog)

    counted = sum(int(row.split(": ")[1].split(" ")[0]) for row in text.splitlines()[2:])
    assert counted == len(catalog.catalog.products)
    assert estimate_tokens(text) <= MAX_INDEX_TOKENS


def test_kept_sections_survive_a_tight_total_and_the_guide_goes_first() -> None:
    sections = [
        ContextSection("system_policy", "core", "p", "p" * 400),
        ContextSection("shop_categories", "categories", "c", "c" * 400),
        ContextSection("store_guide", "guide", "g", "g" * 400),
        ContextSection("user_input", "message", "m", "hi"),
    ]
    budget = ContextBudget(
        total=250, site_profile=50, session_summary=50, recent_turns=50, page_context=50,
        keep_categories=True,
    )  # fmt: skip

    kept = {s.name: s.included for s in assemble(sections, budget).sections}

    assert kept == {"core": True, "categories": True, "guide": False, "message": True}


def test_a_budget_too_small_for_the_permanent_context_stops_startup() -> None:
    prompts = PromptRegistry(PROMPT_DIR, core="base_v6", site="site_v3", tools="tools_v1")
    check_permanent_context(prompts, load_sites(), {}, 8000)
    with pytest.raises(ValueError, match="permanent context needs"):
        check_permanent_context(prompts, load_sites(), {}, 3000)


def test_guides_load_from_the_store_data_and_match_the_nearest_section(tmp_path: Path) -> None:
    (tmp_path / "skills").mkdir()
    (tmp_path / "profile.md").write_text("Fit before price.", encoding="utf-8")
    (tmp_path / "skills/phones.md").write_text("Ask about the camera.", encoding="utf-8")
    index = tmp_path / "skills/index.toml"
    index.write_text('[phones]\nwhen = "choosing a phone"\ndepartments = ["phones"]\n')
    guide = StoreGuide.load(tmp_path)

    parents = {"smartphones": "phones", "phones": None, "audio": None}
    found = guide.for_section("smartphones", parents)
    assert guide.profile == "Fit before price." and found and found.key == "phones"
    assert guide.for_section("audio", parents) is None

    index.write_text('["../secrets"]\nwhen = "never"\n')
    with pytest.raises(ValueError, match="bad guide key"):
        StoreGuide.load(tmp_path)


def test_a_guide_comes_by_the_visitors_own_words_on_any_page() -> None:
    gifts = Guide(key="gifts", when="for someone else", words=["هديه", "gift*"], text="Show two.")
    oud = Guide(
        key="oud", when="incense", words=["عود", "بخور"], departments=["incense"], text="Show it."
    )
    guide = StoreGuide(guides={"gifts": gifts, "oud": oud})

    def key(text: str) -> str | None:
        return found.key if (found := guide.for_message(text)) else None

    assert key("أبي بخور للبيت") == "oud" and key("وش عندكم بالعود؟") == "oud"
    assert key("أبي هدية بخور") == "gifts"  # the store's order decides
    assert key("any GIFTS?") == "gifts"
    assert key("متى عودة المنتج؟") is None  # a longer word is another word


def test_a_store_map_gives_live_counts_and_hides_what_is_not_sold(tmp_path: Path) -> None:
    (tmp_path / "catalog_map.toml").write_text(
        '[[kind]]\nname = "Phones"\ncategory = "smartphones"\n'
        'ask = "main use"\ngoes_with = "charger"\n'
        '[[kind]]\nname = "Boats"\ncategory = "boats"\n',
        encoding="utf-8",
    )
    catalog = load_catalogs(load_sites())["demo-electronics"]
    phones = catalog.search(ProductQuery(category="smartphones", limit=999)).products
    text = department_index(catalog, StoreGuide.load(tmp_path).kinds)
    low, high = min(p.price for p in phones), max(p.price for p in phones)
    assert f"- Phones (`smartphones`): {len(phones)}, {low:,.0f}-{high:,.0f};" in text
    assert "Ask: main use. With: charger" in text and "Boats" not in text
    assert "- Others: " in text  # what no line covers is still told, never read as not sold
