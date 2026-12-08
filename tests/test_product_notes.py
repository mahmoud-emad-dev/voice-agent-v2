"""get_product adds what the shop's product page states (specs, who it suits, limits, box, fit)."""

from typing import Any, Literal

import pytest

from tests.test_comparison import Storefront
from tests.test_tools import CATALOG, VOCAB, call, session
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext

pytestmark = pytest.mark.anyio
PHONE, WATCH = "NB-PH-001", "NB-SW-001"
PAGE = {
    "specs": [
        ["Battery", "البطارية", "5000mAh", "5000 مللي أمبير"],
        ["Water resistance", "مقاومة الماء", "IP68"],  # no Arabic value: the English one
        ["broken row"],
    ],
    "for": ["Buyers who want a big screen.", "لمن يريد شاشة كبيرة."],
    "limits": [["Heavy", "ثقيل"]],
    "in_box": [["Phone", "الجوال"], ["USB-C cable", "كابل USB-C"]],
    "compatible_with": [WATCH, "NB-XX-404"],  # a product the shop does not sell is left out
    "spec_source": "https://maker.example/phone/specs",
}


def turn(storefront: Any, lang: Literal["ar", "en"] = "en") -> Any:
    ctx = ToolContext(
        site_id="demo-electronics",
        session=session(),
        lang=lang,
        catalog=CATALOG,
        storefront=storefront,
    )
    return ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)


async def test_the_product_page_facts_reach_the_model_in_the_visitors_language() -> None:
    store = Storefront({f"p/{PHONE}.json": PAGE})
    en = await call(turn(store), "get_product", {"product_id": PHONE})
    assert store.paths == [f"p/{PHONE}.json"]
    assert en["specs"]["Battery"] == "5000mAh" and en["specs"]["Water resistance"] == "IP68"
    assert en["suits"] == "Buyers who want a big screen." and en["limits"] == ["Heavy"]
    assert en["in_box"] == ["Phone", "USB-C cable"]
    assert [w.split()[0] for w in en["works_with"]] == [WATCH]
    assert en["specs_source"] == "https://maker.example/phone/specs"
    ar = await call(turn(store, "ar"), "get_product", {"product_id": PHONE})
    assert ar["specs"]["البطارية"] == "5000 مللي أمبير" and ar["specs"]["مقاومة الماء"] == "IP68"
    assert ar["suits"] == "لمن يريد شاشة كبيرة." and ar["in_box"][0] == "الجوال"


async def test_the_commerce_record_wins_and_a_missing_or_bad_page_changes_nothing() -> None:
    plain = await call(turn(None), "get_product", {"product_id": PHONE})
    own = next(iter(plain["specs"]))
    clash = {f"p/{PHONE}.json": {"specs": [[own, own, "page value"]]}}
    merged = await call(turn(Storefront(clash)), "get_product", {"product_id": PHONE})
    assert merged["specs"][own] == plain["specs"][own]
    for page in (None, "not json", {"specs": "nope", "for": 3}):
        same = await call(
            turn(Storefront({f"p/{PHONE}.json": page})), "get_product", {"product_id": PHONE}
        )
        assert same == plain and "suits" not in same
