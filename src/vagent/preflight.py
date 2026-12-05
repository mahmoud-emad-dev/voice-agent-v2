"""`python -m vagent.preflight`: can this release start with these settings and this database?

deploy/release.sh runs it as the service user, with the service's settings file, before it
touches the running service: a bad setting, a missing secret or a migration nobody ran then
stops the release while the previous one keeps serving. It calls no provider (an outage there
is not a reason to refuse a release) and changes nothing.
"""

import asyncio
import sys

from pydantic import ValidationError

from vagent.adapters.outbound.postgres.database import (
    DatabaseNotReady,
    check_schema,
    create_engine,
)
from vagent.config import DatabaseSettings, Settings
from vagent.main import create_app


async def _check_database(settings: DatabaseSettings) -> None:
    engine = create_engine(settings)
    try:
        await check_schema(engine)
    finally:
        await engine.dispose()


def problem() -> str | None:
    """Why the service would not start; None when nothing found stands in its way."""
    try:
        settings = Settings()
        create_app(settings)  # site files, folders and tokens are read here
        if settings.database.url is not None:
            asyncio.run(_check_database(settings.database))
    except ValidationError as error:
        # Names and reasons only: the rejected value may be a secret.
        return "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'settings'}: {e['msg']}" for e in error.errors()
        )
    except (DatabaseNotReady, ValueError, OSError) as error:
        return str(error)
    return None


def main() -> None:
    if found := problem():
        sys.exit(f"preflight: {found}")
    print("preflight: ok")


if __name__ == "__main__":
    main()
