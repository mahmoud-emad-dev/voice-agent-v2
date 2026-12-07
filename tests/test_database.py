"""The database foundation against real PostgreSQL: migrations, privileges, lifecycle."""

import asyncio
import secrets

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import ROOT, Postgres, create_database, drop_database, migrate, needs_postgres
from vagent.adapters.outbound.postgres.database import (
    SCHEMA_HEAD,
    DatabaseNotReady,
    check_schema,
)
from vagent.adapters.outbound.postgres.database import (
    create_engine as create_app_engine,
)
from vagent.adapters.outbound.postgres.schema import metadata
from vagent.config import DatabaseSettings, Settings
from vagent.main import create_app

pytestmark = needs_postgres


def settings_for(db: Postgres) -> Settings:
    return Settings(
        _env_file=None,
        database=DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))),
        identity={"token_secret": "t" * 32},
    )


def test_the_code_expects_the_newest_migration() -> None:
    script = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    assert script.get_current_head() == SCHEMA_HEAD


def test_an_empty_database_migrates_to_the_current_schema() -> None:
    name = f"vagent_zero_{secrets.token_hex(4)}"
    db = create_database(name)
    try:
        migrate(db)
        engine = create_engine(db.owner_url)
        with engine.connect() as connection:
            version = connection.scalar(text("SELECT version_num FROM alembic_version"))
            tables = set(inspect(connection).get_table_names())
            # The migrated schema is exactly what the code's tables describe.
            diff = compare_metadata(
                MigrationContext.configure(connection, opts={"compare_server_default": True}),
                metadata,
            )
        engine.dispose()
    finally:
        drop_database(name)
    assert version == SCHEMA_HEAD
    assert tables == {"alembic_version", *metadata.tables}
    assert diff == []


def test_the_service_role_reads_and_writes_rows_but_cannot_change_the_schema(
    postgres: Postgres,
) -> None:
    engine = create_engine(postgres.app_url)
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO tenants (id) VALUES ('t1')"))
        assert connection.scalar(text("SELECT count(*) FROM tenants")) == 1
    with pytest.raises(ProgrammingError, match="permission denied"), engine.begin() as connection:
        connection.execute(text("CREATE TABLE intruder (id int)"))
    with pytest.raises(ProgrammingError, match="must be owner"), engine.begin() as connection:
        connection.execute(text("ALTER TABLE tenants ADD COLUMN extra text"))
    engine.dispose()


def test_startup_refuses_a_database_that_is_not_migrated_to_head() -> None:
    name = f"vagent_bare_{secrets.token_hex(4)}"
    db = create_database(name)
    try:
        with (
            pytest.raises(DatabaseNotReady, match="not migrated"),
            TestClient(create_app(settings_for(db))),
        ):
            pass
        migrate(db, "0001")  # one migration behind the code
        with (
            pytest.raises(DatabaseNotReady, match="schema at 0001"),
            TestClient(create_app(settings_for(db))),
        ):
            pass
    finally:
        drop_database(name)


def test_readiness_asks_the_database_on_every_probe(postgres: Postgres) -> None:
    owner = create_engine(postgres.owner_url)
    with TestClient(create_app(settings_for(postgres))) as client:
        assert client.get("/health/ready").status_code == 200
        # A schema that is no longer the one this release needs (e.g. a rollback of the
        # database under a running service) makes the service not ready.
        with owner.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num = '0000'"))
        try:
            response = client.get("/health/ready")
        finally:
            with owner.begin() as connection:
                connection.execute(
                    text(f"UPDATE alembic_version SET version_num = '{SCHEMA_HEAD}'")
                )
        assert response.status_code == 503
        assert response.json() == {
            "status": "not_ready",
            "missing": ["database"],
            "degraded": [],
        }
        assert client.get("/health/ready").status_code == 200
    owner.dispose()


def test_the_previous_release_serves_on_a_newer_schema(postgres: Postgres) -> None:
    """An application rollback after a migration: the schema stays, the older code starts."""
    owner = create_engine(postgres.owner_url)
    with owner.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    try:
        with TestClient(create_app(settings_for(postgres))) as client:
            assert client.get("/health/ready").status_code == 200
    finally:
        with owner.begin() as connection:
            connection.execute(text(f"UPDATE alembic_version SET version_num = '{SCHEMA_HEAD}'"))
        owner.dispose()


def test_an_unreachable_database_is_reported_without_its_address() -> None:
    settings = DatabaseSettings(
        url=SecretStr("postgresql+psycopg://vagent:pw@/vagent?host=/nonexistent-socket-dir"),
        connect_timeout_s=1,
    )
    engine = create_app_engine(settings)
    with pytest.raises(DatabaseNotReady) as error:
        asyncio.run(check_schema(engine))
    asyncio.run(engine.dispose())
    assert "nonexistent" not in str(error.value) and "pw" not in str(error.value)


def test_a_socket_url_without_a_password_works(postgres: Postgres) -> None:
    # Servers use peer authentication over the Unix socket: the URL names a role, no password.
    if not str(postgres.app_url.query.get("host", "")).startswith("/"):
        pytest.skip("the test server is reached over TCP")
    url = postgres.app_url.set(password=None).render_as_string(hide_password=False)
    engine = create_app_engine(DatabaseSettings(url=SecretStr(url)))
    asyncio.run(check_schema(engine))
    asyncio.run(engine.dispose())
