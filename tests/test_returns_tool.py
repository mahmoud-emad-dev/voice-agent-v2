"""A return request end to end: the model's tool proposes it, only the visitor's click on the
card (the endpoint, with their token) sends it, once."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from tests.conftest import Postgres, Visitor, needs_postgres
from tests.returns_world import ITEM, PROOF, SITE, WINDOW, Shop
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine
from vagent.adapters.outbound.postgres.returns_workflow import PostgresReturnWorkflows
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.application.interaction import InteractionDispatcher
from vagent.application.returns import ReturnsDesk
from vagent.application.tools.shop import RequestReturnArgs, request_return
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import load_sites
from vagent.config import DatabaseSettings, Settings
from vagent.domain.commerce import OrderItem, OrderView
from vagent.domain.events import ReturnProposed
from vagent.domain.sessions import Session
from vagent.domain.ui_commands import ShowReturnProposal
from vagent.domain.workflows import ReturnRequest
from vagent.main import create_app

pytestmark = pytest.mark.anyio


def order(status: str = "completed") -> OrderView:
    return OrderView(
        order_id=PROOF.order_id,
        status=status,
        items=(OrderItem(name=ITEM, quantity=1),),
        total=1299.0,
        currency="SAR",
        completed_at=datetime.now(UTC) - timedelta(days=2),
    )


ARGS = RequestReturnArgs(
    order_id=PROOF.order_id,
    order_key=PROOF.order_key,
    email=PROOF.email,
    item=ITEM,
    reason="damaged",
)


@needs_postgres
@pytest.mark.parametrize("status", ["completed", "processing"])
async def test_the_tool_proposes_a_card_only_when_the_shop_allows_it(
    postgres: Postgres, status: str
) -> None:
    engine = create_engine(DatabaseSettings(url=SecretStr(postgres.sync_url(postgres.app_url))))
    try:
        await register_sites(engine, load_sites())
        me = await PostgresVisitorStore(engine).create("demo", SITE)
        shop = Shop(order(status), refuse=False)
        session = Session(
            session_id="s" * 20,
            tenant_id="demo",
            site_id=SITE,
            visitor_id=me.visitor_id,
            created_at=datetime.now(UTC),
        )
        context = ToolContext(
            site_id=SITE,
            session=session,
            lang="en",
            returns=PostgresReturnWorkflows(engine, {SITE: ReturnsDesk(shop, WINDOW)}),
        )
        out = await request_return(ARGS, context)
    finally:
        await engine.dispose()

    if status == "processing":
        assert out.result.model_dump() == {"status": "refused", "reason": "not_completed"}
        assert out.events == ()
        return
    assert out.result.status == "awaiting_visitor_confirmation"  # type: ignore[attr-defined]
    (event,) = out.events
    assert isinstance(event, ReturnProposed) and event.item == ITEM
    commands = InteractionDispatcher(None, "SAR", None).on_events([event])
    assert commands == [
        ShowReturnProposal(
            workflow_id=event.workflow_id,
            order_id=PROOF.order_id,
            item=ITEM,
            quantity=1,
            reason="damaged",
        )
    ]
    assert shop.asked == 0  # proposing sends nothing


@needs_postgres
def test_only_the_visitors_click_sends_the_return_once(postgres: Postgres) -> None:
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
    )
    shop = Shop(order(), refuse=False)
    with TestClient(create_app(settings, FakeTextModel())) as client:
        app = client.app
        workflows = PostgresReturnWorkflows(
            app.state.database,  # type: ignore[attr-defined]
            {SITE: ReturnsDesk(shop, WINDOW)},
        )
        app.state.returns = {SITE: workflows}  # type: ignore[attr-defined]
        visitor, other = Visitor(client, SITE), Visitor(client, SITE)
        scope = app.state.tokens.verify(visitor.token)  # type: ignore[attr-defined]
        request = ReturnRequest(proof=PROOF, item=ITEM, reason="damaged")
        started = client.portal.call(workflows.start, scope, None, request)  # type: ignore[union-attr]
        path = f"/api/v1/returns/{started.workflow_id}"

        stranger = other.post(path, json={"decision": "confirm", "idempotency_key": "k" * 16})
        first = visitor.post(path, json={"decision": "confirm", "idempotency_key": "a" * 16})
        again = visitor.post(path, json={"decision": "confirm", "idempotency_key": "b" * 16})
        cancel = visitor.post(path, json={"decision": "cancel", "idempotency_key": "c" * 16})

    assert stranger.status_code == 404
    assert first.status_code == 200 and first.json()["status"] == "completed"
    assert again.json() == first.json() == cancel.json()
    assert shop.asked == 1
