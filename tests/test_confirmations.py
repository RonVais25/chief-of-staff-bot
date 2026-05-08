"""Phase 14 tests: inline confirmation flow."""
from __future__ import annotations

import json
import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.db import override_engine
from assistant.storage.models import Base, User, PendingAction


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


@pytest_asyncio.fixture
async def pending(user):
    """A PendingAction for delete_task."""
    from assistant.storage.db import get_session
    async with get_session() as session:
        pa = PendingAction(
            user_id=1,
            tool_name="delete_task",
            tool_input_json=json.dumps({"task_id": 42}),
            description="Delete task #42",
        )
        session.add(pa)
        await session.flush()
        pa_id = pa.id
    return pa_id


# ── send_confirmation_message ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_send_confirmation_message_sends_keyboard(pending):
    mock_bot = MagicMock()
    mock_msg = MagicMock()
    mock_msg.message_id = 999
    mock_bot.send_message = AsyncMock(return_value=mock_msg)

    from assistant.confirmations import send_confirmation_message
    msg_id = await send_confirmation_message(
        bot=mock_bot,
        chat_id=111,
        pending_action_id=pending,
        description="Delete task #42",
    )

    assert msg_id == 999
    mock_bot.send_message.assert_called_once()
    call_kwargs = mock_bot.send_message.call_args[1]
    assert call_kwargs["chat_id"] == 111
    assert "Delete task #42" in call_kwargs["text"]
    # Keyboard has approve/cancel/edit buttons
    keyboard = call_kwargs["reply_markup"]
    button_labels = [btn.text for row in keyboard.inline_keyboard for btn in row]
    assert any("Approve" in label or "✅" in label for label in button_labels)
    assert any("Cancel" in label or "❌" in label for label in button_labels)


# ── handle_confirmation_callback: cancel ─────────────────────────────────────

@pytest.mark.asyncio
async def test_cancel_resolves_not_approved(pending):
    from assistant.confirmations import handle_confirmation_callback
    result = await handle_confirmation_callback(
        action="cancel",
        pending_action_id=pending,
        update=MagicMock(),
        context=MagicMock(),
    )
    assert "Cancel" in result or "cancel" in result.lower()

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(PendingAction).where(PendingAction.id == pending))
        pa = r.scalar_one()
    assert pa.resolved is True
    assert pa.approved is False


# ── handle_confirmation_callback: approve ────────────────────────────────────

@pytest.mark.asyncio
async def test_approve_calls_handler(pending):
    """Approving a PendingAction calls the tool's handler."""
    mock_handler = AsyncMock(return_value="Task #42 deleted.")

    mock_spec = MagicMock()
    mock_spec.handler = mock_handler

    mock_registry = MagicMock()
    mock_registry._tools = {"delete_task": mock_spec}

    with patch("assistant.tools.registry.build_registry", return_value=mock_registry), \
         patch("assistant.confirmations.build_registry", return_value=mock_registry, create=True):
        from assistant.confirmations import handle_confirmation_callback
        result = await handle_confirmation_callback(
            action="approve",
            pending_action_id=pending,
            update=MagicMock(),
            context=MagicMock(),
        )

    assert "deleted" in result or "Done" in result
    mock_handler.assert_called_once_with(user_id=1, task_id=42)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(PendingAction).where(PendingAction.id == pending))
        pa = r.scalar_one()
    assert pa.resolved is True
    assert pa.approved is True


@pytest.mark.asyncio
async def test_approve_already_resolved(pending):
    """Trying to act on an already-resolved PendingAction is rejected."""
    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(PendingAction).where(PendingAction.id == pending))
        pa = r.scalar_one()
        pa.resolved = True
        pa.approved = False

    from assistant.confirmations import handle_confirmation_callback
    result = await handle_confirmation_callback(
        action="approve",
        pending_action_id=pending,
        update=MagicMock(),
        context=MagicMock(),
    )
    assert "already" in result.lower()


@pytest.mark.asyncio
async def test_approve_missing_action():
    from assistant.confirmations import handle_confirmation_callback
    result = await handle_confirmation_callback(
        action="approve",
        pending_action_id=99999,
        update=MagicMock(),
        context=MagicMock(),
    )
    assert "not found" in result.lower()


# ── _send_pending_keyboards (integration) ────────────────────────────────────

@pytest.mark.asyncio
async def test_send_pending_keyboards_stamps_message_id(user):
    """_send_pending_keyboards sends keyboard and stamps telegram_message_id."""
    from assistant.storage.db import get_session
    async with get_session() as session:
        pa = PendingAction(
            user_id=1,
            tool_name="send_draft",
            tool_input_json=json.dumps({"email_id": 5}),
            description="Send draft for email #5",
            telegram_message_id=None,
        )
        session.add(pa)
        await session.flush()
        pa_id = pa.id

    mock_msg = MagicMock()
    mock_msg.message_id = 777
    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock(return_value=mock_msg)

    from assistant.telegram_bot import _send_pending_keyboards
    await _send_pending_keyboards(bot=mock_bot, chat_id=111, user_id=1)

    mock_bot.send_message.assert_called_once()

    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(PendingAction).where(PendingAction.id == pa_id))
        pa = r.scalar_one()
    assert pa.telegram_message_id == 777


@pytest.mark.asyncio
async def test_send_pending_keyboards_skips_already_sent(user):
    """PendingActions with telegram_message_id already set are skipped."""
    from assistant.storage.db import get_session
    async with get_session() as session:
        pa = PendingAction(
            user_id=1,
            tool_name="send_draft",
            tool_input_json=json.dumps({"email_id": 6}),
            description="Send draft for email #6",
            telegram_message_id=42,  # already sent
        )
        session.add(pa)
        await session.flush()

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()

    from assistant.telegram_bot import _send_pending_keyboards
    await _send_pending_keyboards(bot=mock_bot, chat_id=111, user_id=1)

    mock_bot.send_message.assert_not_called()
