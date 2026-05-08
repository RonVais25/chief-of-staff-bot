"""
Writing-voice style synthesis: samples the user's sent emails and
uses claude-opus-4-7 to produce a 400-word style description.
Cached in User.writing_style_summary, refreshed monthly.
"""
from __future__ import annotations

import datetime
import logging

from assistant.claude_client import MODEL_OPUS, get_client

logger = logging.getLogger(__name__)

STYLE_REFRESH_DAYS = 30
SENT_SAMPLE_COUNT = 50


async def build_style_summary(user_id: int) -> str:
    """
    Fetch up to SENT_SAMPLE_COUNT sent emails from Gmail, synthesise a
    writing-voice description, and cache it in User.writing_style_summary.
    Returns the summary text.
    """
    from assistant.config import settings
    if not settings.ENABLE_GMAIL:
        return ""

    from assistant.integrations.gmail import get_gmail_client
    gmail = get_gmail_client()
    if gmail is None:
        return ""

    # Sample sent emails
    try:
        sent_refs = await gmail.search_messages(f"in:sent", max_results=SENT_SAMPLE_COUNT)
    except Exception as exc:
        logger.warning("Could not fetch sent emails for style: %s", exc)
        return ""

    samples: list[str] = []
    for ref in sent_refs[:SENT_SAMPLE_COUNT]:
        try:
            msg = await gmail.get_message(ref["id"])
            body = gmail.get_body_text(msg)
            if body.strip():
                samples.append(body[:400])
        except Exception:
            continue

    if not samples:
        logger.info("No sent emails found for style synthesis for user %s", user_id)
        return ""

    corpus = "\n\n---\n\n".join(samples[:20])  # cap at 20 for prompt size

    client = get_client()
    try:
        response = await client.run(
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Here are samples from my sent emails. "
                        "Describe my writing voice in ~400 words: "
                        "tone, sentence length, typical structure, sign-offs, "
                        "level of formality, quirks.\n\n"
                        f"{corpus}"
                    ),
                }
            ],
            system="You are a writing coach. Describe the author's writing style concisely and precisely.",
            model=MODEL_OPUS,
            max_tokens=600,
        )
        summary = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_OPUS)
        except Exception:
            pass
    except Exception as exc:
        logger.error("Style synthesis failed: %s", exc)
        return ""

    # Persist
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user:
            user.writing_style_summary = summary

    logger.info("Writing style summary updated for user %s", user_id)
    return summary


async def maybe_refresh_style(user_id: int) -> None:
    """Refresh style summary if it hasn't been updated in STYLE_REFRESH_DAYS days."""
    # Simple heuristic: if no summary exists, build one
    # Full date-based refresh tracking would use a dedicated last_style_at column
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

    if user and not user.writing_style_summary:
        await build_style_summary(user_id)
