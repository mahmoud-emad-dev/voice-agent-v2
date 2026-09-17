"""Application factory: the composition point of the service.

Run with `uvicorn vagent.main:create_app --factory`. A factory (not a module-level
`app`) lets every test and process build an isolated app from its own Settings.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI

from vagent import __version__
from vagent.adapters.inbound.http.request_logging import RequestLoggingMiddleware
from vagent.adapters.inbound.http.router import router
from vagent.config import Settings
from vagent.observability.logging import configure_logging

logger = structlog.stdlib.get_logger("vagent")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.ready = True
        logger.info("startup complete", version=__version__)
        try:
            yield
        finally:
            # Stop advertising readiness before anything is released.
            app.state.ready = False
            logger.info("shutdown complete")

    app = FastAPI(title=settings.runtime.service_name, version=__version__, lifespan=lifespan)
    # Configured here, not in the lifespan: uvicorn loads the factory before it logs
    # "Started server process", so those first lines are JSON too.
    app.state.run_id = configure_logging(settings)
    app.state.settings = settings
    app.state.ready = False
    app.add_middleware(RequestLoggingMiddleware)
    app.include_router(router)
    return app
