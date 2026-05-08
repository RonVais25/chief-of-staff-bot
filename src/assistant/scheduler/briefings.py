"""Morning briefing, evening review, and follow-up nudge messages."""
from __future__ import annotations

import datetime
import logging

from assistant.claude_client import MODEL_SONNET, get_client
from assistant.config import settings

logger = logging.getLogger(__name__)


async def send_morning_briefing(user_id: int, bot) -> None:
    """Build and send the morning briefing for one user."""
    if bot is None:
        return

    from assistant.storage.db import get_session
    from assistant.storage.models import User
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

    if user is None:
        return

    context = await _gather_briefing_context(user_id)

    prompt = (
        f"You are preparing a morning briefing for the user. Today is "
        f"{datetime.datetime.now().strftime('%A, %d %B %Y')}.\n\n"
        "Produce a concise 6-line briefing covering:\n"
        "1. Open tasks\n"
        "2. Reminders due today\n"
        "3. Calendar events today\n"
        "4. Top 3 emails needing attention\n"
        "5. Active follow-ups\n"
        "6. One brief observation or suggestion\n\n"
        f"Context:\n{context}"
    )

    client = get_client()
    try:
        response = await client.run(
            messages=[{"role": "user", "content": "Generate my morning briefing."}],
            system=prompt,
            model=MODEL_SONNET,
        )
        text = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_SONNET)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Morning briefing generation failed for user %s: %s", user_id, exc)
        return

    await _send_to_user(bot, user.telegram_id, f"☀️ Good morning!\n\n{text}")


async def send_evening_review(user_id: int, bot) -> None:
    """Build and send the evening review for one user."""
    if bot is None:
        return

    from assistant.storage.db import get_session
    from assistant.storage.models import User
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

    if user is None:
        return

    context = await _gather_briefing_context(user_id)

    prompt = (
        "You are preparing an evening review. Produce a concise summary:\n"
        "1. What was accomplished today (completed tasks)\n"
        "2. What rolled over (still-open tasks due today)\n"
        "3. One observation about today's patterns\n"
        "4. Follow-ups still outstanding\n\n"
        f"Context:\n{context}"
    )

    client = get_client()
    try:
        response = await client.run(
            messages=[{"role": "user", "content": "Generate my evening review."}],
            system=prompt,
            model=MODEL_SONNET,
        )
        text = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_SONNET)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Evening review failed for user %s: %s", user_id, exc)
        return

    await _send_to_user(bot, user.telegram_id, f"🌙 Evening review:\n\n{text}")


async def send_followup_nudges(user_id: int, bot) -> None:
    """Send overdue follow-up nudge messages."""
    if bot is None:
        return

    from assistant.storage.db import get_session
    from assistant.storage.models import User, Followup, Contact
    from sqlalchemy import select

    async with get_session() as session:
        user_result = await session.execute(select(User).where(User.id == user_id))
        user = user_result.scalar_one_or_none()
        if user is None:
            return

        fu_result = await session.execute(
            select(Followup)
            .where(Followup.user_id == user_id)
            .where(Followup.resolved == False)  # noqa: E712
        )
        followups = fu_result.scalars().all()

    now = datetime.datetime.now(datetime.timezone.utc)

    for fu in followups:
        age_days = (now - fu.created_at).days
        if age_days < 1:
            continue  # too fresh

        if fu.direction == "i_owe":
            msg = (
                f"⚠️ You owe a reply (from {age_days} day{'s' if age_days > 1 else ''} ago): "
                f"{fu.summary or 'no summary'}. Reply now?"
            )
        else:
            msg = (
                f"⏳ It's been {age_days} day{'s' if age_days > 1 else ''} since you sent "
                f"a message asking for a reply: {fu.summary or 'no summary'}. "
                "Want me to draft a nudge?"
            )

        await _send_to_user(bot, user.telegram_id, msg)


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _gather_briefing_context(user_id: int) -> str:
    """Compile context text for briefing prompts."""
    parts: list[str] = []

    try:
        from assistant.tools.tasks import _list_tasks
        parts.append("Tasks:\n" + await _list_tasks(user_id=user_id, filter="open"))
    except Exception:
        pass

    try:
        from assistant.tools.reminders import _list_reminders
        parts.append("Reminders:\n" + await _list_reminders(user_id=user_id))
    except Exception:
        pass

    if settings.ENABLE_CALENDAR:
        try:
            from assistant.integrations.google_calendar import get_calendar_client
            client = get_calendar_client()
            if client:
                today = datetime.date.today().isoformat()
                events = await client.list_events(today, today)
                if events:
                    parts.append("Calendar events today:\n" + "\n".join(
                        f"• {e.get('summary','(no title)')} at {e.get('start',{}).get('dateTime','?')}"
                        for e in events[:5]
                    ))
        except Exception:
            pass

    if settings.ENABLE_GMAIL:
        try:
            from assistant.storage.db import get_session
            from assistant.storage.models import Email
            from sqlalchemy import select
            async with get_session() as session:
                result = await session.execute(
                    select(Email)
                    .where(Email.user_id == user_id)
                    .where(Email.label == "urgent")
                    .where(Email.processed == False)  # noqa: E712
                    .limit(3)
                )
                urgent = result.scalars().all()
            if urgent:
                parts.append("Urgent emails:\n" + "\n".join(
                    f"• From {e.from_addr}: {e.subject}" for e in urgent
                ))
        except Exception:
            pass

    return "\n\n".join(parts) or "(no context available)"


async def _send_to_user(bot, telegram_id: int, text: str) -> None:
    if bot is None:
        logger.info("[no bot] Would send to %s: %s", telegram_id, text[:80])
        return
    try:
        # Split if needed
        max_len = 4000
        for i in range(0, len(text), max_len):
            await bot.send_message(chat_id=telegram_id, text=text[i:i+max_len])
    except Exception as exc:
        logger.error("Failed to send message to %s: %s", telegram_id, exc)
