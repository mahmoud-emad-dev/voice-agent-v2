"""The store's product webhooks: only signed deliveries are stored, each once.

The app runs with one commerce site from a server-local sites file, whose store address
refuses connections: deliveries are stored and their processing fails and waits (what the
processor does with a reachable store is tested in test_catalog_sync).
"""

import base64
import hashlib
import hmac
import json
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from tests.conftest import Postgres, needs_postgres
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.main import create_app

pytestmark = needs_postgres

SECRET = b"webhook-secret-for-tests"
URL = "/api/v1/webhooks/woocommerce/test-woo"
SITE = """
[test-woo]
tenant_id = "test-shop"
name = "Test Shop"
kind = "online shop"
country = "EG"
currency = "EGP"
primary_language = "ar"
tone = "kind"
capabilities = ["help"]
allowed_origins = ["https://shop.example"]

[test-woo.commerce]
provider = "woocommerce"
home_url = "https://shop.example"
base_url = "http://127.0.0.1:9"
credentials = "test-woo"
"""


@pytest.fixture
def client(postgres: Postgres, tmp_path: Path) -> Iterator[TestClient]:
    sites = tmp_path / "sites.toml"
    sites.write_text(SITE)
    keys = tmp_path / "secrets" / "test-woo"
    keys.mkdir(parents=True)
    (keys / "rest-read-consumer-key").write_text("ck_test")
    (keys / "rest-read-consumer-secret").write_text("cs_test")
    (keys / "webhook-secret").write_bytes(SECRET + b"\n")
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
        sites={"extra_file": sites},
        commerce={"secrets_dir": tmp_path / "secrets", "webhook_max_bytes": 4096},
    )
    with TestClient(create_app(settings, FakeTextModel())) as test_client:
        yield test_client


def deliver(client: TestClient, body: bytes, *, delivery: str = "a" * 32, **headers: str) -> int:
    signature = base64.b64encode(hmac.new(SECRET, body, hashlib.sha256).digest()).decode()
    sent = {
        "X-WC-Webhook-Topic": "product.updated",
        "X-WC-Webhook-Delivery-ID": delivery,
        "X-WC-Webhook-Signature": signature,
        "Content-Type": "application/json",
    } | headers
    return client.post(URL, content=body, headers=sent).status_code


def inbox(db: Postgres) -> list[tuple[str, str]]:
    owner = create_engine(db.owner_url)
    with owner.connect() as conn:
        rows = conn.execute(text("SELECT delivery_id, resource_id FROM webhook_inbox ORDER BY id"))
        found = [(r.delivery_id, r.resource_id) for r in rows]
    owner.dispose()
    return found


def test_a_signed_delivery_is_stored_once(client: TestClient, postgres: Postgres) -> None:
    body = json.dumps({"id": 22, "name": "anything"}).encode()

    first = deliver(client, body)
    again = deliver(client, body)  # the store retrying the same delivery

    assert (first, again) == (202, 202)
    assert inbox(postgres) == [("a" * 32, "22")]


def test_a_forged_or_unsigned_delivery_is_refused(client: TestClient, postgres: Postgres) -> None:
    body = json.dumps({"id": 22}).encode()

    forged = deliver(client, body, **{"X-WC-Webhook-Signature": "AAAA"})
    tampered = client.post(
        URL,
        content=json.dumps({"id": 23}).encode(),
        headers={"X-WC-Webhook-Signature": base64.b64encode(b"x" * 32).decode()},
    )
    unsigned = client.post(URL, content=body)

    assert (forged, tampered.status_code, unsigned.status_code) == (401, 401, 401)
    assert inbox(postgres) == []


def test_the_ping_on_saving_a_webhook_is_answered_and_ignored(
    client: TestClient, postgres: Postgres
) -> None:
    response = client.post(
        URL, content=b"webhook_id=7", headers={"Content-Type": "application/x-www-form-urlencoded"}
    )

    assert response.status_code == 200 and inbox(postgres) == []


def test_other_topics_are_acknowledged_without_being_stored(
    client: TestClient, postgres: Postgres
) -> None:
    status = deliver(client, b'{"id": 5}', **{"X-WC-Webhook-Topic": "order.created"})

    assert status == 202 and inbox(postgres) == []


def test_bodies_too_large_or_without_a_product_are_refused(
    client: TestClient, postgres: Postgres
) -> None:
    big = json.dumps({"id": 22, "pad": "x" * 5000}).encode()

    assert deliver(client, big) == 413
    assert deliver(client, b'{"name": "no id"}') == 422
    assert deliver(client, b'{"id": 22}', delivery="bad id!") == 422
    assert inbox(postgres) == []


def test_a_site_without_a_webhook_secret_has_no_webhook(client: TestClient) -> None:
    response = client.post("/api/v1/webhooks/woocommerce/demo-perfume", content=b"{}")

    assert response.status_code == 404


# ---- commerce site configuration -----------------------------------------------------------


def test_a_commerce_site_must_name_its_storefront_and_cannot_also_have_a_fixture() -> None:
    from pydantic import ValidationError

    from vagent.domain.sites import Site

    base = tomllib.loads(SITE)["test-woo"]
    Site(site_id="ok", **base)
    for broken in (
        base | {"allowed_origins": []},
        base | {"catalog": "electronics"},
        base | {"allowed_origins": ["https://shop.example/path"]},
    ):
        with pytest.raises(ValidationError):
            Site(site_id="bad", **broken)


def test_a_site_in_both_sites_files_is_refused(tmp_path: Path) -> None:
    from vagent.bootstrap import load_sites

    extra = tmp_path / "sites.toml"
    extra.write_text(
        SITE.replace("[test-woo]", "[demo-perfume]").replace("test-woo.", "demo-perfume.")
    )

    with pytest.raises(ValueError, match="demo-perfume"):
        load_sites(extra=extra)
