"""Phase 13 tests: meeting prep briefs."""
from __future__ import annotations

import datetime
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


def _make_event(title: str, minutes_from_now: float, event_id: str = "ev1") -> dict:
    start = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes_from_now)
    return {
        "id": event_id,
        "summary": title,
        "start": {"dateTime": start.isoformat()},
        "attendees": [{"email": "colleague@example.com"}],
        "description": "Discuss Q4 targets",
        "location": "Zoom",
    }


@pytest.mark.asyncio
async def test_no_brief_when_calendar_disabled(user):
    with patch("assistant.scheduler.meeting_prep.settings") as s:
        s.ENABLE_CALENDAR = False
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await send_meeting_prep(user_id=1, bot=MagicMock())
    # No exception, nothing sent


@pytest.mark.asyncio
async def test_no_brief_when_no_bot(user):
    with patch("assistant.scheduler.meeting_prep.settings") as s:
        s.ENABLE_CALENDAR = True
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await send_meeting_prep(user_id=1, bot=None)


@pytest.mark.asyncio
async def test_brief_sent_for_upcoming_event(user):
    """Event within 15-minute window triggers a brief."""
    # Reset briefed cache between tests
    import assistant.scheduler.meeting_prep as mp
    mp._briefed.clear()

    event = _make_event("Q4 Planning", minutes_from_now=10, event_id="ev_upcoming")
    mock_gcal = MagicMock()
    mock_gcal.list_events = AsyncMock(return_value=[event])

    mock_response = MagicMock()
    mock_response.content = [MagicMock(text="• Purpose: discuss Q4\n• Key: Alice\n• Prep: numbers\n• Watch: budget")]
    mock_response.usage = MagicMock(input_tokens=100, output_tokens=50)
    mock_response.model = "claude-sonnet-4-6"
    mock_client = MagicMock()
    mock_client.run = AsyncMock(return_value=mock_response)

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()

    with (
        patch("assistant.scheduler.meeting_prep.settings") as s,
        patch("assistant.integrations.google_calendar.get_calendar_client", return_value=mock_gcal),
        patch("assistant.scheduler.meeting_prep.get_client", return_value=mock_client),
        patch("assistant.scheduler.briefings._send_to_user", new=AsyncMock()) as mock_send,
    ):
        s.ENABLE_CALENDAR = True
        s.TIMEZONE = "UTC"
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await send_meeting_prep(user_id=1, bot=mock_bot)

    mock_send.assert_called_once()
    text = mock_send.call_args[0][2]
    assert "Q4 Planning" in text


@pytest.mark.asyncio
async def test_no_brief_for_far_future_event(user):
    """Event more than 15 min away should not trigger a brief."""
    import assistant.scheduler.meeting_prep as mp
    mp._briefed.clear()

    event = _make_event("Far future meeting", minutes_from_now=60, event_id="ev_far")
    mock_gcal = MagicMock()
    mock_gcal.list_events = AsyncMock(return_value=[event])

    with (
        patch("assistant.scheduler.meeting_prep.settings") as s,
        patch("assistant.integrations.google_calendar.get_calendar_client", return_value=mock_gcal),
        patch("assistant.scheduler.briefings._send_to_user", new=AsyncMock()) as mock_send,
    ):
        s.ENABLE_CALENDAR = True
        s.TIMEZONE = "UTC"
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await send_meeting_prep(user_id=1, bot=MagicMock())

    mock_send.assert_not_called()


@pytest.mark.asyncio
async def test_no_duplicate_brief(user):
    """The same event is only briefed once per process run."""
    import assistant.scheduler.meeting_prep as mp
    mp._briefed.clear()

    event = _make_event("Standup", minutes_from_now=5, event_id="ev_standup")
    mock_gcal = MagicMock()
    mock_gcal.list_events = AsyncMock(return_value=[event])

    mock_response = MagicMock()
    mock_response.content = [MagicMock(text="Brief text.")]
    mock_response.usage = MagicMock(input_tokens=50, output_tokens=30)
    mock_response.model = "claude-sonnet-4-6"
    mock_client = MagicMock()
    mock_client.run = AsyncMock(return_value=mock_response)

    with (
        patch("assistant.scheduler.meeting_prep.settings") as s,
        patch("assistant.integrations.google_calendar.get_calendar_client", return_value=mock_gcal),
        patch("assistant.scheduler.meeting_prep.get_client", return_value=mock_client),
        patch("assistant.scheduler.briefings._send_to_user", new=AsyncMock()) as mock_send,
    ):
        s.ENABLE_CALENDAR = True
        s.TIMEZONE = "UTC"
        from assistant.scheduler.meeting_prep import send_meeting_prep
        await send_meeting_prep(user_id=1, bot=MagicMock())
        await send_meeting_prep(user_id=1, bot=MagicMock())

    # Sent only once despite two calls
    assert mock_send.call_count == 1
