"""Reminder tools: set, list, cancel. Optionally mirrors to Apple Reminders."""
from __future__ import annotations

import datetime
import logging
from typing import Optional

from pydantic import BaseModel

from assistant.storage.db import get_session
from assistant.storage.models import Reminder
from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)


# ── Input validation ──────────────────────────────────────────────────────────

class SetReminderInput(BaseModel):
    message: str
    when: str  # natural language or ISO datetime string


class CancelReminderInput(BaseModel):
    id: int


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _set_reminder(user_id: int, message: str, when: str) -> str:
    SetReminderInput(message=message, when=when)

    # Parse the time
    fire_at: datetime.datetime | None = None
    try:
        import dateparser
        from assistant.config import settings
        parsed = dateparser.parse(
            when,
            settings={
                "RETURN_AS_TIMEZONE_AWARE": True,
                "TIMEZONE": settings.TIMEZONE,
                "PREFER_DATES_FROM": "future",
            },
        )
        if parsed:
            fire_at = parsed
    except Exception as exc:
        logger.warning("dateparser failed for %r: %s", when, exc)

    if fire_at is None:
        return f"Could not parse time from: {when!r}. Please try a clearer format."

    # Write canonical SQLite row
    async with get_session() as session:
        reminder = Reminder(user_id=user_id, message=message, fire_at=fire_at)
        session.add(reminder)
        await session.flush()
        reminder_id = reminder.id

    # Best-effort mirror to Apple Reminders
    try:
        from assistant.config import settings as cfg
        if cfg.ENABLE_APPLE_REMINDERS:
            await _mirror_to_apple(reminder_id, message, fire_at, user_id)
    except Exception as exc:
        logger.warning("Apple Reminders mirror failed for reminder #%s: %s", reminder_id, exc)
        # Never propagate — this is best-effort

    fire_str = fire_at.strftime("%Y-%m-%d %H:%M %Z")
    return f"Reminder #{reminder_id} set: '{message}' at {fire_str}"


async def _mirror_to_apple(reminder_id: int, message: str, fire_at: datetime.datetime, user_id: int) -> None:
    """Best-effort write to iCloud CalDAV and persist the returned UID."""
    from assistant.integrations.apple_reminders import get_apple_client
    from assistant.storage.memory import update_reminder_external
    from assistant.config import settings

    client = get_apple_client()
    if client is None:
        return

    list_name = getattr(settings, "DEFAULT_REMINDER_LIST", None)
    uid = await client.add_reminder(
        title=message,
        due=fire_at.isoformat() if fire_at else None,
        list_name=list_name,
    )
    if uid:
        await update_reminder_external(reminder_id, uid, list_name or "")
        logger.info("Mirrored reminder #%s to Apple Reminders as UID %s", reminder_id, uid)


async def _list_reminders(user_id: int) -> str:
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(
            select(Reminder)
            .where(Reminder.user_id == user_id)
            .where(Reminder.sent == False)  # noqa: E712
            .order_by(Reminder.fire_at.asc())
        )
        reminders = result.scalars().all()

    if not reminders:
        return "No upcoming reminders."

    lines = []
    for r in reminders:
        fire_str = r.fire_at.strftime("%Y-%m-%d %H:%M")
        apple = " 🍎" if r.external_uid else ""
        lines.append(f"🔔 #{r.id}: {r.message} — {fire_str}{apple}")
    return "\n".join(lines)


async def _cancel_reminder(user_id: int, id: int) -> str:
    CancelReminderInput(id=id)
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(
            select(Reminder).where(Reminder.id == id).where(Reminder.user_id == user_id)
        )
        reminder = result.scalar_one_or_none()
        if reminder is None:
            return f"Reminder #{id} not found."
        await session.delete(reminder)

    return f"Reminder #{id} cancelled."


# ── Specs ─────────────────────────────────────────────────────────────────────

def get_reminder_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="set_reminder",
            description="Set a reminder for a specific time. Accepts natural language times like 'tomorrow 6pm' or 'in 30 minutes'.",
            input_schema={
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Reminder message"},
                    "when": {"type": "string", "description": "When to fire (natural language or ISO datetime)"},
                },
                "required": ["message", "when"],
            },
            handler=_set_reminder,
        ),
        ToolSpec(
            name="list_reminders",
            description="List all upcoming (unsent) reminders.",
            input_schema={"type": "object", "properties": {}},
            handler=_list_reminders,
        ),
        ToolSpec(
            name="cancel_reminder",
            description="Cancel (delete) an upcoming reminder.",
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "Reminder ID"}},
                "required": ["id"],
            },
            handler=_cancel_reminder,
        ),
    ]
