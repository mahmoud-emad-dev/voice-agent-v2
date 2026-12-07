import asyncio
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from vagent.adapters.inbound.http.health import STARTUP_PARTS
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.bootstrap import build_retrieval, load_sites
from vagent.config import Settings
from vagent.main import create_app


def make_settings() -> Settings:
    return Settings(_env_file=None)


def test_readiness_follows_the_lifespan() -> None:
    client = TestClient(create_app(make_settings()))

    # Before startup the process is alive but not ready for traffic.
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 503

    with client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "missing": [], "degraded": []}

    assert client.get("/health/ready").json()["status"] == "not_ready"


def test_readiness_names_the_part_startup_still_waits_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A cold dense index takes minutes to embed; until it is built the app must say so.
    app = create_app(make_settings(), FakeTextModel())
    building, release = asyncio.Event(), asyncio.Event()

    async def slow_build(*args: Any) -> Any:
        building.set()
        await release.wait()
        return await build_retrieval(*args)

    monkeypatch.setattr("vagent.main.build_retrieval", slow_build)

    async def run() -> tuple[httpx2.Response, httpx2.Response]:
        # The transport sends requests only; the lifespan is entered by hand so the test can
        # look at readiness while startup is still inside the index build.
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://app") as client:
            startup = asyncio.create_task(_enter(app))
            await building.wait()
            during = await client.get("/health/ready")
            release.set()
            context = await startup
            after = await client.get("/health/ready")
            await context.__aexit__(None, None, None)
            return during, after

    during, after = asyncio.run(run())
    assert during.status_code == 503
    assert during.json() == {
        "status": "not_ready",
        "missing": ["retrieval", "turns"],
        "degraded": [],
    }
    assert after.status_code == 200


async def _enter(app: Any) -> Any:
    context = app.router.lifespan_context(app)
    await context.__aenter__()
    return context


def test_each_app_has_its_own_settings_and_state() -> None:
    first = create_app(make_settings())
    second = create_app(Settings(_env_file=None, runtime={"service_name": "other"}))

    with TestClient(first):
        assert first.state.loaded == list(STARTUP_PARTS)
        assert second.state.loaded == []

    assert second.state.settings.runtime.service_name == "other"
    assert first.state.settings is not second.state.settings


def test_the_widget_is_served_for_host_pages(tmp_path: Path) -> None:
    widget = tmp_path / "widget"
    widget.mkdir()
    (widget / "widget.js").write_text("export {};", encoding="utf-8")
    settings = Settings(
        _env_file=None, http={"widget_dir": widget, "cors_origins": ["https://shop.example"]}
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        response = client.get("/widget/widget.js", headers={"Origin": "https://shop.example"})

    # Module scripts load cross-origin, so the allowed shop origin must get CORS headers.
    assert response.status_code == 200 and "javascript" in response.headers["content-type"]
    assert response.headers["access-control-allow-origin"] == "https://shop.example"
    # The loader's address is the same for every release: revalidated on every load.
    assert response.headers["cache-control"] == "no-cache"
    with TestClient(create_app(settings, FakeTextModel())) as client:
        again = client.get("/widget/widget.js", headers={"If-None-Match": response.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"


def test_each_release_serves_its_widget_at_its_own_address(tmp_path: Path) -> None:
    widget = tmp_path / "widget"
    widget.mkdir()
    (widget / "app.js").write_text("export const release = 1;", encoding="utf-8")
    settings = Settings(_env_file=None, http={"widget_dir": widget})
    with TestClient(create_app(settings, FakeTextModel())) as client:
        first = client.get("/api/v1/widget/config")
        version = first.json()["asset_version"]
        current = client.get(f"/widget/v/{version}/app.js")
        unknown = client.get("/widget/v/0123456789ab/app.js")
        missing = client.get(f"/widget/v/{version}/nothing.js")

    # The loader reads the version on every page load, so its answer is never cached.
    assert first.headers["cache-control"] == "no-store"
    # The release's own address never changes content: cached for good.
    assert current.status_code == 200 and current.text == "export const release = 1;"
    assert current.headers["cache-control"] == "public, max-age=31536000, immutable"
    # A page from before a release still loads, but nothing old is cached for good.
    assert unknown.status_code == 200 and unknown.headers["cache-control"] == "no-cache"
    assert missing.status_code == 404

    (widget / "app.js").write_text("export const release = 2;", encoding="utf-8")
    with TestClient(create_app(settings, FakeTextModel())) as client:
        after = client.get("/api/v1/widget/config").json()["asset_version"]
    assert after != version  # a release with other files is a new address


def test_the_host_page_is_served_at_the_root_behind_the_api(tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<h1>store</h1>", encoding="utf-8")
    settings = Settings(_env_file=None, http={"site_dir": site})
    with TestClient(create_app(settings, FakeTextModel())) as client:
        page = client.get("/")
        health = client.get("/health/ready")

    assert page.status_code == 200 and "store" in page.text
    # The mount at / must not shadow the service's own routes.
    assert health.json()["status"] == "ready"


def test_a_provider_that_is_down_is_named_but_the_service_stays_ready() -> None:
    livekit = {
        "url": "ws://127.0.0.1:9", "browser_url": "wss://media.example",
        "api_key": "key", "api_secret": "a-secret-of-at-least-32-characters",
    }  # fmt: skip
    settings = Settings(_env_file=None, livekit=livekit)
    with TestClient(create_app(settings, FakeTextModel())) as client:
        state = client.app.state  # type: ignore[attr-defined]
        state.voice_lane_rests["native"] = time.monotonic() + 60
        answer = client.get("/health/ready")
    assert answer.status_code == 200
    assert answer.json()["degraded"] == ["voice:native", "livekit"]


def test_a_dedicated_deployment_serves_its_own_site_and_no_other() -> None:
    def bootstraps(**sites: Any) -> dict[str, int]:
        with TestClient(create_app(Settings(_env_file=None, sites=sites), FakeTextModel())) as c:
            return {
                site: c.post("/api/v1/widget/bootstrap", json={"site_id": site}).status_code
                for site in ("demo-electronics", "demo-docs")
            }

    assert bootstraps() == {"demo-electronics": 200, "demo-docs": 200}  # shared
    assert bootstraps(only=["demo-docs"]) == {"demo-electronics": 404, "demo-docs": 200}
    with pytest.raises(ValueError, match="unknown sites: typo"):
        load_sites(only=["typo"])


def test_without_the_demo_sites_the_service_starts_with_no_site_and_no_docs_folder() -> None:
    # What the container image runs: no demo help pages on disk, so no site may need them.
    settings = Settings(_env_file=None, sites={"demo": False}, http={"docs_dir": None})
    with TestClient(create_app(settings, FakeTextModel())) as client:
        ready = client.get("/health/ready").status_code
        demo = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-electronics"})
    assert (ready, demo.status_code) == (200, 404)


def test_a_configured_host_page_folder_that_is_missing_stops_startup(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="site_dir"):
        create_app(Settings(_env_file=None, http={"site_dir": tmp_path / "absent"}))


def test_no_host_page_is_served_unless_configured() -> None:
    with TestClient(create_app(make_settings(), FakeTextModel())) as client:
        assert client.get("/").status_code == 404


def test_the_widget_config_names_the_days_visitor_text_is_kept() -> None:
    def config(**observability: Any) -> Any:
        settings = Settings(_env_file=None, observability=observability)
        with TestClient(create_app(settings, FakeTextModel())) as client:
            return client.get("/api/v1/widget/config").json()["visitor_text_days"]

    assert config() is None
    assert config(trace_visitor_content=True, retention_days=14) == 14
