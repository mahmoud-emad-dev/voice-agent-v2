"""`vagent-catalog`: keep every commerce site's local catalog in step with its backend.

    vagent-catalog [auto|full|poll|reconcile|inbox] [--site SITE]

`auto` (the timer, every 5 minutes): process webhook deliveries left waiting, poll (a full
sync the first time), and reconcile when the last reconciliation is older than
`commerce.reconcile_every_s`. It runs as its own process with its own small pool (two
connections), so a sync never takes connections from visitor turns, and holds no
transaction across a backend request.
"""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta

import structlog

from vagent.adapters.outbound.commerce.woocommerce import WooCatalog
from vagent.adapters.outbound.postgres.catalog_store import PostgresCatalogStore
from vagent.adapters.outbound.postgres.database import check_schema, create_engine
from vagent.application.catalog_sync import CatalogSync
from vagent.bootstrap import load_sites, woo_client
from vagent.config import Settings
from vagent.domain.sessions import Scope
from vagent.observability.logging import configure_logging

logger = structlog.stdlib.get_logger("vagent.catalog")
KINDS = ("auto", "full", "poll", "reconcile", "inbox")


async def sync(settings: Settings, kind: str, only: str | None = None) -> int:
    """Run `kind` for every commerce site (or `only`); the number of failed runs."""
    sites = {
        sid: site
        for sid, site in load_sites(
            extra=settings.sites.extra_file, only=settings.sites.only, demo=settings.sites.demo
        ).items()
        if site.commerce is not None and (only is None or sid == only)
    }
    if only is not None and not sites:
        raise SystemExit(f"no commerce site {only!r}")
    database = settings.database.model_copy(update={"pool_size": 1, "max_overflow": 1})
    engine = create_engine(database)
    failed = 0
    try:
        await check_schema(engine)
        store = PostgresCatalogStore(engine)
        for site_id, site in sites.items():
            scope = Scope(tenant_id=site.tenant_id, site_id=site_id)
            source = WooCatalog(woo_client(site, settings.commerce))
            try:
                runner = CatalogSync(store, source, scope)
                runs = []
                if kind in ("auto", "inbox"):
                    runs.append(await runner.process_inbox())
                if kind in ("auto", "poll"):
                    runs.append(await runner.poll())
                if kind == "full":
                    runs.append(await runner.full())
                due = kind == "reconcile"
                if kind == "auto":
                    status = await store.status(scope)
                    every = timedelta(seconds=settings.commerce.reconcile_every_s)
                    last = status.reconcile_at
                    due = last is None or datetime.now(UTC) - last >= every
                if due:
                    runs.append(await runner.reconcile())
                failed += sum(1 for run in runs if run is not None and run.status == "failed")
            finally:
                await source.aclose()
    finally:
        await engine.dispose()
    return failed


def main() -> None:
    parser = argparse.ArgumentParser(prog="vagent-catalog")
    parser.add_argument("kind", nargs="?", default="auto", choices=KINDS)
    parser.add_argument("--site", default=None)
    args = parser.parse_args()
    settings = Settings()
    configure_logging(settings)
    if settings.database.url is None:
        raise SystemExit("vagent-catalog needs database.url")
    failed = asyncio.run(sync(settings, args.kind, args.site))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
