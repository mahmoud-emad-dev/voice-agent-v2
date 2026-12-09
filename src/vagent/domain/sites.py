"""A site (tenant) the agent works for, and the profile the agent is told about it.

The profile is configuration, not shop data: name, kind, market, language, tone, what the
assistant can do there and fixed constraints. Catalog, live prices, stock and policy texts
never belong here; they arrive later through tools and retrieval.
"""

import re
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from vagent.domain.roles import RoleName
from vagent.domain.specialists import SpecialistName

_URL = r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$"
_ORIGIN = r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$"


class CommerceConfig(BaseModel):
    """The site's commerce backend: where it is and which secrets reach it, never the secrets.

    `credentials` names a folder under the deployment's secrets directory holding the files
    `rest-read-consumer-key`, `rest-read-consumer-secret` and `webhook-secret`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["woocommerce"]
    # WordPress's home URL (the public name shoppers use).
    home_url: str = Field(pattern=_URL)
    # Where the server sends requests, when not the home URL (a private address).
    base_url: str | None = Field(default=None, pattern=_URL)
    credentials: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")


# A model's thinking level. TOML has no null, so `thinking = "none"` stands for a model that
# takes no such setting (3.8 Live rejects thinkingLevel): None, and the adapter omits it.
Thinking = Annotated[
    Literal["minimal"] | None, BeforeValidator(lambda v: None if v == "none" else v)
]


class VoiceFallback(BaseModel):
    """The model used instead when the site's own model will not open (VoiceSession)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(pattern=r"^[a-z0-9.-]{3,64}$")
    voice: str = Field(pattern=r"^[A-Za-z0-9-]{2,64}$")
    thinking: Thinking = "minimal"


class VoiceProfile(BaseModel):
    """A site's native voice: only controls the provider proves and we measured.

    Non-secret configuration, kept with the site profile; the provider key stays a server
    secret. Turn detection stays the provider's own (its sensitivity and silence settings).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(default="gemini-4-live", pattern=r"^[a-z0-9.-]{3,64}$")
    voice: str = Field(default="Kore", pattern=r"^[A-Za-z0-9-]{2,64}$")
    # The voice's language/accent conditioning (BCP-47); replies still follow the visitor.
    language_code: str | None = Field(default=None, pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,4})?$")
    # Pinned, not left to a provider default: tools are BLOCKING (the model waits for the
    # shop's answer before speaking about it), which 4 Live allows at minimal thinking only.
    # None (`"none"` in TOML): the model has no such setting (3.8 Live).
    thinking: Thinking = "minimal"
    # Native lane: another model and voice for when this model fails to open twice in a row
    # (unavailable or out of quota) or rejects the setup. Kept for the rest of that voice
    # session. None: no switch, as before.
    fallback: VoiceFallback | None = None
    # How to speak, added to the site's prompt for the voice channel only.
    style: str = Field(default="", max_length=1200)
    # Phones only: how much quieter the widget plays the voice, in dB (0: as sent). The
    # voice, its speed and every other device stay as they are.
    phone_gain_db: float = Field(default=0.0, ge=-12.0, le=0.0)
    # One voice connection lasts at most this long; then the visitor continues in text or
    # starts voice again.
    max_session_s: int = Field(default=600, ge=60, le=900)
    # Provider turn detection: how much silence ends the visitor's turn, and how eagerly
    # speech is detected (low: fewer false starts from noise, slower to react).
    end_silence_ms: int | None = Field(default=None, ge=100, le=3000)
    start_sensitivity: Literal["high", "low"] | None = None
    end_sensitivity: Literal["high", "low"] | None = None
    # Speech needed before the visitor counts as speaking (the provider's prefix padding).
    # Measured in P8: 500 ms did not stop short backchannels ("mm", "okay") interrupting.
    start_padding_ms: int | None = Field(default=None, ge=0, le=2000)
    # Words visitors of this site say, for the provider's transcription of weak or broken
    # sound in the site's own language. Never a yes, a no, or "add it": a cut-off "لا لحظة"
    # was written as the listed "تمام".
    heard_words: tuple[str, ...] = Field(default=(), max_length=100)
    # Who decides that speech over the agent is an interruption. "provider": its turn
    # detection, as in P8 (the frozen reference lane). "app": the application holds the
    # microphone back while the agent plays and lets through only speech that lasts
    # `barge_in_ms` above `barge_in_dbfs` (application/interruption.py).
    interruption: Literal["provider", "app"] = "provider"
    barge_in_ms: int = Field(default=500, ge=100, le=2000)
    barge_in_dbfs: float = Field(default=-40.0, ge=-70.0, le=-10.0)
    # App mode, echo: while the agent plays, speech must also be at most this far below the
    # agent's own audio (its loudest 20 ms around that moment), so its echo through a
    # speaker never counts (application/interruption.py): 10 dB above an echo at -20 dB,
    # the leak measured to cut every reply. -10 dropped a laptop microphone's normal voice
    # (with echo cancellation, often 10+ dB under the agent's peaks): -20.
    # None: the fixed level only.
    barge_in_agent_db: float | None = Field(default=-20.0, ge=-40.0, le=0.0)
    # App mode: pause the agent's audio once speech over it has lasted `pause_after_ms`,
    # resume it if the speech is rejected; so the agent falls silent quickly while the
    # takeover is still undecided. Not on the first loud frame: a cough or an echo burst
    # would make audible stops even when the gate rejects them.
    pause_on_speech: bool = True
    pause_after_ms: int = Field(default=200, ge=0, le=1000)
    # Cascade only (it has the transcript): speech that lasts `barge_in_ms` pauses the agent
    # and its words decide; only a backchannel ("آه", "تمام", "uh-huh") lets the agent go on.
    barge_in_words: bool = False
    # Shown on the microphone as "Beta" (D-089): voice is an opt-in beta until a lane meets
    # the turn-taking gate. A site offers voice only with this profile; without it, none.
    beta: bool = True
    # Which voice lane serves the site, and the one used instead when this deployment cannot
    # start it (its provider is not configured). "native": one realtime speech model
    # (`model`, `voice`). "cascade": speech-to-text -> the typed turn -> text-to-speech,
    # with the provider's own endpointing and the same app-owned barge-in settings above.
    # Chosen per session at its start, never switched inside a session (D-084).
    lane: Literal["native", "cascade"] = "native"
    fallback_lane: Literal["native", "cascade"] | None = None
    # Cascade only. What the speech-to-text listens for (BCP-47, or "multi" for its language
    # detection); default: `language_code`, else "multi". The text-to-speech voice (provider
    # voice id); default: the provider's own voice for the language.
    stt_language: str | None = Field(
        default=None, pattern=r"^([a-z]{2,3}(-[A-Za-z0-9]{2,4})?|multi)$"
    )
    tts_voice: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{2,64}$")

    @model_validator(mode="after")
    def _cascade_has_a_language(self) -> Self:
        # The text-to-speech needs a real language to speak in; "multi" is a speech-to-text
        # mode only.
        if "cascade" in (self.lane, self.fallback_lane) and self.language_code is None:
            raise ValueError("a voice profile with a cascade lane needs language_code")
        return self


class Greeting(BaseModel):
    """The widget's opening words for a site: fixed text the widget shows, never a model call
    and never sound. Shown once per browser session (not again on navigation, reconnect or
    reload)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The opening line in the conversation, per language (it names the site and what the
    # assistant can do); a language left out uses the widget's own default line.
    ar: str | None = Field(default=None, min_length=1, max_length=400)
    en: str | None = Field(default=None, min_length=1, max_length=400)
    # For a visitor this site has seen before (a kept visitor token).
    returning_ar: str | None = Field(default=None, min_length=1, max_length=400)
    returning_en: str | None = Field(default=None, min_length=1, max_length=400)
    # The short note beside the closed launcher; None: the opening line.
    nudge_ar: str | None = Field(default=None, min_length=1, max_length=120)
    nudge_en: str | None = Field(default=None, min_length=1, max_length=120)
    # One or two things to ask, shown on the welcome card as buttons that send them.
    suggestions_ar: list[Annotated[str, Field(min_length=1, max_length=48)]] = Field(
        default=[], max_length=2
    )
    suggestions_en: list[Annotated[str, Field(min_length=1, max_length=48)]] = Field(
        default=[], max_length=2
    )
    # Opening the panel on an empty conversation shows the greeting as the assistant's line.
    on_open: bool = True
    # A short note beside the closed launcher after this many seconds on the site; None: none.
    nudge_after_s: int | None = Field(default=None, ge=3, le=120)
    # Page events the site approves to show that note at once (the page dispatches
    # `vagent:greet` with {detail: {event}}), e.g. "added_to_cart".
    events: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]] = Field(
        default=[], max_length=5
    )


_HEX = r"^#[0-9a-fA-F]{6}$"


class WidgetTheme(BaseModel):
    """The widget's look on a site, so it reads as part of the site: its colours, type and
    corner radius, and the side of the screen it sits on. Values become CSS custom properties
    (the widget's --va-* tokens); anything left out keeps the widget's neutral default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accent: str | None = Field(default=None, pattern=_HEX)
    text: str | None = Field(default=None, pattern=_HEX)
    muted: str | None = Field(default=None, pattern=_HEX)
    line: str | None = Field(default=None, pattern=_HEX)
    surface: str | None = Field(default=None, pattern=_HEX)
    # A font stack of names only (no url() or other CSS can get through).
    font: str | None = Field(default=None, max_length=160, pattern=r"^[A-Za-z0-9 ,\"'-]+$")
    radius_px: int | None = Field(default=None, ge=0, le=28)
    # The physical side the launcher and panel start on; None: the page's reading side.
    side: Literal["left", "right"] | None = None
    # The studio look's voice visual around its disc; None: the widget's default (ring).
    visualizer: Literal["ring", "radial"] | None = None


# The widget's presentations (web/widget/app.js view()), smallest to largest.
WidgetView = Literal["closed", "ambient", "compact", "standard", "expanded"]


class Site(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    site_id: str
    # The tenant (customer) that owns the site and every visitor, session and preference on it.
    tenant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    name: str = Field(min_length=1)
    # The name the widget's welcome card shows in each language; None: `name`.
    name_ar: str | None = Field(default=None, min_length=1, max_length=60)
    name_en: str | None = Field(default=None, min_length=1, max_length=60)
    kind: str = Field(min_length=1)  # e.g. "online perfume shop"
    country: str = Field(pattern=r"^[A-Z]{2}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    primary_language: Literal["ar", "en"]
    # The Arabic most visitors write, as a hint only: replies follow the visitor's own words.
    dialect: Literal["saudi", "egyptian", "gulf", "msa"] | None = None
    tone: str = Field(min_length=1, max_length=300)
    capabilities: list[str] = Field(min_length=1, max_length=10)
    constraints: list[str] = Field(default=[], max_length=10)
    # When the model is offered the site's tools: what it can do in addition, and the
    # constraints that replace `constraints` (None: the same constraints).
    tool_capabilities: list[str] = Field(default=[], max_length=10)
    tool_constraints: list[str] | None = Field(default=None, max_length=10)
    # The site's catalog fixture (fixtures/<name>); None: the agent has no shop data here.
    catalog: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
    # A real commerce backend: its catalog is synchronized into the database, its live terms
    # and cart are the authority. Exclusive with a catalog fixture.
    commerce: CommerceConfig | None = None
    # A commerce site's own data beside its synchronized catalog (fixtures/<name>): its
    # policy pages as a policy book (policies.json) and the words shoppers use for its brands
    # and categories, and what it does not sell (vocabulary.json).
    data: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
    # Trusted site configuration, never a browser/model URL. Base of the shop's published JSON.
    comparison_data_url: str | None = Field(default=None, max_length=300)
    # The core prompt for this site when it is not the deployment's (prompts/<name>.md): a
    # website that is not a shop, such as a help centre.
    prompt: str | None = Field(default=None, pattern=r"^[a-z0-9_]+$")
    # A documentation site served by this deployment under this path (its pages are read
    # from the deployment's docs folder at startup, http.docs_dir).
    docs: str | None = Field(default=None, pattern=r"^/[a-z0-9/_-]*$")
    # Page origins allowed to start a widget visitor for this site (exact scheme://host[:port]).
    # Empty: any page may (demo sites only; a commerce site must name its storefront).
    allowed_origins: list[str] = Field(default=[], max_length=10)
    # Native voice for this site; None: text only.
    voice: VoiceProfile | None = None
    # Roles a turn may be routed to besides the single agent (domain/roles.py); empty: none.
    roles: list[RoleName] = []
    # Specialists delegated voice work may go to (domain/specialists.py); empty: none.
    specialists: list[SpecialistName] = []
    # Days after delivery a return may be requested through the agent; None: returns off.
    # Needs a commerce backend that records returns (WooCommerce does not: see its adapter).
    returns_window_days: int | None = Field(default=None, ge=1, le=365)
    # The widget's opening words; None: the widget's default line, no nudge.
    greeting: Greeting | None = None
    # The widget's look on this site; None: the neutral default.
    theme: WidgetTheme | None = None
    # The widget views a visitor can reach here; one not listed is never shown (its button is
    # hidden, and the widget steps to the nearest listed view). The launcher and the panel
    # (closed, standard) are always there.
    views: list[WidgetView] = ["closed", "ambient", "compact", "standard", "expanded"]
    # Where the visitor checks out: the widget's guided checkout, or the shop's own cart and
    # checkout pages ("host": the cart commands open the host's cart; no guided checkout).
    checkout: Literal["guided", "host"] = "guided"

    @field_validator("views")
    @classmethod
    def _views_keep_launcher_and_panel(cls, views: list[WidgetView]) -> list[WidgetView]:
        if not {"closed", "standard"} <= set(views) or len(set(views)) < len(views):
            raise ValueError("list each view once; closed and standard are always there")
        return views

    @field_validator("roles")
    @classmethod
    def _roles_beside_general(cls, roles: list[RoleName]) -> list[RoleName]:
        if "general" in roles or len(set(roles)) < len(roles):
            raise ValueError("list each role once; general is always there")
        return roles

    @model_validator(mode="after")
    def _one_catalog_source(self) -> Self:
        if self.catalog and self.commerce:
            raise ValueError("a site has a catalog fixture or a commerce backend, not both")
        if self.commerce and not self.allowed_origins:
            raise ValueError("a commerce site must list the allowed_origins of its storefront")
        for origin in self.allowed_origins:
            if not _matches(_ORIGIN, origin):
                raise ValueError("allowed_origins holds scheme://host[:port] origins only")
        if self.comparison_data_url and not any(
            re.fullmatch(
                re.escape(origin) + r"(?:/[A-Za-z0-9_-]+)*/data/?", self.comparison_data_url
            )
            for origin in self.allowed_origins
        ):
            raise ValueError("comparison_data_url must be a /data path on an allowed origin")
        return self


def _matches(pattern: str, value: str) -> bool:
    return re.fullmatch(pattern, value) is not None
