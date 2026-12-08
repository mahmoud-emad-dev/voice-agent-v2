"""Voice and text are one agent: the same tool call gives the same answer and the same page.

Each case runs a tool call twice on the same services: once as a typed turn (the model's
call goes through TurnService), once as a spoken turn (the provider's call goes through
VoiceSession). What the model reads back and the UI commands the page receives must be the
same, on the fixture shop, a WooCommerce shop and the help site. Ids minted per call (cart
offers) are the only difference allowed.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from tests.fake_woo import FakeWooStore
from tests.test_commerce import fake_woo
from tests.test_docs import DOCS, RESET
from tests.test_shop_cart import SHOP, synced
from tests.test_turn_service import make_service
from tests.test_voice import World, spoken
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.ports import ToolCall
from vagent.application.realtime import InputText, ToolCalls
from vagent.application.services.catalog import CatalogService
from vagent.application.turn_service import TurnService
from vagent.domain.turns import TurnRequest
from vagent.domain.ui_commands import MAX_HIGHLIGHT

pytestmark = pytest.mark.anyio

MINTED = {"proposal_id", "expires_at"}

Make = Callable[[FakeTextModel, InMemorySessionStore], TurnService]


def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "<minted>" if k in MINTED else scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


async def both(
    make: Make, site: str, words: str, call: ToolCall, shop_cart: str | None = None
) -> tuple[Any, Any]:
    # Typed: the model asks for the call, reads the result, says "ok".
    model = FakeTextModel(scripts=[[[call], "ok"]])
    typed = await make(model, InMemorySessionStore(idle_ttl_s=600, max_sessions=10)).handle(
        TurnRequest(site_id=site, message=words, shop_cart=shop_cart)
    )
    text_reply = scrub(model.tool_replies[0][0].content)
    text_ui = scrub([c.model_dump(mode="json") for c in typed.ui])

    # Spoken: the provider asks for the same call.
    store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
    w = World(site=site, service=make(FakeTextModel(), store), store=store)
    _, conn = await w.start(shop_cart=shop_cart)
    conn.emit(InputText(words), ToolCalls((call,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    conn.emit(*spoken([], ["ok"]))
    await w.browser.wait("turn_done")
    await w.stop()
    voice_reply = scrub(conn.replies[0].content)
    voice_ui = scrub([c for m in w.browser.of("ui") for c in m["commands"]])
    return (text_reply, text_ui), (voice_reply, voice_ui)


def fixture_shop(model: FakeTextModel, store: InMemorySessionStore) -> TurnService:
    """The demo shop on its bundled catalog (its cart is the session's own)."""
    return make_service(model, [], store=store, tools=True)


SHOP_CALLS = [
    (
        "وريني ساعات سامسونج",
        ToolCall("c1", "search_products", {"brand": "samsung", "category": "smartwatches"}),
    ),
    ("احكيلي عن بكسل 8 برو", ToolCall("c1", "get_product", {"product_id": "NB-PH-007"})),
    ("الشحن بياخد قد ايه؟", ToolCall("c1", "get_policy", {"topic": "shipping"})),
    ("ايه اللي في السلة؟", ToolCall("c1", "get_cart", {})),
    ("تمام ضيفه", ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-007"})),
]


@pytest.mark.parametrize(("words", "call"), SHOP_CALLS, ids=[c.name for _, c in SHOP_CALLS])
async def test_shop_tools_answer_the_same_by_voice_and_by_text(words: str, call: ToolCall) -> None:
    text, voice = await both(fixture_shop, "demo-electronics", words, call)
    result, commands = voice
    if call.name == "search_products":
        # Live sends tool-time speech candidates; a text reply that names none of the
        # products lights the same results in order (MAX_HIGHLIGHT), so both match.
        cue = commands[-1]
        assert cue["type"] == "highlight_products"
        assert cue["products"] == commands[0]["products"][:MAX_HIGHLIGHT]
    assert (result, commands) == text
    # Real answers, not two equal refusals.
    assert voice[0] and "error" not in voice[0]


async def test_on_a_woocommerce_shop_a_spoken_offer_is_the_same_offer_and_adds_nothing() -> None:
    woo = FakeWooStore(SHOP)
    shop = fake_woo(woo)
    catalog = CatalogService(synced(woo))
    token = (await shop.read_cart(None)).handle

    def make(model: FakeTextModel, store: InMemorySessionStore) -> TurnService:
        return make_service(
            model,
            [],
            store=store,
            tools=True,
            commerce={"demo-electronics": shop},
            catalogs={"demo-electronics": catalog},
        )

    offer = ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-007"})
    text, voice = await both(make, "demo-electronics", "تمام، ضيفه للسلة", offer, token)
    assert voice == text
    assert voice[0]["status"] == "awaiting_visitor_confirmation"
    assert [c["type"] for c in voice[1]] == ["show_cart_proposal"]
    # Neither the typed nor the spoken "yes" reached the store's cart: only a click does.
    assert woo.requests.count("POST /cart/add-item") == 0


@pytest.mark.parametrize(
    ("words", "call"),
    [
        ("ازاي اعمل factory reset؟", ToolCall("c1", "search_docs", {"query": "factory reset"})),
        (
            "وريني الجزء ده",
            ToolCall("c1", "show_docs_section", {"page": RESET, "section": "factory-reset"}),
        ),
    ],
    ids=["search_docs", "show_docs_section"],
)
async def test_help_site_tools_answer_the_same_by_voice_and_by_text(
    words: str, call: ToolCall
) -> None:
    def make(model: FakeTextModel, store: InMemorySessionStore) -> TurnService:
        return make_service(model, [], store=store, tools=True, docs=DOCS)

    text, voice = await both(make, "demo-docs", words, call)
    assert voice == text and voice[0] and "error" not in voice[0]


async def test_a_call_the_model_got_wrong_is_refused_the_same_way() -> None:
    bad = ToolCall("c1", "get_product", {"product_id": "x" * 80})
    text, voice = await both(fixture_shop, "demo-electronics", "?", bad)
    assert voice == text and voice[1] == []
    unknown = ToolCall("c1", "add_to_cart", {"product_id": "NB-PH-007"})  # no such tool
    text, voice = await both(fixture_shop, "demo-electronics", "?", unknown)
    assert voice == text and voice[1] == []


async def test_voice_adds_to_the_cart_only_through_a_spoken_yes_the_server_checks() -> None:
    # Voice may add an offered line after one short yes. The only adding tool is
    # confirm_add_to_cart, which decides from the visitor's own words (test_spoken_add.py).
    w = World(
        service=fixture_shop(FakeTextModel(), InMemorySessionStore(idle_ttl_s=60, max_sessions=5))
    )
    _, conn = await w.start()
    names = {t.name for t in conn.setup.tools}
    await w.stop()
    assert "propose_add_to_cart" in names
    assert {n for n in names if "confirm" in n} == {"confirm_add_to_cart"}
    assert not names & {"add_to_cart", "checkout"}
