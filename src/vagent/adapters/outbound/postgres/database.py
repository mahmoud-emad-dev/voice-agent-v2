"""The PostgreSQL engine of one process: its connection pool, and the schema check.

One engine per process, made at startup and disposed at shutdown; never one per request.
The service never migrates: the operator runs `alembic upgrade head` before switching a
release. Startup refuses a database that is unreachable or older than SCHEMA_HEAD (a newer
one is fine: migrations only add, so the previous release can be put back), and
readiness asks again on every probe, so a database that goes away turns the service
not-ready instead of failing turns one by one.
"""

import asyncio

from psycopg.errors import UndefinedTable
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from vagent.config import DatabaseSettings

# The newest migration in migrations/versions (a test keeps the two equal).
SCHEMA_HEAD = "0009"


class DatabaseNotReady(Exception):
    """Unreachable, or its schema is not the version this code expects."""


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    assert settings.url is not None
    return create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_timeout=settings.pool_timeout_s,
        # A connection the server closed (restart, idle timeout) is replaced, not handed out.
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": settings.connect_timeout_s,
            "application_name": "vagent",
            "options": f"-c statement_timeout={settings.statement_timeout_ms}",
        },
    )


async def check_schema(engine: AsyncEngine, timeout_s: float = 3.0) -> None:
    """Raise DatabaseNotReady unless the database answers within `timeout_s` at SCHEMA_HEAD
    or a later migration (revisions are zero-padded numbers, so they compare as text)."""
    try:
        async with asyncio.timeout(timeout_s), engine.connect() as connection:
            version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
    except TimeoutError as error:
        raise DatabaseNotReady("database did not answer in time") from error
    except ProgrammingError as error:
        if isinstance(error.orig, UndefinedTable):
            raise DatabaseNotReady(
                f"schema not migrated, this release needs {SCHEMA_HEAD}"
            ) from error
        raise DatabaseNotReady(f"database unavailable ({type(error).__name__})") from error
    except SQLAlchemyError as error:
        # The driver's message can carry the host and role, never a password; the class is
        # enough to tell "unreachable" from "not migrated" in the log.
        raise DatabaseNotReady(f"database unavailable ({type(error).__name__})") from error
    if version is None or version < SCHEMA_HEAD:
        raise DatabaseNotReady(f"schema at {version}, this release needs {SCHEMA_HEAD}")
