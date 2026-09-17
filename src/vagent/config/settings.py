"""Typed runtime settings: the only place that reads environment variables.

Names use the `VAGENT_` prefix and `__` for nesting, e.g. `VAGENT_RUNTIME__ENVIRONMENT`.
Groups exist only when a phase needs them. Tenant/site configuration (store, currency,
language, policies) is not runtime configuration and never lives here.

Host and port are deliberately absent: uvicorn owns them (`--host`, `--port`), so there is
one source of truth for where the server listens.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class RuntimeSettings(BaseModel):
    environment: Environment = "development"
    service_name: str = Field(default="vagent", min_length=1)


class ObservabilitySettings(BaseModel):
    log_level: LogLevel = "INFO"
    resource_ledger_path: Path = Path("benchmarks/resources.jsonl")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VAGENT_",
        env_nested_delimiter="__",
        env_file=".env",
        # An unknown key in .env fails at startup instead of being silently ignored.
        # (Unknown process environment variables are ignored by pydantic-settings.)
        extra="forbid",
    )

    runtime: RuntimeSettings = RuntimeSettings()
    observability: ObservabilitySettings = ObservabilitySettings()
