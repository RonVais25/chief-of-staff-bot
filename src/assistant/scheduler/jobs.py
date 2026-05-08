"""
APScheduler setup and core recurring jobs:
- reminder delivery poll (every 30s)
- morning briefing
- evening review
- follow-up nudges (daily)
"""
from __future__ import annotations

import datetime
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from assistant.config import settings

logger = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
_bot = None  # set by wire_scheduler()


def wire_scheduler(bot) -> AsyncIOScheduler:
    """
    Create and configure the scheduler. Call once at startup after init_db().
    `bot` is the python-telegram-bot Bot instance (for sending proactive messages).
    """
    global _scheduler, _bot
    _bot = bot

    _scheduler = AsyncIOScheduler(timezone=settings.TIMEZONE)

    # Reminder delivery poll every 30 seconds
    _scheduler.add_job(
        poll_reminders,
        IntervalTrigger(seconds=30),
        id="reminder_poll",
        replace_existing=True,
    )

    # Morning briefing
    h, m = settings.BRIEFING_TIME_MORNING.split(":")
    _scheduler.add_job(
        run_morning_briefing,
        CronTrigger(hour=int(h), minute=int(m), timezone=settings.TIMEZONE),
        id="morning_briefing",
        replace_existing=True,
    )

    # Evening review
    h2, m2 = settings.BRIEFING_TIME_EVENING.split(":")
    _scheduler.add_job(
        run_evening_review,
        CronTrigger(hour=int(h2), minute=int(m2), timezone=settings.TIMEZONE),
        id="evening_review",
        replace_existing=True,
    )

    # Daily follow-up nudges at 10:00
    _scheduler.add_job(
        run_followup_nudges,
        CronTrigger(hour=10, minute=0, timezone=settings.TIMEZONE),
        id="followup_nudges",
        replace_existing=True,
    )

    # Email triage (if enabled)
    if settings.ENABLE_GMAIL:
        _scheduler.add_job(
            run_email_triage,
            IntervalTrigger(minutes=settings.EMAIL_TRIAGE_INTERVAL_MINUTES),
            id="email_triage",
            replace_existing=True,
        )

    # Meeting prep check every 5 minutes (if calendar enabled)
    if settings.ENABLE_CALENDAR:
        _scheduler.add_job(
            run_meeting_prep,
            IntervalTrigger(minutes=5),
            id="meeting_prep",
            replace_existing=True,
        )

    # Weekly review on Sundays at 20:00
    _scheduler.add_job(
        run_weekly_review,
        CronTrigger(day_of_week="sun", hour=20, minute=0, timezone=settings.TIMEZONE),
        id="weekly_review",
        replace_existing=True,
    )

    # Nightly backup
    if settings.ENABLE_BACKUPS:
        h3, m3 = settings.BACKUP_TIME_LOCAL.split(":")
        _scheduler.add_job(
            run_backup,
            CronTrigger(hour=int(h3), minute=int(m3), timezone=settings.TIMEZONE),
            id="nightly_backup",
            replace_existing=True,
        )

    # Apple Reminders completion poll (stretch)
    if settings.ENABLE_APPLE_REMINDERS:
        _scheduler.add_job(
            run_apple_sync,
            IntervalTrigger(seconds=180),
            id="apple_sync",
            replace_existing=True,
        )

    _scheduler.start()
    logger.info("Scheduler started with %d jobs", len(_scheduler.get_jobs()))
    return _scheduler


def get_scheduler() -> AsyncIOScheduler | None:
    return _scheduler


# ── Quiet hours helper ────────────────────────────────────────────────────────

def is_in_quiet_hours(user, now: datetime.datetime) -> bool:
    """
    Return True if `now` (tz-aware) falls inside the user's quiet hours.
    Handles wrap-around (e.g. 22:00–08:00 spans midnight).
    """
    start_str = getattr(user, "quiet_hours_start", None)
    end_str = getattr(user, "quiet_hours_end", None)
    if not start_str or not end_str:
        return False

    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(user.timezone or settings.TIMEZONE)
        local = now.astimezone(tz)
        current_minutes = local.hour * 60 + local.minute

        sh, sm = start_str.split(":")
        eh, em = end_str.split(":")
        start_minutes = int(sh) * 60 + int(sm)
        end_minutes = int(eh) * 60 + int(em)

        if start_minutes <= end_minutes:
            # Normal window (e.g. 09:00–17:00)
            return start_minutes <= current_minutes < end_minutes
        else:
            # Wrap-around (e.g. 22:00–08:00)
            return current_minutes >= start_minutes or current_minutes < end_minutes
    except Exception as exc:
        logger.warning("is_in_quiet_hours failed: %s", exc)
        return False


# ── Reminder delivery ─────────────────────────────────────────────────────────

async def poll_reminders() -> None:
    """
    Fire any reminders where fire_at <= now and sent=False.
    Defers reminders that are in quiet hours (if they drifted, i.e. fire_at < now - 30min).
    Optionally marks the iCloud VTODO complete.
    """
    import zoneinfo
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Reminder, User

    now = datetime.datetime.now(datetime.timezone.utc)

    async with get_session() as session:
        result = await session.execute(
            select(Reminder)
            .where(Reminder.sent == False)  # noqa: E712
            .where(Reminder.fire_at <= now)
        )
        due = result.scalars().all()

    for reminder in due:
        await _fire_reminder(reminder, now)


async def _fire_reminder(reminder, now: datetime.datetime) -> None:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User, Reminder

    GRACE_MINUTES = 30

    async with get_session() as session:
        user_result = await session.execute(select(User).where(User.id == reminder.user_id))
        user = user_result.scalar_one_or_none()

    if user is None:
        return

    # Check quiet hours
    if is_in_quiet_hours(user, now):
        # Fresh reminder (fire_at within grace period) → fire regardless
        if (now - reminder.fire_at).total_seconds() <= GRACE_MINUTES * 60:
            logger.debug("Reminder #%s fires despite quiet hours (fresh)", reminder.id)
        else:
            # Drifted reminder → defer to end of quiet hours today
            deferred = _next_quiet_end(user, now)
            async with get_session() as session:
                result = await session.execute(
                    select(Reminder).where(Reminder.id == reminder.id)
                )
                r = result.scalar_one_or_none()
                if r:
                    r.fire_at = deferred
            logger.info(
                "Reminder #%s deferred to %s (quiet hours)", reminder.id, deferred
            )
            return

    # Send the reminder
    await _send_reminder_to_user(user, reminder)

    # Mark sent
    async with get_session() as session:
        result = await session.execute(
            select(Reminder).where(Reminder.id == reminder.id)
        )
        r = result.scalar_one_or_none()
        if r:
            r.sent = True

    # Best-effort complete the iCloud VTODO
    if reminder.external_uid and settings.ENABLE_APPLE_REMINDERS:
        await _complete_apple_mirror(reminder)


async def _send_reminder_to_user(user, reminder) -> None:
    """Send a Telegram message for a fired reminder."""
    if _bot is None:
        logger.warning("Bot not wired — cannot send reminder #%s", reminder.id)
        return
    try:
        await _bot.send_message(
            chat_id=user.telegram_id,
            text=f"🔔 Reminder: {reminder.message}",
        )
        logger.info("Reminder #%s delivered to user %s", reminder.id, user.telegram_id)
    except Exception as exc:
        logger.error("Failed to send reminder #%s: %s", reminder.id, exc)


async def _complete_apple_mirror(reminder) -> None:
    """Mark the iCloud VTODO as complete (trusted system path — no confirmation)."""
    try:
        from assistant.integrations.apple_reminders import get_apple_client
        client = get_apple_client()
        if client:
            await client.complete_reminder(reminder.external_list, reminder.external_uid)
            logger.info("Completed Apple Reminder UID %s", reminder.external_uid)
    except Exception as exc:
        logger.warning("Apple mirror completion failed for reminder #%s: %s", reminder.id, exc)


def _next_quiet_end(user, now: datetime.datetime) -> datetime.datetime:
    """Return the next quiet_hours_end datetime from now in the user's timezone."""
    import zoneinfo
    end_str = getattr(user, "quiet_hours_end", "08:00") or "08:00"
    eh, em = end_str.split(":")
    tz = zoneinfo.ZoneInfo(user.timezone or settings.TIMEZONE)
    local = now.astimezone(tz)
    candidate = local.replace(hour=int(eh), minute=int(em), second=0, microsecond=0)
    if candidate <= local:
        candidate += datetime.timedelta(days=1)
    return candidate.astimezone(datetime.timezone.utc)


# ── Briefings ─────────────────────────────────────────────────────────────────

async def run_morning_briefing() -> None:
    from assistant.scheduler.briefings import send_morning_briefing
    await _for_all_users(send_morning_briefing)


async def run_evening_review() -> None:
    from assistant.scheduler.briefings import send_evening_review
    await _for_all_users(send_evening_review)


# ── Follow-up nudges ──────────────────────────────────────────────────────────

async def run_followup_nudges() -> None:
    try:
        from assistant.scheduler.briefings import send_followup_nudges
        await _for_all_users(send_followup_nudges, skip_quiet=True)
    except Exception as exc:
        logger.error("Follow-up nudges failed: %s", exc)


# ── Email triage ──────────────────────────────────────────────────────────────

async def run_email_triage() -> None:
    try:
        from assistant.scheduler.spend_guard import guard
        from assistant.scheduler.email_triage import triage_inbox
        await _for_all_users(lambda uid, bot: guard("email_triage", uid, lambda: triage_inbox(uid, bot)))
    except Exception as exc:
        logger.error("Email triage job failed: %s", exc)


# ── Meeting prep ──────────────────────────────────────────────────────────────

async def run_meeting_prep() -> None:
    try:
        from assistant.scheduler.spend_guard import guard
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await _for_all_users(
            lambda uid, bot: guard("meeting_prep", uid, lambda: send_meeting_prep(uid, bot)),
            skip_quiet=True,
        )
    except Exception as exc:
        logger.error("Meeting prep job failed: %s", exc)


# ── Weekly review ─────────────────────────────────────────────────────────────

async def run_weekly_review() -> None:
    try:
        from assistant.scheduler.spend_guard import guard
        from assistant.scheduler.weekly_review import send_weekly_review
        await _for_all_users(
            lambda uid, bot: guard("weekly_review", uid, lambda: send_weekly_review(uid, bot))
        )
    except Exception as exc:
        logger.error("Weekly review job failed: %s", exc)


# ── Backup ────────────────────────────────────────────────────────────────────

async def run_backup() -> None:
    try:
        from assistant.scheduler.backup import run_backup as do_backup
        await do_backup()
    except Exception as exc:
        logger.error("Backup job failed: %s", exc)


# ── Apple sync ────────────────────────────────────────────────────────────────

async def run_apple_sync() -> None:
    try:
        from assistant.scheduler.apple_sync import poll_apple_completions
        await poll_apple_completions()
    except Exception as exc:
        logger.warning("Apple sync job failed: %s", exc)


# ── Helper: iterate over all users ───────────────────────────────────────────

async def _for_all_users(fn, skip_quiet: bool = False) -> None:
    """Call fn(user_id, bot) for every user row."""
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User))
        users = result.scalars().all()

    now = datetime.datetime.now(datetime.timezone.utc)
    for user in users:
        if skip_quiet and is_in_quiet_hours(user, now):
            logger.debug("Skipping job for user %s (quiet hours)", user.id)
            continue
        try:
            await fn(user.id, _bot)
        except Exception as exc:
            logger.error("Job failed for user %s: %s", user.id, exc)
