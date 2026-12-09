"""End-to-end in a real browser: test host page + widget + streamed turns + page effects.

The service runs in this process with a scripted fake model, so every flow is exact and
free; real-model tool behaviour is measured by tool_v0. The browser is the installed
Google Chrome driven by Playwright (no browser is downloaded); without it these tests are
skipped. Screenshots go to $VAGENT_E2E_ARTIFACTS when set.
"""

import asyncio
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import Request
from fastapi.staticfiles import StaticFiles

from tests.fake_voice import FakeVoice
from vagent.adapters.outbound.llm.fake import FakeTextModel, Step
from vagent.application.ports import ModelError, ToolCall
from vagent.application.realtime import (
    AudioOut,
    InputText,
    Interrupted,
    OutputText,
    ToolCalls,
    TurnDone,
)
from vagent.config import Settings
from vagent.main import create_app

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("google-chrome"), reason="needs Google Chrome")
playwright = pytest.importorskip("playwright.sync_api")
ARTIFACTS = os.environ.get("VAGENT_E2E_ARTIFACTS")


@contextmanager
def shop(
    scripts: list[list[Step]],
    tmp_path: Path,
    limits: dict[str, int] | None = None,
    visitor_text: bool = False,
    start: str = "/test-host/index.html?catalog=/fixture/catalog.json&api={base}",
    voice: Any = None,
    viewport: tuple[int, int] = (1280, 860),
    mobile: bool = False,
    extra: dict[str, Any] | None = None,
    lang: str | None = "en",
) -> Iterator[tuple[Any, FakeTextModel]]:
    """The service with the test host page, and a browser page on it with the widget open.
    With `voice` (a RealtimeVoicePort), voice is on and Chrome's fake microphone streams.
    `extra`: more settings groups. `lang`: the visitor's choice on the switch before the
    first load (the tests read English words); None: the site's own language."""
    model = FakeTextModel(scripts=scripts)
    settings = Settings(
        _env_file=None,
        observability={
            "turn_ledger_path": tmp_path / "turns.jsonl",
            "trace_visitor_content": visitor_text,
        },
        model={"tools": True},
        http={"widget_dir": ROOT / "web" / "widget", "docs_dir": ROOT / "web" / "docs-site"},
        limits=limits or {},
        voice={"enabled": voice is not None, "api_key": "test-key", "sites": ["demo-electronics"]},
        **(extra or {}),
    )
    app = create_app(settings, model)

    # The two Store API reads the WooCommerce bridge makes (web/test-host/woo/).
    @app.get("/wp-json/wc/store/v1/products")
    def woo_product(request: Request, sku: str) -> list[dict[str, str]]:
        return [{"sku": sku, "permalink": f"{request.base_url}test-host/woo/product.html"}]

    @app.get("/wp-json/wc/store/v1/products/categories")
    def woo_categories(request: Request) -> list[dict[str, str]]:
        return [{"slug": "smartphones", "permalink": f"{request.base_url}test-host/woo/shop.html"}]

    app.mount("/test-host", StaticFiles(directory=ROOT / "web" / "test-host"))
    app.mount("/fixture", StaticFiles(directory=ROOT / "src/vagent/fixtures/demo-electronics"))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if voice is not None:
        app.state.voice_port = voice
    base = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    try:
        with playwright.sync_playwright() as p:
            fake_mic = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]
            browser = p.chromium.launch(
                channel="chrome", headless=True, args=fake_mic if voice else []
            )
            page = browser.new_page(
                viewport={"width": viewport[0], "height": viewport[1]},
                is_mobile=mobile,
                has_touch=mobile,
            )
            if lang:
                key = "vagent:demo-electronics:lang"
                page.add_init_script(
                    f"localStorage.getItem('{key}') || localStorage.setItem('{key}', '{lang}')"
                )
            page.goto(base + start.format(base=base))
            launcher = page.locator("agent-widget .launcher")
            # Emulated taps miss fixed elements on a zoomed-out mobile page: a DOM click.
            launcher.dispatch_event("click") if mobile else launcher.click()
            yield page, model
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)


def ask(page: Any, text: str) -> str:
    """Send a message and wait for the finished reply; returns its text."""
    replies = page.locator("agent-widget .msg.assistant")
    before = replies.count()
    page.locator("agent-widget textarea").fill(text)
    page.keyboard.press("Enter")
    page.wait_for_function(
        """n => { const r = document.querySelector('agent-widget').shadowRoot;
                 const m = r.querySelectorAll('.msg.assistant:not(.streaming)');
                 return m.length > n && !r.querySelector('.send').disabled; }""",
        arg=before,
    )
    return str(replies.last.inner_text())


def grid(page: Any) -> list[str]:
    cards = page.locator("#grid .card")
    return [str(sku) for sku in cards.evaluate_all("cs => cs.map(c => c.dataset.sku)")]


def rings(page: Any) -> list[str]:
    return [
        str(r)
        for r in page.locator("agent-widget .fx .ring").evaluate_all(
            "rs => rs.map(r => r.dataset.productId)"
        )
    ]


def shot(page: Any, name: str) -> None:
    if ARTIFACTS:
        Path(ARTIFACTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=f"{ARTIFACTS}/{name}.png")


def acks(tmp_path: Path) -> list[dict[str, Any]]:
    time.sleep(0.3)  # acks are posted after the reply
    lines = (tmp_path / "turns.jsonl").read_text(encoding="utf-8").splitlines()
    return [a for r in map(json.loads, lines) if r["kind"] == "ui_ack" for a in r["acks"]]


def search(**args: Any) -> list[ToolCall]:
    return [ToolCall("c1", "search_products", args)]


def test_search_reflects_filters_and_sort_and_highlights_the_named_product(tmp_path: Path) -> None:
    reply = "The cheapest is the Samsung Galaxy Watch (46 mm) at 718 SAR."
    with shop([[search(category="smartwatches", sort="price_asc"), reply]], tmp_path) as (page, _):
        assert ask(page, "cheapest smartwatch?") == reply
        assert grid(page) == ["NB-SW-001", "NB-SW-002"]
        assert page.locator("#sort").input_value() == "price_asc"
        assert page.locator("#category").input_value() == "smartwatches"
        assert rings(page) == ["NB-SW-001"]
        shot(page, "1-search-filter-highlight")
    assert [(a["type"], a["status"]) for a in acks(tmp_path)] == [
        ("show_products", "done"),
        ("highlight_products", "done"),
    ]


# A host that keys categories by their names (KITRA's "Charger", not "power-carry-charger").
NAME_KEYED_HOST = """() => { const host = window.AgentHost, own = host.showSearch.bind(host);
  const slugs = { Smartwatches: "smartwatches" };
  host.showSearch = (s, extra) => s.category in slugs
    ? own({ ...s, category: slugs[s.category] }, extra)
    : s.category ? Promise.resolve({ ok: false, error: "unknown_category" }) : own(s, extra); }"""


def test_a_name_keyed_host_gets_the_category_name_and_unlisted_highlights_are_not_failures(
    tmp_path: Path,
) -> None:
    reply = "The cheapest is the Samsung Galaxy Watch (46 mm) at 718 SAR."
    phones = search(category="smartphones", brand="samsung", sort="price_asc")
    scripts: list[list[Step]] = [
        [search(category="smartwatches", sort="price_asc"), reply],
        [phones, "The Galaxy S22 Ultra is the cheapest Samsung."],
    ]
    with shop(scripts, tmp_path) as (page, _):
        page.evaluate(NAME_KEYED_HOST)
        ask(page, "cheapest smartwatch?")
        assert grid(page) == ["NB-SW-001", "NB-SW-002"]
        assert rings(page) == ["NB-SW-001"]
        # A host that cannot list the agent's products: the highlight that follows is not a
        # second failure; the listing's own ack already says what went wrong.
        page.evaluate("window.AgentHost.showSearch = async () => ({ ok: false, error: 'busy' })")
        ask(page, "and Samsung phones?")
        assert rings(page) == []
    # Check each command's immediate outcome; a late presentation ack reports separately.
    assert [
        (a["type"], a["status"], a["detail"]) for a in acks(tmp_path) if not a.get("final")
    ] == [
        ("show_products", "done", "2/2 shown"),
        ("highlight_products", "done", "1/1 located"),
        ("show_products", "failed", "busy"),
        ("highlight_products", "stale", "not listed by the host"),
    ]


def test_the_second_one_is_sent_by_position_and_framed_on_the_page(tmp_path: Path) -> None:
    lookup = [ToolCall("c1", "get_product", {"product_id": "NB-PH-001"})]
    with shop([[lookup, "Its battery is 5000 mAh."]], tmp_path) as (page, model):
        ask(page, "التاني بطاريته كم؟")
        shot(page, "2-visual-reference")
        assert rings(page) == ["NB-PH-001"]
        assert page.locator("agent-widget .fx .ring.referenced").count() == 1
    # The page went to the server once, as positions and ids; the model read it as text.
    sent = model.calls[0][1][-1].content
    assert "2. NB-PH-001 Samsung Galaxy S23 Ultra" in sent


def test_two_recommended_products_get_only_one_ring_at_a_time(tmp_path: Path) -> None:
    reply = "Two picks: Galaxy S22 Ultra and Samsung Galaxy Z Flip3 5G."
    script: list[Step] = [search(category="smartphones", brand="samsung", sort="price_asc"), reply]
    with shop([script], tmp_path) as (page, _):
        ask(page, "Samsung phones?")
        shot(page, "3-two-highlights")
        # Typed replies frame one recommendation at a time, never two simultaneous rings.
        (framed,) = rings(page)
        badges = page.locator("agent-widget .fx .ring .badge").all_inner_texts()
        assert badges == [{"NB-PH-002": "1", "NB-PH-003": "2"}[framed]]


def test_a_product_not_on_screen_gets_a_preview_card_that_opens_it(tmp_path: Path) -> None:
    lookup = [ToolCall("c1", "get_product", {"product_id": "NB-LP-002"})]
    with shop([[lookup, "It has 8 GB of RAM."]], tmp_path) as (page, _):
        ask(page, "How much RAM does the Surface Pro 9 have?")
        card = page.locator("agent-widget .card")
        assert "Microsoft Surface Pro 9" in card.inner_text() and "4,999 SAR" in card.inner_text()
        shot(page, "4-preview-card")
        card.locator("button.open").click()  # the workspace buttons are hidden here (CSS)
        page.wait_for_selector('#main .pp[data-sku="NB-LP-002"]')


def test_a_search_shows_its_first_products_as_cards_in_the_chat(tmp_path: Path) -> None:
    script: list[Step] = [search(category="smartwatches", sort="price_asc"), "Two watches."]
    with shop([script], tmp_path) as (page, _):
        ask(page, "smartwatches?")
        strip = page.locator("agent-widget .strip .card.mini")
        ids = strip.evaluate_all("cs => cs.map(c => c.dataset.productId)")
        assert ids == grid(page) == ["NB-SW-001", "NB-SW-002"]
        first = strip.first
        assert "Samsung Galaxy Watch (46 mm)" in first.inner_text()
        assert first.locator(".price s").inner_text() == "899 SAR"  # on sale: old price struck
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shot(page, "5-search-cards")
        strip.nth(1).locator("button.open").click()
        page.wait_for_selector('#main .pp[data-sku="NB-SW-002"]')


def test_a_conversation_turn_without_tools_leaves_the_page_alone(tmp_path: Path) -> None:
    with shop([["Hello! How can I help?"]], tmp_path) as (page, _):
        before = grid(page)
        assert ask(page, "hello") == "Hello! How can I help?"
        assert grid(page) == before and rings(page) == []
        shot(page, "6-no-tool")
    assert acks(tmp_path) == []


def test_at_the_daily_cap_the_widget_says_it_is_unavailable_today(tmp_path: Path) -> None:
    with shop([["Hello!"]], tmp_path, limits={"daily_turn_cap": 1}) as (page, model):
        assert ask(page, "hello") == "Hello!"
        page.locator("agent-widget textarea").fill("one more")
        page.keyboard.press("Enter")
        # Said once in a note under the message (the redesign's notes replaced error bubbles).
        note = page.locator("agent-widget .msg.note")
        playwright.expect(note).to_contain_text("unavailable for the rest of today")
        assert note.locator("button").count() == 0  # no retry offered today
        assert len(model.calls) == 1


def test_delete_my_data_forgets_the_visitor_and_starts_over(tmp_path: Path) -> None:
    with shop([["Hello!"], ["Welcome."]], tmp_path) as (page, model):
        assert ask(page, "hello") == "Hello!"
        key = "vagent:demo-electronics:visitor"
        before = page.evaluate(f"localStorage.getItem('{key}')")
        forget = page.locator("agent-widget .forget")
        privacy = page.locator("agent-widget .privacy")
        forget.click()  # one click only asks: Keep or Delete
        playwright.expect(privacy).to_be_visible()
        privacy.locator(".keep").click()
        playwright.expect(privacy).to_be_hidden()
        assert page.evaluate(f"localStorage.getItem('{key}')") == before  # kept
        forget.click()
        privacy.locator(".delete").click()
        playwright.expect(page.locator("agent-widget .status")).to_contain_text("Deleted")
        assert page.locator("agent-widget .msg.user, agent-widget .msg.assistant").count() == 0
        assert ask(page, "hi") == "Welcome."
        after = page.evaluate(f"localStorage.getItem('{key}')")
    # A new visitor in a new conversation: nothing of the first one reached the model.
    assert before and after and before != after
    assert [m.content for m in model.calls[1][1]] == ["hi"]


def test_the_visitor_is_told_before_writing_only_when_their_text_is_kept(tmp_path: Path) -> None:
    with shop([], tmp_path, visitor_text=True) as (page, _):
        notice = page.locator("agent-widget .notice")
        playwright.expect(notice).to_be_visible()
        playwright.expect(notice).to_contain_text("30")
    with shop([], tmp_path) as (page, _):
        config = page.evaluate("fetch('/api/v1/widget/config').then(r => r.json())")
        assert config["visitor_text_days"] is None
        playwright.expect(page.locator("agent-widget .notice")).to_be_hidden()


def test_the_panel_moves_off_a_highlighted_card_it_would_cover(tmp_path: Path) -> None:
    with shop([], tmp_path) as (page, model):
        covered = grid(page)[4]  # the fifth card sits under the open panel at 1280 px
        model._scripts.append([[ToolCall("c1", "get_product", {"product_id": covered})], "Sure."])
        ask(page, "the fifth one?")
        shot(page, "5-panel-docked")
        assert rings(page) == [covered]
        # The panel moves to the other side, away from the card.
        assert page.locator("agent-widget").get_attribute("data-dock") == "flip"
        # A bubble's direction is set from its own text (not "auto"): English here.
        assert page.locator("agent-widget .msg.user").first.get_attribute("dir") == "ltr"


def test_a_cart_offer_adds_only_on_the_visitors_click_and_only_once(tmp_path: Path) -> None:
    offer = [ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "512"})]
    with shop([[offer, "Confirm on the card to add it."]], tmp_path) as (page, _):
        ask(page, "add the S23 Ultra 512 to my cart")
        card = page.locator("agent-widget .card.offer")
        assert "5,199 SAR" in card.inner_text() and "512" in card.inner_text()
        assert page.locator("#cart-count").inner_text() == "0"  # offered, not added
        shot(page, "7-cart-offer")
        button = card.locator("button.primary")
        button.dblclick()  # an impatient double click is still one effect
        page.wait_for_function(
            "() => document.querySelector('agent-widget').shadowRoot"
            ".querySelector('.card.offer .note').textContent !== ''"
        )
        shot(page, "8-cart-added")
        assert page.locator("#cart-count").inner_text() == "1"
    effects = [r for r in _records(tmp_path) if r["kind"] == "cart_effect"]
    assert [e["status"] for e in effects] == ["added"]
    assert [(a["type"], a["status"]) for a in acks(tmp_path)][-1] == ("cart_mirror", "done")


def test_with_the_chat_hidden_the_offer_is_a_chip_whose_add_is_the_cards_own(
    tmp_path: Path,
) -> None:
    offer = [ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "512"})]
    with shop([[offer, "Press Add to add it."]], tmp_path) as (page, _):
        page.locator("agent-widget .minimise").click()
        page.evaluate("document.querySelector('agent-widget').submit('add the S23 Ultra 512')")
        chip = page.locator("agent-widget .cart-chip")
        playwright.expect(chip).to_be_visible()
        assert "5,199 SAR" in chip.inner_text() and "512" in chip.inner_text()
        assert page.locator("#cart-count").inner_text() == "0"  # offered, not added
        chip.locator("button.primary").dblclick()  # still one effect
        playwright.expect(chip.locator(".note")).to_have_text("Added to your cart")
        assert page.locator("#cart-count").inner_text() == "1"
        # The card in the (hidden) chat took the same answer: one offer, one outcome.
        card_note = page.locator("agent-widget .log .card.offer .note")
        assert card_note.inner_text() == "Added to your cart"
        playwright.expect(chip).to_be_hidden(timeout=6000)
    effects = [r for r in _records(tmp_path) if r["kind"] == "cart_effect"]
    assert [e["status"] for e in effects] == ["added"]


@pytest.mark.parametrize(
    ("in_browser_cart", "note"),
    [(True, "Added to your cart"), (False, "not to the cart of this browser")],
)
def test_on_a_shop_added_is_said_only_when_this_browsers_cart_shows_the_line(
    tmp_path: Path, in_browser_cart: bool, note: str
) -> None:
    # The page plays a WooCommerce storefront: bootstrap says the shop owns the cart, and
    # the storefront's own cart (same origin) holds the line or not. A first-time shopper's
    # token could name a cart the browser does not hold (P7 staging finding).
    offer = [ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "512"})]
    with shop([[offer, "Confirm on the card to add it."]], tmp_path) as (page, _):

        def bootstrap(route: Any) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json=answer.json() | {"shop": "woocommerce"})

        def shop_cart(route: Any) -> None:
            items = [{"sku": "NB-PH-001-LAVENDER-512", "quantity": 1}] if in_browser_cart else []
            route.fulfill(json={"items": items}, headers={"Cart-Token": "browser-cart"})

        page.route("**/api/v1/widget/bootstrap", bootstrap)
        page.route("**/wp-json/wc/store/v1/cart", shop_cart)
        page.evaluate("sessionStorage.clear(); localStorage.clear()")
        page.reload()
        page.locator("agent-widget .launcher").click()
        ask(page, "add the S23 Ultra 512 to my cart")
        page.locator("agent-widget .card.offer button.primary").click()
        page.wait_for_function(
            "() => document.querySelector('agent-widget').shadowRoot"
            ".querySelector('.card.offer .note').textContent !== ''"
        )
        shown = page.locator("agent-widget .card.offer .note").inner_text()
    assert note in shown
    mirror = [a for a in acks(tmp_path) if a["type"] == "cart_mirror"]
    assert [m["status"] for m in mirror] == (["done"] if in_browser_cart else ["failed"])


def test_a_shopper_who_signs_in_mid_chat_has_the_add_go_to_their_own_cart(
    tmp_path: Path,
) -> None:
    # A storefront signs in without a reload, and its cart token then names the account's cart.
    # The widget must ask the host at the click, not reuse the guest token it saw earlier.
    offer = [ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "512"})]
    with shop([[offer, "Confirm on the card to add it."]], tmp_path) as (page, _):

        def bootstrap(route: Any) -> None:
            answer = route.fetch()
            route.fulfill(response=answer, json=answer.json() | {"shop": "woocommerce"})

        page.route("**/api/v1/widget/bootstrap", bootstrap)
        page.evaluate("sessionStorage.clear(); localStorage.clear()")
        page.reload()
        page.wait_for_function("() => window.AgentHost")
        page.evaluate(
            "window.__cart = 'guest'; window.AgentHost.cartToken = async () => window.__cart"
        )
        page.locator("agent-widget .launcher").click()
        ask(page, "add the S23 Ultra 512 to my cart")
        page.evaluate("window.__cart = 'account'")  # signed in on the page
        with page.expect_request("**/confirm") as confirmed:
            page.locator("agent-widget .card.offer button.primary").click()
        sent = confirmed.value.post_data_json
    assert sent["shop_cart"] == "account"


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    time.sleep(0.3)
    lines = (tmp_path / "turns.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_a_help_answer_opens_its_page_and_frames_the_section(tmp_path: Path) -> None:
    reset = "/docs/en/troubleshooting.html"
    script: list[Step] = [
        [ToolCall("c1", "search_docs", {"query": "factory reset"})],
        [ToolCall("c2", "show_docs_section", {"page": reset, "section": "factory-reset"})],
        "Hold the back button for 20 seconds (Troubleshooting, Factory reset).",
    ]
    with shop([script], tmp_path, start="/docs/en/setup.html") as (page, _):
        page.locator("agent-widget textarea").fill("how do I factory reset the hub?")
        page.keyboard.press("Enter")
        page.wait_for_url(f"**{reset}")  # the page moves once the reply is complete
        page.locator("agent-widget .fx .ring").wait_for()
        shot(page, "docs-section")

        framed = rings(page)  # each ring names what it frames
        replies = page.locator("agent-widget .msg.assistant").all_inner_texts()

    assert replies and "20 seconds" in replies[-1]  # the conversation came along, open
    assert framed == ["factory-reset"]  # that section of the new page, nothing else
    assert [a["type"] for a in acks(tmp_path)] == ["go_to_page"]


class ScriptedVoice:
    """A voice provider that plays a fixed exchange once the browser's microphone streams:
    a tool call that changes the page and a short answer, then a long answer the visitor
    interrupts."""

    protocol = "fake"

    def __init__(self) -> None:
        self.fake = FakeVoice()
        self.connections = self.fake.connections

    async def open(self, setup: Any) -> Any:
        conn = await self.fake.open(setup)
        asyncio.get_running_loop().create_task(self.script(conn))
        return conn

    async def script(self, conn: Any) -> None:
        while len(conn.audio) < 5:  # the browser's microphone is streaming
            conn.audio_arrived.clear()
            await conn.audio_arrived.wait()
        args = {"category": "smartwatches", "sort": "price_asc"}
        conn.emit(
            InputText("show me smartwatches"), ToolCalls((ToolCall("c1", "search_products", args),))
        )
        await asyncio.wait_for(conn.replied.wait(), 10)
        tone = b"\x00\x10\x00\xf0" * 6000  # 0.5 s at 24 kHz
        conn.emit(AudioOut(tone), OutputText("Here are the smartwatches."), TurnDone())
        await asyncio.sleep(1.0)
        conn.emit(InputText("and the cheapest?"))
        for _ in range(8):  # 4 s of answer, sent faster than it plays
            conn.emit(AudioOut(tone))
        conn.emit(OutputText("The cheapest one is"))
        await asyncio.sleep(1.2)  # the visitor talks over it
        conn.emit(Interrupted(), TurnDone())


def test_voice_turns_show_words_change_the_page_and_stop_at_once_on_barge_in(
    tmp_path: Path,
) -> None:
    voice = ScriptedVoice()
    with shop([], tmp_path, voice=voice) as (page, _):
        mic = page.locator("agent-widget .mic")
        playwright.expect(mic).to_be_visible()
        mic.click()
        playwright.expect(page.locator("agent-widget .msg.user").first).to_have_text(
            "show me smartwatches"
        )
        playwright.expect(page.locator("#category")).to_have_value("smartwatches")
        said = page.locator("agent-widget .msg.assistant")
        playwright.expect(said.first).to_have_text("Here are the smartwatches.")
        playwright.expect(said.nth(1)).to_have_text("The cheapest one is …", timeout=10000)
        # This server takes typed words while voice is on ("ready" says typed).
        assert page.locator("agent-widget .send").is_enabled()
        shot(page, "voice-1-barge-in")
        mic.click()  # stop
        playwright.expect(page.locator("agent-widget .status")).to_have_text(
            "Ask me anything about the shop"
        )
        assert not page.locator("agent-widget .send").is_disabled()

    records = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    metrics = [r for r in records if r["kind"] == "voice_client"]
    cut = [m for m in metrics if m.get("interrupt_to_silence_ms") is not None]
    assert cut, metrics
    # Measured in the browser: the interruption signal to silence in the speakers.
    assert cut[0]["interrupt_to_silence_ms"] < 300
    turns = [r for r in records if r["kind"] == "voice_turn"]
    assert [t["interrupted"] for t in turns] == [False, True]
    assert turns[0]["tool_calls"][0]["name"] == "search_products"
    session = next(r for r in records if r["kind"] == "voice_session")
    assert session["end"] == "visitor" and session["audio_in_bytes"] > 0


def test_the_orb_look_is_the_microphone_and_another_look_can_be_chosen(tmp_path: Path) -> None:
    voice = ScriptedVoice()
    start = "/test-host/index.html?catalog=/fixture/catalog.json&api={base}&vagent_look=orb"
    with shop([], tmp_path, voice=voice, start=start) as (page, _):
        widget = page.locator("agent-widget")
        # "studio" became the default look in the redesign; the orb is still one to choose.
        playwright.expect(widget).to_have_attribute("data-look", "orb")
        orb = page.locator("agent-widget .stage-orb")
        playwright.expect(orb).to_be_visible()  # in view before voice starts: it invites a tap
        # A site's light colours do not turn the dark look light; its accent still applies.
        text = page.evaluate(
            """() => { const w = document.querySelector('agent-widget');
                 w.style.setProperty('--va-text', '#111111');
                 return getComputedStyle(w.shadowRoot.querySelector('.panel')).color; }"""
        )
        assert text == "rgb(245, 243, 255)"
        # A face can be mounted on the orb: an empty slot until something is put in it.
        face = page.locator("agent-widget .face")
        playwright.expect(face).to_be_hidden()
        page.evaluate(
            "document.querySelector('agent-widget').faceSlot.append(document.createElement('i'))"
        )
        assert (
            page.evaluate(
                "getComputedStyle(document.querySelector('agent-widget').faceSlot).display"
            )
            == "grid"
        )
        mic = page.locator("agent-widget .mic")
        orb.click()
        playwright.expect(mic).to_have_attribute("aria-pressed", "true")
        playwright.expect(widget).to_have_attribute("data-voice", "speaking", timeout=10000)
        mic.click()  # stop
        playwright.expect(mic).to_have_attribute("aria-pressed", "false")
        page.goto(page.url.replace("vagent_look=orb", "vagent_look=classic"))
        playwright.expect(widget).to_have_attribute("data-look", "classic")
        page.locator("agent-widget .launcher").click()
        playwright.expect(orb).to_be_hidden()  # shown there only while voice is on


def test_a_site_can_give_the_assistant_a_face_with_a_greeting_once(tmp_path: Path) -> None:
    start = (
        "/test-host/index.html?catalog=/fixture/catalog.json&api={base}&vagent_avatar=saudi-youth"
    )
    with shop([], tmp_path, start=start) as (page, _):
        widget = page.locator("agent-widget")
        playwright.expect(widget).to_have_attribute("data-avatar", "saudi-youth")
        playwright.expect(page.locator("agent-widget .face svg")).to_have_count(1)
        # A new visit: the launcher shows the face, and a greeting points at it.
        page.evaluate("sessionStorage.removeItem('vagent:demo-electronics:greeted')")
        page.reload()
        playwright.expect(page.locator("agent-widget .launcher-face svg")).to_have_count(1)
        greeting = page.locator("agent-widget .greeting")
        playwright.expect(greeting).to_be_visible()
        page.locator("agent-widget .greeting-text").click()  # it opens the conversation
        playwright.expect(page.locator("agent-widget .panel")).to_be_visible()
        playwright.expect(greeting).to_be_hidden()
        page.locator("agent-widget .close").click()
        page.reload()  # once per visit
        page.wait_for_timeout(1600)
        playwright.expect(greeting).to_be_hidden()
        page.goto(page.url.replace("vagent_avatar=saudi-youth", "vagent_avatar=off"))
        playwright.expect(widget).not_to_have_attribute("data-avatar", "saudi-youth")
        playwright.expect(page.locator("agent-widget .launcher-face svg")).to_have_count(0)


def test_voice_comes_back_after_the_service_restarts(tmp_path: Path) -> None:
    # A release restarts the service: the socket closes (1012) and ticket calls fail for a
    # few seconds. The widget must keep asking and reopen the same conversation.
    voice = FakeVoice()
    sockets: list[Any] = []
    failing = {"left": 0, "calls": 0}

    def route_socket(ws: Any) -> None:
        sockets.append((ws, ws.connect_to_server()))

    def route_ticket(route: Any) -> None:
        failing["calls"] += 1
        if failing["left"]:
            failing["left"] -= 1
            route.fulfill(status=502, body="<html>bad gateway</html>")
        else:
            route.continue_()

    with shop([], tmp_path, voice=voice) as (page, _):
        page.route_web_socket("**/api/v1/voice/ws", route_socket)
        page.route("**/api/v1/voice/tickets", route_ticket)
        mic = page.locator("agent-widget .mic")
        mic.click()
        playwright.expect(mic).to_have_attribute("aria-pressed", "true")
        deadline = time.monotonic() + 10
        while not voice.connections and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert len(voice.connections) == 1
        # Restarted during a conversation: the widget has its session (ready) by then.
        playwright.expect(page.locator("agent-widget")).to_have_attribute("data-voice", "listening")
        first_calls = failing["calls"]

        failing["left"] = 3  # the service is down for the next three ticket calls
        browser_side, server_side = sockets[0]
        server_side.close(code=1012, reason="service restart")
        browser_side.close(code=1012, reason="service restart")
        deadline = time.monotonic() + 20
        while len(voice.connections) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(200)

        assert len(voice.connections) == 2, failing
        assert failing["calls"] - first_calls == 4  # three failures, then a ticket
        playwright.expect(mic).to_have_attribute("aria-pressed", "true")
        mic.click()  # stop
        playwright.expect(mic).to_have_attribute("aria-pressed", "false")


def test_a_reply_cut_by_a_dropped_connection_is_silenced_and_not_timed_as_a_barge_in(
    tmp_path: Path,
) -> None:
    # The connection drops while a reply plays: the widget silences it and reconnects. The
    # silence is the network's, not the visitor's: the next turn reports no interruption.
    voice = FakeVoice()
    sockets: list[Any] = []
    tone = b"\x00\x10\x00\xf0" * 6000  # 0.5 s at 24 kHz

    def route_socket(ws: Any) -> None:
        sockets.append((ws, ws.connect_to_server()))

    with shop([], tmp_path, voice=voice) as (page, _):
        page.route_web_socket("**/api/v1/voice/ws", route_socket)
        page.locator("agent-widget .mic").click()
        widget = page.locator("agent-widget")
        playwright.expect(widget).to_have_attribute("data-voice", "listening")
        first = voice.connections[0]
        first.emit(InputText("tell me about watches"), *[AudioOut(tone)] * 8)  # 4 s of reply
        playwright.expect(widget).to_have_attribute("data-voice", "speaking")
        browser_side, server_side = sockets[0]
        server_side.close(code=1006)
        browser_side.close(code=1006)
        deadline = time.monotonic() + 10
        while len(voice.connections) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert len(voice.connections) == 2
        playwright.expect(widget).to_have_attribute("data-voice", "listening")
        voice.connections[1].emit(InputText("and the cheapest?"), AudioOut(tone), TurnDone())
        page.wait_for_timeout(1500)  # the reply plays and its timings are reported
        page.locator("agent-widget .mic").click()  # stop

    records = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    metrics = [r for r in records if r["kind"] == "voice_client"]
    assert metrics, records
    assert all(m.get("interrupt_to_silence_ms") is None for m in metrics), metrics
    turns = [r for r in records if r["kind"] == "voice_turn"]
    assert len({t["session_id"] for t in turns}) == 1  # one conversation across the drop


def test_a_dead_link_that_closes_nothing_is_noticed_and_voice_reconnects(tmp_path: Path) -> None:
    # A phone changes network: nothing arrives either way and neither side sees a close. The
    # widget's pings go unanswered: it gives the socket up and opens a new one on the same
    # conversation, instead of showing "listening" to a link that is gone.
    voice = FakeVoice()
    dead = {"on": False}

    def route_socket(ws: Any) -> None:
        server = ws.connect_to_server()
        ws.on_message(lambda m: None if dead["on"] else server.send(m))
        server.on_message(lambda m: None if dead["on"] else ws.send(m))

    with shop([], tmp_path, voice=voice) as (page, _):
        page.route_web_socket("**/api/v1/voice/ws", route_socket)
        page.locator("agent-widget .mic").click()
        widget = page.locator("agent-widget")
        playwright.expect(widget).to_have_attribute("data-voice", "listening")
        page.wait_for_timeout(2500)  # a ping answered: the server keeps the link alive
        dead["on"] = True
        deadline = time.monotonic() + 15
        while len(voice.connections) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(200)
            if (
                len(voice.connections) < 2
                and page.locator("agent-widget").get_attribute("data-voice") == "reconnecting"
            ):
                dead["on"] = False  # the new socket goes through
        assert len(voice.connections) == 2
        playwright.expect(widget).to_have_attribute("data-voice", "listening")
        page.locator("agent-widget .mic").click()  # stop

    records = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    sessions = [r for r in records if r["kind"] == "voice_session"]
    assert len({s["session_id"] for s in sessions}) == 1  # the same conversation


WOO = "/test-host/woo/shop.html"


def test_on_a_woocommerce_shop_the_agent_opens_the_product_with_its_option(
    tmp_path: Path,
) -> None:
    """The page-actions bridge: the shop's own product page opens in the tab with the asked
    option selected and framed; the widget (and so a voice conversation) is the same element."""
    opened = [
        ToolCall(
            "c1", "open_page", {"page": "product", "product_id": "NB-PH-001", "variant": "512"}
        )
    ]
    with shop([[opened, "Here it is, with 512 GB."]], tmp_path, start=WOO) as (page, _):
        page.evaluate("window.__widget = document.querySelector('agent-widget')")
        ask(page, "open the S23 Ultra with 512")
        page.wait_for_function("document.body.classList.contains('single-product')")
        assert page.url.endswith("/test-host/woo/product.html")
        assert page.locator("#pa_storage").input_value() == "512-gb"
        assert page.evaluate("window.__widget === document.querySelector('agent-widget')")
        assert rings(page) == ["NB-PH-001"]
        shot(page, "woo-1-product-option")
        page.go_back()  # the shop's listing again, in the tab
        page.wait_for_function("document.body.classList.contains('archive')")
        assert page.evaluate("window.__widget === document.querySelector('agent-widget')")
    assert ("navigate", "done") in [(a["type"], a["status"]) for a in acks(tmp_path)]


def test_asked_to_see_a_policy_the_shops_own_page_opens_at_its_section(tmp_path: Path) -> None:
    """The answer stays in the chat; asked to see it, the shop's page for that policy opens in
    the tab and its section is framed. A topic the shop declares no page for moves nothing."""
    asked = [ToolCall("c1", "get_policy", {"topic": "warranty", "show_page": True})]
    other = [ToolCall("c2", "get_policy", {"topic": "shipping", "show_page": True})]
    with shop([[asked, "Two years."], [other, "Free over 299."]], tmp_path, start=WOO) as (page, _):
        ask(page, "show me the warranty policy")
        page.wait_for_function("location.pathname.endsWith('/returns.html')")
        assert rings(page) == ["warranty"]
        shot(page, "woo-2-policy-section")
        ask(page, "and shipping?")
        assert page.url.endswith("/returns.html")  # no page declared for shipping: stays put
    statuses = [(a["type"], a["status"]) for a in acks(tmp_path)]
    assert statuses[:2] == [("navigate", "done"), ("navigate", "rejected")]


def test_the_language_switch_sets_the_widget_and_the_reply_language(tmp_path: Path) -> None:
    with shop([["Hello."], ["أهلًا"]], tmp_path, start=WOO, lang=None) as (page, model):
        english = page.locator("agent-widget .langs [data-lang=en]")
        arabic = page.locator("agent-widget .langs [data-lang=ar]")
        # An English page (<html lang="en">) on an Arabic site: the site's language first.
        playwright.expect(arabic).to_have_attribute("aria-pressed", "true")
        english.click()
        playwright.expect(english).to_have_attribute("aria-pressed", "true")
        ask(page, "مرحبا")
        arabic.click()
        playwright.expect(arabic).to_have_attribute("aria-pressed", "true")
        assert (
            page.locator("agent-widget textarea").get_attribute("placeholder") == "اسأل عن أي منتج…"
        )
        ask(page, "hello")
        assert page.evaluate("localStorage.getItem('vagent:demo-electronics:lang')") == "ar"
    # Each reply follows the switch, not the language the visitor wrote in.
    assert "chose English" in model.calls[0][0] and "chose Arabic" in model.calls[1][0]


# ---- phases, minimise, sheet and move -----------------------------------------------------

WIDGET = "document.querySelector('agent-widget')"
# Every data-phase the widget takes from now on, with the time it took it.
RECORD_PHASES = f"""() => {{ const w = {WIDGET};
  window.__phases = [[w.dataset.phase, performance.now()]];
  new MutationObserver(() => {{ if (window.__phases.at(-1)[0] !== w.dataset.phase)
    window.__phases.push([w.dataset.phase, performance.now()]); }})
  .observe(w, {{ attributes: true, attributeFilter: ['data-phase'] }}); }}"""


def box(page: Any, selector: str) -> dict[str, float]:
    return dict(page.locator(f"agent-widget {selector}").bounding_box())


def settled(page: Any) -> None:
    """The panel is open and its animation (opening, or a change of height) is over. During it
    the panel is moved and scaled, so a position or a drag is off by some pixels."""
    page.locator("agent-widget .panel").wait_for()
    page.evaluate(
        f"""() => Promise.all({WIDGET}.shadowRoot.querySelector('.panel')
            .getAnimations().map((a) => a.finished))"""
    )


def drag(page: Any, selector: str, to: tuple[float, float]) -> None:
    """A pointer drag from the middle of the widget's `selector` to `to`, in small steps."""
    b = box(page, selector)
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    page.mouse.down()
    page.mouse.move(*to, steps=8)
    page.mouse.up()


LISTENING = re.compile("^(listening|hearing)$")


def start_voice(page: Any) -> None:
    page.locator("agent-widget .mic").click()
    playwright.expect(page.locator("agent-widget")).to_have_attribute("data-voice", "listening")


def test_the_phase_follows_voice_with_a_beat_on_interruption(tmp_path: Path) -> None:
    with shop([], tmp_path, voice=ScriptedVoice()) as (page, _):
        widget = page.locator("agent-widget")
        page.evaluate(RECORD_PHASES)
        start_voice(page)
        playwright.expect(widget).to_have_attribute("data-phase", "speaking", timeout=10000)
        playwright.expect(page.locator("agent-widget .msg.assistant").nth(1)).to_have_text(
            "The cheapest one is …", timeout=10000
        )
        playwright.expect(widget).to_have_attribute("data-phase", LISTENING)
        page.locator("agent-widget .mic").click()  # stop
        playwright.expect(widget).to_have_attribute("data-phase", "idle")
        seen = page.evaluate("window.__phases")
    names = [name for name, _ in seen]
    assert names[:3] == ["idle", "opening", "listening"]
    assert "speaking" in names and names[-1] == "idle"
    # The interruption is a visible beat after the agent spoke, then back to listening (the
    # fake microphone's tone may count as the visitor's speech: "hearing").
    cut = names.index("interrupted")
    assert names[cut - 1] == "speaking" and LISTENING.match(names[cut + 1])
    assert 600 <= seen[cut + 1][1] - seen[cut][1] < 1500


def test_typed_words_during_voice_go_into_the_live_conversation_when_the_server_takes_them(
    tmp_path: Path,
) -> None:
    with shop([], tmp_path, voice=FakeVoice()) as (page, _):
        start_voice(page)
        box, send = page.locator("agent-widget textarea"), page.locator("agent-widget .send")
        # This server announces typed words at "ready": the field stays a live one, and the
        # words go into the voice link once while voice stays on (the bubble comes back from
        # the server as "heard", not drawn here).
        playwright.expect(box).to_have_attribute("placeholder", "Type here, voice stays on…")
        playwright.expect(send).to_be_enabled()
        page.evaluate(
            f"""() => {{ const w = {WIDGET}; window.__sent = [];
                 const send = w.voice.send.bind(w.voice);
                 w.voice.send = (m) => {{ window.__sent.push(m); send(m); }}; }}"""
        )
        box.fill("and the cheapest?")
        box.press("Enter")
        playwright.expect(box).to_have_value("")
        sent = page.evaluate("window.__sent.filter((m) => m.type === 'text')")
        assert sent == [{"type": "text", "text": "and the cheapest?"}]
        assert page.evaluate(f"{WIDGET}.voice.active && !{WIDGET}.busy")
        page.locator("agent-widget .mic").click()  # stop: the composer is the text one again
        playwright.expect(box).to_have_attribute("placeholder", re.compile("^(?!Type here)"))
        playwright.expect(send).to_be_enabled()


def test_when_voice_is_refused_the_visitor_is_offered_typing_and_a_retry(tmp_path: Path) -> None:
    voice = FakeVoice()
    voice.refuse(ModelError("rejected", "bad key"))
    with shop([], tmp_path, voice=voice) as (page, _):
        widget = page.locator("agent-widget")
        page.locator("agent-widget .mic").click()
        playwright.expect(widget).to_have_attribute("data-phase", "text-fallback")
        alert = page.locator("agent-widget .alert")
        playwright.expect(alert).to_contain_text("Voice unavailable — type instead")
        focused = page.evaluate(f"{WIDGET}.shadowRoot.activeElement?.localName")
        assert focused == "textarea"  # the caret is where they type
        shot(page, "voice-text-fallback")
        alert.locator(".alert-retry").click()  # the provider takes it this time
        playwright.expect(widget).to_have_attribute("data-phase", LISTENING)
        playwright.expect(alert).to_be_hidden()
        page.locator("agent-widget .mic").click()
        playwright.expect(widget).to_have_attribute("data-phase", "idle")


def test_minimising_keeps_voice_running_and_the_pill_brings_the_panel_back(
    tmp_path: Path,
) -> None:
    voice = FakeVoice()
    with shop([], tmp_path, voice=voice) as (page, _):
        widget = page.locator("agent-widget")
        start_voice(page)
        page.locator("agent-widget .minimise").click()
        pill = page.locator("agent-widget .pill")
        playwright.expect(pill).to_be_visible()
        # Live either way: the fake microphone's tone may count as the visitor's speech.
        playwright.expect(pill).to_contain_text(re.compile("Listening…|Hearing you…"))
        playwright.expect(page.locator("agent-widget .panel")).to_be_hidden()
        page.wait_for_timeout(800)
        assert widget.get_attribute("data-voice") == "listening"
        assert len(voice.connections) == 1 and not voice.connections[0].closed
        shot(page, "minimised-pill")
        pill.focus()
        page.keyboard.press("Enter")
        playwright.expect(page.locator("agent-widget .panel")).to_be_visible()
        playwright.expect(pill).to_be_hidden()
        assert widget.get_attribute("data-voice") == "listening"
        page.locator("agent-widget .mic").click()
        playwright.expect(widget).to_have_attribute("data-voice", "off")


def test_on_a_phone_the_sheet_snaps_and_drops_to_a_peek_bar(tmp_path: Path) -> None:
    with shop([], tmp_path, viewport=(390, 844)) as (page, _):
        widget = page.locator("agent-widget")
        playwright.expect(widget).to_have_attribute("data-sheet", "half")
        settled(page)
        assert abs(box(page, ".panel")["height"] - 844 * 0.55) < 3
        assert box(page, ".log")["height"] >= 220  # a compact stage leaves room to read
        touch = page.evaluate(
            f"getComputedStyle({WIDGET}.shadowRoot.querySelector('.handle')).touchAction"
        )
        assert touch == "none"  # the drag never fights the page's scrolling
        drag(page, ".handle", (195, 10))
        playwright.expect(widget).to_have_attribute("data-sheet", "full")
        page.wait_for_timeout(400)
        panel = box(page, ".panel")
        assert panel["y"] == 16 and panel["height"] == 844 - 32
        drag(page, "h2", (195, 420))  # the header drags too
        playwright.expect(widget).to_have_attribute("data-sheet", "half")
        drag(page, ".handle", (195, 830))  # below the half sheet: the peek bar
        playwright.expect(page.locator("agent-widget .pill")).to_be_visible()
        pill = box(page, ".pill")
        assert pill["height"] == 52 and pill["width"] <= 290
        playwright.expect(page.locator("agent-widget .launcher")).to_be_hidden()
        shot(page, "phone-peek")
        drag(page, ".pill", (195, 500))
        playwright.expect(page.locator("agent-widget .panel")).to_be_visible()
        playwright.expect(widget).not_to_have_attribute("data-minimised", "")


def test_on_a_phone_a_page_wider_than_the_screen_does_not_push_the_sheet_off_it(
    tmp_path: Path,
) -> None:
    # The test host's header is wider than 390 px: a phone browser widens its layout viewport to
    # fit it, and a sheet sized by the layout viewport would hide its close button off screen.
    with shop([], tmp_path, viewport=(390, 844), mobile=True) as (page, _):
        settled(page)
        seen = page.evaluate("visualViewport.offsetLeft + visualViewport.width")
        assert page.evaluate("document.documentElement.scrollWidth") > seen  # the page is too wide
        for part in (".panel", ".close", ".send"):
            assert box(page, part)["x"] + box(page, part)["width"] <= seen + 1, part
        page.locator("agent-widget .close").dispatch_event("click")
        launcher = box(page, ".launcher")
        assert launcher["x"] >= 0 and launcher["x"] + launcher["width"] <= seen + 1


def test_the_panel_moves_sideways_by_its_header_stays_on_screen_and_is_kept(
    tmp_path: Path,
) -> None:
    # The redesign docks the panel above the bottom edge: a drag moves it sideways only.
    key = "vagent:demo-electronics:pos"
    with shop([], tmp_path) as (page, _):
        settled(page)
        docked = box(page, ".panel")["y"]
        drag(page, "h2", (-400, -400))  # far off the left: kept inside, height unchanged
        panel = box(page, ".panel")
        assert (panel["x"], panel["y"]) == (16, docked)
        assert box(page, ".launcher")["x"] == 16
        page.locator("agent-widget .forget").focus()
        page.keyboard.press("Alt+ArrowRight")
        panel = box(page, ".panel")
        assert panel["x"] == 40
        launcher = box(page, ".launcher")
        assert launcher["x"] + launcher["width"] / 2 == panel["x"] + panel["width"] / 2
        page.reload()  # kept for this site
        page.locator("agent-widget .launcher").click()
        page.wait_for_timeout(600)
        assert box(page, ".panel")["x"] == 40
        drag(page, "h2", (3000, 3000))
        page.set_viewport_size({"width": 900, "height": 700})  # a smaller window: still inside
        page.wait_for_function("innerWidth === 900")  # its resize event has run by then
        panel = box(page, ".panel")
        assert panel["x"] + panel["width"] == 900 - 16
        assert panel["y"] >= 16 and panel["y"] + panel["height"] <= 700 - 16
        page.locator("agent-widget h2").dblclick()  # back to its corner
        panel = box(page, ".panel")
        assert panel["x"] + panel["width"] == 900 - 20
        assert page.evaluate(f"localStorage.getItem('{key}')") is None


# A browser recognizer that only counts: the server's words ("partial") must replace it.
FAKE_RECOGNIZER = """
window.__rec = { starts: 0, aborts: 0 };
class FakeRecognizer {
  start() { window.__rec.starts += 1; }
  abort() { window.__rec.aborts += 1; setTimeout(() => this.onend?.(), 0); }
}
FakeRecognizer.prototype.processLocally = false;
FakeRecognizer.available = async () => "available";
window.SpeechRecognition = FakeRecognizer;
"""


def test_the_servers_live_words_replace_the_browsers_recognizer(tmp_path: Path) -> None:
    sockets: list[Any] = []

    def route_socket(ws: Any) -> None:
        sockets.append(ws)
        ws.connect_to_server()

    with shop([], tmp_path, voice=FakeVoice()) as (page, _):
        page.add_init_script(FAKE_RECOGNIZER)
        page.route_web_socket("**/api/v1/voice/ws", route_socket)
        page.reload()
        page.locator("agent-widget .launcher").click()
        start_voice(page)
        page.wait_for_function("window.__rec.starts === 1")
        # The words show in the visitor's bubble only: the caption under the orb was removed
        # on purpose, so it is no longer checked here.
        browser = sockets[0]
        browser.send(json.dumps({"type": "partial", "text": "show me"}))
        interim = page.locator("agent-widget .msg.user.interim")
        playwright.expect(interim).to_have_text("show me")
        browser.send(json.dumps({"type": "something_new"}))  # unknown: ignored
        browser.send(json.dumps({"type": "partial", "text": "show me smart watches"}))
        playwright.expect(interim).to_have_text("show me smart watches")  # replaced, not added
        playwright.expect(interim).to_have_count(1)
        # Stopped once, and not started again for this session.
        assert page.evaluate("window.__rec") == {"starts": 1, "aborts": 1}
        page.locator("agent-widget .mic").click()


def test_the_language_switches_during_voice_without_stopping_it(tmp_path: Path) -> None:
    with shop([], tmp_path, voice=FakeVoice()) as (page, _):
        start_voice(page)
        page.locator("agent-widget .langs [data-lang=ar]").click()
        widget = page.locator("agent-widget")
        playwright.expect(widget).to_have_attribute("dir", "rtl")
        playwright.expect(widget).to_have_attribute("data-voice", "listening")  # still on
        assert page.locator("agent-widget textarea").get_attribute("placeholder") != ""
        page.locator("agent-widget .mic").click()


# A shop's checkout answers, kept in the page: the widget's checkout calls go to it.
FAKE_CHECKOUT = """() => {
  const w = document.querySelector('agent-widget');
  const line = (key, name, quantity) => ({ key, product_id: key, name, options: {}, quantity,
    unit_price: 10, line_total: 10 * quantity });
  const shop = { lines: [line('a', 'Speaker', 1), line('b', 'Cable', 2)], address: {}, rate: '' };
  const rates = () => (shop.address.city ? [{ package_id: 0, rate_id: 'flat', name: 'Flat rate',
    price: 5, selected: shop.rate === 'flat' }] : []);
  const view = () => ({ lines: shop.lines, coupons: [], needs_shipping: true,
    payment_methods: ['cod'], shipping_rates: rates(),
    address: { first_name: '', last_name: '', email: '', phone: '', address_1: '', city: '',
               postcode: '', ...shop.address },
    totals: { items: 30, discount: 0, shipping: 0, tax: 0, total: 30, currency: 'USD' } });
  const answer = () => ({ ok: true, status: 200,
    data: { view: view(), revision: JSON.stringify(view()) } });
  const setQuantity = (key, quantity) => {
    shop.lines = shop.lines.map((l) => (l.key === key ? line(l.key, l.name, quantity) : l));
  };
  window.fakeShop = { setQuantity };
  w.checkout.api = { checkout: async (path, body) => {
    if (path === '/details' && body.address) shop.address = body.address;
    if (path === '/details' && body.rate_id) shop.rate = body.rate_id;
    if (path === '/cart' && body.op === 'set_quantity') setQuantity(body.value, body.quantity);
    return answer();
  } };
}"""


def test_the_guided_checkout_has_four_steps_and_follows_a_cart_changed_outside_it(
    tmp_path: Path,
) -> None:
    with shop([], tmp_path) as (page, _):
        page.evaluate(FAKE_CHECKOUT)
        page.evaluate("() => document.querySelector('agent-widget').effects.onCheckout()")
        co = page.locator("agent-widget dialog.va-checkout")
        playwright.expect(co.locator(".va-checkout-steps li")).to_have_count(4)
        names = co.locator(".va-step-name").all_inner_texts()
        assert names == ["Items", "Delivery", "Payment", "Confirm"]
        playwright.expect(co.locator(".va-line")).to_have_count(2)
        # The visitor's own change is not marked; one made outside the checkout is, briefly.
        co.locator(".va-line").first.locator(".va-step").last.click()
        playwright.expect(co.locator(".va-line output").first).to_have_text("2")
        assert co.locator(".va-touched").count() == 0
        page.evaluate("() => window.fakeShop.setQuantity('b', 3)")
        page.evaluate("() => document.querySelector('agent-widget').checkout.sync()")
        changed = co.locator('.va-line[data-key="b"]')
        playwright.expect(changed.locator("output")).to_have_text("3")
        playwright.expect(changed).to_have_class(re.compile("va-touched"))
        playwright.expect(co.locator(".va-touched")).to_have_count(0, timeout=4000)  # it fades
        # Details and delivery are one step: the rates follow the saved address.
        co.locator(".va-next").click()
        playwright.expect(co.locator(".va-next")).to_have_text("Continue to payment")
        details = {"first_name": "Ann", "last_name": "Lee", "phone": "555", "email": "a@b.co"}
        for name, value in {**details, "city": "Town", "address_1": "1 Road"}.items():
            co.locator(f"input[name={name}]").fill(value)
        co.locator(".va-next").click()
        playwright.expect(co.locator(".va-pay-hint")).to_be_visible()  # a rate must be chosen
        co.locator(".va-option", has_text="Flat rate").click()
        playwright.expect(co.locator(".va-option.selected")).to_have_count(1)
        co.locator(".va-next").click()
        co.locator(".va-option[data-method=cod]").click()
        co.locator(".va-next").click()
        playwright.expect(co.locator(".va-place")).to_contain_text("Place order")
        current = co.locator(".va-checkout-steps li.current .va-step-name")
        playwright.expect(current).to_have_text("Confirm")


def test_esc_in_the_guided_checkout_and_the_assistants_x_close_it_at_its_step(
    tmp_path: Path,
) -> None:
    with shop([], tmp_path) as (page, _):
        page.evaluate(FAKE_CHECKOUT)
        open_checkout = "() => document.querySelector('agent-widget').effects.onCheckout()"
        page.evaluate(open_checkout)
        co = page.locator("agent-widget dialog.va-checkout")
        co.locator(".va-next").click()
        playwright.expect(co.locator(".va-next")).to_have_text("Continue to payment")
        page.keyboard.press("Escape")
        playwright.expect(co).to_be_hidden()
        page.evaluate(open_checkout)
        playwright.expect(co.locator(".va-next")).to_have_text("Continue to payment")
        page.locator("agent-widget .close").click()
        playwright.expect(co).to_be_hidden()
        playwright.expect(page.locator("agent-widget .launcher")).to_be_visible()


def test_comparison_steps_go_on_from_the_last_row_after_differences_only(tmp_path: Path) -> None:
    with shop([], tmp_path) as (page, _):
        steps = page.evaluate("""async () => {
          const c = document.querySelector('agent-widget').effects.comparison;
          const row = (criterion, values) => ({ criterion, label: criterion, values });
          await c.run({ type: 'show_comparison', comparison_id: 'C1', product_ids: ['a', 'b'],
            products: [{ product_id: 'a', name: 'A' }, { product_id: 'b', name: 'B' }],
            criteria: ['brand', 'battery', 'weight', 'price'],
            rows: [row('brand', ['X', 'X']), row('battery', ['1', '2']), row('weight', ['1', '2']),
                   row('price', ['1', '2'])] }, {}, () => null);
          const go = async (type, extra = {}) => {
            const ack = await c.run({ type, comparison_id: 'C1', ...extra }, {}, () => null);
            return ack.status + ' ' + (c.criterion ?? '-') + ' ' + c.progress.textContent;
          };
          return [
            await go('focus_criterion', { criterion: 'weight' }),
            (c.cancelCues(), c.criterion ?? '-'),  // the agent's sentence ended: no focus shown
            await go('filter_comparison', { differences_only: true }),
            await go('next_comparison_criterion'),
            await go('previous_comparison_criterion'),
            await go('previous_comparison_criterion'),
            await go('previous_comparison_criterion'),
            await go('filter_comparison', { differences_only: false }),
            await go('focus_criterion', { criterion: 'brand' }),
            await go('filter_comparison', { differences_only: true }),
            await go('next_comparison_criterion'),
          ];
        }""")
        assert steps == [
            "done weight 3 / 4",
            "-",
            "done - 0 / 3",
            "done price 3 / 3",  # after weight, not the first shown row
            "done weight 2 / 3",
            "done battery 1 / 3",
            "skipped battery 1 / 3",
            "done battery 2 / 4",
            "done brand 1 / 4",
            "done - 0 / 3",  # brand is hidden: the next shown row after it
            "done battery 1 / 3",
        ]


def test_the_assistants_checkout_change_is_re_read_moved_to_and_marked(tmp_path: Path) -> None:
    with shop([], tmp_path) as (page, _):
        page.evaluate(FAKE_CHECKOUT)
        w = "document.querySelector('agent-widget')"
        page.evaluate(f"() => {w}.effects.onCheckout()")
        co = page.locator("agent-widget dialog.va-checkout")
        playwright.expect(co.locator(".va-line")).to_have_count(2)
        state = page.evaluate(f"() => {w}.checkout.state()")
        assert state["open"] and state["step"] == "cart"
        assert {"first_name", "city", "rate", "payment"} <= set(state["missing"])
        # The backend filled the city and moved the visitor on: the newest view, that step,
        # the field marked; the command's own payload is never shown.
        page.evaluate("() => window.fakeShop.setQuantity('a', 4)")
        ack = page.evaluate(
            f"""() => {w}.effects.run({{ type: 'checkout_updated', changed: ['line:a'],
                 step: 'shipping' }}, {{}})"""
        )
        assert ack["status"] == "done"
        playwright.expect(co.locator(".va-checkout-steps li.current .va-step-name")).to_have_text(
            "Delivery"
        )
        assert page.evaluate(f"() => {w}.checkout.state().step") == "shipping"
        page.evaluate(f"() => {w}.checkout.go(0)")
        playwright.expect(co.locator('.va-line[data-key="a"] output')).to_have_text("4")
        # Closed, nothing opens.
        page.evaluate(f"() => {w}.checkout.close()")
        ack = page.evaluate(
            f"() => {w}.effects.run({{ type: 'checkout_updated', changed: [] }}, {{}})"
        )
        assert ack["status"] == "skipped" and not page.evaluate(f"() => {w}.checkout.open")


def test_a_product_sheet_the_agent_opened_goes_once_the_conversation_moves_on(
    tmp_path: Path,
) -> None:
    phones = search(category="smartphones", brand="samsung", sort="price_asc")
    sheet = [ToolCall("c1", "open_quick_view", {"product_id": "NB-PH-002"})]
    scripts: list[list[Step]] = [
        [phones, "Here are the Samsung phones."],
        [sheet, "Here is the Galaxy S22 Ultra."],
        ["The Galaxy S22 Ultra has a 5000 mAh battery."],  # still about it: the sheet stays
        ["You can return an order within 14 days."],  # another subject: the sheet goes
        ["Delivery takes two days."],
    ]
    with shop(scripts, tmp_path) as (page, _):
        page.locator("agent-widget .expand").click()
        ask(page, "Samsung phones?")
        open_sheet = page.locator("agent-widget .ws-sheet:not([hidden])")
        ask(page, "show me the S22 Ultra")
        assert open_sheet.get_attribute("data-product-id") == "NB-PH-002"
        ask(page, "and its battery?")
        assert open_sheet.count() == 1
        ask(page, "what is your return policy?")
        page.wait_for_timeout(300)
        assert open_sheet.count() == 0
        # One the visitor opened is theirs: a reply about something else leaves it.
        page.locator('agent-widget .card[data-product-id="NB-PH-001"] .ws-details').last.click()
        assert open_sheet.get_attribute("data-product-id") == "NB-PH-001"
        ask(page, "how fast is delivery?")
        page.wait_for_timeout(300)
        assert open_sheet.count() == 1


# Every frame drawn on the page, in order (a product framed twice shows twice).
FRAMES_SEEN = """() => { window.framesSeen = [];
  new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes)
    if (n.classList?.contains('ring')) window.framesSeen.push(n.dataset.productId); })
  .observe(document.querySelector('agent-widget').shadowRoot,
           { childList: true, subtree: true }); }"""


def kept_marks(page: Any) -> list[tuple[str, str]]:
    marks = page.locator('agent-widget .fx .mark[data-state="kept"]')
    return [
        (str(i), str(n))
        for i, n in marks.evaluate_all("ms => ms.map(m => [m.dataset.productId, m.innerText])")
    ]


def test_products_a_reply_talks_about_stay_marked_together_until_the_talk_moves_on(
    tmp_path: Path,
) -> None:
    reply = "Two picks: Galaxy S22 Ultra and Samsung Galaxy Z Flip3 5G."
    phones = search(category="smartphones", brand="samsung", sort="price_asc")
    scripts: list[list[Step]] = [[phones, reply], ["Delivery takes two days."]]
    with shop(scripts, tmp_path) as (page, _):
        page.evaluate(FRAMES_SEEN)
        ask(page, "Samsung phones?")
        # The server sends the set again as the reply names one more: the presentation goes on
        # from there (each product framed once), and when it is over both stay marked.
        page.wait_for_function(
            """() => document.querySelector('agent-widget').shadowRoot
                 .querySelectorAll('.fx .mark[data-state="kept"]').length === 2""",
            timeout=15000,
        )
        assert sorted(kept_marks(page)) == [("NB-PH-002", "1"), ("NB-PH-003", "2")]
        assert rings(page) == []
        assert page.evaluate("window.framesSeen") == ["NB-PH-002", "NB-PH-003"]
        shot(page, "kept-set")
        ask(page, "how fast is delivery?")
        page.wait_for_timeout(300)
        assert kept_marks(page) == []


def test_in_the_workspace_the_cards_a_reply_talks_about_stay_marked_together(
    tmp_path: Path,
) -> None:
    reply = "Two picks: Galaxy S22 Ultra and Samsung Galaxy Z Flip3 5G."
    phones = search(category="smartphones", brand="samsung", sort="price_asc")
    with shop([[phones, reply]], tmp_path) as (page, _):
        page.locator("agent-widget .expand").click()
        ask(page, "Samsung phones?")
        page.wait_for_function(
            """() => document.querySelector('agent-widget').shadowRoot
                 .querySelectorAll('.card.ws-kept').length === 2""",
            timeout=10000,
        )
        kept = page.locator("agent-widget .card.ws-kept").evaluate_all(
            "cs => cs.map(c => [c.dataset.productId, c.dataset.ordinal])"
        )
        assert sorted(map(tuple, kept)) == [("NB-PH-002", "1"), ("NB-PH-003", "2")]
        assert page.locator("agent-widget .card.ws-focus").count() == 0
