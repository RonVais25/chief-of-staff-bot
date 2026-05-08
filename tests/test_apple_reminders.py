"""Phase 16 tests: Apple Reminders iCloud CalDAV integration."""
from __future__ import annotations

import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.db import override_engine
from assistant.storage.models import Base, User, Reminder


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


# ── get_apple_client ──────────────────────────────────────────────────────────

def test_get_apple_client_returns_none_when_disabled():
    from assistant.integrations import apple_reminders
    apple_reminders._client = None  # reset singleton
    with patch.object(apple_reminders.settings, "ENABLE_APPLE_REMINDERS", False):
        result = apple_reminders.get_apple_client()
    assert result is None


def test_get_apple_client_returns_none_when_no_creds():
    from assistant.integrations import apple_reminders
    apple_reminders._client = None
    with (
        patch.object(apple_reminders.settings, "ENABLE_APPLE_REMINDERS", True),
        patch.object(apple_reminders.settings, "APPLE_ID", None),
        patch.object(apple_reminders.settings, "APPLE_APP_PASSWORD", None),
    ):
        result = apple_reminders.get_apple_client()
    assert result is None


# ── AppleRemindersClient.add_reminder ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_add_reminder_returns_uid():
    from assistant.integrations.apple_reminders import AppleRemindersClient

    client = AppleRemindersClient("user@icloud.com", "xxxx-xxxx-xxxx-xxxx")

    mock_list = MagicMock()
    mock_list.add_todo = MagicMock()

    with patch.object(client, "_find_list", return_value=mock_list):
        uid = await client.add_reminder(title="Buy milk", due=None)

    assert isinstance(uid, str)
    assert len(uid) > 0
    mock_list.add_todo.assert_called_once()


@pytest.mark.asyncio
async def test_add_reminder_no_list_raises():
    from assistant.integrations.apple_reminders import AppleRemindersClient

    client = AppleRemindersClient("user@icloud.com", "xxxx")

    with patch.object(client, "_find_list", return_value=None):
        with pytest.raises(RuntimeError, match="No Reminders list"):
            await client.add_reminder(title="Test")


# ── AppleRemindersClient.complete_reminder ────────────────────────────────────

@pytest.mark.asyncio
async def test_complete_reminder_calls_todo_complete():
    from assistant.integrations.apple_reminders import AppleRemindersClient

    client = AppleRemindersClient("user@icloud.com", "xxxx")
    target_uid = "abc-123"

    mock_todo = MagicMock()
    mock_todo.instance.vtodo.uid = target_uid
    mock_todo.complete = MagicMock()

    mock_list = MagicMock()
    mock_list.todos = MagicMock(return_value=[mock_todo])

    with patch.object(client, "_find_list", return_value=mock_list):
        await client.complete_reminder(list_name=None, uid=target_uid)

    mock_todo.complete.assert_called_once()


# ── Mirror integration in reminders.py ───────────────────────────────────────

@pytest.mark.asyncio
async def test_mirror_failure_is_silent(user):
    """Apple mirror failure must NOT bubble up and break set_reminder."""
    import datetime
    from assistant.storage.db import get_session
    from sqlalchemy import select

    # Patch get_apple_client at its source (imported locally inside _mirror_to_apple)
    with patch("assistant.integrations.apple_reminders.get_apple_client") as mock_get:
        mock_client = MagicMock()
        mock_client.add_reminder = AsyncMock(side_effect=RuntimeError("network error"))
        mock_get.return_value = mock_client

        from assistant.tools.reminders import _set_reminder
        result = await _set_reminder(
            user_id=1,
            message="Take meds",
            when="in 1 hour",
        )

    # Reminder was still created despite Apple failure
    assert "Take meds" in result or "Reminder" in result

    async with get_session() as session:
        r = await session.execute(select(Reminder).where(Reminder.user_id == 1))
        reminders = r.scalars().all()
    assert len(reminders) == 1


# ── apple_sync scheduler job ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_apple_sync_no_op_when_disabled():
    """poll_apple_completions does nothing when ENABLE_APPLE_REMINDERS is false."""
    with patch("assistant.integrations.apple_reminders.get_apple_client", return_value=None):
        from assistant.scheduler.apple_sync import poll_apple_completions
        await poll_apple_completions()  # must not raise
