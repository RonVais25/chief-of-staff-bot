"""Memory tools: remember a fact, recall facts by query."""
from __future__ import annotations

from pydantic import BaseModel

from assistant.storage.db import get_session
from assistant.storage.models import Fact
from assistant.tools.registry import ToolSpec


class RememberInput(BaseModel):
    fact: str


class RecallInput(BaseModel):
    query: str


async def _remember(user_id: int, fact: str) -> str:
    RememberInput(fact=fact)
    async with get_session() as session:
        session.add(Fact(user_id=user_id, content=fact, source="user"))
    return f"Remembered: {fact}"


async def _recall(user_id: int, query: str) -> str:
    RecallInput(query=query)
    from sqlalchemy import select

    pattern = f"%{query}%"
    async with get_session() as session:
        result = await session.execute(
            select(Fact)
            .where(Fact.user_id == user_id)
            .where(Fact.content.like(pattern))
            .order_by(Fact.created_at.desc())
            .limit(10)
        )
        facts = result.scalars().all()

    if not facts:
        return f"No facts found matching: {query}"

    return "\n".join(f"• {f.content}" for f in facts)


def get_memory_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="remember",
            description="Store a fact about the user or their world for later recall.",
            input_schema={
                "type": "object",
                "properties": {"fact": {"type": "string", "description": "The fact to remember"}},
                "required": ["fact"],
            },
            handler=_remember,
        ),
        ToolSpec(
            name="recall",
            description="Search stored facts by keyword.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Search term"}},
                "required": ["query"],
            },
            handler=_recall,
        ),
    ]
