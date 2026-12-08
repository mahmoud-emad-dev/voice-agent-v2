"""Composes the HTTP endpoint routers. Composition only, no handlers here."""

from fastapi import APIRouter

from vagent.adapters.inbound.http import (
    app_socket,
    checkout,
    health,
    livekit,
    turns,
    voice,
    webhooks,
    widget,
)

router = APIRouter()
router.include_router(health.router)
router.include_router(turns.router)
router.include_router(widget.router)
router.include_router(checkout.router)
router.include_router(app_socket.router)
router.include_router(webhooks.router)
router.include_router(voice.router)
router.include_router(livekit.router)
