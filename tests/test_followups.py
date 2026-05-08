"""Phase 12 tests: followup tools and auto-creation from email triage."""
from __future__ import annotations

import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.db import override_engine
from assistant.storage.models import Base, User, Email, Followup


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


# ── Tool: list_followups ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_list_followups_empty(user):
    from assistant.tools.followup_tools import _list_followups
    result = await _list_followups(user_id=1, direction="i_owe")
    assert "No" in result


@pytest.mark.asyncio
async def test_list_followups_by_direction(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Followup(user_id=1, direction="i_owe", summary="Reply to Alice", resolved=False))
        session.add(Followup(user_id=1, direction="owed_to_me", summary="Bob owes me", resolved=False))
        await session.flush()

    from assistant.tools.followup_tools import _list_followups
    i_owe = await _list_followups(user_id=1, direction="i_owe")
    owed = await _list_followups(user_id=1, direction="owed_to_me")
    all_fu = await _list_followups(user_id=1, direction="all")

    assert "Alice" in i_owe
    assert "Bob" not in i_owe
    assert "Bob" in owed
    assert "Alice" in all_fu and "Bob" in all_fu


@pytest.mark.asyncio
async def test_list_followups_hides_resolved(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Followup(user_id=1, direction="i_owe", summary="Done task", resolved=True))
        await session.flush()

    from assistant.tools.followup_tools import _list_followups
    result = await _list_followups(user_id=1, direction="all")
    assert "Done task" not in result


# ── Tool: add_followup ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_add_followup_i_owe(user):
    from assistant.tools.followup_tools import _add_followup
    result = await _add_followup(user_id=1, direction="i_owe", summary="Reply to Carol")
    assert "Follow-up" in result
    assert "Carol" in result

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Followup).where(Followup.user_id == 1))
        fu = r.scalar_one()
    assert fu.direction == "i_owe"
    assert fu.resolved is False


@pytest.mark.asyncio
async def test_add_followup_owed_to_me(user):
    from assistant.tools.followup_tools import _add_followup
    result = await _add_followup(user_id=1, direction="owed_to_me", summary="Waiting on Dan")
    assert "Follow-up" in result


@pytest.mark.asyncio
async def test_add_followup_invalid_direction(user):
    from assistant.tools.followup_tools import _add_followup
    result = await _add_followup(user_id=1, direction="invalid", summary="test")
    assert "must be" in result


@pytest.mark.asyncio
async def test_add_followup_with_email_link(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        email = Email(user_id=1, gmail_id="e1", from_addr="x@x.com", subject="Q", label="reply_needed", status="unread")
        session.add(email)
        await session.flush()
        eid = email.id

    from assistant.tools.followup_tools import _add_followup
    await _add_followup(user_id=1, direction="i_owe", summary="Reply to X", email_id=eid)

    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(Followup).where(Followup.user_id == 1))
        fu = r.scalar_one()
    assert fu.email_id == eid


# ── Tool: resolve_followup ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_resolve_followup(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        fu = Followup(user_id=1, direction="i_owe", summary="Reply to Eve", resolved=False)
        session.add(fu)
        await session.flush()
        fid = fu.id

    from assistant.tools.followup_tools import _resolve_followup
    result = await _resolve_followup(user_id=1, followup_id=fid)
    assert "resolved" in result

    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(Followup).where(Followup.id == fid))
        fu = r.scalar_one()
    assert fu.resolved is True


@pytest.mark.asyncio
async def test_resolve_followup_not_found(user):
    from assistant.tools.followup_tools import _resolve_followup
    result = await _resolve_followup(user_id=1, followup_id=9999)
    assert "not found" in result


# ── Tool specs ────────────────────────────────────────────────────────────────

def test_followup_tools_exported():
    from assistant.tools.followup_tools import get_followup_tools
    specs = {s.name: s for s in get_followup_tools()}
    assert "list_followups" in specs
    assert "add_followup" in specs
    assert "resolve_followup" in specs


# ── Auto-creation from triage ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_triage_reply_needed_creates_followup(user):
    """reply_needed triage should auto-create a Followup row."""
    fake_msg = {
        "id": "msgX",
        "threadId": "thrX",
        "snippet": "Please respond ASAP",
        "payload": {
            "headers": [
                {"name": "From", "value": "boss@corp.com"},
                {"name": "To", "value": "me@corp.com"},
                {"name": "Subject", "value": "Urgent request"},
                {"name": "Date", "value": "Mon, 14 Apr 2025 09:00:00 +0000"},
            ],
            "body": {"data": ""},
            "parts": [],
        },
    }

    mock_gmail = MagicMock()
    mock_gmail.list_new_messages = AsyncMock(return_value=[{"id": "msgX"}])
    mock_gmail.get_message = AsyncMock(return_value=fake_msg)
    mock_gmail.parse_headers = MagicMock(return_value={
        "from": "boss@corp.com", "to": "me@corp.com",
        "subject": "Urgent request", "date": "Mon, 14 Apr 2025 09:00:00 +0000",
    })
    mock_gmail.get_body_text = MagicMock(return_value="Please respond ASAP.")

    with (
        patch("assistant.scheduler.email_triage.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
        patch("assistant.scheduler.email_triage._classify_email", new=AsyncMock(return_value="reply_needed")),
        patch("assistant.scheduler.email_triage._summarise_email", new=AsyncMock(return_value="Boss wants urgent reply.")),
        patch("assistant.scheduler.email_triage._auto_draft", new=AsyncMock()),
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=None)

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Followup).where(Followup.user_id == 1))
        followups = r.scalars().all()

    assert len(followups) == 1
    assert followups[0].direction == "i_owe"
    assert "boss@corp.com" in followups[0].summary
