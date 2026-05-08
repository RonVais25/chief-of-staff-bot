"""Tests for the storage layer — models, db, memory helpers."""
from __future__ import annotations

import datetime
import json
import os

import pytest
import pytest_asyncio

os.environ.setdefault("TELEGRAM_TOKEN", "test-token")
os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-test")
os.environ.setdefault("ALLOWED_USER_IDS", "1")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("ENABLE_CALENDAR", "false")
os.environ.setdefault("ENABLE_APPLE_REMINDERS", "false")

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from assistant.storage.models import (
    Base,
    Contact,
    Email,
    Fact,
    Followup,
    Message,
    PendingAction,
    Reminder,
    Task,
    User,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture()
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    import assistant.storage.db as db_module
    db_module.override_engine(eng)

    yield eng

    db_module._engine = None
    db_module._session_factory = None
    await eng.dispose()


@pytest_asyncio.fixture()
async def session(engine) -> AsyncSession:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
        await s.rollback()


@pytest_asyncio.fixture()
async def user(session) -> User:
    u = User(telegram_id=999, timezone="UTC")
    session.add(u)
    await session.flush()
    return u


# ── Task CRUD ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_and_read_task(session, user):
    t = Task(user_id=user.id, title="Buy groceries", priority="high")
    session.add(t)
    await session.flush()

    result = await session.execute(select(Task).where(Task.user_id == user.id))
    tasks = result.scalars().all()
    assert len(tasks) == 1
    assert tasks[0].title == "Buy groceries"
    assert tasks[0].status == "open"


@pytest.mark.asyncio
async def test_complete_task(session, user):
    t = Task(user_id=user.id, title="Call dentist")
    session.add(t)
    await session.flush()

    t.status = "done"
    t.completed_at = datetime.datetime.now(datetime.timezone.utc)
    await session.flush()

    result = await session.execute(select(Task).where(Task.id == t.id))
    loaded = result.scalar_one()
    assert loaded.status == "done"
    assert loaded.completed_at is not None


# ── Reminder CRUD + external_uid round-trip ───────────────────────────────────

@pytest.mark.asyncio
async def test_create_reminder(session, user):
    fire = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)
    r = Reminder(user_id=user.id, message="Take medication", fire_at=fire)
    session.add(r)
    await session.flush()

    result = await session.execute(select(Reminder).where(Reminder.user_id == user.id))
    reminders = result.scalars().all()
    assert len(reminders) == 1
    assert reminders[0].sent is False
    assert reminders[0].external_uid is None


@pytest.mark.asyncio
async def test_reminder_external_uid_roundtrip(session, user):
    fire = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)
    r = Reminder(user_id=user.id, message="Call mom", fire_at=fire)
    session.add(r)
    await session.flush()

    r.external_uid = "abc-123-def"
    r.external_list = "Reminders"
    await session.flush()

    result = await session.execute(select(Reminder).where(Reminder.id == r.id))
    loaded = result.scalar_one()
    assert loaded.external_uid == "abc-123-def"
    assert loaded.external_list == "Reminders"


# ── Contact CRUD ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_and_read_contact(session, user):
    c = Contact(
        user_id=user.id,
        name="Sarah Connor",
        email="sarah@example.com",
        notes="Skynet survivor",
        tags_json=json.dumps(["close", "work"]),
    )
    session.add(c)
    await session.flush()

    result = await session.execute(select(Contact).where(Contact.user_id == user.id))
    contacts = result.scalars().all()
    assert len(contacts) == 1
    assert contacts[0].name == "Sarah Connor"
    assert json.loads(contacts[0].tags_json) == ["close", "work"]


# ── Email CRUD ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_email(session, user):
    e = Email(
        user_id=user.id,
        gmail_id="gmail-001",
        from_addr="boss@example.com",
        subject="Quarterly report",
        label="reply_needed",
    )
    session.add(e)
    await session.flush()

    result = await session.execute(select(Email).where(Email.user_id == user.id))
    emails = result.scalars().all()
    assert len(emails) == 1
    assert emails[0].label == "reply_needed"
    assert emails[0].processed is False


# ── Followup CRUD ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_followup_with_email_and_contact(session, user):
    contact = Contact(user_id=user.id, name="Bob", email="bob@example.com")
    session.add(contact)
    await session.flush()

    email = Email(user_id=user.id, gmail_id="gm-002", from_addr="bob@example.com", subject="Hi")
    session.add(email)
    await session.flush()

    fu = Followup(
        user_id=user.id,
        direction="i_owe",
        contact_id=contact.id,
        email_id=email.id,
        summary="Reply about the proposal",
    )
    session.add(fu)
    await session.flush()

    result = await session.execute(select(Followup).where(Followup.user_id == user.id))
    followups = result.scalars().all()
    assert len(followups) == 1
    assert followups[0].direction == "i_owe"
    assert followups[0].contact_id == contact.id
    assert followups[0].email_id == email.id


@pytest.mark.asyncio
async def test_resolve_followup(session, user):
    fu = Followup(user_id=user.id, direction="owed_to_me", summary="Waiting for answer")
    session.add(fu)
    await session.flush()

    fu.resolved = True
    await session.flush()

    result = await session.execute(select(Followup).where(Followup.id == fu.id))
    assert result.scalar_one().resolved is True


# ── PendingAction CRUD ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_pending_action(session, user):
    pa = PendingAction(
        user_id=user.id,
        tool_name="send_draft",
        tool_input_json=json.dumps({"email_id": 42}),
        description="Send reply to Sarah",
        telegram_message_id=777,
    )
    session.add(pa)
    await session.flush()

    result = await session.execute(select(PendingAction).where(PendingAction.user_id == user.id))
    actions = result.scalars().all()
    assert len(actions) == 1
    assert actions[0].resolved is False
    assert actions[0].approved is None


@pytest.mark.asyncio
async def test_approve_pending_action(session, user):
    pa = PendingAction(
        user_id=user.id,
        tool_name="delete_task",
        tool_input_json=json.dumps({"id": 5}),
        description="Delete old task",
    )
    session.add(pa)
    await session.flush()

    pa.resolved = True
    pa.approved = True
    await session.flush()

    result = await session.execute(select(PendingAction).where(PendingAction.id == pa.id))
    loaded = result.scalar_one()
    assert loaded.resolved is True
    assert loaded.approved is True


# ── init_db idempotency ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_init_db_idempotent(engine):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ── Memory helpers ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_and_get_messages(engine):
    """save_message + get_recent_messages round-trip."""
    from sqlalchemy.ext.asyncio import async_sessionmaker
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as s:
        u = User(telegram_id=1234, timezone="UTC")
        s.add(u)
        await s.commit()
        uid = u.id

    import assistant.storage.memory as mem_module
    await mem_module.save_message(uid, "user", "Hello bot")
    await mem_module.save_message(uid, "assistant", "Hello human")

    messages = await mem_module.get_recent_messages(uid, limit=10)
    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_summarize_and_compact(engine, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as s:
        u = User(telegram_id=5678, timezone="UTC")
        s.add(u)
        await s.commit()
        uid = u.id

    import assistant.storage.memory as mem_module

    async def mock_summarise(text):
        return "Mocked summary bullet points"

    monkeypatch.setattr(mem_module, "_call_haiku_summarise", mock_summarise)

    for i in range(mem_module.COMPACT_THRESHOLD + 2):
        role = "user" if i % 2 == 0 else "assistant"
        await mem_module.save_message(uid, role, f"message {i}")

    await mem_module.summarize_and_compact(uid)

    remaining = await mem_module.get_recent_messages(uid, limit=200)
    assert len(remaining) < mem_module.COMPACT_THRESHOLD + 2

    async with factory() as s:
        result = await s.execute(
            select(Fact).where(Fact.user_id == uid).where(Fact.source == "summary")
        )
        facts = result.scalars().all()
    assert len(facts) == 1
    assert "Mocked summary" in facts[0].content
