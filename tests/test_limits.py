"""Edge limits: client IP from trusted proxies only, per-IP/site buckets, daily cap, body size."""

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Visitor
from vagent.adapters.inbound.http.limits import LimitExceeded, TurnLimits
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ModelResponse
from vagent.config import LimitSettings, Settings
from vagent.main import create_app

TURN = {"message": "hello"}


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def limits(clock: Clock, **values: int) -> TurnLimits:
    return TurnLimits(LimitSettings(**values), clock)


def test_an_ip_gets_its_rate_then_waits_for_one_token() -> None:
    clock = Clock()
    gate = limits(clock, turns_per_minute_per_ip=2, turns_per_minute_per_site=100)
    gate.admit("1.1.1.1", "s")
    gate.admit("1.1.1.1", "s")
    with pytest.raises(LimitExceeded) as refused:
        gate.admit("1.1.1.1", "s")
    assert (refused.value.scope, refused.value.retry_after_s) == ("ip", 30)
    gate.admit("2.2.2.2", "s")  # another visitor has a bucket of their own
    clock.now += 30
    gate.admit("1.1.1.1", "s")


def test_a_site_limit_holds_across_visitors_and_a_refusal_costs_nothing() -> None:
    clock = Clock()
    gate = limits(clock, turns_per_minute_per_ip=1, turns_per_minute_per_site=2)
    gate.admit("1.1.1.1", "s")
    with pytest.raises(LimitExceeded, match="ip"):
        gate.admit("1.1.1.1", "s")  # refused by its IP: the site's second token stays
    gate.admit("2.2.2.2", "s")
    with pytest.raises(LimitExceeded) as refused:
        gate.admit("3.3.3.3", "s")
    assert refused.value.scope == "site"


def test_the_daily_cap_counts_all_turns_and_opens_at_the_next_utc_day() -> None:
    day = 86400
    clock = Clock(now=20 * day + day - 100)  # 100 s before midnight UTC
    gate = limits(clock, daily_turn_cap=2)
    gate.admit("1.1.1.1", "s")
    gate.admit("2.2.2.2", "t")
    with pytest.raises(LimitExceeded) as refused:
        gate.admit("3.3.3.3", "u")
    assert (refused.value.scope, refused.value.retry_after_s) == ("daily_cap", 100)
    clock.now += 100
    gate.admit("3.3.3.3", "u")


def test_one_site_cannot_spend_the_day_of_the_others() -> None:
    gate = limits(Clock(), daily_turn_cap=3, daily_turn_cap_per_site=2)
    gate.admit("1.1.1.1", "s")
    gate.admit("2.2.2.2", "s")
    with pytest.raises(LimitExceeded, match="site_daily_cap"):
        gate.admit("3.3.3.3", "s")
    gate.admit("3.3.3.3", "t")  # the refusal took nothing: another site still has its share
    with pytest.raises(LimitExceeded, match=r"^daily_cap"):
        gate.admit("4.4.4.4", "t")


def app_client(**settings: Any) -> TestClient:
    return TestClient(create_app(Settings(_env_file=None, **settings), FakeTextModel()))


def test_over_a_limit_the_api_answers_429_with_retry_after_and_no_model_call() -> None:
    model = FakeTextModel()
    app = create_app(Settings(_env_file=None, limits={"daily_turn_cap": 1}), model)
    with TestClient(app) as client:
        visitor = Visitor(client, "demo-electronics")
        assert visitor.post("/api/v1/turns", json=TURN).status_code == 200
        calls = len(model.calls)
        blocked = visitor.post("/api/v1/turns", json=TURN)
        streamed = visitor.post("/api/v1/turns/stream", json=TURN)

    for response in (blocked, streamed):
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0
        assert response.json()["detail"]["code"] == "demo_resting"
    assert len(model.calls) == calls  # the cap reply never reached the model


def test_a_forged_client_ip_header_from_an_untrusted_peer_is_ignored() -> None:
    # The test client's peer is "testclient": not a trusted proxy, so every request lands in
    # the same bucket whatever the headers claim.
    with app_client(limits={"turns_per_minute_per_ip": 1}) as client:
        visitor = Visitor(client, "demo-electronics")
        first = visitor.post("/api/v1/turns", json=TURN, headers={"CF-Connecting-IP": "9.9.9.1"})
        forged = visitor.post("/api/v1/turns", json=TURN, headers={"CF-Connecting-IP": "9.9.9.2"})
    assert first.status_code == 200
    assert forged.status_code == 429 and forged.json()["detail"]["scope"] == "ip"


def test_the_client_ip_header_from_a_trusted_proxy_picks_the_bucket() -> None:
    settings = Settings(
        _env_file=None,
        http={"trusted_proxies": ["10.0.0.0/8"], "client_ip_header": "X-Forwarded-For"},
        limits={"turns_per_minute_per_ip": 1},
    )
    app = create_app(settings, FakeTextModel())
    with TestClient(app, client=("10.1.2.3", 50000)) as client:
        visitor = Visitor(client, "demo-electronics")
        a = visitor.post(
            "/api/v1/turns", json=TURN, headers={"X-Forwarded-For": "6.6.6.6, 1.2.3.4"}
        )
        b = visitor.post(
            "/api/v1/turns", json=TURN, headers={"X-Forwarded-For": "6.6.6.6, 5.6.7.8"}
        )
        again = visitor.post("/api/v1/turns", json=TURN, headers={"X-Forwarded-For": "1.2.3.4"})
    # The last entry is the address the trusted proxy saw; what the visitor wrote before it
    # (6.6.6.6) does not matter.
    assert (a.status_code, b.status_code, again.status_code) == (200, 200, 429)


def test_an_ipv6_client_counts_by_its_64_not_by_each_address() -> None:
    settings = Settings(
        _env_file=None,
        http={"trusted_proxies": ["10.0.0.0/8"], "client_ip_header": "CF-Connecting-IP"},
        limits={"turns_per_minute_per_ip": 1},
    )
    app = create_app(settings, FakeTextModel())
    with TestClient(app, client=("10.1.2.3", 50000)) as client:
        visitor = Visitor(client, "demo-electronics")

        def turn(address: str) -> int:
            headers = {"CF-Connecting-IP": address}
            return int(visitor.post("/api/v1/turns", json=TURN, headers=headers).status_code)

        first = turn("2001:db8:1:2::1")
        same_64 = turn("2001:db8:1:2:dead:beef:0:7")  # any address the host picks in its /64
        other_64 = turn("2001:db8:1:3::1")
        mapped = (turn("::ffff:1.2.3.4"), turn("1.2.3.4"))  # one IPv4 client, two spellings
    assert (first, same_64, other_64, mapped) == (200, 429, 200, (200, 429))


def test_a_body_over_the_limit_is_refused_before_parsing() -> None:
    with app_client(limits={"max_body_bytes": 1024}) as client:
        response = client.post(
            "/api/v1/turns",
            content=b'{"site_id": "demo-electronics", "message": "' + b"a" * 2000 + b'"}',
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "body_too_large"


def test_widget_bootstraps_have_their_own_ip_limit() -> None:
    # Page loads ask for a token; they neither use up the visitor's turns nor run unbounded.
    with app_client(limits={"bootstraps_per_minute_per_ip": 2}) as client:
        statuses = [
            client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-perfume"}).status_code
            for _ in range(3)
        ]
    assert statuses == [200, 200, 429]


def test_cors_answers_only_configured_origins() -> None:
    with app_client(http={"cors_origins": ["https://shop.example"]}) as client:
        preflight = {"Access-Control-Request-Method": "POST"}
        allowed = client.options(
            "/api/v1/turns", headers={"Origin": "https://shop.example", **preflight}
        )
        other = client.options(
            "/api/v1/turns", headers={"Origin": "https://evil.example", **preflight}
        )
    assert allowed.headers["access-control-allow-origin"] == "https://shop.example"
    assert other.status_code == 400 and "access-control-allow-origin" not in other.headers


def test_a_body_without_a_length_is_cut_off_past_the_limit() -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"site_id": "demo-electronics", "message": "'
        yield from (b"a" * 400 for _ in range(5))
        yield b'"}'

    with app_client(limits={"max_body_bytes": 1024}) as client:
        response = client.post(
            "/api/v1/turns", content=chunks(), headers={"Content-Type": "application/json"}
        )
    assert response.status_code == 400  # unread: no turn ran


class Held(FakeTextModel):
    """Answers once the test lets it."""

    def __init__(self) -> None:
        super().__init__()
        self.started, self.go = threading.Event(), threading.Event()

    async def generate(self, *args: Any, **kwargs: Any) -> ModelResponse:
        self.started.set()
        await asyncio.to_thread(self.go.wait, 5)
        return await super().generate(*args, **kwargs)


def test_past_the_turns_it_can_run_at_once_the_service_says_busy_and_recovers() -> None:
    model = Held()
    settings = Settings(_env_file=None, limits={"max_concurrent_turns": 1})
    with TestClient(create_app(settings, model)) as client, ThreadPoolExecutor(1) as other:
        visitor, second = (Visitor(client, "demo-electronics") for _ in range(2))
        running = other.submit(visitor.post, "/api/v1/turns/stream", json=TURN)
        assert model.started.wait(5)
        for path in ("/api/v1/turns", "/api/v1/turns/stream"):
            refused = second.post(path, json=TURN)
            assert refused.status_code == 503 and int(refused.headers["Retry-After"]) > 0
            assert refused.json()["detail"]["code"] == "busy"
        model.go.set()
        assert running.result(5).status_code == 200
        assert second.post("/api/v1/turns", json=TURN).status_code == 200
        assert len(model.calls) == 2
        assert client.app.state.turn_slots.running == 0  # type: ignore[attr-defined]


def test_a_turn_refused_by_a_rate_limit_or_failed_gives_its_slot_back() -> None:
    limits_ = {"turns_per_minute_per_ip": 1, "max_concurrent_turns": 1}
    app = create_app(Settings(_env_file=None, limits=limits_), FakeTextModel(fail_with="timeout"))
    with TestClient(app) as client:
        visitor = Visitor(client, "demo-electronics")
        assert visitor.post("/api/v1/turns", json=TURN).status_code == 504
        for path in ("/api/v1/turns", "/api/v1/turns/stream"):
            assert visitor.post(path, json=TURN).status_code == 429
        assert app.state.turn_slots.running == 0
