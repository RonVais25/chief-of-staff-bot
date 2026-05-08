"""Tests for the agent loop — mocked Anthropic client."""
from __future__ import annotations

import os

import pytest
import pytest_asyncio

os.environ.setdefault("TELEGRAM_TOKEN", "test-token")
os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-test")
os.environ.setdefault("ALLOWED_USER_IDS", "1")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("ENABLE_CALENDAR", "false")
os.environ.setdefault("ENABLE_APPLE_REMINDERS", "false")

from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.models import Base, User


# ── In-memory DB setup ────────────────────────────────────────────────────────

@pytest_asyncio.fixture()
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Point ALL db access in the process at this engine
    import assistant.storage.db as db_module
    db_module.override_engine(eng)

    yield eng

    db_module._engine = None
    db_module._session_factory = None
    await eng.dispose()


@pytest_asyncio.fixture()
async def seeded_user(engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        u = User(id=1, telegram_id=42, timezone="UTC")
        s.add(u)
        await s.commit()


# ── Mock helpers ──────────────────────────────────────────────────────────────

def _make_text_response(text: str):
    block = MagicMock()
    block.type = "text"
    block.text = text

    usage = MagicMock()
    usage.input_tokens = 10
    usage.output_tokens = 5
    usage.cache_read_input_tokens = 0
    usage.cache_creation_input_tokens = 0

    response = MagicMock()
    response.stop_reason = "end_turn"
    response.content = [block]
    response.usage = usage
    return response


def _make_tool_response(tool_name: str, tool_input: dict, tool_id: str = "t1"):
    block = MagicMock()
    block.type = "tool_use"
    block.id = tool_id
    block.name = tool_name
    block.input = tool_input

    usage = MagicMock()
    usage.input_tokens = 20
    usage.output_tokens = 10
    usage.cache_read_input_tokens = 0
    usage.cache_creation_input_tokens = 0

    response = MagicMock()
    response.stop_reason = "tool_use"
    response.content = [block]
    response.usage = usage
    return response


# ── Tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_simple_text_reply(engine, seeded_user, monkeypatch):
    """A message that needs no tools → returns the plain text reply."""
    mock_response = _make_text_response("Hello! How can I help?")

    import assistant.agent_loop as loop_module
    mock_client = AsyncMock()
    mock_client.run = AsyncMock(return_value=mock_response)
    monkeypatch.setattr(loop_module, "get_client", lambda: mock_client)

    reply = await loop_module.handle_user_turn(1, "Hi there")
    assert reply == "Hello! How can I help?"


@pytest.mark.asyncio
async def test_tool_call_creates_task(engine, seeded_user, monkeypatch):
    """
    Claude calls add_task → registry dispatches it → loop continues to final reply.
    """
    added_tasks: list[str] = []

    async def fake_dispatch(reg, tool_name, tool_input, user_id):
        if tool_name == "add_task":
            added_tasks.append(tool_input["title"])
            return f"Task added: {tool_input['title']}"
        return "ok"

    tool_response = _make_tool_response("add_task", {"title": "Buy milk"})
    final_response = _make_text_response("Done! I've added 'Buy milk' to your tasks.")

    call_count = 0

    async def run_side_effect(**kwargs):
        nonlocal call_count
        call_count += 1
        return tool_response if call_count == 1 else final_response

    import assistant.agent_loop as loop_module
    mock_client = AsyncMock()
    mock_client.run = AsyncMock(side_effect=run_side_effect)
    monkeypatch.setattr(loop_module, "get_client", lambda: mock_client)
    monkeypatch.setattr(loop_module, "_dispatch_tool", AsyncMock(side_effect=fake_dispatch))

    reply = await loop_module.handle_user_turn(1, "Add task buy milk")

    assert len(added_tasks) == 1
    assert added_tasks[0] == "Buy milk"
    assert "Buy milk" in reply or "Done" in reply


@pytest.mark.asyncio
async def test_loop_terminates_cleanly(engine, seeded_user, monkeypatch):
    """Loop stops when Claude returns end_turn."""
    mock_response = _make_text_response("All done.")

    import assistant.agent_loop as loop_module
    mock_client = AsyncMock()
    mock_client.run = AsyncMock(return_value=mock_response)
    monkeypatch.setattr(loop_module, "get_client", lambda: mock_client)

    reply = await loop_module.handle_user_turn(1, "What is 2+2?")
    assert reply == "All done."


@pytest.mark.asyncio
async def test_loop_aborts_at_cap(engine, seeded_user, monkeypatch):
    """Loop aborts safely at MAX_TOOL_ITERATIONS with a fallback reply."""
    import assistant.agent_loop as loop_module

    monkeypatch.setattr(loop_module, "MAX_TOOL_ITERATIONS", 2)

    tool_response = _make_tool_response("add_task", {"title": "Infinite loop"})

    async def always_tool(**kwargs):
        return tool_response

    async def fake_dispatch(reg, name, inp, uid):
        return "ok"

    mock_client = AsyncMock()
    mock_client.run = AsyncMock(side_effect=always_tool)
    monkeypatch.setattr(loop_module, "get_client", lambda: mock_client)
    monkeypatch.setattr(loop_module, "_dispatch_tool", AsyncMock(side_effect=fake_dispatch))

    reply = await loop_module.handle_user_turn(1, "go forever")
    assert "limit" in reply.lower() or "smaller" in reply.lower()
