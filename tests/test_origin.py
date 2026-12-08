"""A merchant's visitors start only on the merchant's own pages (origin-bound bootstrap)."""

import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.domain.sites import Site
from vagent.main import create_app

MERCHANT = """
[merchant]
tenant_id = "merchant"
name = "Merchant"
kind = "online shop"
country = "EG"
currency = "EGP"
primary_language = "ar"
tone = "kind"
capabilities = ["help"]
allowed_origins = ["https://shop.example", "https://www.shop.example"]
"""


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    sites = tmp_path / "sites.toml"
    sites.write_text(MERCHANT)
    settings = Settings(
        _env_file=None, identity={"token_secret": "s" * 32}, sites={"extra_file": sites}
    )
    with TestClient(create_app(settings, FakeTextModel())) as test_client:
        yield test_client


def bootstrap(client: TestClient, site: str, origin: str | None) -> int:
    headers = {"Origin": origin} if origin else {}
    response = client.post("/api/v1/widget/bootstrap", json={"site_id": site}, headers=headers)
    return response.status_code


def test_a_merchant_site_bootstraps_only_from_its_own_pages(client: TestClient) -> None:
    assert bootstrap(client, "merchant", "https://shop.example") == 200
    assert bootstrap(client, "merchant", "https://www.shop.example") == 200
    for elsewhere in ("https://evil.example", "http://shop.example", "https://shop.example.evil"):
        assert bootstrap(client, "merchant", elsewhere) == 403
    assert bootstrap(client, "merchant", None) == 403  # no page origin at all


def test_demo_sites_without_an_origin_list_bootstrap_as_before(client: TestClient) -> None:
    assert bootstrap(client, "demo-perfume", "https://anywhere.example") == 200


def test_the_storefront_may_call_the_api_from_its_origin(client: TestClient) -> None:
    preflight = client.options(
        "/api/v1/widget/bootstrap",
        headers={"Origin": "https://shop.example", "Access-Control-Request-Method": "POST"},
    )
    assert preflight.headers.get("access-control-allow-origin") == "https://shop.example"


def test_the_widget_opens_in_the_sites_language(client: TestClient) -> None:
    issued = client.post(
        "/api/v1/widget/bootstrap",
        json={"site_id": "merchant"},
        headers={"Origin": "https://shop.example"},
    )
    assert issued.json()["language"] == "ar"  # until the visitor picks one with ع / EN


def test_a_sites_published_data_must_live_on_its_own_storefront() -> None:
    # The product pages get_product reads are another tenant's if this URL could point anywhere.
    base = {**tomllib.loads(MERCHANT)["merchant"], "site_id": "merchant"}
    ok = Site.model_validate(base | {"comparison_data_url": "https://shop.example/data"})
    assert ok.comparison_data_url == "https://shop.example/data"
    with pytest.raises(ValueError, match="comparison_data_url"):
        Site.model_validate(base | {"comparison_data_url": "https://other-tenant.example/data"})
