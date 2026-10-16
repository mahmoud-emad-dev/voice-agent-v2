from pathlib import Path

from fastapi.testclient import TestClient

from vagent.adapters.outbound.llm.fake import FakeTextModel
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
        assert response.json() == {"status": "ready"}

    assert client.get("/health/ready").json() == {"status": "not_ready"}


def test_each_app_has_its_own_settings_and_state() -> None:
    first = create_app(make_settings())
    second = create_app(Settings(_env_file=None, runtime={"service_name": "other"}))

    with TestClient(first):
        assert first.state.ready is True
        assert second.state.ready is False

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
