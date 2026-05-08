"""Contact memory / lightweight CRM tools (Phase 15)."""
from __future__ import annotations

import json
import logging

from pydantic import BaseModel

from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)


class UpsertContactInput(BaseModel):
    name: str
    email: str | None = None
    phone: str | None = None
    notes: str | None = None
    tags: list[str] | None = None


class GetContactInput(BaseModel):
    name: str


class NoteContactInput(BaseModel):
    name: str
    note: str


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _upsert_contact(
    user_id: int,
    name: str,
    email: str | None = None,
    phone: str | None = None,
    notes: str | None = None,
    tags: list[str] | None = None,
) -> str:
    UpsertContactInput(name=name, email=email, phone=phone, notes=notes, tags=tags)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Contact

    async with get_session() as session:
        result = await session.execute(
            select(Contact)
            .where(Contact.user_id == user_id)
            .where(Contact.name == name)
        )
        contact = result.scalar_one_or_none()

        if contact is None:
            contact = Contact(user_id=user_id, name=name)
            session.add(contact)
            action = "Created"
        else:
            action = "Updated"

        if email is not None:
            contact.email = email
        if phone is not None:
            contact.phone = phone
        if notes is not None:
            contact.notes = notes
        if tags is not None:
            contact.tags_json = json.dumps(tags)

        await session.flush()
        cid = contact.id

    return f"{action} contact #{cid}: {name}"


async def _get_contact(user_id: int, name: str) -> str:
    GetContactInput(name=name)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Contact

    pattern = f"%{name}%"
    async with get_session() as session:
        result = await session.execute(
            select(Contact)
            .where(Contact.user_id == user_id)
            .where(Contact.name.like(pattern))
            .limit(5)
        )
        contacts = result.scalars().all()

    if not contacts:
        return f"No contact found matching '{name}'."

    lines = []
    for c in contacts:
        tags = json.loads(c.tags_json) if c.tags_json else []
        parts = [f"**{c.name}**"]
        if c.email:
            parts.append(f"Email: {c.email}")
        if c.phone:
            parts.append(f"Phone: {c.phone}")
        if tags:
            parts.append(f"Tags: {', '.join(tags)}")
        if c.notes:
            parts.append(f"Notes: {c.notes}")
        if c.last_interaction_at:
            parts.append(f"Last contact: {c.last_interaction_at.date()}")
        lines.append(" | ".join(parts))

    return "\n".join(lines)


async def _note_contact(user_id: int, name: str, note: str) -> str:
    """Append a note to a contact and update last_interaction_at."""
    NoteContactInput(name=name, note=note)

    import datetime
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Contact

    async with get_session() as session:
        result = await session.execute(
            select(Contact)
            .where(Contact.user_id == user_id)
            .where(Contact.name == name)
        )
        contact = result.scalar_one_or_none()

        if contact is None:
            # Auto-create
            contact = Contact(user_id=user_id, name=name, notes=note)
            session.add(contact)
            action = "Created contact and added note"
        else:
            existing = contact.notes or ""
            ts = datetime.datetime.now().strftime("%Y-%m-%d")
            contact.notes = f"{existing}\n[{ts}] {note}".strip()
            action = "Note added"

        contact.last_interaction_at = datetime.datetime.now(datetime.timezone.utc)
        await session.flush()

    return f"{action} for {name}."


async def _list_contacts(user_id: int, tag: str | None = None) -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Contact

    async with get_session() as session:
        q = select(Contact).where(Contact.user_id == user_id).order_by(Contact.name)
        result = await session.execute(q)
        contacts = result.scalars().all()

    if not contacts:
        return "No contacts saved yet."

    lines = []
    for c in contacts:
        tags = json.loads(c.tags_json) if c.tags_json else []
        if tag and tag not in tags:
            continue
        suffix = f" [{', '.join(tags)}]" if tags else ""
        email_part = f" <{c.email}>" if c.email else ""
        lines.append(f"• {c.name}{email_part}{suffix}")

    return "\n".join(lines) if lines else "No contacts match that filter."


# ── Spec list ─────────────────────────────────────────────────────────────────

def get_contact_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="upsert_contact",
            description="Create or update a contact in your CRM. Updates existing by name.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "notes": {"type": "string"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "e.g. ['client', 'vip']",
                    },
                },
                "required": ["name"],
            },
            handler=_upsert_contact,
        ),
        ToolSpec(
            name="get_contact",
            description="Look up a contact by name (partial match).",
            input_schema={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            handler=_get_contact,
        ),
        ToolSpec(
            name="note_contact",
            description="Append a note to a contact and mark last interaction today.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "note": {"type": "string", "description": "What happened / what to remember"},
                },
                "required": ["name", "note"],
            },
            handler=_note_contact,
        ),
        ToolSpec(
            name="list_contacts",
            description="List all contacts, optionally filtered by tag.",
            input_schema={
                "type": "object",
                "properties": {
                    "tag": {"type": "string", "description": "Filter by tag (optional)"},
                },
            },
            handler=_list_contacts,
        ),
    ]
