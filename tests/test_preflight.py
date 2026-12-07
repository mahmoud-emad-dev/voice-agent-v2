"""The release preflight: what would stop the start is named before anything is switched."""

import secrets

import pytest

from tests.conftest import create_database, drop_database, migrate, needs_postgres
from vagent import preflight


def test_a_bad_setting_is_named_without_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    assert preflight.problem() is None
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "prodution")
    found = preflight.problem()
    assert found and "runtime.environment" in found and "prodution" not in found


@needs_postgres
def test_a_missing_secret_and_a_migration_nobody_ran_stop_the_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = f"vagent_preflight_{secrets.token_hex(4)}"
    db = create_database(name)
    try:
        migrate(db, "0001")
        monkeypatch.setenv("VAGENT_DATABASE__URL", db.sync_url(db.app_url))
        assert "token_secret" in (preflight.problem() or "")
        monkeypatch.setenv("VAGENT_IDENTITY__TOKEN_SECRET", "s" * 40)
        assert "schema at 0001" in (preflight.problem() or "")
        migrate(db)
        assert preflight.problem() is None
    finally:
        drop_database(name)
