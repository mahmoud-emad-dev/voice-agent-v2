"""Composes the HTTP endpoint routers. Composition only, no handlers here."""

from fastapi import APIRouter

from vagent.adapters.inbound.http import health

router = APIRouter()
router.include_router(health.router)
# Product endpoints arrive under /api/v1 (turns in P1).
