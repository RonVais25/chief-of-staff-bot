"""Gmail tools for the agent registry."""
from __future__ import annotations

import logging
from typing import Optional

from pydantic import BaseModel

from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)


class DraftReplyInput(BaseModel):
    email_id: int
    intent: str


class SendDraftInput(BaseModel):
    email_id: int


class ArchiveEmailInput(BaseModel):
    email_id: int


class LabelEmailInput(BaseModel):
    email_id: int
    label: str


class SearchEmailsInput(BaseModel):
    query: str


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _list_recent_emails(user_id: int, filter: str = "unread") -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email

    async with get_session() as session:
        q = select(Email).where(Email.user_id == user_id)
        if filter == "unread":
            q = q.where(Email.status == "unread")
        elif filter == "urgent":
            q = q.where(Email.label == "urgent")
        q = q.order_by(Email.received_at.desc()).limit(10)
        result = await session.execute(q)
        emails = result.scalars().all()

    if not emails:
        return "No emails found."

    label_icons = {
        "urgent": "🔴", "reply_needed": "💬", "newsletter": "📰",
        "notification": "🔔", "fyi": "ℹ️",
    }
    lines = []
    for e in emails:
        icon = label_icons.get(e.label or "", "📧")
        lines.append(f"{icon} #{e.id}: From {e.from_addr} — {e.subject or '(no subject)'}")
    return "\n".join(lines)


async def _get_email(user_id: int, id: int) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email

    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == id).where(Email.user_id == user_id)
        )
        email = result.scalar_one_or_none()

    if email is None:
        return f"Email #{id} not found."

    draft_section = f"\n\nDraft reply:\n{email.draft_text}" if email.draft_text else ""
    return (
        f"From: {email.from_addr}\n"
        f"Subject: {email.subject}\n"
        f"Received: {email.received_at}\n"
        f"Label: {email.label}\n"
        f"Snippet: {email.snippet}"
        f"{draft_section}"
    )


async def _draft_reply(user_id: int, email_id: int, intent: str) -> str:
    """Generate a draft reply in user's voice. Stored but NOT sent."""
    DraftReplyInput(email_id=email_id, intent=intent)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email, User

    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == email_id).where(Email.user_id == user_id)
        )
        email = result.scalar_one_or_none()
        user_result = await session.execute(select(User).where(User.id == user_id))
        user = user_result.scalar_one_or_none()

    if email is None:
        return f"Email #{email_id} not found."

    style = (user.writing_style_summary or "") if user else ""
    style_guidance = f"\n\nWrite in this style:\n{style}" if style else ""

    from assistant.claude_client import MODEL_SONNET, get_client
    client = get_client()
    prompt = (
        f"Draft a reply to this email:\n\n"
        f"From: {email.from_addr}\nSubject: {email.subject}\n"
        f"Snippet: {email.snippet}\n\n"
        f"Intent: {intent}"
        f"{style_guidance}"
    )
    try:
        response = await client.run(
            messages=[{"role": "user", "content": prompt}],
            system="You are drafting an email reply. Output only the reply body, no subject line.",
            model=MODEL_SONNET,
        )
        draft_text = response.content[0].text
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_SONNET)
        except Exception:
            pass
    except Exception as exc:
        return f"Draft generation failed: {exc}"

    # Store draft (not sent)
    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == email_id)
        )
        e = result.scalar_one_or_none()
        if e:
            e.draft_text = draft_text

    return f"Draft saved for email #{email_id}:\n\n{draft_text}\n\nUse send_draft to send after review."


async def _send_draft(user_id: int, email_id: int) -> str:
    """Send the stored draft via Gmail API. Requires confirmation."""
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email

    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == email_id).where(Email.user_id == user_id)
        )
        email = result.scalar_one_or_none()

    if email is None:
        return f"Email #{email_id} not found."
    if not email.draft_text:
        return f"No draft stored for email #{email_id}. Use draft_reply first."

    from assistant.integrations.gmail import get_gmail_client
    gmail = get_gmail_client()
    if gmail is None:
        return "Gmail is not available."

    headers = {}
    try:
        draft = await gmail.create_draft(
            thread_id=email.thread_id or "",
            to=email.from_addr or "",
            subject=f"Re: {email.subject or ''}",
            body=email.draft_text,
        )
        await gmail.send_message(draft["id"])
    except Exception as exc:
        return f"Failed to send: {exc}"

    async with get_session() as session:
        result = await session.execute(select(Email).where(Email.id == email_id))
        e = result.scalar_one_or_none()
        if e:
            e.status = "replied"

    return f"Reply sent to {email.from_addr} for email #{email_id}."


async def _archive_email(user_id: int, email_id: int) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email
    from assistant.integrations.gmail import get_gmail_client

    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == email_id).where(Email.user_id == user_id)
        )
        email = result.scalar_one_or_none()

    if email is None:
        return f"Email #{email_id} not found."

    gmail = get_gmail_client()
    if gmail and email.gmail_id:
        try:
            await gmail.archive_message(email.gmail_id)
        except Exception as exc:
            logger.warning("Gmail archive failed: %s", exc)

    async with get_session() as session:
        result = await session.execute(select(Email).where(Email.id == email_id))
        e = result.scalar_one_or_none()
        if e:
            e.status = "archived"

    return f"Email #{email_id} archived."


async def _label_email(user_id: int, email_id: int, label: str) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Email

    async with get_session() as session:
        result = await session.execute(
            select(Email).where(Email.id == email_id).where(Email.user_id == user_id)
        )
        email = result.scalar_one_or_none()

    if email is None:
        return f"Email #{email_id} not found."

    async with get_session() as session:
        result = await session.execute(select(Email).where(Email.id == email_id))
        e = result.scalar_one_or_none()
        if e:
            e.label = label

    return f"Email #{email_id} labelled as '{label}'."


async def _search_emails(user_id: int, query: str) -> str:
    SearchEmailsInput(query=query)
    from sqlalchemy import select, or_
    from assistant.storage.db import get_session
    from assistant.storage.models import Email

    pattern = f"%{query}%"
    async with get_session() as session:
        result = await session.execute(
            select(Email)
            .where(Email.user_id == user_id)
            .where(
                or_(
                    Email.subject.like(pattern),
                    Email.from_addr.like(pattern),
                    Email.snippet.like(pattern),
                )
            )
            .limit(10)
        )
        emails = result.scalars().all()

    if not emails:
        return f"No emails found matching: {query}"

    return "\n".join(
        f"#{e.id}: From {e.from_addr} — {e.subject}" for e in emails
    )


# ── Specs ─────────────────────────────────────────────────────────────────────

def get_email_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="list_recent_emails",
            description="List recent emails from the inbox. Filter: unread, urgent, or all.",
            input_schema={
                "type": "object",
                "properties": {
                    "filter": {"type": "string", "enum": ["unread", "urgent", "all"]},
                },
            },
            handler=_list_recent_emails,
        ),
        ToolSpec(
            name="get_email",
            description="Get full details of a specific email including any draft reply.",
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            },
            handler=_get_email,
        ),
        ToolSpec(
            name="draft_reply",
            description="Generate a draft reply to an email in the user's writing style. Stores the draft — does NOT send.",
            input_schema={
                "type": "object",
                "properties": {
                    "email_id": {"type": "integer"},
                    "intent": {"type": "string", "description": "What the reply should say"},
                },
                "required": ["email_id", "intent"],
            },
            handler=_draft_reply,
        ),
        ToolSpec(
            name="send_draft",
            description="Send the stored draft reply for an email. Requires user confirmation.",
            input_schema={
                "type": "object",
                "properties": {"email_id": {"type": "integer"}},
                "required": ["email_id"],
            },
            handler=_send_draft,
            requires_confirmation=True,
        ),
        ToolSpec(
            name="archive_email",
            description="Archive an email (remove from inbox).",
            input_schema={
                "type": "object",
                "properties": {"email_id": {"type": "integer"}},
                "required": ["email_id"],
            },
            handler=_archive_email,
        ),
        ToolSpec(
            name="label_email",
            description="Apply a label to an email.",
            input_schema={
                "type": "object",
                "properties": {
                    "email_id": {"type": "integer"},
                    "label": {"type": "string"},
                },
                "required": ["email_id", "label"],
            },
            handler=_label_email,
        ),
        ToolSpec(
            name="search_emails",
            description="Search emails by subject, sender, or content snippet.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            handler=_search_emails,
        ),
    ]
