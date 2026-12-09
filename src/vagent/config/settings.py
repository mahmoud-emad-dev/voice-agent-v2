"""Typed runtime settings: the only place that reads environment variables.

Names use the `VAGENT_` prefix and `__` for nesting, e.g. `VAGENT_RUNTIME__ENVIRONMENT`.
Groups exist only when a phase needs them. Tenant/site configuration (store, currency,
language, policies) is not runtime configuration and never lives here.

Host and port are deliberately absent: uvicorn owns them (`--host`, `--port`), so there is
one source of truth for where the server listens.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, IPvAnyNetwork, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class _Group(BaseModel):
    """A settings group. A validation error never shows the values it was given: they hold
    keys, the database URL and the token secret, and errors end up in the service log."""

    model_config = ConfigDict(hide_input_in_errors=True)


class RuntimeSettings(_Group):
    environment: Environment = "development"
    service_name: str = Field(default="vagent", min_length=1)


class HttpSettings(_Group):
    # Browser origins allowed to call the API (e.g. the chat client in development).
    # Empty means no cross-origin access.
    cors_origins: list[str] = []
    # The embeddable widget's files, served at /widget/ when the folder exists (sites load
    # <api>/widget/widget.js). None: not served by this process.
    widget_dir: Path | None = Path("web/widget")
    # A static host page (e.g. the demo store) served at / on the same origin as the API.
    # None: nothing is served at /. A configured folder that does not exist stops startup.
    site_dir: Path | None = None
    # A documentation website's pages, served at /docs/ when the folder exists; a site
    # whose profile names `docs` also reads its help pages from here at startup.
    docs_dir: Path | None = Path("web/docs-site")
    # Peers whose client-IP header is believed (the tunnel or edge proxy in front, as
    # addresses or networks). Empty: the client IP is always the direct peer.
    trusted_proxies: list[IPvAnyNetwork] = []
    # The header such a proxy sets; for a list (X-Forwarded-For) the last entry is used.
    client_ip_header: str = Field(default="CF-Connecting-IP", min_length=1)


class LimitSettings(_Group):
    """Edge limits on turns (adapters/inbound/http/limits.py). Each turn may cost a model
    call on a shared quota; over a limit the caller gets 429 with Retry-After."""

    turns_per_minute_per_ip: int = Field(default=10, gt=0)
    turns_per_minute_per_site: int = Field(default=30, gt=0)
    # Turns of all visitors per UTC day; past it the widget says the demo is resting.
    # 0: no daily cap.
    daily_turn_cap: int = Field(default=500, ge=0)
    # The same for each site, so one site of a shared deployment cannot spend the day of all
    # the others. 0: only the total above.
    daily_turn_cap_per_site: int = Field(default=0, ge=0)
    # Typed turns running at once in this process; one more is told "busy" at once (503).
    # Measured: about 22 at once were served with room to spare; at about 67 the database
    # pool (4 + 2) was full and turns waited for a connection until they failed.
    max_concurrent_turns: int = Field(default=32, ge=1)
    # Largest request body; a turn with a full page state is a few kilobytes.
    max_body_bytes: int = Field(default=65536, gt=0)
    # Widget bootstraps per client IP (each page load asks for its visitor token once).
    bootstraps_per_minute_per_ip: int = Field(default=20, gt=0)


class ObservabilitySettings(_Group):
    log_level: LogLevel = "INFO"
    resource_ledger_path: Path = Path("benchmarks/resources.jsonl")
    turn_ledger_path: Path = Path("benchmarks/turns.jsonl")
    # The exact text each turn sent to the model (with its budget record), for debugging a
    # prompt. It holds visitor messages: off unless a path is set, never on a public site.
    context_log_path: Path | None = None
    # OTLP/HTTP base URL of a tracing backend (spans go to <url>/v1/traces as protobuf).
    # Empty: no export; the turn ledger is written either way.
    otlp_endpoint: str = ""
    # Sent as the Authorization header when the backend needs one.
    otlp_authorization: SecretStr | None = None
    otlp_queue_size: int = Field(default=1000, gt=0)
    # Visitor content in spans: the message, the reply and tool arguments. Off unless the
    # deployment keeps it for a stated time and tells the visitor (the widget shows a notice
    # while it is on).
    trace_visitor_content: bool = False
    # Turn-ledger records older than this are deleted by `vagent-prune` (a daily timer on a
    # server). The tracing backend keeps spans for the same time (its own setting).
    retention_days: int = Field(default=30, ge=1)


class ModelSettings(_Group):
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
    # The model's context window, from its documentation; it caps the context budget.
    context_window_tokens: int = Field(default=32768, gt=0)
    # "automatic_prefix" only when verified for this provider and model.
    prompt_caching: Literal["none", "automatic_prefix", "unknown"] = "unknown"
    timeout_s: float = Field(default=20, gt=0)
    # Live models report usage at turnComplete, 3-7 s after the reply (after playback
    # time). The reply never waits for it: usage is collected in the background for at
    # most this long and written to the turn record when it arrives.
    usage_wait_s: float = Field(default=12.0, ge=0)
    # Live models only: after a turn, keep one session set up with the same system prompt and
    # tools for this long, so the next message skips connect + setup (about 0.4 s measured).
    # 0: off. It holds one provider session while idle (no tokens are counted until a
    # message is sent; the session counts against the key's concurrent-session limit).
    spare_session_s: float = Field(default=0, ge=0, le=300)
    # The model may call the site's tools (only once its adapter and evals support it).
    tools: bool = False
    # Sent only when set, to providers that support it (e.g. "low", "none").
    reasoning_effort: str | None = None
    price_input_per_m: float = Field(default=0, ge=0)
    price_output_per_m: float = Field(default=0, ge=0)
    price_cached_input_per_m: float | None = Field(default=None, ge=0)


class TurnSettings(_Group):
    prompt_version: str = Field(default="base_v5", pattern=r"^[a-z0-9_]+$")
    site_prompt_version: str = Field(default="site_v2", pattern=r"^[a-z0-9_]+$")
    # Tool rules kept apart from the core (base_v6 needs tools_v1); None: the core has them.
    tools_prompt_version: str | None = Field(default=None, pattern=r"^[a-z0-9_]+$")
    voice_prompt_version: str = Field(default="voice_v2", pattern=r"^[a-z0-9_]+$")


class ContextSettings(_Group):
    """How a turn's context is built. Budgets are estimated tokens (see application/context).

    What goes first over the total budget: ContextBudget in application/context. Policy, the
    store profile and the current message are never dropped.
    """

    # ctx_v2: the store's main sections are permanent (a short index, never dropped), and the
    # store's guide for the section being discussed is added when it fits.
    policy_version: Literal["ctx_v1", "ctx_v2"] = "ctx_v1"
    # Keep and send what the visitor was recommended and offered (recommendations of older
    # subjects too), apart from the page.
    shopping_state: bool = False
    # Twelve turns word for word. Real conversations rarely pass that and their messages are
    # short, while a summary costs about 4 s before the reply and loses the exact words.
    recent_max_messages: int = Field(default=24, ge=0)
    min_recent_messages: int = Field(default=2, ge=0)
    total_budget_tokens: int = Field(default=8000, gt=0)
    site_budget_tokens: int = Field(default=250, gt=0)
    summary_budget_tokens: int = Field(default=400, gt=0)
    recent_budget_tokens: int = Field(default=2000, gt=0)
    page_budget_tokens: int = Field(default=600, gt=0)
    memory_budget_tokens: int = Field(default=200, gt=0)


class PageSettings(_Group):
    """How the visitor's page state is shown to the model (application/page_context.py)."""

    format: Literal["lines_v1", "lines_min", "json_v1"] = "lines_v1"
    # Visible products listed, in screen order; the rest are counted, not listed.
    max_items: int = Field(default=8, ge=0, le=30)


class ToolSettings(_Group):
    """The model -> tool -> model loop (application/tools/runner.py)."""

    # Tool rounds per turn; one round is every call the model makes at once. Past it the
    # model is told to answer, and a further call ends the turn.
    max_rounds: int = Field(default=3, ge=1, le=6)
    # Offer only these tools (names); None: every tool the site's data supports.
    only: list[str] | None = None
    # full: the model sees every tool as it is. compact: about a dozen tools that stand for
    # them (application/tools/surface.py); the same handlers, checks and authority run.
    surface: Literal["full", "compact"] = "full"


class RouterSettings(_Group):
    """Which role answers a turn on a site with roles (application/routing.py).

    off: every turn is answered by the single agent (all tools, the full prompt). rules:
    cue rules, then the previous turn's role, else the single agent. small_model: as rules,
    but a message the rules cannot place is classified by the turn model.
    """

    mode: Literal["off", "rules", "small_model"] = "off"


class RetrievalSettings(_Group):
    """Which retrieval profiles serve free-text search, and where a dense leg embeds.

    Profiles are named in `src/vagent/retrieval.toml` (values chosen on the dev set). The
    default is the lexical profile: no network, no key. A profile with a dense leg embeds
    its units at startup (cached under `vector_dir` per model and dims, by each unit's
    text, so a restart embeds only what the cache lacks) and each query live; the key is
    the embedding provider's.
    """

    products_profile: str | None = Field(default="products-lexical", min_length=1)
    policies_profile: str | None = Field(default="policies-lexical", min_length=1)
    docs_profile: str = Field(default="docs-lexical", min_length=1)
    # The provider's endpoint; empty: the route's public default (route "local" needs one).
    embedding_base_url: str = ""
    embedding_api_key: SecretStr | None = None
    # A query embedding slower than this fails the dense leg for that query; the lexical
    # leg answers alone and the trace says so. Well under the search tool's own 2 s limit.
    embedding_timeout_s: float = Field(default=1.5, gt=0)
    # After a rate limit, retry a query embedding only while the total wait stays under
    # this (the provider's own retry delay when it gives one); each wait is traced.
    embedding_retry_budget_s: float = Field(default=0.5, ge=0)
    # The startup index build is a different call from a live query: batches of up to 100
    # texts that take seconds. Its own timeout, a pace in texts per minute (free tiers count
    # every text as a request; 0 = no pacing) and a total wait for rate-limit retries; past
    # that the startup fails, keeping what it already cached.
    embedding_build_timeout_s: float = Field(default=30, gt=0)
    embedding_build_texts_per_minute: int = Field(default=90, ge=0)
    embedding_build_retry_budget_s: float = Field(default=300, ge=0)
    vector_dir: Path = Path(".cache/vectors")


class SessionSettings(_Group):
    """Server-held conversations (PostgreSQL, or process memory in development without a
    database) and when older messages become a summary.

    Messages not yet summarized are folded into the summary once there are more than
    `context.recent_max_messages` of them or they pass `summary_trigger_tokens`; the newest
    `keep_recent_messages` stay verbatim.
    """

    # A session not written for this long can no longer be continued.
    idle_ttl_s: float = Field(default=1800, gt=0)
    # In-memory store only: past this many sessions the least recently used goes.
    max_sessions: int = Field(default=1000, gt=0)
    # A turn holds its session for at most this long; normally it releases it when done. It
    # bounds how long a crashed process can keep a session busy. Longer than the slowest
    # turn (a summary fold, every tool round and the answer, each up to the model timeout:
    # checked at load); a turn that still outlives it cannot write (its writes are fenced).
    lease_ttl_s: float = Field(default=120, gt=0)
    summary_prompt_version: str = Field(default="summary_v2", pattern=r"^[a-z0-9_]+$")
    # Below `context.recent_budget_tokens`: older messages are summarized, never just cut.
    summary_trigger_tokens: int = Field(default=1800, gt=0)
    keep_recent_messages: int = Field(default=12, ge=2)


class IdentitySettings(_Group):
    """Visitor tokens: how the widget proves which site and visitor it speaks for.

    The server signs (HMAC-SHA256) the tenant, site and anonymous visitor it resolved at the
    widget's bootstrap; turns take their scope from that token, never from the body. The
    secret must stay the same across restarts and processes, or every visitor becomes a new
    one: required with a database. Without one (development), each process makes its own.
    """

    token_secret: SecretStr | None = Field(default=None, min_length=32)
    # A visitor token lasts this long; each bootstrap with a valid one renews it.
    token_days: int = Field(default=30, ge=1, le=365)


class MemorySettings(_Group):
    """What the agent may remember about a visitor across conversations (application/memory).

    Strict by default: only what the visitor said is stored; the model's own conclusions
    need `store_inferred`, and reach the model only above `min_confidence_to_use`.
    """

    enabled: bool = True
    store_inferred: bool = False
    min_confidence_to_use: float = Field(default=0.8, ge=0, le=1)
    # A preference lasts this long after it was last stated (inferred: inferred_days).
    retention_days: int = Field(default=30, ge=1, le=365)
    inferred_days: int = Field(default=7, ge=1, le=365)
    # At most this many reach the model on a turn, newest first.
    max_in_context: int = Field(default=8, ge=1, le=20)


class DatabaseSettings(_Group):
    """PostgreSQL, where application state lives (sessions, visitors, preferences).

    No URL: sessions stay in process memory, which only development allows. The URL may name
    a Unix socket and no password (`postgresql+psycopg://vagent@/vagent?host=/run/postgresql`,
    peer authentication). The schema is migrated by the operator (`alembic upgrade head`),
    never by the service; startup and readiness check that it is at the version this code
    expects.

    Transactions last milliseconds (no model call runs inside one), so a few connections
    serve many sessions: pool_size + max_overflow is the most this process opens.
    """

    url: SecretStr | None = None
    pool_size: int = Field(default=4, ge=1, le=10)
    max_overflow: int = Field(default=2, ge=0, le=10)
    # How long a request waits for a free pooled connection before it fails.
    pool_timeout_s: float = Field(default=5, gt=0)
    # How long opening a new connection may take (whole seconds, as the driver takes it).
    connect_timeout_s: int = Field(default=5, gt=0)
    # Any statement running longer is cancelled by the server.
    statement_timeout_ms: int = Field(default=5000, gt=0)


class SitesSettings(_Group):
    """Where site profiles come from besides the packaged `sites.toml`."""

    # A server-local TOML file of more sites (same format), read at startup: a real store's
    # address stays out of the repository. A site id in both files is an error.
    extra_file: Path | None = None
    # Serve the packaged demo sites too. The container image turns this off: it ships without
    # the demo help pages, so it starts with no site until one is configured.
    demo: bool = True
    # The only sites this deployment serves; empty: all of them, the packaged demo sites
    # included. A deployment dedicated to one client names that client's sites here.
    only: list[str] = []


class CommerceSettings(_Group):
    """Commerce backends (WooCommerce): how they are called and how the catalog keeps up.

    Starting controls (P7): timeout 3 s, 2 retries for sync reads, 1 for the reads behind an
    answer or a confirm (a visitor is waiting), poll every 300 s (the timer), reconcile hourly.
    """

    # Per-site credential folders (site `commerce.credentials` names one), readable only by
    # the service. Required when any site has a commerce backend.
    secrets_dir: Path | None = None
    timeout_s: float = Field(default=3.0, gt=0, le=30)
    retries: int = Field(default=2, ge=0, le=5)
    live_retries: int = Field(default=1, ge=0, le=3)
    # The service checks its sites' local catalog version this often (a webhook it processed
    # itself reloads at once).
    refresh_s: float = Field(default=15, gt=0)
    # The sync command reconciles when the last reconciliation is older than this.
    reconcile_every_s: int = Field(default=3600, gt=0)
    # A webhook body larger than this is refused unread (a product is a few kilobytes).
    webhook_max_bytes: int = Field(default=262144, gt=0)
    # After a cart add that got no answer, how long the shop may still apply it: until then
    # a click only reads the cart, never sends again. Above the store's longest request.
    effect_settle_s: int = Field(default=90, ge=10, le=600)


class VoiceSettings(_Group):
    """Native realtime voice (P8): the provider connection; sites choose model and voice in
    their VoiceProfile. Off unless enabled with a key; text works either way.
    """

    enabled: bool = False
    # The sites that offer voice here, by id (a JSON list in the environment). None unless
    # named: voice is an opt-in beta (D-089), so a deployment can serve it on one demo site
    # while every other site, its voice profile or not, stays text only.
    sites: list[str] = []
    protocol: Literal["gemini_live"] = "gemini_live"
    url: str = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    )
    api_key: SecretStr | None = None
    connect_timeout_s: float = Field(default=10, gt=0, le=30)
    # A ticket (from an authenticated HTTP call) opens one voice WebSocket within this time.
    ticket_ttl_s: int = Field(default=30, ge=5, le=120)
    # Open voice connections this process serves at once (each holds a provider socket and
    # streams audio both ways); one more is refused with voice_busy. A LiveKit room counts
    # once, from its creation; a visitor has at most one (a new one replaces its earlier).
    # One process has about 1.5 cores of work in it and a native session over LiveKit takes
    # about 0.7, so two; a lighter setup may allow more, once measured.
    max_connections: int = Field(default=2, ge=1, le=50)
    # Of those, how many one site may hold (a shared deployment). None: all of them.
    max_connections_per_site: int | None = Field(default=None, ge=1, le=50)
    # And how many one client address may hold, below the total so that one address cannot
    # take every slot. Visitors behind one shared address (an office, a carrier's NAT) share
    # it: the next one there waits for a slot.
    max_connections_per_ip: int = Field(default=1, ge=1, le=50)
    # Seconds of voice a visitor, and a whole site, may use per UTC day (both lanes; counted
    # when a connection ends, checked before a ticket or room is issued with the time of the
    # sessions still running added, so each running session can overrun by at most its own
    # length). Voice is bounded by minutes, not by the daily turn cap
    # (D-085): it uses provider time while the visitor only listens.
    visitor_daily_s: int = Field(default=600, ge=60, le=86400)
    site_daily_s: int = Field(default=7200, ge=60, le=864000)
    # Provider reconnects in a row without a finished turn before the connection gives up.
    max_reconnects: int = Field(default=2, ge=0, le=5)
    # List prices per million tokens by modality (gemini-4-live and 3.8-live, paid tier,
    # 2026-11-13); the free tier costs nothing, the record shows what it would cost.
    price_text_in_per_m: float = Field(default=0.75, ge=0)
    price_audio_in_per_m: float = Field(default=3.0, ge=0)
    price_text_out_per_m: float = Field(default=4.5, ge=0)
    price_audio_out_per_m: float = Field(default=12.0, ge=0)


class SpeechSettings(_Group):
    """Speech-to-text for the cascade lane, and for word evidence on the native lane (D-088);
    text-to-speech for the cascade lane.
    Off ("none") unless a provider is named; with a provider but no key the service starts
    without it and logs why. Text and native voice work either way."""

    stt_provider: Literal["none", "deepgram"] = "none"
    stt_model: str = Field(default="nova-3", min_length=1)
    # Silence that ends an utterance (the provider's endpointing).
    stt_endpointing_ms: int = Field(default=300, ge=10, le=5000)
    # The word-gap fallback that ends an utterance endpointing missed (provider minimum 1000).
    stt_utterance_end_ms: int = Field(default=1000, ge=1000, le=5000)
    stt_api_key: SecretStr | None = None
    # Text-to-speech; the cascade lane needs both. The voice speaks when a site's profile
    # names none (any voice speaks the profile's language; a native one sounds best).
    tts_provider: Literal["none", "inworld"] = "none"
    tts_model: str = Field(default="inworld-tts-2", min_length=1)
    tts_voice: str = Field(default="Dennis", pattern=r"^[A-Za-z0-9_.-]{2,64}$")
    tts_api_key: SecretStr | None = None


class ExecutionSettings(_Group):
    """How native voice work is executed (application/execution.py). Typed and cascade turns
    are not affected: they already run in the backend.

    direct: the realtime model calls the shop's tools itself. hybrid: it only talks, and
    delegates all work to the backend. auto: quick tools stay direct, work that waits on the
    shop's order system or has a specialist is delegated.
    """

    voice_mode: Literal["direct", "hybrid", "auto"] = "direct"
    # A voice connection may ask for its own mode, and is told which path served it: for
    # demonstrations and measurements. Never in production.
    demo: bool = False
    specialists: bool = True  # off: delegated work goes to ordinary roles only
    # When a specialist's attempt fails or is doubtful, repeat it once on `strong_model`.
    # always: start on it (evaluations). Nothing happens without a strong_model.
    escalation: Literal["off", "auto", "always"] = "auto"
    # auto mode: a tool allowed to take longer than this is slow, and its work is delegated.
    direct_max_tool_s: float = Field(default=2.0, gt=0, le=10)
    # All attempts of one delegated task together.
    deadline_s: float = Field(default=20.0, gt=0, le=60)
    # How long delegated work waits for one tool, where the tool's own limit is shorter: the
    # visitor is not kept in silence meanwhile, so a slow shop can still answer.
    tool_timeout_s: float = Field(default=10.0, ge=0, le=30)
    # A delegated task running this long is acknowledged to the visitor, once.
    filler_after_s: float = Field(default=1.2, ge=0, le=10)


class LiveKitSettings(_Group):
    """Voice over a self-hosted LiveKit server (WebRTC), beside the voice WebSocket. The API
    joins each room itself as the agent; off unless both URLs, key and secret are set."""

    # The server as the API reaches it, and as the browser does. Both are set, even when
    # equal: the API's address may be private and is never handed to a browser by default.
    url: str | None = Field(default=None, pattern=r"^wss?://")
    browser_url: str | None = Field(default=None, pattern=r"^wss?://")
    api_key: SecretStr | None = None
    api_secret: SecretStr | None = None
    # Rooms this deployment makes carry this prefix, so deployments sharing one server and
    # key never take each other's rooms for their own.
    room_prefix: str = Field(default="dev-", pattern=r"^[a-z0-9]{1,12}-$")
    # A browser token only joins: once in, the server keeps the participant connected.
    token_ttl_s: int = Field(default=60, ge=10, le=600)
    # How long the agent waits for the visitor to join and say start.
    join_timeout_s: float = Field(default=20, gt=0, le=120)

    @property
    def ready(self) -> bool:
        return bool(self.url and self.browser_url and self.api_key and self.api_secret)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VAGENT_",
        env_nested_delimiter="__",
        env_file=".env",
        # An unknown key in .env fails at startup instead of being silently ignored.
        # (Unknown process environment variables are ignored by pydantic-settings.)
        extra="forbid",
        # Errors name the setting and the problem, never the values (secrets among them).
        hide_input_in_errors=True,
    )

    runtime: RuntimeSettings = RuntimeSettings()
    http: HttpSettings = HttpSettings()
    limits: LimitSettings = LimitSettings()
    observability: ObservabilitySettings = ObservabilitySettings()
    model: ModelSettings = ModelSettings()
    turns: TurnSettings = TurnSettings()
    context: ContextSettings = ContextSettings()
    sessions: SessionSettings = SessionSettings()
    page: PageSettings = PageSettings()
    tools: ToolSettings = ToolSettings()
    router: RouterSettings = RouterSettings()
    retrieval: RetrievalSettings = RetrievalSettings()
    database: DatabaseSettings = DatabaseSettings()
    identity: IdentitySettings = IdentitySettings()
    memory: MemorySettings = MemorySettings()
    sites: SitesSettings = SitesSettings()
    commerce: CommerceSettings = CommerceSettings()
    voice: VoiceSettings = VoiceSettings()
    speech: SpeechSettings = SpeechSettings()
    livekit: LiveKitSettings = LiveKitSettings()
    execution: ExecutionSettings = ExecutionSettings()
    # The model that writes summaries; the turn model when unset.
    summary_model: ModelSettings | None = None
    # A stronger (slower, dearer) model some delegated work may be repeated on; None: no
    # escalation. The same model with more `reasoning_effort` counts.
    strong_model: ModelSettings | None = None
    # The approved second model, at another provider: it answers a turn the first model's
    # provider failed (timeout, quota, outage). None: such a turn fails and says so.
    fallback_model: ModelSettings | None = None

    @model_validator(mode="after")
    def _real_model_outside_development(self) -> Self:
        # The fake model is a development default; staging or production must never
        # answer visitors with it because a variable was forgotten.
        for name, model in (
            ("model", self.model),
            ("summary_model", self.summary_model),
            ("strong_model", self.strong_model),
            ("fallback_model", self.fallback_model),
        ):
            if model is None:
                continue
            if model.protocol == "fake" and self.runtime.environment != "development":
                raise ValueError(f"{name}.protocol 'fake' needs runtime.environment 'development'")
            if model.protocol != "fake" and not (model.base_url and model.api_key):
                raise ValueError(f"{name}.protocol {model.protocol!r} needs base_url and api_key")
        if self.voice.enabled and self.voice.api_key is None:
            raise ValueError("voice.enabled needs voice.api_key")
        if self.execution.demo and self.runtime.environment == "production":
            raise ValueError("execution.demo is not allowed in runtime.environment 'production'")
        # Sessions in process memory are lost on every restart: development only.
        if self.database.url is None and self.runtime.environment != "development":
            raise ValueError("database.url is required outside runtime.environment 'development'")
        if self.database.url is not None and self.identity.token_secret is None:
            raise ValueError("identity.token_secret is required with database.url")
        if self.database.pool_size + self.database.max_overflow > 10:
            raise ValueError("database.pool_size + database.max_overflow exceeds 10 connections")
        slowest_turn_s = self.model.timeout_s * (self.tools.max_rounds + 2)
        if self.fallback_model:  # the whole answer once more, on the backup
            slowest_turn_s += self.fallback_model.timeout_s * (self.tools.max_rounds + 1)
        if self.sessions.lease_ttl_s <= slowest_turn_s:
            raise ValueError(
                f"sessions.lease_ttl_s must exceed the slowest turn ({slowest_turn_s:g} s:"
                " model.timeout_s x (tools.max_rounds + 2), and with a fallback_model its"
                " timeout_s x (tools.max_rounds + 1))"
            )
        if self.sessions.keep_recent_messages > self.context.recent_max_messages:
            raise ValueError("sessions.keep_recent_messages exceeds context.recent_max_messages")
        return self
