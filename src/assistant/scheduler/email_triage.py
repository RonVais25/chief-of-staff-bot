"""
Hourly email triage job:
- Fetch new unread messages
- Classify with Claude Haiku
- Store as Email rows
- Auto-draft replies for reply_needed emails
- Alert on urgent emails immediately
"""
from __future__ import annotations

import datetime
import logging

from assistant.claude_client import MODEL_HAIKU, get_client
from assistant.config import settings

logger = logging.getLogger(__name__)

CATEGORIES = ["urgent", "reply_needed", "newsletter", "notification", "fyi"]


async def triage_inbox(user_id: int, bot) -> None:
    if not settings.ENABLE_GMAIL:
        return

    from assistant.integrations.gmail import get_gmail_client
    gmail = get_gmail_client()
    if gmail is None:
        return

    from assistant.storage.db import get_session
    from assistant.storage.models import Email
    from sqlalchemy import select

    try:
        refs = await gmail.list_new_messages(max_results=20)
    except Exception as exc:
        logger.error("Gmail fetch failed: %s", exc)
        return

    urgent_alerts: list[str] = []

    for ref in refs:
        msg_id = ref["id"]

        async with get_session() as session:
            existing = await session.execute(
                select(Email).where(Email.gmail_id == msg_id)
            )
            if existing.scalar_one_or_none() is not None:
                continue

        try:
            msg = await gmail.get_message(msg_id)
        except Exception as exc:
            logger.warning("Could not fetch message %s: %s", msg_id, exc)
            continue

        headers = gmail.parse_headers(msg)
        body = gmail.get_body_text(msg)
        snippet = msg.get("snippet", "")[:200]

        label = await _classify_email(headers["subject"], snippet, body[:500])
        summary = await _summarise_email(headers["subject"], snippet, body[:500])

        received_at = None
        try:
            from email.utils import parsedate_to_datetime
            received_at = parsedate_to_datetime(headers["date"])
        except Exception:
            received_at = datetime.datetime.now(datetime.timezone.utc)

        async with get_session() as session:
            email_row = Email(
                user_id=user_id,
                gmail_id=msg_id,
                thread_id=msg.get("threadId"),
                from_addr=headers["from"],
                to_addr=headers["to"],
                subject=headers["subject"],
                snippet=summary,
                received_at=received_at,
                label=label,
                status="unread",
                processed=False,
            )
            session.add(email_row)
            await session.flush()
            email_db_id = email_row.id

        if label == "reply_needed":
            await _auto_draft(user_id, email_db_id, headers, snippet)
            await _create_followup(user_id, email_db_id, headers["from"], headers["subject"])

        if label == "urgent":
            urgent_alerts.append(
                f"🔴 Urgent from {headers['from']}: {headers['subject']}\n{summary}"
            )

    if urgent_alerts and bot:
        from assistant.scheduler.briefings import _send_to_user
        from assistant.storage.models import User
        from sqlalchemy import select

        async with get_session() as session:
            result = await session.execute(select(User).where(User.id == user_id))
            user = result.scalar_one_or_none()

        if user:
            text = "📬 Urgent emails:\n\n" + "\n\n".join(urgent_alerts)
            await _send_to_user(bot, user.telegram_id, text)


async def _classify_email(subject: str, snippet: str, body: str) -> str:
    client = get_client()
    text = f"Subject: {subject}\n\nSnippet: {snippet}\n\nBody: {body[:300]}"
    try:
        return await client.classify(text, CATEGORIES, model=MODEL_HAIKU)
    except Exception:
        return "fyi"


async def _summarise_email(subject: str, snippet: str, body: str) -> str:
    client = get_client()
    try:
        response = await client.run(
            messages=[{
                "role": "user",
                "content": (
                    f"Subject: {subject}\nSnippet: {snippet}\nBody: {body[:400]}\n\n"
                    "Summarise in one sentence."
                ),
            }],
            system="Summarise this email in one concise sentence.",
            model=MODEL_HAIKU,
            max_tokens=80,
        )
        return response.content[0].text.strip()
    except Exception:
        return snippet[:100]


async def _create_followup(user_id: int, email_db_id: int, from_addr: str, subject: str) -> None:
    try:
        from assistant.storage.db import get_session
        from assistant.storage.models import Followup
        async with get_session() as session:
            f = Followup(
                user_id=user_id,
                direction="i_owe",
                summary=f"Reply to {from_addr}: {subject[:80]}",
                email_id=email_db_id,
                resolved=False,
            )
            session.add(f)
        logger.info("Auto-created followup for email #%s", email_db_id)
    except Exception as exc:
        logger.warning("Auto-followup failed for email #%s: %s", email_db_id, exc)


async def _auto_draft(user_id: int, email_db_id: int, headers: dict, snippet: str) -> None:
    try:
        from assistant.tools.email_tools import _draft_reply
        await _draft_reply(
            user_id=user_id,
            email_id=email_db_id,
            intent=f"Reply to this email: {snippet[:100]}",
        )
        logger.info("Auto-drafted reply for email #%s", email_db_id)
    except Exception as exc:
        logger.warning("Auto-draft failed for email #%s: %s", email_db_id, exc)
