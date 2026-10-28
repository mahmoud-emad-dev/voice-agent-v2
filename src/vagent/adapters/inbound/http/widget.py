"""What the widget needs to know about this deployment before the first message."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1/widget", tags=["widget"])


class WidgetConfig(BaseModel):
    # Days visitor text is kept, when this deployment keeps it (the widget then tells the
    # visitor before they write); null when it does not.
    visitor_text_days: int | None


@router.get("/config")
async def widget_config(request: Request) -> WidgetConfig:
    obs = request.app.state.settings.observability
    return WidgetConfig(visitor_text_days=obs.retention_days if obs.trace_visitor_content else None)
