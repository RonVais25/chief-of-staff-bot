"""Tests for core tools: tasks, reminders, memory, registry."""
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
os.environ.setdefault("ENABLE_GMAIL", "false")

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from assistant.storage.models import Base, Fact, PendingAction, Reminder, Task, User


# ── DB fixture ────────────────────────────────────────────────────────────────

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
async def user(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        u = User(id=1, telegram_id=42, timezone="UTC")
        s.add(u)
        await s.commit()
    return 1  # user_id


# ── Registry schema ───────────────────────────────────────────────────────────

def test_registry_as_anthropic_tools(engine):
    from assistant.tools.registry import build_registry
    registry = build_registry()
    tools = registry.as_anthropic_tools()

    names = {t["name"] for t in tools}
    # Core tools must always be present
    assert "add_task" in names
    assert "list_tasks" in names
    assert "set_reminder" in names
    assert "remember" in names
    assert "recall" in names

    # Each tool must have required Anthropic fields
    for t in tools:
        assert "name" in t
        assert "description" in t
        assert "input_schema" in t


# ── Tasks ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_add_task(engine, user):
    from assistant.tools.tasks import _add_task
    result = await _add_task(user_id=user, title="Write tests")
    assert "Write tests" in result
    assert "added" in result.lower()


@pytest.mark.asyncio
async def test_list_tasks_empty(engine, user):
    from assistant.tools.tasks import _list_tasks
    result = await _list_tasks(user_id=user, filter="open")
    assert "No tasks" in result


@pytest.mark.asyncio
async def test_list_tasks_shows_added(engine, user):
    from assistant.tools.tasks import _add_task, _list_tasks
    await _add_task(user_id=user, title="Task A")
    await _add_task(user_id=user, title="Task B")
    result = await _list_tasks(user_id=user, filter="open")
    assert "Task A" in result
    assert "Task B" in result


@pytest.mark.asyncio
async def test_complete_task(engine, user):
    from assistant.tools.tasks import _add_task, _complete_task, _list_tasks
    await _add_task(user_id=user, title="Finish report")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        result = await s.execute(select(Task).where(Task.user_id == user))
        task = result.scalar_one()

    result = await _complete_task(user_id=user, id=task.id)
    assert "done" in result.lower()

    done_list = await _list_tasks(user_id=user, filter="done")
    assert "Finish report" in done_list


@pytest.mark.asyncio
async def test_delete_task_requires_confirmation(engine, user):
    """delete_task must NOT execute directly — it creates a PendingAction."""
    from assistant.tools.tasks import _add_task
    from assistant.tools.registry import build_registry

    await _add_task(user_id=user, title="Task to delete")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        result = await s.execute(select(Task).where(Task.user_id == user))
        task = result.scalar_one()

    registry = build_registry()
    result = await registry.dispatch("delete_task", {"id": task.id}, user_id=user)

    # Should return a pending stub, not actually delete
    assert result.startswith("pending_")

    # Task should still exist
    async with factory() as s:
        result2 = await s.execute(select(Task).where(Task.id == task.id))
        assert result2.scalar_one_or_none() is not None

    # PendingAction row should exist
    async with factory() as s:
        result3 = await s.execute(select(PendingAction).where(PendingAction.user_id == user))
        pa = result3.scalar_one_or_none()
        assert pa is not None
        assert pa.tool_name == "delete_task"
        assert pa.resolved is False


# ── Reminders ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_set_reminder(engine, user):
    from assistant.tools.reminders import _set_reminder
    result = await _set_reminder(user_id=user, message="Take pills", when="tomorrow 9am")
    assert "Take pills" in result
    assert "Reminder #" in result


@pytest.mark.asyncio
async def test_list_reminders_empty(engine, user):
    from assistant.tools.reminders import _list_reminders
    result = await _list_reminders(user_id=user)
    assert "No upcoming" in result


@pytest.mark.asyncio
async def test_cancel_reminder(engine, user):
    from assistant.tools.reminders import _set_reminder, _cancel_reminder
    await _set_reminder(user_id=user, message="Dentist", when="in 2 hours")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        result = await s.execute(select(Reminder).where(Reminder.user_id == user))
        reminder = result.scalar_one()

    result = await _cancel_reminder(user_id=user, id=reminder.id)
    assert "cancelled" in result.lower()


@pytest.mark.asyncio
async def test_set_reminder_mirror_failure_is_silent(engine, user, monkeypatch):
    """Apple mirror failure must not propagate to the user-visible result."""
    from assistant.tools import reminders as rem_module

    async def boom(*args, **kwargs):
        raise RuntimeError("iCloud is down")

    monkeypatch.setattr(rem_module, "_mirror_to_apple", boom)

    # Force ENABLE_APPLE_REMINDERS=true for this test
    import assistant.config as cfg_module
    monkeypatch.setattr(cfg_module.settings, "ENABLE_APPLE_REMINDERS", True)

    result = await rem_module._set_reminder(user_id=user, message="Buy milk", when="tomorrow 8am")
    assert "Buy milk" in result  # call succeeded despite mirror failure


# ── Memory tools ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_remember_and_recall(engine, user):
    from assistant.tools.memory_tools import _remember, _recall
    await _remember(user_id=user, fact="I prefer dark mode interfaces")
    result = await _recall(user_id=user, query="dark mode")
    assert "dark mode" in result


@pytest.mark.asyncio
async def test_recall_no_match(engine, user):
    from assistant.tools.memory_tools import _recall
    result = await _recall(user_id=user, query="nonexistent fact xyz")
    assert "No facts found" in result


# ── Registry: Apple tools absent when disabled ────────────────────────────────

def test_registry_omits_apple_tools_when_disabled(engine, monkeypatch):
    import assistant.config as cfg_module
    monkeypatch.setattr(cfg_module.settings, "ENABLE_APPLE_REMINDERS", False)

    from assistant.tools.registry import build_registry
    registry = build_registry()
    names = {t["name"] for t in registry.as_anthropic_tools()}
    assert "add_apple_reminder" not in names
    assert "complete_apple_reminder" not in names
