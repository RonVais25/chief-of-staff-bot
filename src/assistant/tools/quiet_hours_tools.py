"""Quiet hours tools (Phase 19): get and set quiet hours per-user."""
from __future__ import annotations

import logging
import re

from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _valid_time(t: str) -> bool:
    return bool(_TIME_RE.match(t))


async def _get_quiet_hours(user_id: int) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

    if user is None:
        return "User not found."

    start = user.quiet_hours_start or "22:00"
    end = user.quiet_hours_end or "08:00"
    return f"Quiet hours: {start}–{end} (no proactive messages during this window)."


async def _set_quiet_hours(user_id: int, start: str, end: str) -> str:
    if not _valid_time(start) or not _valid_time(end):
        return "Invalid time format. Use HH:MM (24h), e.g. '22:00' and '08:00'."

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            return "User not found."
        user.quiet_hours_start = start
        user.quiet_hours_end = end

    return f"Quiet hours set to {start}–{end}."


async def _disable_quiet_hours(user_id: int) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            return "User not found."
        user.quiet_hours_start = None
        user.quiet_hours_end = None

    return "Quiet hours disabled. I'll send proactive messages any time."


def get_quiet_hours_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="get_quiet_hours",
            description="Get the user's current quiet hours setting.",
            input_schema={"type": "object", "properties": {}},
            handler=_get_quiet_hours,
        ),
        ToolSpec(
            name="set_quiet_hours",
            description=(
                "Set quiet hours — no proactive alerts or briefings during this window. "
                "Wrap-around midnight is supported (e.g. start=22:00, end=08:00)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": "Start time HH:MM (24h)"},
                    "end": {"type": "string", "description": "End time HH:MM (24h)"},
                },
                "required": ["start", "end"],
            },
            handler=_set_quiet_hours,
        ),
        ToolSpec(
            name="disable_quiet_hours",
            description="Disable quiet hours entirely.",
            input_schema={"type": "object", "properties": {}},
            handler=_disable_quiet_hours,
        ),
    ]
