"""`vagent-prune`: the daily retention run (deploy/vagent-prune.timer).

Deletes turn-ledger records past the observability retention, and, with a database, the
application state past its lifetime (adapters/outbound/postgres/retention.py).
"""

import asyncio

import structlog

from vagent.adapters.outbound.postgres.database import create_engine
from vagent.adapters.outbound.postgres.retention import prune_state
from vagent.config import Settings
from vagent.observability.logging import configure_logging
from vagent.observability.retention import prune_ledger

logger = structlog.stdlib.get_logger("vagent.retention")


async def _prune_database(settings: Settings) -> None:
    engine = create_engine(settings.database)
    try:
        result = await prune_state(
            engine,
            visitor_days=settings.identity.token_days,
            log_days=settings.observability.retention_days,
        )
    finally:
        await engine.dispose()
    logger.info(
        "state pruned",
        sites=result.sites,
        sessions=result.sessions,
        preferences=result.preferences,
        visitors=result.visitors,
        sync_records=result.sync_records,
        voice_days=result.voice_days,
        returns=result.returns,
        returns_expired=result.returns_expired,
    )


def main() -> None:
    settings = Settings()
    configure_logging(settings)
    obs = settings.observability
    result = prune_ledger(obs.turn_ledger_path, keep_days=obs.retention_days)
    logger.info(
        "ledger pruned",
        ledger="turns",
        keep_days=obs.retention_days,
        removed=result.removed,
        kept=result.kept,
    )
    if settings.database.url is not None:
        asyncio.run(_prune_database(settings))


if __name__ == "__main__":
    main()
