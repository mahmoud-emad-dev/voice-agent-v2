from pathlib import Path

import pytest
from pydantic import ValidationError

from vagent.config import Settings


def test_nested_environment_variables_load_typed_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAGENT_RUNTIME__ENVIRONMENT", "staging")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("VAGENT_OBSERVABILITY__RESOURCE_LEDGER_PATH", "/data/ledger.jsonl")

    settings = Settings(_env_file=None)

    assert settings.runtime.environment == "staging"
    assert settings.observability.log_level == "DEBUG"
    assert settings.observability.resource_ledger_path == Path("/data/ledger.jsonl")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("VAGENT_RUNTIME__ENVIRONMENT", "prod"),
        ("VAGENT_OBSERVABILITY__LOG_LEVEL", "LOUD"),
        ("VAGENT_RUNTIME__SERVICE_NAME", ""),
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
