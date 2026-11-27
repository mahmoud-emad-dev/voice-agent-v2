"""The return card in a real browser, over the real workflow on PostgreSQL: the model only
proposes, the visitor's click is what asks the shop, and the card says what came of it."""

from pathlib import Path
from typing import Any

import pytest

import vagent.main
from tests.conftest import Postgres, needs_postgres
from tests.returns_world import ITEM, PROOF, SITE, WINDOW, Shop
from tests.test_browser_e2e import ask, pytestmark, shop
from tests.test_returns_tool import order
from vagent.adapters.outbound.postgres.returns_workflow import PostgresReturnWorkflows
from vagent.application.ports import ToolCall
from vagent.application.returns import ReturnsDesk

__all__ = ["pytestmark"]  # skipped without Chrome, like every browser test

REQUEST = ToolCall(
    "r1",
    "request_return",
    {
        "order_id": PROOF.order_id,
        "order_key": PROOF.order_key,
        "email": PROOF.email,
        "item": ITEM,
        "reason": "damaged",
    },
)


@needs_postgres
@pytest.mark.parametrize(
    ("lang", "button", "said", "asked"),
    [
        ("en", "Request the return", "Return requested (R1042-1)", 1),
        ("ar", "اطلب الإرجاع", "تم طلب الإرجاع (R1042-1)", 1),
        ("en", "Not now", "No return requested", 0),
    ],
)
def test_only_the_click_on_the_card_sends_the_return(
    postgres: Postgres,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    button: str,
    said: str,
    asked: int,
) -> None:
    backend = Shop(order(), refuse=False)

    def returns(_settings: Any, _sites: Any, _commerce: Any, engine: Any) -> dict[str, Any]:
        return {SITE: PostgresReturnWorkflows(engine, {SITE: ReturnsDesk(backend, WINDOW)})}

    monkeypatch.setattr(vagent.main, "build_returns", returns)
    extra = {
        "database": {"url": postgres.sync_url(postgres.app_url)},
        "identity": {"token_secret": "s" * 32},
        "router": {"mode": "rules"},
    }
    scripts: list[Any] = [[[REQUEST], "Please confirm on the card."], ["Use the card."]]
    with shop(scripts, tmp_path, extra=extra) as (page, _):
        page.locator(f"agent-widget .langs [data-lang={lang}]").click()
        ask(page, "I want to return my order, it arrived damaged")
        card = page.locator("agent-widget li.card.offer")
        assert ITEM in card.inner_text()
        ask(page, "yes, return it")  # words are not a confirmation
        assert backend.asked == 0

        card.get_by_role("button", name=button).click()
        card.get_by_text(said).wait_for(timeout=5000)

        assert card.get_by_role("button").count() == 0
    assert backend.asked == asked
