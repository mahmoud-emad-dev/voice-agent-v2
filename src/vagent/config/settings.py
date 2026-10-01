"""Typed runtime settings: the only place that reads environment variables.

Names use the `VAGENT_` prefix and `__` for nesting, e.g. `VAGENT_RUNTIME__ENVIRONMENT`.
Groups exist only when a phase needs them. Tenant/site configuration (store, currency,
language, policies) is not runtime configuration and never lives here.

Host and port are deliberately absent: uvicorn owns them (`--host`, `--port`), so there is
one source of truth for where the server listens.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class RuntimeSettings(BaseModel):
    environment: Environment = "development"
    service_name: str = Field(default="vagent", min_length=1)


class HttpSettings(BaseModel):
    # Browser origins allowed to call the API (e.g. the chat client in development).
    # Empty means no cross-origin access.
    cors_origins: list[str] = []


class ObservabilitySettings(BaseModel):
    log_level: LogLevel = "INFO"
    resource_ledger_path: Path = Path("benchmarks/resources.jsonl")
    turn_ledger_path: Path = Path("benchmarks/turns.jsonl")


class ModelSettings(BaseModel):
    """The text model behind TurnService. Switching models is a settings change only.

    `route` names the provider that serves the model, `protocol` picks the adapter and
    `model_id` is the provider's exact id. Prices are the model's list price per million
    tokens.
    """

    protocol: Literal["fake", "openai_chat", "gemini_live"] = "fake"
    route: str = Field(default="fake", min_length=1)
    model_id: str = Field(default="fake-echo", min_length=1)
    base_url: str = ""
    api_key: SecretStr | None = None
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_output_tokens: int = Field(default=400, gt=0)
    timeout_s: float = Field(default=20, gt=0)
    # Sent only when set, to providers that support it (e.g. "low", "none").
    reasoning_effort: str | None = None
    price_input_per_m: float = Field(default=0, ge=0)
    price_output_per_m: float = Field(default=0, ge=0)
    price_cached_input_per_m: float | None = Field(default=None, ge=0)


class TurnSettings(BaseModel):
    prompt_version: str = Field(default="base_v2", pattern=r"^[a-z0-9_]+$")
    site_prompt_version: str = Field(default="site_v1", pattern=r"^[a-z0-9_]+$")


class ContextSettings(BaseModel):
    """How a turn's context is built. Budgets are estimated tokens (see application/context).

    Over the total budget the assembler drops page context first, then older recent turns
    (keeping at least `min_recent_messages`), then the session summary. Policy and the
    current message are never dropped.
    """

    policy_version: str = Field(default="ctx_v1", pattern=r"^[a-z0-9_]+$")
    recent_max_messages: int = Field(default=8, ge=0)
    min_recent_messages: int = Field(default=2, ge=0)
    total_budget_tokens: int = Field(default=4000, gt=0)
    site_budget_tokens: int = Field(default=250, gt=0)
    summary_budget_tokens: int = Field(default=400, gt=0)
    recent_budget_tokens: int = Field(default=1500, gt=0)
    page_budget_tokens: int = Field(default=600, gt=0)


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
    http: HttpSettings = HttpSettings()
    observability: ObservabilitySettings = ObservabilitySettings()
    model: ModelSettings = ModelSettings()
    turns: TurnSettings = TurnSettings()
    context: ContextSettings = ContextSettings()

    @model_validator(mode="after")
    def _real_model_outside_development(self) -> Self:
        # The fake model is a development default; staging or production must never
        # answer visitors with it because a variable was forgotten.
        if self.runtime.environment != "development" and self.model.protocol == "fake":
            raise ValueError("model.protocol 'fake' needs runtime.environment 'development'")
        if self.model.protocol != "fake" and not (self.model.base_url and self.model.api_key):
            raise ValueError(
                f"model.protocol {self.model.protocol!r} needs model.base_url and model.api_key"
            )
        return self
