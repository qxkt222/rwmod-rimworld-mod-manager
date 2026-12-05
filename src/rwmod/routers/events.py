"""Events router — persisted bottom-console events."""

from fastapi import APIRouter, Query

from rwmod.database import events_append, events_clear, events_list, get_conn
from rwmod.models.schemas import (
    EventClearResponse,
    EventCreateRequest,
    EventCreateResponse,
    EventListResponse,
)

router = APIRouter(prefix="/api", tags=["events"])


def _events_total() -> int:
    """Total rows in the table (not just the current page)."""
    row = get_conn().execute("SELECT COUNT(*) FROM events").fetchone()
    return int(row[0]) if row is not None else 0


@router.get("/events", response_model=EventListResponse)
def list_events(
    limit: int = Query(200, ge=1, le=500),
    before_id: int | None = Query(None),
):
    return {"items": events_list(limit=limit, before_id=before_id), "total": _events_total()}


@router.post("/events", response_model=EventCreateResponse)
def create_event(payload: EventCreateRequest):
    item = events_append(
        level=payload.level,
        category=payload.category,
        message=payload.message,
        detail=payload.detail,
    )
    return {"ok": True, "item": item}


@router.post("/events/clear", response_model=EventClearResponse)
def clear_events():
    return {"ok": True, "deleted": events_clear()}
