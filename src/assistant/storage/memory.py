"""Rolling-window conversation memory with compaction into Fact rows."""
from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import delete, select

from assistant.storage.db import get_session
from assistant.storage.models import Fact, Message, Reminder

logger = logging.getLogger(__name__)

ROLLING_WINDOW = 20
COMPACT_THRESHOLD = 40  # compact when messages exceed this


async def save_message(user_id: int, role: str, content: Any) -> None:
    """Persist a message turn. content may be str or list (multimodal)."""
    content_json = json.dumps(content) if not isinstance(content, str) else json.dumps(content)
    async with get_session() as session:
        session.add(Message(user_id=user_id, role=role, content_json=content_json))


async def get_recent_messages(user_id: int, limit: int = ROLLING_WINDOW) -> list[dict]:
    """Return the most recent `limit` messages for a user, oldest-first."""
    async with get_session() as session:
        result = await session.execute(
            select(Message)
            .where(Message.user_id == user_id)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        rows = result.scalars().all()
    rows = list(reversed(rows))
    return [{"role": r.role, "content": json.loads(r.content_json)} for r in rows]


async def summarize_and_compact(user_id: int) -> None:
    """
    When message count exceeds COMPACT_THRESHOLD, summarise the oldest half
    using Claude Haiku and store the result as a Fact row, then delete the
    summarised messages.
    """
    async with get_session() as session:
        result = await session.execute(
            select(Message)
            .where(Message.user_id == user_id)
            .order_by(Message.created_at.asc())
        )
        all_messages = result.scalars().all()

    if len(all_messages) < COMPACT_THRESHOLD:
        return

    # Split: summarise the older half, keep the newer half
    split = len(all_messages) // 2
    to_summarise = all_messages[:split]

    conversation_text = "\n".join(
        f"{m.role.upper()}: {json.loads(m.content_json)}"
        for m in to_summarise
        if isinstance(json.loads(m.content_json), str)
    )

    summary = await _call_haiku_summarise(conversation_text)

    ids_to_delete = [m.id for m in to_summarise]
    async with get_session() as session:
        session.add(Fact(user_id=user_id, content=summary, source="summary"))
        await session.execute(
            delete(Message).where(Message.id.in_(ids_to_delete))
        )

    logger.info("Compacted %d messages into a Fact for user %s", len(to_summarise), user_id)


async def _call_haiku_summarise(text: str) -> str:
    """Call Claude Haiku to produce a compact summary of a conversation excerpt."""
    try:
        import anthropic
        from assistant.config import settings

        client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
        response = await client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=512,
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Summarise the following conversation excerpt in 3-5 bullet points. "
                        "Preserve facts, decisions, and commitments. Be concise.\n\n"
                        + text
                    ),
                }
            ],
        )
        return response.content[0].text
    except Exception as exc:
        logger.warning("Haiku summarisation failed: %s", exc)
        return f"[Summary unavailable: {exc}]"


# ── Storage helpers used by Phase 16 ──────────────────────────────────────────

async def update_reminder_external(
    reminder_id: int, external_uid: str, external_list: str
) -> None:
    """Persist the iCloud VTODO UID back onto a Reminder row."""
    async with get_session() as session:
        result = await session.execute(
            select(Reminder).where(Reminder.id == reminder_id)
        )
        reminder = result.scalar_one_or_none()
        if reminder:
            reminder.external_uid = external_uid
            reminder.external_list = external_list


async def get_unsent_reminders_with_external_uid() -> list[Reminder]:
    """Return unsent reminders that have an iCloud mirror UID (for optional sync)."""
    async with get_session() as session:
        result = await session.execute(
            select(Reminder)
            .where(Reminder.sent == False)  # noqa: E712
            .where(Reminder.external_uid.isnot(None))
        )
        return list(result.scalars().all())
