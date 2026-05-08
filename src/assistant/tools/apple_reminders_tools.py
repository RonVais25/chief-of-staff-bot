"""Apple Reminders tools — list lists and surface sync status."""
from __future__ import annotations
from assistant.tools.registry import ToolSpec


async def _list_apple_lists(user_id: int) -> str:
    """Return the available iCloud Reminders lists."""
    from assistant.integrations.apple_reminders import get_apple_client
    client = get_apple_client()
    if client is None:
        return "Apple Reminders is not connected."
    try:
        lists = await _get_lists(client)
        if not lists:
            return "No Reminders lists found on your iCloud account."
        return "iCloud Reminders lists:\n" + "\n".join(f"• {name}" for name in lists)
    except Exception as exc:
        return f"Could not fetch Reminders lists: {exc}"


async def _get_lists(client) -> list[str]:
    import asyncio
    def _sync():
        return [c.name for c in client._get_reminder_lists() if c.name]
    return await asyncio.to_thread(_sync)


def get_apple_reminder_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="list_apple_reminder_lists",
            description="List the available iCloud Reminders lists on the user's Apple account.",
            input_schema={"type": "object", "properties": {}},
            handler=_list_apple_lists,
        ),
    ]
