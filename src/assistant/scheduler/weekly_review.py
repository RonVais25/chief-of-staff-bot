"""
Weekly growth review — runs every Sunday at 20:00 local time.
Uses claude-opus-4-7 to surface patterns, improvements, and a growth idea.
Result stored as a Fact with source='weekly_review'.
"""
from __future__ import annotations

import datetime
import logging

from assistant.claude_client import MODEL_OPUS, get_client
from assistant.config import settings

logger = logging.getLogger(__name__)


async def send_weekly_review(user_id: int, bot) -> None:
    from assistant.storage.db import get_session
    from assistant.storage.models import User
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
    if user is None:
        return

    context = await _gather_week_context(user_id)
    system = _build_review_prompt(user)

    client = get_client()
    try:
        response = await client.run(
            messages=[{"role": "user", "content": f"Here is my week:\n\n{context}"}],
            system=system,
            model=MODEL_OPUS,
            max_tokens=1024,
        )
        text = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_OPUS)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Weekly review generation failed for user %s: %s", user_id, exc)
        return

    # Persist as Fact
    async with get_session() as session:
        from assistant.storage.models import Fact
        week_label = datetime.date.today().strftime("week of %Y-%m-%d")
        session.add(Fact(
            user_id=user_id,
            content=f"Weekly review ({week_label}):\n{text}",
            source="weekly_review",
        ))

    # Send to user
    from assistant.scheduler.briefings import _send_to_user
    await _send_to_user(bot, user.telegram_id, f"📊 Weekly review:\n\n{text}")
    logger.info("Weekly review sent to user %s", user_id)


def _build_review_prompt(user) -> str:
    return (
        "You are the user's personal growth coach. Analyse their week and produce "
        "exactly three sections, clearly labelled:\n\n"
        "**1. Patterns noticed** (3 bullet points)\n"
        "Observe patterns in tasks, meetings, focus time, email load, and follow-ups.\n\n"
        "**2. Concrete workflow improvements** (2 bullet points)\n"
        "Specific, actionable changes the user can make next week.\n\n"
        "**3. Growth idea** (1 paragraph)\n"
        "One growth idea aligned with the user's stated goals from their stored facts. "
        "Be specific and encouraging, not generic.\n\n"
        "Be honest, not flattering. If the week was unproductive, say so constructively. "
        "Keep the total response under 400 words."
    )


async def _gather_week_context(user_id: int) -> str:
    import datetime
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Task, Fact, Followup

    now = datetime.datetime.now(datetime.timezone.utc)
    week_ago = now - datetime.timedelta(days=7)
    parts: list[str] = []

    async with get_session() as session:
        # Completed tasks this week
        result = await session.execute(
            select(Task)
            .where(Task.user_id == user_id)
            .where(Task.status == "done")
            .where(Task.completed_at >= week_ago)
        )
        done = result.scalars().all()
        if done:
            parts.append("Completed tasks:\n" + "\n".join(f"• {t.title}" for t in done))

        # Missed tasks (open and overdue)
        result = await session.execute(
            select(Task)
            .where(Task.user_id == user_id)
            .where(Task.status == "open")
            .where(Task.due_at <= now)
            .where(Task.due_at >= week_ago)
        )
        missed = result.scalars().all()
        if missed:
            parts.append("Overdue/missed tasks:\n" + "\n".join(f"• {t.title}" for t in missed))

        # Facts added this week (user-stated goals etc.)
        result = await session.execute(
            select(Fact)
            .where(Fact.user_id == user_id)
            .where(Fact.source == "user")
            .where(Fact.created_at >= week_ago)
        )
        new_facts = result.scalars().all()
        if new_facts:
            parts.append("New things noted this week:\n" + "\n".join(f"• {f.content}" for f in new_facts))

        # Outstanding follow-ups
        result = await session.execute(
            select(Followup)
            .where(Followup.user_id == user_id)
            .where(Followup.resolved == False)  # noqa: E712
        )
        fups = result.scalars().all()
        if fups:
            i_owe = [f for f in fups if f.direction == "i_owe"]
            owed = [f for f in fups if f.direction == "owed_to_me"]
            if i_owe:
                parts.append(f"Replies still owed: {len(i_owe)}")
            if owed:
                parts.append(f"Replies still awaited from others: {len(owed)}")

        # Prior weekly reviews for context
        result = await session.execute(
            select(Fact)
            .where(Fact.user_id == user_id)
            .where(Fact.source == "weekly_review")
            .order_by(Fact.created_at.desc())
            .limit(2)
        )
        prior = result.scalars().all()
        if prior:
            parts.append(
                "Prior reviews (for continuity):\n" +
                "\n---\n".join(f.content[:300] for f in prior)
            )

    return "\n\n".join(parts) or "(no data available for this week)"
