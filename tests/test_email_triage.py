"""
Phase 11 tests: email triage, email tools, voice style synthesis.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from assistant.storage.db import override_engine
from assistant.storage.models import Base, Email, User


@pytest_asyncio.fixture(autouse=True)
async def in_memory_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    override_engine(engine)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded_user(in_memory_db):
    from assistant.storage.db import get_session
    async with get_session() as session:
        user = User(id=1, telegram_id=111)
        session.add(user)
        await session.flush()
    return user


# ── triage_inbox ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_triage_skips_when_gmail_disabled(seeded_user):
    with patch("assistant.scheduler.email_triage.settings") as mock_settings:
        mock_settings.ENABLE_GMAIL = False
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=None)
    # no exception, no rows
    from assistant.storage.db import get_session
    from sqlalchemy import select
    async with get_session() as session:
        result = await session.execute(select(Email))
        assert result.scalars().all() == []


@pytest.mark.asyncio
async def test_triage_classifies_urgent_and_alerts(seeded_user):
    """Urgent email → Telegram alert is sent; Email row has label='urgent'."""
    fake_msg = {
        "id": "msg001",
        "threadId": "thread001",
        "snippet": "SERVER DOWN CRITICAL",
        "payload": {
            "headers": [
                {"name": "From", "value": "ops@example.com"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Subject", "value": "CRITICAL: prod outage"},
                {"name": "Date", "value": "Mon, 14 Apr 2025 09:00:00 +0000"},
            ],
            "body": {"data": ""},
            "parts": [],
        },
    }

    mock_gmail = MagicMock()
    mock_gmail.list_new_messages = AsyncMock(return_value=[{"id": "msg001"}])
    mock_gmail.get_message = AsyncMock(return_value=fake_msg)
    mock_gmail.parse_headers = MagicMock(return_value={
        "from": "ops@example.com", "to": "me@example.com",
        "subject": "CRITICAL: prod outage", "date": "Mon, 14 Apr 2025 09:00:00 +0000",
    })
    mock_gmail.get_body_text = MagicMock(return_value="Production server is down!")

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()

    with (
        patch("assistant.scheduler.email_triage.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
        patch("assistant.scheduler.email_triage._classify_email", new=AsyncMock(return_value="urgent")),
        patch("assistant.scheduler.email_triage._summarise_email", new=AsyncMock(return_value="Production server is down.")),
        patch("assistant.scheduler.briefings._send_to_user", new=AsyncMock()) as mock_send,
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=mock_bot)

    from assistant.storage.db import get_session
    from sqlalchemy import select
    async with get_session() as session:
        result = await session.execute(select(Email).where(Email.gmail_id == "msg001"))
        email = result.scalar_one_or_none()

    assert email is not None
    assert email.label == "urgent"
    assert email.subject == "CRITICAL: prod outage"
    mock_send.assert_called_once()
    alert_text = mock_send.call_args[0][2]
    assert "Urgent" in alert_text or "urgent" in alert_text.lower()


@pytest.mark.asyncio
async def test_triage_newsletter_no_alert_no_draft(seeded_user):
    """Newsletter emails are stored but no alert and no auto-draft."""
    fake_msg = {
        "id": "msg002",
        "threadId": "thread002",
        "snippet": "Weekly digest",
        "payload": {
            "headers": [
                {"name": "From", "value": "newsletter@substack.com"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Subject", "value": "Weekly digest"},
                {"name": "Date", "value": "Mon, 14 Apr 2025 08:00:00 +0000"},
            ],
            "body": {"data": ""},
            "parts": [],
        },
    }

    mock_gmail = MagicMock()
    mock_gmail.list_new_messages = AsyncMock(return_value=[{"id": "msg002"}])
    mock_gmail.get_message = AsyncMock(return_value=fake_msg)
    mock_gmail.parse_headers = MagicMock(return_value={
        "from": "newsletter@substack.com", "to": "me@example.com",
        "subject": "Weekly digest", "date": "Mon, 14 Apr 2025 08:00:00 +0000",
    })
    mock_gmail.get_body_text = MagicMock(return_value="Your weekly digest is here.")

    with (
        patch("assistant.scheduler.email_triage.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
        patch("assistant.scheduler.email_triage._classify_email", new=AsyncMock(return_value="newsletter")),
        patch("assistant.scheduler.email_triage._summarise_email", new=AsyncMock(return_value="Weekly digest.")),
        patch("assistant.scheduler.email_triage._auto_draft", new=AsyncMock()) as mock_draft,
        patch("assistant.scheduler.briefings._send_to_user", new=AsyncMock()) as mock_send,
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=None)

    mock_draft.assert_not_called()
    mock_send.assert_not_called()

    from assistant.storage.db import get_session
    from sqlalchemy import select
    async with get_session() as session:
        result = await session.execute(select(Email).where(Email.gmail_id == "msg002"))
        email = result.scalar_one_or_none()
    assert email is not None
    assert email.label == "newsletter"


@pytest.mark.asyncio
async def test_triage_reply_needed_auto_drafts(seeded_user):
    """reply_needed emails trigger _auto_draft; draft is stored, NOT sent."""
    fake_msg = {
        "id": "msg003",
        "threadId": "thread003",
        "snippet": "Can you review my proposal?",
        "payload": {
            "headers": [
                {"name": "From", "value": "colleague@work.com"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Subject", "value": "Proposal review"},
                {"name": "Date", "value": "Mon, 14 Apr 2025 10:00:00 +0000"},
            ],
            "body": {"data": ""},
            "parts": [],
        },
    }

    mock_gmail = MagicMock()
    mock_gmail.list_new_messages = AsyncMock(return_value=[{"id": "msg003"}])
    mock_gmail.get_message = AsyncMock(return_value=fake_msg)
    mock_gmail.parse_headers = MagicMock(return_value={
        "from": "colleague@work.com", "to": "me@example.com",
        "subject": "Proposal review", "date": "Mon, 14 Apr 2025 10:00:00 +0000",
    })
    mock_gmail.get_body_text = MagicMock(return_value="Please review my proposal and let me know.")

    with (
        patch("assistant.scheduler.email_triage.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
        patch("assistant.scheduler.email_triage._classify_email", new=AsyncMock(return_value="reply_needed")),
        patch("assistant.scheduler.email_triage._summarise_email", new=AsyncMock(return_value="Colleague requests proposal review.")),
        patch("assistant.scheduler.email_triage._auto_draft", new=AsyncMock()) as mock_draft,
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=None)

    mock_draft.assert_called_once()
    args = mock_draft.call_args
    assert args.kwargs.get("user_id") == 1 or args[0][0] == 1


@pytest.mark.asyncio
async def test_triage_skips_already_processed(seeded_user):
    """Messages already in the DB are skipped (idempotent)."""
    from assistant.storage.db import get_session
    async with get_session() as session:
        existing = Email(
            user_id=1, gmail_id="msg_existing", thread_id="t1",
            from_addr="x@x.com", subject="already here", label="fyi", status="unread",
        )
        session.add(existing)
        await session.flush()

    mock_gmail = MagicMock()
    mock_gmail.list_new_messages = AsyncMock(return_value=[{"id": "msg_existing"}])
    mock_gmail.get_message = AsyncMock()

    with (
        patch("assistant.scheduler.email_triage.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.scheduler.email_triage import triage_inbox
        await triage_inbox(user_id=1, bot=None)

    # get_message should never be called — we short-circuited early
    mock_gmail.get_message.assert_not_called()


# ── email_tools ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_list_recent_emails_empty(seeded_user):
    from assistant.tools.email_tools import _list_recent_emails
    result = await _list_recent_emails(user_id=1, filter="unread")
    assert "No emails" in result


@pytest.mark.asyncio
async def test_list_recent_emails_shows_entries(seeded_user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Email(
            user_id=1, gmail_id="m1", from_addr="boss@corp.com",
            subject="Q4 targets", label="urgent", status="unread",
        ))
        await session.flush()

    from assistant.tools.email_tools import _list_recent_emails
    result = await _list_recent_emails(user_id=1, filter="unread")
    assert "boss@corp.com" in result
    assert "Q4 targets" in result


@pytest.mark.asyncio
async def test_get_email_not_found(seeded_user):
    from assistant.tools.email_tools import _get_email
    result = await _get_email(user_id=1, id=9999)
    assert "not found" in result


@pytest.mark.asyncio
async def test_get_email_with_draft(seeded_user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Email(
            user_id=1, gmail_id="m2", from_addr="friend@example.com",
            subject="Lunch?", label="reply_needed", status="unread",
            draft_text="Sure, let's do Tuesday!",
        ))
        await session.flush()
        from sqlalchemy import select
        result = await session.execute(select(Email).where(Email.gmail_id == "m2"))
        eid = result.scalar_one().id

    from assistant.tools.email_tools import _get_email
    result = await _get_email(user_id=1, id=eid)
    assert "Draft reply" in result
    assert "Tuesday" in result


@pytest.mark.asyncio
async def test_draft_reply_generates_and_stores(seeded_user):
    """_draft_reply calls Claude and stores draft_text; does NOT send."""
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Email(
            user_id=1, gmail_id="m3", from_addr="someone@test.com",
            subject="Quick question", label="reply_needed", status="unread",
            snippet="Can you confirm the meeting time?",
        ))
        await session.flush()
        from sqlalchemy import select
        result = await session.execute(select(Email).where(Email.gmail_id == "m3"))
        eid = result.scalar_one().id

    mock_response = MagicMock()
    mock_response.content = [MagicMock(text="Yes, 2 PM works great!")]
    mock_response.usage = MagicMock(input_tokens=100, output_tokens=20)
    mock_response.model = "claude-sonnet-4-6"

    mock_client = MagicMock()
    mock_client.run = AsyncMock(return_value=mock_response)

    with patch("assistant.claude_client.get_client", return_value=mock_client):
        from assistant.tools.email_tools import _draft_reply
        result = await _draft_reply(user_id=1, email_id=eid, intent="Confirm meeting time")

    assert "Draft saved" in result
    assert "2 PM" in result

    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(Email).where(Email.id == eid))
        email = r.scalar_one()
    assert email.draft_text == "Yes, 2 PM works great!"


@pytest.mark.asyncio
async def test_send_draft_requires_confirmation_flag():
    """send_draft tool must have requires_confirmation=True."""
    from assistant.tools.email_tools import get_email_tools
    specs = {spec.name: spec for spec in get_email_tools()}
    assert specs["send_draft"].requires_confirmation is True


@pytest.mark.asyncio
async def test_archive_email(seeded_user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Email(
            user_id=1, gmail_id="m4", from_addr="spam@bad.com",
            subject="Win a prize", label="newsletter", status="unread",
        ))
        await session.flush()
        from sqlalchemy import select
        result = await session.execute(select(Email).where(Email.gmail_id == "m4"))
        eid = result.scalar_one().id

    with patch("assistant.integrations.gmail.get_gmail_client", return_value=None):
        from assistant.tools.email_tools import _archive_email
        result = await _archive_email(user_id=1, email_id=eid)

    assert "archived" in result

    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(Email).where(Email.id == eid))
        email = r.scalar_one()
    assert email.status == "archived"


@pytest.mark.asyncio
async def test_search_emails(seeded_user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Email(
            user_id=1, gmail_id="m5", from_addr="boss@corp.com",
            subject="Budget review", snippet="Q4 budget numbers", label="fyi", status="unread",
        ))
        await session.flush()

    from assistant.tools.email_tools import _search_emails
    result = await _search_emails(user_id=1, query="Budget")
    assert "Budget review" in result

    empty = await _search_emails(user_id=1, query="xyzzy_no_match")
    assert "No emails found" in empty


# ── voice_style ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_build_style_summary_skips_when_disabled(seeded_user):
    with patch("assistant.config.settings") as mock_settings:
        mock_settings.ENABLE_GMAIL = False
        from assistant.voice_style import build_style_summary
        result = await build_style_summary(user_id=1)
    assert result == ""


@pytest.mark.asyncio
async def test_build_style_summary_stores_in_user(seeded_user):
    mock_gmail = MagicMock()
    mock_gmail.search_messages = AsyncMock(return_value=[{"id": "s1"}, {"id": "s2"}])
    mock_gmail.get_message = AsyncMock(return_value={})
    mock_gmail.get_body_text = MagicMock(return_value="Hi team, please see the attached report.")

    mock_response = MagicMock()
    mock_response.content = [MagicMock(text="Concise, professional, uses bullet points.")]
    mock_response.usage = MagicMock(input_tokens=500, output_tokens=100)
    mock_response.model = "claude-opus-4-7"

    mock_client = MagicMock()
    mock_client.run = AsyncMock(return_value=mock_response)

    with (
        patch("assistant.config.settings") as mock_settings,
        patch("assistant.integrations.gmail.get_gmail_client", return_value=mock_gmail),
        patch("assistant.voice_style.get_client", return_value=mock_client),
    ):
        mock_settings.ENABLE_GMAIL = True
        from assistant.voice_style import build_style_summary
        result = await build_style_summary(user_id=1)

    assert "professional" in result

    from assistant.storage.db import get_session
    from sqlalchemy import select
    async with get_session() as session:
        r = await session.execute(select(User).where(User.id == 1))
        user = r.scalar_one()
    assert user.writing_style_summary == "Concise, professional, uses bullet points."


@pytest.mark.asyncio
async def test_maybe_refresh_style_builds_when_missing(seeded_user):
    """maybe_refresh_style calls build_style_summary when user has no summary."""
    with patch("assistant.voice_style.build_style_summary", new=AsyncMock()) as mock_build:
        from assistant.voice_style import maybe_refresh_style
        await maybe_refresh_style(user_id=1)
    mock_build.assert_called_once_with(1)


@pytest.mark.asyncio
async def test_maybe_refresh_style_skips_when_present(seeded_user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        from sqlalchemy import select
        r = await session.execute(select(User).where(User.id == 1))
        user = r.scalar_one()
        user.writing_style_summary = "Already computed style."

    with patch("assistant.voice_style.build_style_summary", new=AsyncMock()) as mock_build:
        from assistant.voice_style import maybe_refresh_style
        await maybe_refresh_style(user_id=1)
    mock_build.assert_not_called()
