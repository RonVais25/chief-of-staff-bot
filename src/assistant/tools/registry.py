"""Tool registry — ToolSpec dataclass, dispatch, and build_registry()."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: Callable[..., Coroutine[Any, Any, str]]
    requires_confirmation: bool = False


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def as_anthropic_tools(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
            }
            for t in self._tools.values()
        ]

    async def dispatch(self, name: str, args: dict, user_id: int) -> str:
        spec = self._tools.get(name)
        if spec is None:
            return f"Unknown tool: {name}"

        if spec.requires_confirmation:
            return await _create_pending_action(user_id, name, args, spec.description)

        try:
            return await spec.handler(user_id=user_id, **args)
        except Exception as exc:
            logger.error("Tool %s raised: %s", name, exc, exc_info=True)
            return f"Tool error in {name}: {exc}"


async def _create_pending_action(user_id: int, tool_name: str, tool_input: dict, description: str) -> str:
    """Store a PendingAction and return a stub so Claude knows it's queued."""
    import json
    from assistant.storage.db import get_session
    from assistant.storage.models import PendingAction

    async with get_session() as session:
        pa = PendingAction(
            user_id=user_id,
            tool_name=tool_name,
            tool_input_json=json.dumps(tool_input),
            description=description,
        )
        session.add(pa)
        await session.flush()
        pa_id = pa.id

    return f"pending_{pa_id}"


def build_registry() -> ToolRegistry:
    """Assemble the registry based on enabled feature flags."""
    from assistant.config import settings
    from assistant.tools.tasks import get_task_tools
    from assistant.tools.reminders import get_reminder_tools
    from assistant.tools.memory_tools import get_memory_tools

    registry = ToolRegistry()

    for spec in get_task_tools():
        registry.register(spec)

    for spec in get_reminder_tools():
        registry.register(spec)

    for spec in get_memory_tools():
        registry.register(spec)

    if settings.ENABLE_CALENDAR:
        try:
            from assistant.tools.calendar_tools import get_calendar_tools
            for spec in get_calendar_tools():
                registry.register(spec)
        except Exception as exc:
            logger.warning("Calendar tools unavailable: %s", exc)

    if settings.ENABLE_GMAIL:
        try:
            from assistant.tools.email_tools import get_email_tools
            for spec in get_email_tools():
                registry.register(spec)
        except Exception as exc:
            logger.warning("Email tools unavailable: %s", exc)

    try:
        from assistant.tools.contact_tools import get_contact_tools
        for spec in get_contact_tools():
            registry.register(spec)
    except Exception as exc:
        logger.warning("Contact tools unavailable: %s", exc)

    try:
        from assistant.tools.followup_tools import get_followup_tools
        for spec in get_followup_tools():
            registry.register(spec)
    except Exception as exc:
        logger.warning("Followup tools unavailable: %s", exc)

    if settings.ENABLE_APPLE_REMINDERS:
        try:
            from assistant.tools.apple_reminders_tools import get_apple_reminder_tools
            for spec in get_apple_reminder_tools():
                registry.register(spec)
        except Exception as exc:
            logger.warning("Apple Reminder tools unavailable: %s", exc)

    try:
        from assistant.tools.quiet_hours_tools import get_quiet_hours_tools
        for spec in get_quiet_hours_tools():
            registry.register(spec)
    except Exception as exc:
        logger.warning("Quiet hours tools unavailable: %s", exc)

    return registry
