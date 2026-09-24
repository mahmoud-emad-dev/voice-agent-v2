from pathlib import Path

import pytest
from pydantic import ValidationError

from vagent.config import Settings


def test_nested_environment_variables_load_typed_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "staging")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__RESOURCE_LEDGER_PATH", "/data/ledger.jsonl")
    monkeypatch.setenv("VAGENT_MODEL__PROTOCOL", "openai_chat")
    monkeypatch.setenv("VAGENT_MODEL__BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("VAGENT_MODEL__API_KEY", "secret-value")

    settings = Settings(_env_file=None)

    assert settings.runtime.environment == "staging"
    assert settings.observability.log_level == "DEBUG"
    assert settings.observability.resource_ledger_path == Path("/data/ledger.jsonl")
    assert settings.model.protocol == "openai_chat"
    assert "secret-value" not in repr(settings)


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
