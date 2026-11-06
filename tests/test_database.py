"""The database schema against real PostgreSQL: migrations and privileges."""

import secrets

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import Postgres, create_database, drop_database, migrate, needs_postgres
from vagent.adapters.outbound.postgres.schema import metadata

pytestmark = needs_postgres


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
    assert version == "0001"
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
