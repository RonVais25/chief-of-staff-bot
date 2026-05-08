"""Google Calendar tools for the agent registry."""
from __future__ import annotations

import logging
from typing import Optional

from pydantic import BaseModel

from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)


# ── Input schemas ─────────────────────────────────────────────────────────────

class GetEventsInput(BaseModel):
    date: Optional[str] = None  # YYYY-MM-DD; defaults to today


class ScheduleEventInput(BaseModel):
    title: str
    start: str   # ISO datetime
    end: str     # ISO datetime
    description: Optional[str] = None
    attendees: Optional[list[str]] = None


class CancelEventInput(BaseModel):
    event_id: str


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _get_calendar_events(user_id: int, date: str | None = None) -> str:
    import datetime
    GetEventsInput(date=date)

    from assistant.integrations.google_calendar import get_calendar_client
    client = get_calendar_client()
    if client is None:
        return "Google Calendar is not available. Check credentials and ENABLE_CALENDAR."

    if not date:
        date = datetime.date.today().isoformat()

    events = await client.list_events(date, date)
    if not events:
        return f"No events on {date}."

    lines = []
    for e in events:
        start = e.get("start", {}).get("dateTime") or e.get("start", {}).get("date", "?")
        title = e.get("summary", "(no title)")
        attendees = e.get("attendees", [])
        att_str = ", ".join(a.get("email", "") for a in attendees[:3]) if attendees else ""
        lines.append(f"• {start[:16]} — {title}" + (f" ({att_str})" if att_str else ""))
    return "\n".join(lines)


async def _schedule_event(
    user_id: int,
    title: str,
    start: str,
    end: str,
    description: str | None = None,
    attendees: list[str] | None = None,
) -> str:
    """Requires confirmation — routed through PendingAction by registry."""
    ScheduleEventInput(title=title, start=start, end=end)

    from assistant.integrations.google_calendar import get_calendar_client
    client = get_calendar_client()
    if client is None:
        return "Google Calendar is not available."

    event = await client.create_event(
        title=title,
        start=start,
        end=end,
        description=description or "",
        attendees=attendees,
    )
    return f"Event created: {event.get('summary')} (id: {event.get('id')})"


async def _cancel_event(user_id: int, event_id: str) -> str:
    """Requires confirmation — routed through PendingAction by registry."""
    CancelEventInput(event_id=event_id)

    from assistant.integrations.google_calendar import get_calendar_client
    client = get_calendar_client()
    if client is None:
        return "Google Calendar is not available."

    await client.delete_event(event_id)
    return f"Event {event_id} cancelled."


# ── Specs ─────────────────────────────────────────────────────────────────────

def get_calendar_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="get_calendar_events",
            description="List calendar events for a given date (default: today). Returns time, title, and attendees.",
            input_schema={
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Date in YYYY-MM-DD format (defaults to today)"},
                },
            },
            handler=_get_calendar_events,
        ),
        ToolSpec(
            name="schedule_event",
            description="Create a new calendar event. Requires user confirmation before creating.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "start": {"type": "string", "description": "ISO datetime, e.g. 2024-03-15T14:00:00"},
                    "end": {"type": "string", "description": "ISO datetime"},
                    "description": {"type": "string"},
                    "attendees": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of attendee email addresses",
                    },
                },
                "required": ["title", "start", "end"],
            },
            handler=_schedule_event,
            requires_confirmation=True,
        ),
        ToolSpec(
            name="cancel_event",
            description="Cancel (delete) a calendar event by its ID. Requires user confirmation.",
            input_schema={
                "type": "object",
                "properties": {
                    "event_id": {"type": "string", "description": "Google Calendar event ID"},
                },
                "required": ["event_id"],
            },
            handler=_cancel_event,
            requires_confirmation=True,
        ),
    ]
