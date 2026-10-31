"""The load smoke tool, against the app in process (fake model, real SSE)."""

import asyncio
from pathlib import Path

import httpx2

from scripts import load_smoke as smoke
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.main import create_app


def test_sessions_stream_turns_and_limits_are_counted_apart(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        limits={"turns_per_minute_per_ip": 3},
    )
    app = create_app(settings, FakeTextModel(scripts=[["Hi."]] * 10))

    async def run() -> list[dict[str, object]]:
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            return await smoke.smoke("http://agent", 2, 2, "demo-electronics", transport)

    result = smoke.summary(asyncio.run(run()))
    assert result["turns"] == 4 and result["ok"] == 3 and result["limited_429"] == 1
    assert result["errors"] == 0 and result["ttft_p50_ms"] is not None
