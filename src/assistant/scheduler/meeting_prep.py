"""
Meeting prep briefs: fires 15 minutes before a calendar event starts.
Skips events already briefed (tracks by event ID + start time in a module-level set).
"""
from __future__ import annotations

import datetime
import logging

from assistant.claude_client import MODEL_SONNET, get_client
from assistant.config import settings

logger = logging.getLogger(__name__)

# In-memory set of (user_id, event_id, start_iso) already briefed this process run.
# Resets on restart — that's fine; it just means one extra brief after redeploy.
_briefed: set[tuple[int, str, str]] = set()

LOOKAHEAD_MINUTES = 15  # brief if event starts within this window
LOOKBACK_MINUTES = 2    # don't re-fire if we already passed the window


async def send_meeting_prep(user_id: int, bot) -> None:
    if not settings.ENABLE_CALENDAR or bot is None:
        return

    from assistant.integrations.google_calendar import get_calendar_client
    gcal = get_calendar_client()
    if gcal is None:
        return

    from assistant.storage.db import get_session
    from assistant.storage.models import User
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
    if user is None:
        return

    now = datetime.datetime.now(datetime.timezone.utc)
    window_start = now.isoformat()
    window_end = (now + datetime.timedelta(minutes=LOOKAHEAD_MINUTES + LOOKBACK_MINUTES)).isoformat()

    try:
        events = await gcal.list_events(window_start[:10], window_end[:10])
    except Exception as exc:
        logger.warning("Meeting prep: could not fetch events for user %s: %s", user_id, exc)
        return

    for event in events:
        start_raw = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date")
        if not start_raw:
            continue

        try:
            event_start = datetime.datetime.fromisoformat(start_raw)
            if event_start.tzinfo is None:
                import zoneinfo
                event_start = event_start.replace(tzinfo=zoneinfo.ZoneInfo(user.timezone or settings.TIMEZONE))
        except Exception:
            continue

        minutes_until = (event_start - now).total_seconds() / 60

        # Only brief if within the lookahead window and not in the past
        if not (-LOOKBACK_MINUTES <= minutes_until <= LOOKAHEAD_MINUTES):
            continue

        event_id = event.get("id", "unknown")
        key = (user_id, event_id, start_raw)
        if key in _briefed:
            continue
        _briefed.add(key)

        await _send_brief(user, bot, event, minutes_until)


async def _send_brief(user, bot, event: dict, minutes_until: float) -> None:
    title = event.get("summary", "(no title)")
    description = event.get("description", "")
    attendees = [a.get("email", "") for a in event.get("attendees", [])]
    location = event.get("location", "")
    start_raw = event.get("start", {}).get("dateTime", "")

    attendee_str = ", ".join(attendees[:5]) if attendees else "none listed"
    timing = f"in {int(minutes_until)} minute{'s' if minutes_until != 1 else ''}" if minutes_until > 0 else "now"

    prompt = (
        f"Meeting: {title}\n"
        f"Starts: {timing}\n"
        f"Location: {location or 'not specified'}\n"
        f"Attendees: {attendee_str}\n"
        f"Description: {description[:300] or 'none'}\n\n"
        "Write a concise 4-bullet prep brief: purpose, key people, what to prepare, one thing to watch for."
    )

    client = get_client()
    try:
        response = await client.run(
            messages=[{"role": "user", "content": prompt}],
            system="You are a sharp executive assistant. Give punchy, actionable meeting prep in 4 bullets.",
            model=MODEL_SONNET,
            max_tokens=300,
        )
        brief = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user.id, response, MODEL_SONNET)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Meeting prep brief generation failed for user %s: %s", user.id, exc)
        return

    from assistant.scheduler.briefings import _send_to_user
    text = f"📅 Meeting {timing}: **{title}**\n\n{brief}"
    await _send_to_user(bot, user.telegram_id, text)
    logger.info("Meeting prep brief sent for '%s' to user %s", title, user.id)
