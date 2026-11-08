"""Edge limits: client IP from trusted proxies only, per-IP/site buckets, daily cap, body size."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Visitor
from vagent.adapters.inbound.http.limits import LimitExceeded, TurnLimits
from vagent.adapters.outbound.llm.fake import FakeTextModel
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
