"""The permanent context of the layered policy: abilities, store sections, guides, budget."""

from pathlib import Path
from typing import Any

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


PARENTS = {"smartphones": "phones", "phones": None, "laptops": None, "incense": None}


def _store_guides() -> StoreGuide:
    entries: list[dict[str, Any]] = [
        {"key": "returns", "role": "support", "words": ["cancel*", "الغاء*"],
         "ignore": ["noise cancel*", "الغاء الضوضاء"]},
        {"key": "value", "role": "skill", "words": ["غالي*", "too expensive"]},
        {"key": "computing", "departments": ["laptops"], "words": ["لابتوب*", "laptop*"]},
        {"key": "phones", "departments": ["phones"], "words": ["جوال*", "phone*"],
         "hints": ["تصوير"]},
        {"key": "audio", "words": ["سماعه*", "سماعات*", "headphone*"]},
        {"key": "power", "words": ["شاحن*", "charger*"]},
        {"key": "oud", "departments": ["incense"], "words": ["عود", "بخور"]},
    ]  # fmt: skip
    return StoreGuide(guides={e["key"]: Guide(when="w", text="t", **e) for e in entries})


@pytest.mark.parametrize(
    ("message", "earlier", "sections", "expected"),
    [
        ("أبي بخور للبيت", [], [], ["oud"]),
        ("متى عودة المنتج؟", [], [], []),  # a longer word is another word
        # The thing asked for, not what it is for or what they own.
        ("أبي شاحن للابتوب", [], [], ["power"]),
        ("عندي لابتوب وأبي سماعة", [], [], ["audio"]),
        ("My laptop is old, which headphones suit it?", [], [], ["audio"]),
        ("يشتغل مع جوالي؟", ["أبي سماعة"], [], ["audio"]),
        # An order question gets no sales advice, and a feature is not an order question.
        ("ابي الغاء طلب السماعة", [], ["laptops"], ["returns"]),
        ("سماعات الغاء الضوضاء", [], [], ["audio"]),
        ("noise cancelling headphones", [], [], ["audio"]),
        # What they refuse is not what they ask for.
        ("ما أبي جوال، أبي لابتوب", [], [], ["computing"]),
        ("something for home, no oud please", [], [], []),
        # A way to help comes with the subject.
        ("هذا غالي", ["أبي جوال"], [], ["value", "phones"]),
        # What they named last beats what was recommended before it.
        ("للهندسة", ["أبي لابتوب"], ["smartphones"], ["computing"]),
        ("وش رايك؟", [], ["smartphones"], ["phones"]),
        # A hint counts only while nothing is being discussed.
        ("التصوير", [], [], ["phones"]),
        ("التصوير", ["أبي لابتوب"], [], ["computing"]),
    ],
)
def test_guides_follow_what_the_conversation_is_about(
    message: str, earlier: list[str], sections: list[str], expected: list[str]
) -> None:
    chosen = _store_guides().choose(message, earlier, sections, PARENTS)
    assert [c.guide.key for c in chosen] == expected


def test_a_question_about_the_open_product_gets_its_guide() -> None:
    guides = _store_guides()
    chosen = guides.choose("هل هذا مناسب للسفر؟", ["أبي جوال"], [], PARENTS, pointed="laptops")
    assert [(c.guide.key, c.why) for c in chosen] == [("computing", "open product")]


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
    assert "Matters: main use. With: charger" in text and "Boats" not in text
    assert "- Others: " in text  # what no line covers is still told, never read as not sold
