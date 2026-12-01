import configparser
from pathlib import Path

import pytest
from pydantic import ValidationError

from vagent.config import ModelSettings, Settings


def test_nested_environment_variables_load_typed_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "staging")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__RESOURCE_LEDGER_PATH", "/data/ledger.jsonl")
    monkeypatch.setenv("VAGENT_MODEL__PROTOCOL", "openai_chat")
    monkeypatch.setenv("VAGENT_MODEL__BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("VAGENT_MODEL__API_KEY", "secret-value")
    monkeypatch.setenv("VAGENT_DATABASE__URL", "postgresql+psycopg://vagent@/vagent?host=/run/x")
    monkeypatch.setenv("VAGENT_IDENTITY__TOKEN_SECRET", "k" * 40)

    settings = Settings(_env_file=None)

    assert settings.runtime.environment == "staging"
    assert "k" * 40 not in repr(settings)
    assert settings.observability.log_level == "DEBUG"
    assert settings.observability.resource_ledger_path == Path("/data/ledger.jsonl")
    assert settings.model.protocol == "openai_chat"
    assert "secret-value" not in repr(settings)
    assert (
        settings.database.url is not None
        and "host=/run/x" in settings.database.url.get_secret_value()
    )


def test_a_deployment_needs_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    # Sessions in process memory vanish on restart: only development may run without one.
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "production")
    monkeypatch.setenv("VAGENT_MODEL__PROTOCOL", "openai_chat")
    monkeypatch.setenv("VAGENT_MODEL__BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("VAGENT_MODEL__API_KEY", "secret-value")

    with pytest.raises(ValidationError, match=r"database\.url is required"):
        Settings(_env_file=None)


def test_a_database_needs_a_visitor_token_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    # Visitors are stored for weeks; a per-process secret would sign them out at each restart.
    monkeypatch.setenv("VAGENT_DATABASE__URL", "postgresql+psycopg://vagent@/vagent?host=/run/x")

    with pytest.raises(ValidationError, match=r"identity\.token_secret is required"):
        Settings(_env_file=None)

    monkeypatch.setenv("VAGENT_IDENTITY__TOKEN_SECRET", "short")
    with pytest.raises(ValidationError, match="token_secret"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        # A rule across groups fails (the whole settings input was printed with it).
        ("VAGENT_SESSIONS__LEASE_TTL_S", "90"),
        # A secret itself is invalid.
        ("VAGENT_IDENTITY__TOKEN_SECRET", "short-secret-value-0123"),
    ],
)
def test_a_settings_error_never_shows_a_secret(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    # The error reaches the service log (journald) when a start fails.
    monkeypatch.setenv("VAGENT_MODEL__API_KEY", "model-key-0123456789")
    monkeypatch.setenv("VAGENT_SUMMARY_MODEL__API_KEY", "summary-key-0123456789")
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    shown = str(error.value)
    assert name.split("__")[-1].lower() in shown  # it still says what is wrong
    assert "0123" not in shown and "input_value" not in shown


def test_a_turn_lease_outlasts_the_slowest_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    # A summary fold, 3 tool rounds and the answer at a 20 s timeout: 100 s.
    monkeypatch.setenv("VAGENT_SESSIONS__LEASE_TTL_S", "90")

    with pytest.raises(ValidationError, match="slowest turn"):
        Settings(_env_file=None)


def test_the_pool_cannot_open_more_than_ten_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAGENT_DATABASE__POOL_SIZE", "8")
    monkeypatch.setenv("VAGENT_DATABASE__MAX_OVERFLOW", "3")

    with pytest.raises(ValidationError, match="exceeds 10 connections"):
        Settings(_env_file=None)


def test_the_deployment_example_parses_once_its_blanks_are_filled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every VAGENT_ name in deploy/vagent.env.example must be a real setting, and its sample
    # values (proxy list, limits) must parse; the operator fills the blank ones.
    example = Path(__file__).parents[1] / "deploy" / "vagent.env.example"
    defaults = Settings(_env_file=None)
    for line in example.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if not name.startswith("VAGENT_"):
            continue
        group, field = name.removeprefix("VAGENT_").lower().split("__")
        # summary_model is unset by default; its fields are ModelSettings'.
        kind = ModelSettings if group == "summary_model" else type(getattr(defaults, group))
        assert field in kind.model_fields, name
        if value:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("VAGENT_HTTP__TRUSTED_PROXIES", '["10.0.0.1", "fd00::/8"]')

    settings = Settings(_env_file=None)

    assert [str(net) for net in settings.http.trusted_proxies] == ["10.0.0.1/32", "fd00::/8"]
    assert settings.limits.daily_turn_cap == 500


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("VAGENT_RUNTIME__ENVIRONMENT", "prod"),
        ("VAGENT_OBSERVABILITY__LOG_LEVEL", "LOUD"),
        ("VAGENT_RUNTIME__SERVICE_NAME", ""),
        # A forgotten model setting must not put the fake model in front of visitors.
        ("VAGENT_RUNTIME__ENVIRONMENT", "staging"),
        ("VAGENT_MODEL__PROTOCOL", "openai_chat"),
    ],
)
def test_invalid_values_fail_at_load(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    # The error names the offending setting so the operator can fix it.
    field = name.removeprefix("VAGENT_").lower().split("__")[-1]
    assert field in str(error.value)


def test_the_service_unit_cannot_restart_fast_enough_to_hammer_a_provider() -> None:
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.read_string(
        (Path(__file__).parents[1] / "deploy" / "vagent.service").read_text(encoding="utf-8")
    )
    assert float(unit["Service"]["RestartSec"]) >= 30
    assert int(unit["Unit"]["StartLimitBurst"]) <= 3
    assert int(unit["Unit"]["StartLimitIntervalSec"]) >= 300


def test_the_execution_demonstration_never_runs_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "production")
    monkeypatch.setenv("VAGENT_MODEL__PROTOCOL", "openai_chat")
    monkeypatch.setenv("VAGENT_MODEL__BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("VAGENT_MODEL__API_KEY", "secret-value")
    monkeypatch.setenv("VAGENT_EXECUTION__DEMO", "true")

    with pytest.raises(ValidationError, match=r"execution\.demo is not allowed"):
        Settings(_env_file=None)
