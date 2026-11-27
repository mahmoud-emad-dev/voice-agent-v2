"""Real PostgreSQL for the tests that depend on it (migrations, constraints, isolation,
transactions, concurrency, durability).

Set VAGENT_TEST_DATABASE_URL to a superuser URL of a disposable server (a Unix socket with
no password works). Each test run creates the two roles of deploy/postgres-setup.sql if they
are missing, a fresh database set up by that file and migrated to head by Alembic as the
owner role, and drops it at the end. The service code connects as the runtime role, as it
does on a server. Without the variable these tests are skipped, and say so.
"""

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, make_url, text

ROOT = Path(__file__).parents[1]
ADMIN_URL = os.environ.get("VAGENT_TEST_DATABASE_URL")
TABLES = (
    "webhook_inbox", "sync_runs", "catalog_state", "catalog_variants", "catalog_products",
    "catalog_categories", "workflows", "preferences", "messages", "sessions", "visitors",
    "sites", "tenants",
)  # fmt: skip
# Roles belong to the whole server, not to one database: one password per role for the whole
# test run, so creating another database never invalidates the URLs of an open one. Random,
# for servers reached over TCP (CI); a socket with trust ignores them.
PASSWORDS = {role: secrets.token_urlsafe(16) for role in ("vagent_migrate", "vagent")}

# The hosted WooCommerce test store, when the run may reach it: base URL, home URL and a
# folder of key files. Empty when any is missing (those tests skip).
_WOO = {k: os.environ.get(f"VAGENT_TEST_WOO_{k}") for k in ("BASE_URL", "HOME_URL", "SECRETS")}
LIVE_WOO: dict[str, str] = {k: v for k, v in _WOO.items() if v} if all(_WOO.values()) else {}

needs_postgres = pytest.mark.skipif(
    not ADMIN_URL, reason="VAGENT_TEST_DATABASE_URL not set: no PostgreSQL to test against"
)


@dataclass(frozen=True)
class Postgres:
    owner_url: URL  # vagent_migrate: owns the schema
    app_url: URL  # vagent: what the service connects as

    def sync_url(self, url: URL) -> str:
        return url.render_as_string(hide_password=False)


def _admin(sql: str, *params: dict[str, str]) -> None:
    assert ADMIN_URL
    engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(sql), *params)
    engine.dispose()


def create_database(name: str) -> Postgres:
    """A new database, set up as on a server (roles, privileges), not yet migrated."""
    assert ADMIN_URL
    admin = make_url(ADMIN_URL)
    for role, password in PASSWORDS.items():
        limit = " CONNECTION LIMIT 12" if role == "vagent" else ""
        _admin(
            f"DO $$ BEGIN CREATE ROLE {role} LOGIN{limit};"
            " EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
        _admin(f"ALTER ROLE {role} PASSWORD '{password}'")
    _admin(f'CREATE DATABASE "{name}" OWNER vagent_migrate')
    setup = (ROOT / "deploy" / "postgres-setup.sql").read_text(encoding="utf-8")
    engine = create_engine(admin.set(database=name), isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        # The driver's own execute: no parameters, so the file's `%I` stays SQL.
        driver = connection.connection.driver_connection
        assert driver is not None
        driver.execute(setup)
    engine.dispose()

    def url(role: str) -> URL:
        return admin.set(username=role, password=PASSWORDS[role], database=name)

    return Postgres(owner_url=url("vagent_migrate"), app_url=url("vagent"))


def drop_database(name: str) -> None:
    _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def migrate(db: Postgres, revision: str = "head") -> None:
    """Run the migrations as the owner, exactly as an operator would."""
    previous = os.environ.get("VAGENT_DATABASE__URL")
    os.environ["VAGENT_DATABASE__URL"] = db.sync_url(db.owner_url)
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), revision)
    finally:
        if previous is None:
            del os.environ["VAGENT_DATABASE__URL"]
        else:
            os.environ["VAGENT_DATABASE__URL"] = previous


@pytest.fixture(scope="session")
def migrated_postgres() -> Iterator[Postgres]:
    if not ADMIN_URL:
        pytest.skip("VAGENT_TEST_DATABASE_URL not set: no PostgreSQL to test against")
    name = f"vagent_test_{secrets.token_hex(4)}"
    db = create_database(name)
    try:
        migrate(db)
        yield db
    finally:
        drop_database(name)


@pytest.fixture
def postgres(migrated_postgres: Postgres) -> Iterator[Postgres]:
    """The migrated test database, emptied after each test."""
    yield migrated_postgres
    engine = create_engine(migrated_postgres.owner_url)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    engine.dispose()


def register_tenants(db: Postgres, *pairs: tuple[str, str]) -> None:
    """Register (tenant, site) pairs as the schema owner, as an operator would."""
    owner = create_engine(db.owner_url)
    with owner.begin() as conn:
        for tenant, site in pairs:
            conn.execute(text("INSERT INTO tenants (id) VALUES (:t)"), {"t": tenant})
            conn.execute(
                text("INSERT INTO sites (id, tenant_id) VALUES (:s, :t)"), {"s": site, "t": tenant}
            )
    owner.dispose()


class Visitor:
    """One browser on one site, as the widget behaves: it bootstraps a visitor token once
    and sends it with every call; bodies name no site."""

    def __init__(self, client: TestClient, site_id: str) -> None:
        response = client.post("/api/v1/widget/bootstrap", json={"site_id": site_id})
        assert response.status_code == 200, response.text
        self.client = client
        self.token: str = response.json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def post(self, path: str, json: Any, headers: dict[str, str] | None = None) -> Any:
        return self.client.post(path, json=json, headers=self.headers | (headers or {}))
