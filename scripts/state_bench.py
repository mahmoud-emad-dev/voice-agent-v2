"""What durable state costs: PostgreSQL store operations, and whole turns with the in-memory
store against PostgreSQL at 1, 5 and 20 concurrent visitors.

The model is the fake one (instant answers, no provider), so the numbers are the
application's and the database's own cost, the worst case for the database's share of a
turn. Needs an empty database prepared with deploy/postgres-setup.sql:

    uv run python -m scripts.state_bench --owner-url <URL> --app-url <URL> [--out FILE]

The owner URL migrates (timed, as a release would); the app URL is the service role.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
from pydantic import SecretStr

from scripts.load_smoke import smoke, summary
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine
from vagent.adapters.outbound.postgres.preference_store import PostgresPreferenceStore
from vagent.adapters.outbound.postgres.session_store import PostgresSessionStore
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.bootstrap import load_sites
from vagent.config import DatabaseSettings, Settings
from vagent.domain.sessions import SessionMessage
from vagent.main import create_app

SITE = "demo-electronics"
OPEN_LIMITS = {
    "turns_per_minute_per_ip": 1_000_000,
    "turns_per_minute_per_site": 1_000_000,
    "bootstraps_per_minute_per_ip": 1_000_000,
    "daily_turn_cap": 0,
}


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))], 2)


def migrate(owner_url: str) -> float:
    started = time.perf_counter()
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env={**os.environ, "VAGENT_DATABASE__URL": owner_url},
        check=True,
        capture_output=True,
    )
    return round((time.perf_counter() - started) * 1000)


async def timed(n: int, op: Callable[[], Awaitable[object]]) -> dict[str, float]:
    samples = []
    for _ in range(n):
        started = time.perf_counter()
        await op()
        samples.append((time.perf_counter() - started) * 1000)
    return {"p50_ms": pct(samples, 0.5), "p95_ms": pct(samples, 0.95), "n": n}


async def store_ops(app_url: str, n: int) -> dict[str, Any]:
    """Each store call on its own, sequentially: one short transaction each."""
    engine = create_engine(DatabaseSettings(url=SecretStr(app_url)))
    try:
        await register_sites(engine, load_sites())
        visitors = PostgresVisitorStore(engine)
        store = PostgresSessionStore(engine, idle_ttl_s=1800, lease_ttl_s=120)
        prefs = PostgresPreferenceStore(engine)
        visitor = await visitors.create("demo", SITE)
        session = await store.create(visitor)
        now = datetime.now(UTC)
        two = [
            SessionMessage.model_validate({"role": r, "content": "a typical message", "at": now})
            for r in ("user", "assistant")
        ]
        for _ in range(5):  # a session of 10 messages
            await store.append(session.key, two)

        async def claim_release() -> None:
            lease = await store.claim_turn(session.key)
            assert lease is not None
            await store.release_turn(session.key, lease)

        return {
            "visitor_create": await timed(n, lambda: visitors.create("demo", SITE)),
            "visitor_touch": await timed(n, lambda: visitors.touch(visitor)),
            "session_create": await timed(n, lambda: store.create(visitor)),
            "session_get_10_messages": await timed(
                n, lambda: store.get(visitor, session.session_id)
            ),
            "append_2_messages": await timed(n, lambda: store.append(session.key, two)),
            "claim_and_release_lease": await timed(n, claim_release),
            "preferences_current": await timed(n, lambda: prefs.current(visitor)),
        }
    finally:
        await engine.dispose()


async def turns(settings: Settings, sessions: int, per_visitor: int) -> dict[str, Any]:
    app = create_app(settings, FakeTextModel())
    peak = {"checked_out": 0, "overflow": 0}
    async with app.router.lifespan_context(app):
        engine = app.state.database
        stop = asyncio.Event()

        async def sample() -> None:
            while not stop.is_set():
                if engine is not None:
                    pool = engine.pool
                    peak["checked_out"] = max(peak["checked_out"], pool.checkedout())
                    peak["overflow"] = max(peak["overflow"], max(0, pool.overflow()))
                await asyncio.sleep(0.002)

        sampler = asyncio.create_task(sample())
        started = time.perf_counter()
        rows = await smoke(
            "http://agent", sessions, per_visitor, SITE, httpx2.ASGITransport(app=app)
        )
        wall = time.perf_counter() - started
        stop.set()
        await sampler
    result = summary(rows)
    result.pop("ttft_p50_ms", None)
    result.pop("ttft_p95_ms", None)
    return {
        "sessions": sessions,
        **result,
        "turns_per_s": round(len(rows) / wall, 1),
        **({"pool_peak": peak} if settings.database.url else {}),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-url", required=True)
    parser.add_argument("--app-url", required=True)
    parser.add_argument("--ops", type=int, default=300)
    parser.add_argument("--turns", type=int, default=5, help="turns per visitor")
    parser.add_argument("--out")
    args = parser.parse_args()

    report: dict[str, Any] = {"at": datetime.now(UTC).isoformat(), "model": "fake"}
    report["migration_ms"] = migrate(args.owner_url)
    report["store_ops"] = asyncio.run(store_ops(args.app_url, args.ops))
    common: dict[str, Any] = {"_env_file": None, "limits": OPEN_LIMITS}
    memory = Settings(**common)
    database = Settings(
        **common,
        database={"url": args.app_url},
        identity={"token_secret": "bench-" + "x" * 32},
    )
    report["pool"] = database.database.model_dump(exclude={"url"})
    report["turns"] = {
        name: [asyncio.run(turns(s, n, args.turns)) for n in (1, 5, 20)]
        for name, s in (("memory", memory), ("postgres", database))
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as out:
            out.write(text + "\n")


if __name__ == "__main__":
    main()
