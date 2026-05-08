"""
Inline confirmation flow for destructive / externally-visible actions.
Full implementation in Phase 14.
"""
from __future__ import annotations

import json
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from assistant.storage.db import get_session
from assistant.storage.models import PendingAction

logger = logging.getLogger(__name__)


async def send_confirmation_message(
    bot,
    chat_id: int,
    pending_action_id: int,
    description: str,
    extra_text: str = "",
) -> int | None:
    """Send inline keyboard buttons for a PendingAction. Returns the Telegram message id."""
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"approve:{pending_action_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"cancel:{pending_action_id}"),
            InlineKeyboardButton("✏️ Edit", callback_data=f"edit:{pending_action_id}"),
        ]
    ])
    text = f"Confirm action:\n{description}"
    if extra_text:
        text += f"\n\n{extra_text}"

    msg = await bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard)
    return msg.message_id


async def handle_confirmation_callback(
    action: str,
    pending_action_id: int,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> str:
    """
    Handle Approve / Cancel / Edit button presses.
    Returns the text to set on the confirmation message.
    """
    from sqlalchemy import select
    from assistant.tools.registry import build_registry

    async with get_session() as session:
        result = await session.execute(
            select(PendingAction).where(PendingAction.id == pending_action_id)
        )
        pa = result.scalar_one_or_none()
        if pa is None:
            return "Action not found."
        if pa.resolved:
            return "This action was already resolved."

        if action == "cancel":
            pa.resolved = True
            pa.approved = False
            return "Cancelled."

        if action == "approve":
            pa.resolved = True
            pa.approved = True
            tool_name = pa.tool_name
            tool_input = json.loads(pa.tool_input_json)
            user_id = pa.user_id

    if action == "approve":
        try:
            registry = build_registry()
            spec = registry._tools.get(tool_name)
            if spec is None:
                return f"Tool '{tool_name}' not found in registry."
            result_str = await spec.handler(user_id=user_id, **tool_input)
            return f"✅ Done: {result_str}"
        except Exception as exc:
            logger.error("Confirmed tool %s failed: %s", tool_name, exc)
            return f"Action failed: {exc}"

    if action == "edit":
        # Phase 14 full edit flow — for now just acknowledge
        return "✏️ Reply with the updated version and I'll re-confirm."

    return f"Unknown action: {action}"
