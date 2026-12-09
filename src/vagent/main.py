"""Application factory: the composition point of the service.

Run with `uvicorn vagent.main:create_app --factory`. A factory (not a module-level
`app`) lets every test and process build an isolated app from its own Settings.
"""

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope as AsgiScope

from vagent import __version__
from vagent.adapters.inbound.http.limits import BodyLimitMiddleware, TurnLimits, TurnSlots
from vagent.adapters.inbound.http.request_logging import RequestLoggingMiddleware
from vagent.adapters.inbound.http.router import router
from vagent.adapters.inbound.http.turn_ledger import TurnLedger
from vagent.adapters.inbound.http.voice import VoiceTickets
from vagent.adapters.outbound.commerce.woocommerce import WooCatalog
from vagent.adapters.outbound.otlp import TraceExporter
from vagent.adapters.outbound.postgres.catalog_store import PostgresCatalogStore
from vagent.adapters.outbound.postgres.checkout_orders import PostgresOrderClaims
from vagent.adapters.outbound.postgres.database import check_schema, create_engine
from vagent.adapters.outbound.postgres.preference_store import PostgresPreferenceStore
from vagent.adapters.outbound.postgres.session_store import PostgresSessionStore
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.adapters.outbound.postgres.voice_usage import PostgresVoiceUsage
from vagent.adapters.outbound.session.memory import InMemoryVisitorStore, InMemoryVoiceUsage
from vagent.adapters.outbound.speech.deepgram import DeepgramStt
from vagent.adapters.outbound.speech.inworld import InworldTts
from vagent.adapters.outbound.voice.gemini_live import GeminiLiveVoice
from vagent.application.catalog_sync import CatalogSync, InboxProcessor, SiteCatalogs
from vagent.application.checkout import CheckoutService
from vagent.application.identity import VisitorTokens
from vagent.application.ports import StateUnavailable, TextModelPort
from vagent.application.realtime import RealtimeVoicePort
from vagent.application.returns import run_recovery
from vagent.application.speech import STTPort
from vagent.application.voice import VoicePricing
from vagent.bootstrap import (
    build_commerce,
    build_model,
    build_retrieval,
    build_returns,
    build_turn_service,
    fact_files,
    load_catalogs,
    load_policies,
    load_sites,
    load_vocabularies,
    webhook_secret,
    woo_client,
)
from vagent.config import Settings
from vagent.domain.sessions import Scope
from vagent.observability.logging import configure_logging
from vagent.observability.measurement import TurnRecord, append_record

logger = structlog.stdlib.get_logger("vagent")


class ReleaseFiles(StaticFiles):
    """Static files of this release (the widget's, the help site's), at two kinds of address.

    /widget/v/<version>/<file>: the files of the release whose content hash is <version>.
    They never change under that address, so browsers and CDNs keep them for good, and the
    next release is a new address. The loader (widget.js) imports the widget from here.

    /widget/<file>: the same files without a version, revalidated on every load (ETag, a
    cheap 304). Host pages embed the loader at this address; it must stay small and stable,
    because a CDN may still keep it for hours whatever the origin says (D-082).

    An old version (a page loaded before a release) gets today's files, revalidated: one
    page could then mix two releases, but only until its next load, and never under an
    address cached for good.
    """

    def __init__(self, *, directory: Path, html: bool = False) -> None:
        super().__init__(directory=directory, html=html)
        self.version = asset_version(directory)

    async def get_response(self, path: str, scope: AsgiScope) -> Response:
        parts = path.split("/", 2)
        version = None
        if len(parts) == 3 and parts[0] == "v":
            version, path = parts[1], parts[2]
        response = await super().get_response(path, scope)
        if version == self.version and response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


def asset_version(directory: Path) -> str:
    """A short hash of every file's path and content: the same files, the same version."""
    digest = hashlib.sha256()
    for file in sorted(p for p in directory.rglob("*") if p.is_file()):
        digest.update(file.relative_to(directory).as_posix().encode() + b"\0")
        digest.update(file.read_bytes())
    return digest.hexdigest()[:12]


def create_app(settings: Settings | None = None, model: TextModelPort | None = None) -> FastAPI:
    """Build the app. `model` overrides the configured one (tests inject a fake)."""
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        loaded: list[str] = app.state.loaded
        engine = None
        if settings.database.url is not None:
            engine = create_engine(settings.database)
            try:
                await check_schema(engine)
            except BaseException:
                await engine.dispose()
                raise
        app.state.database = engine
        loaded.append("database")
        text_model = model or build_model(settings.model)
        # A separate summary model only when configured (and never with an injected model).
        summary_model = None
        if settings.summary_model and model is None:
            summary_model = build_model(settings.summary_model)
        strong_model = None
        if settings.strong_model and model is None:
            strong_model = build_model(settings.strong_model)
        fallback_model = None
        if settings.fallback_model and model is None:
            fallback_model = build_model(settings.fallback_model)
        loaded.append("model")
        sites = app.state.sites = load_sites(
            extra=settings.sites.extra_file, only=settings.sites.only, demo=settings.sites.demo
        )
        if engine is None and any(site.commerce for site in sites.values()):
            raise ValueError("a site with a commerce backend needs database.url (its catalog)")
        sessions, preferences = None, None
        app.state.visitors = InMemoryVisitorStore()
        app.state.voice_usage = InMemoryVoiceUsage()
        if engine is not None:
            await register_sites(engine, sites)
            sessions = PostgresSessionStore(
                engine,
                idle_ttl_s=settings.sessions.idle_ttl_s,
                lease_ttl_s=settings.sessions.lease_ttl_s,
            )
            app.state.visitors = PostgresVisitorStore(engine)
            preferences = PostgresPreferenceStore(engine)
            app.state.voice_usage = PostgresVoiceUsage(engine)
        loaded.append("sites")
        catalogs, policies = load_catalogs(sites), load_policies(sites)
        app.state.catalogs = catalogs  # each site's current catalog service
        loaded.append("catalogs")
        retrieval = await build_retrieval(settings.retrieval, catalogs, policies)
        refresher: asyncio.Task[None] | None = None
        sources: list[WooCatalog] = []
        inbox = InboxProcessor({}, lambda: None)
        if engine is not None:
            # Commerce sites: the synchronized catalog from the database, swapped in with its
            # retrievers whenever the sync moves its version; webhook deliveries processed
            # here as they arrive (the timer's sync is the safety net).
            store = app.state.catalog_store = PostgresCatalogStore(engine)
            site_catalogs = SiteCatalogs(
                store,
                sites,
                catalogs,
                retrieval.sites,
                lambda site_id, catalog: retrieval.build_site(catalog, policies.get(site_id)),
                load_vocabularies(sites),
                fact_files(sites),
            )
            await site_catalogs.refresh_all()
            syncs: dict[str, CatalogSync] = {}
            for site_id in site_catalogs.site_ids:
                site = sites[site_id]
                sources.append(WooCatalog(woo_client(site, settings.commerce)))
                syncs[site_id] = CatalogSync(
                    store, sources[-1], Scope(tenant_id=site.tenant_id, site_id=site_id)
                )
                if (secret := webhook_secret(site, settings.commerce)) is not None:
                    app.state.webhook_secrets[site_id] = secret
            inbox = InboxProcessor(syncs, site_catalogs.wake.set)
            if syncs:
                refresher = asyncio.create_task(site_catalogs.run(settings.commerce.refresh_s))
        app.state.inbox = inbox
        commerce = app.state.commerce = build_commerce(sites, settings.commerce)
        checkout = app.state.checkout = CheckoutService(
            PostgresOrderClaims(engine) if engine else None
        )
        # Return requests are durable workflows: only with the database.
        returns = app.state.returns = (
            build_returns(settings, sites, commerce, engine) if engine else {}
        )
        recovery = (
            asyncio.create_task(run_recovery(returns, sites, settings.commerce.effect_settle_s))
            if returns
            else None
        )
        loaded.append("retrieval")
        exporter = app.state.trace_exporter = _trace_exporter(settings)
        app.state.turn_service = build_turn_service(
            settings,
            text_model,
            record=_recorder(settings, exporter),
            summary_model=summary_model,
            strong_model=strong_model,
            fallback_model=fallback_model,
            sessions=sessions,
            preferences=preferences,
            sites=sites,
            catalogs=catalogs,
            policies=policies,
            retrieval=retrieval,
            commerce=commerce,
            returns=returns,
            checkout=checkout,
        )
        app.state.voice_port = _voice_port(settings)
        # The cascade lane starts only with both; speech-to-text alone still serves the
        # native lane's word evidence.
        app.state.stt_port = _stt_port(settings)
        app.state.tts_port = tts = _tts_port(settings)
        app.state.voice_recorder = lambda record: append_record(
            settings.observability.turn_ledger_path, record
        )
        loaded.append("turns")
        logger.info("startup complete", version=__version__, **text_model.info.model_dump())
        try:
            yield
        finally:
            # Stop advertising readiness before anything is released.
            loaded.clear()
            for live in list(app.state.voice_sessions.values()):
                live.session.stop("shutdown")
            # LiveKit rooms end with their sessions; the agent leaves each before exit.
            if rooms := [room.task for room in app.state.livekit_rooms.values()]:
                for room in rooms:
                    room.cancel()
                await asyncio.wait(rooms, timeout=5)
            for task in (refresher, recovery):
                if task is not None:
                    task.cancel()
            await inbox.aclose()
            for source in sources:
                await source.aclose()
            for backend in commerce.values():
                await backend.aclose()
            await app.state.turn_service.aclose()
            await retrieval.aclose()
            if exporter:
                await exporter.aclose()
            await text_model.aclose()
            if tts is not None:
                await tts.aclose()
            for extra in (summary_model, strong_model, fallback_model):
                if extra:
                    await extra.aclose()
            if engine:
                await engine.dispose()
            logger.info("shutdown complete")

    app = FastAPI(title=settings.runtime.service_name, version=__version__, lifespan=lifespan)
    # Configured here, not in the lifespan: uvicorn loads the factory before it logs
    # "Started server process", so those first lines are JSON too.
    app.state.run_id = configure_logging(settings)
    app.state.settings = settings
    app.state.loaded = []
    app.state.database = None
    app.state.sites = {}
    app.state.webhook_secrets = {}
    app.state.tokens = _visitor_tokens(settings)
    app.state.limits = TurnLimits(settings.limits)
    app.state.turn_slots = TurnSlots(settings.limits.max_concurrent_turns)
    app.state.voice_port = None
    app.state.voice_usage = InMemoryVoiceUsage()
    # The cascade lane's speech providers; None: that lane cannot start here.
    app.state.stt_port = None
    app.state.catalogs = {}
    app.state.tts_port = None
    app.state.widget_version = None
    app.state.voice_tickets = VoiceTickets(settings.voice.ticket_ttl_s)
    app.state.socket_tickets = VoiceTickets(settings.voice.ticket_ttl_s)  # the widget socket's
    app.state.turn_ledger = TurnLedger()
    app.state.voice_sessions = {}  # session id -> voice.Live
    app.state.voice_lane_rests = {}  # lane -> until when a failed provider is left alone
    app.state.livekit_rooms = {}  # room name -> livekit.Room
    app.state.voice_pricing = VoicePricing(
        text_in=settings.voice.price_text_in_per_m,
        audio_in=settings.voice.price_audio_in_per_m,
        text_out=settings.voice.price_text_out_per_m,
        audio_out=settings.voice.price_audio_out_per_m,
    )
    # A merchant site's storefront calls the API from its own origin. CORS only lets its
    # browser read the answers; the boundary is the bootstrap's origin check (widget.py).
    merchants = [
        origin
        for site in load_sites(
            extra=settings.sites.extra_file, only=settings.sites.only, demo=settings.sites.demo
        ).values()
        for origin in site.allowed_origins
    ]
    if origins := list(dict.fromkeys([*settings.http.cors_origins, *merchants])):
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.limits.max_body_bytes)
    app.add_middleware(RequestLoggingMiddleware)
    app.include_router(router)
    app.add_exception_handler(StateUnavailable, _state_unavailable)
    widget_dir = settings.http.widget_dir
    if widget_dir and widget_dir.is_dir():
        widget_files = ReleaseFiles(directory=widget_dir)
        app.state.widget_version = widget_files.version
        app.mount("/widget", widget_files, name="widget")
    docs_dir = settings.http.docs_dir
    if docs_dir and docs_dir.is_dir():
        app.mount("/docs", ReleaseFiles(directory=docs_dir, html=True), name="docs")
    if site_dir := settings.http.site_dir:
        if not site_dir.is_dir():
            raise ValueError(f"http.site_dir {site_dir} is not a folder")
        # Last: a mount at / matches every path, so the API and widget routes come first.
        app.mount("/", StaticFiles(directory=site_dir, html=True), name="site")
    return app


def _voice_port(settings: Settings) -> RealtimeVoicePort | None:
    voice = settings.voice
    if not voice.enabled or voice.api_key is None:
        return None
    return GeminiLiveVoice(
        url=voice.url,
        api_key=voice.api_key.get_secret_value(),
        connect_timeout_s=voice.connect_timeout_s,
    )


def _stt_port(settings: Settings) -> STTPort | None:
    speech = settings.speech
    if speech.stt_provider == "none":
        return None
    if speech.stt_api_key is None:
        # Not a startup failure: text and native voice serve visitors without it.
        logger.error("speech-to-text not started: no key", provider=speech.stt_provider)
        return None
    return DeepgramStt(
        api_key=speech.stt_api_key.get_secret_value(),
        model=speech.stt_model,
        endpointing_ms=speech.stt_endpointing_ms,
        utterance_end_ms=speech.stt_utterance_end_ms,
    )


def _tts_port(settings: Settings) -> InworldTts | None:
    speech = settings.speech
    if speech.tts_provider == "none":
        return None
    if speech.tts_api_key is None:
        # Not a startup failure, as for speech-to-text.
        logger.error("text-to-speech not started: no key", provider=speech.tts_provider)
        return None
    return InworldTts(
        api_key=speech.tts_api_key.get_secret_value(),
        model=speech.tts_model,
        voice=speech.tts_voice,
    )


def _visitor_tokens(settings: Settings) -> VisitorTokens:
    identity = settings.identity
    # Settings require a fixed secret with a database; without one (development, sessions
    # in memory) a per-process secret is enough, as nothing outlives the process anyway.
    secret = (
        identity.token_secret.get_secret_value().encode()
        if identity.token_secret
        else secrets.token_bytes(32)
    )
    return VisitorTokens(secret, lifetime_s=identity.token_days * 86400)


def _trace_exporter(settings: Settings) -> TraceExporter | None:
    obs = settings.observability
    if not obs.otlp_endpoint:
        return None
    exporter = TraceExporter(
        obs.otlp_endpoint,
        service=settings.runtime.service_name,
        environment=settings.runtime.environment,
        authorization=obs.otlp_authorization.get_secret_value() if obs.otlp_authorization else None,
        content=obs.trace_visitor_content,
        queue_size=obs.otlp_queue_size,
    )
    exporter.start()
    return exporter


def _recorder(settings: Settings, exporter: TraceExporter | None) -> Callable[[TurnRecord], None]:
    """Each turn record goes to the ledger, then (when configured) to the trace exporter."""
    ledger = settings.observability.turn_ledger_path

    def record(turn: TurnRecord) -> None:
        append_record(ledger, turn)
        if exporter:
            exporter.submit(turn)

    return record


async def _state_unavailable(request: Request, error: Exception) -> JSONResponse:
    # The database cannot answer now (restart, outage, pool exhausted): nothing was changed,
    # so the client may send again shortly. Readiness reports the same at the same time.
    logger.warning("state unavailable", reason=str(error), path=request.url.path)
    return JSONResponse(
        {"detail": {"code": "state_unavailable"}},
        status_code=503,
        headers={"Retry-After": "5"},
    )
