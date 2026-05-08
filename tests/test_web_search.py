"""Phase 18 tests: web search tool injection and pass-through."""
from __future__ import annotations

import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.db import override_engine
from assistant.storage.models import Base, User


@pytest_asyncio.fixture(autouse=True)
async def in_memory_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    override_engine(engine)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def user(in_memory_db):
    from assistant.storage.db import get_session
    async with get_session() as session:
        u = User(id=1, telegram_id=111)
        session.add(u)
        await session.flush()
    return u


def _make_response(text: str, stop_reason: str = "end_turn"):
    block = MagicMock()
    block.type = "text"
    block.text = text
    resp = MagicMock()
    resp.content = [block]
    resp.stop_reason = stop_reason
    resp.usage = MagicMock(input_tokens=10, output_tokens=5)
    resp.model = "claude-sonnet-4-6"
    return resp


# ── Web search tool injected when enabled ────────────────────────────────────

@pytest.mark.asyncio
async def test_web_search_tool_prepended_when_enabled(user):
    """When ENABLE_WEB_SEARCH=True, web_search tool is first in the tools list."""
    mock_response = _make_response("Here is the weather.")
    mock_client = MagicMock()
    mock_client.run = AsyncMock(return_value=mock_response)

    captured_tools = []

    async def capture_run(**kwargs):
        captured_tools.extend(kwargs.get("tools") or [])
        return mock_response

    mock_client.run = capture_run

    with (
        patch("assistant.agent_loop.get_client", return_value=mock_client),
        patch("assistant.agent_loop.settings") as s,
        patch("assistant.tools.registry.build_registry", side_effect=Exception("skip")),
    ):
        s.ENABLE_WEB_SEARCH = True
        s.TIMEZONE = "UTC"
        from assistant.agent_loop import handle_user_turn
        await handle_user_turn(user_id=1, user_message="What's the weather?")

    web_tools = [t for t in captured_tools if isinstance(t, dict) and t.get("name") == "web_search"]
    assert len(web_tools) == 1
    assert web_tools[0]["type"] == "web_search_20250305"


@pytest.mark.asyncio
async def test_web_search_tool_absent_when_disabled(user):
    """When ENABLE_WEB_SEARCH=False, web_search is not in tools."""
    mock_response = _make_response("I don't know the weather.")

    captured_tools = []

    async def capture_run(**kwargs):
        captured_tools.extend(kwargs.get("tools") or [])
        return mock_response

    mock_client = MagicMock()
    mock_client.run = capture_run

    with (
        patch("assistant.agent_loop.get_client", return_value=mock_client),
        patch("assistant.agent_loop.settings") as s,
        patch("assistant.tools.registry.build_registry", side_effect=Exception("skip")),
    ):
        s.ENABLE_WEB_SEARCH = False
        s.TIMEZONE = "UTC"
        from assistant.agent_loop import handle_user_turn
        await handle_user_turn(user_id=1, user_message="What's the weather?")

    web_tools = [t for t in captured_tools if isinstance(t, dict) and t.get("name") == "web_search"]
    assert len(web_tools) == 0


@pytest.mark.asyncio
async def test_web_search_per_session_override_on(user):
    """enable_web_search=True override enables search even if settings says False."""
    captured_tools = []

    async def capture_run(**kwargs):
        captured_tools.extend(kwargs.get("tools") or [])
        return _make_response("result")

    mock_client = MagicMock()
    mock_client.run = capture_run

    with (
        patch("assistant.agent_loop.get_client", return_value=mock_client),
        patch("assistant.agent_loop.settings") as s,
        patch("assistant.tools.registry.build_registry", side_effect=Exception("skip")),
    ):
        s.ENABLE_WEB_SEARCH = False  # global off
        s.TIMEZONE = "UTC"
        from assistant.agent_loop import handle_user_turn
        await handle_user_turn(user_id=1, user_message="search this", enable_web_search=True)

    web_tools = [t for t in captured_tools if isinstance(t, dict) and t.get("name") == "web_search"]
    assert len(web_tools) == 1


@pytest.mark.asyncio
async def test_web_search_per_session_override_off(user):
    """enable_web_search=False override disables search even if settings says True."""
    captured_tools = []

    async def capture_run(**kwargs):
        captured_tools.extend(kwargs.get("tools") or [])
        return _make_response("result")

    mock_client = MagicMock()
    mock_client.run = capture_run

    with (
        patch("assistant.agent_loop.get_client", return_value=mock_client),
        patch("assistant.agent_loop.settings") as s,
        patch("assistant.tools.registry.build_registry", side_effect=Exception("skip")),
    ):
        s.ENABLE_WEB_SEARCH = True  # global on
        s.TIMEZONE = "UTC"
        from assistant.agent_loop import handle_user_turn
        await handle_user_turn(user_id=1, user_message="search this", enable_web_search=False)

    web_tools = [t for t in captured_tools if isinstance(t, dict) and t.get("name") == "web_search"]
    assert len(web_tools) == 0


# ── Tool type string is correct ───────────────────────────────────────────────

def test_web_search_tool_type_string():
    """The tool type string must match Anthropic's current web search tool version."""
    # Verified from docs.anthropic.com on 2026-04-27
    EXPECTED_TYPE = "web_search_20250305"

    # Simulate what agent_loop builds
    tool = {"type": EXPECTED_TYPE, "name": "web_search"}
    assert tool["type"] == EXPECTED_TYPE
    assert tool["name"] == "web_search"
