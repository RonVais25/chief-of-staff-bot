"""Follow-up tracking tools (Phase 12)."""
from __future__ import annotations

import logging
from pydantic import BaseModel

from assistant.tools.registry import ToolSpec

logger = logging.getLogger(__name__)


class AddFollowupInput(BaseModel):
    direction: str  # "i_owe" | "owed_to_me"
    summary: str
    email_id: int | None = None


class ResolveFollowupInput(BaseModel):
    followup_id: int


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _list_followups(user_id: int, direction: str = "all") -> str:
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Followup

    async with get_session() as session:
        q = (
            select(Followup)
            .where(Followup.user_id == user_id)
            .where(Followup.resolved == False)  # noqa: E712
            .order_by(Followup.created_at.desc())
        )
        if direction in ("i_owe", "owed_to_me"):
            q = q.where(Followup.direction == direction)
        result = await session.execute(q)
        followups = result.scalars().all()

    if not followups:
        label = direction.replace("_", " ") if direction != "all" else "open"
        return f"No {label} follow-ups."

    icons = {"i_owe": "📤", "owed_to_me": "📥"}
    lines = []
    for f in followups:
        icon = icons.get(f.direction, "•")
        ref = f" (email #{f.email_id})" if f.email_id else ""
        lines.append(f"{icon} #{f.id}: {f.summary or '(no summary)'}{ref}")
    return "\n".join(lines)


async def _add_followup(user_id: int, direction: str, summary: str, email_id: int | None = None) -> str:
    AddFollowupInput(direction=direction, summary=summary, email_id=email_id)

    if direction not in ("i_owe", "owed_to_me"):
        return "direction must be 'i_owe' or 'owed_to_me'."

    from assistant.storage.db import get_session
    from assistant.storage.models import Followup

    async with get_session() as session:
        f = Followup(
            user_id=user_id,
            direction=direction,
            summary=summary,
            email_id=email_id,
            resolved=False,
        )
        session.add(f)
        await session.flush()
        fid = f.id

    label = "You owe a reply" if direction == "i_owe" else "Awaiting reply from them"
    return f"Follow-up #{fid} added ({label}): {summary}"


async def _resolve_followup(user_id: int, followup_id: int) -> str:
    ResolveFollowupInput(followup_id=followup_id)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import Followup

    async with get_session() as session:
        result = await session.execute(
            select(Followup)
            .where(Followup.id == followup_id)
            .where(Followup.user_id == user_id)
        )
        f = result.scalar_one_or_none()
        if f is None:
            return f"Follow-up #{followup_id} not found."
        f.resolved = True

    return f"Follow-up #{followup_id} marked resolved."


# ── Spec list ─────────────────────────────────────────────────────────────────

def get_followup_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="list_followups",
            description=(
                "List open follow-ups. direction: 'i_owe' (replies you need to send), "
                "'owed_to_me' (waiting on others), or 'all'."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "enum": ["i_owe", "owed_to_me", "all"],
                    },
                },
            },
            handler=_list_followups,
        ),
        ToolSpec(
            name="add_followup",
            description="Track a follow-up action: either a reply you owe or one you're waiting on.",
            input_schema={
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "enum": ["i_owe", "owed_to_me"],
                        "description": "'i_owe' = you need to reply; 'owed_to_me' = waiting on them",
                    },
                    "summary": {"type": "string", "description": "Brief description"},
                    "email_id": {
                        "type": "integer",
                        "description": "Optional linked email DB id",
                    },
                },
                "required": ["direction", "summary"],
            },
            handler=_add_followup,
        ),
        ToolSpec(
            name="resolve_followup",
            description="Mark a follow-up as resolved/done.",
            input_schema={
                "type": "object",
                "properties": {"followup_id": {"type": "integer"}},
                "required": ["followup_id"],
            },
            handler=_resolve_followup,
        ),
    ]
