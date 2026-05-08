"""Phase 19 tests: quiet hours tools and scheduler logic."""
from __future__ import annotations

import datetime
import pytest
import pytest_asyncio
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
        u = User(id=1, telegram_id=111, quiet_hours_start="22:00", quiet_hours_end="08:00")
        session.add(u)
        await session.flush()
    return u


# ── get_quiet_hours tool ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_quiet_hours(user):
    from assistant.tools.quiet_hours_tools import _get_quiet_hours
    result = await _get_quiet_hours(user_id=1)
    assert "22:00" in result
    assert "08:00" in result


# ── set_quiet_hours tool ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_set_quiet_hours_valid(user):
    from assistant.tools.quiet_hours_tools import _set_quiet_hours
    result = await _set_quiet_hours(user_id=1, start="23:00", end="07:30")
    assert "23:00" in result
    assert "07:30" in result

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(User).where(User.id == 1))
        u = r.scalar_one()
    assert u.quiet_hours_start == "23:00"
    assert u.quiet_hours_end == "07:30"


@pytest.mark.asyncio
async def test_set_quiet_hours_invalid_format(user):
    from assistant.tools.quiet_hours_tools import _set_quiet_hours
    result = await _set_quiet_hours(user_id=1, start="10pm", end="8am")
    assert "Invalid" in result


@pytest.mark.asyncio
async def test_set_quiet_hours_out_of_range(user):
    from assistant.tools.quiet_hours_tools import _set_quiet_hours
    result = await _set_quiet_hours(user_id=1, start="25:00", end="08:00")
    assert "Invalid" in result


# ── disable_quiet_hours tool ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_disable_quiet_hours(user):
    from assistant.tools.quiet_hours_tools import _disable_quiet_hours
    result = await _disable_quiet_hours(user_id=1)
    assert "disabled" in result.lower()

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(User).where(User.id == 1))
        u = r.scalar_one()
    assert u.quiet_hours_start is None
    assert u.quiet_hours_end is None


# ── Spec exported ─────────────────────────────────────────────────────────────

def test_quiet_hours_tools_exported():
    from assistant.tools.quiet_hours_tools import get_quiet_hours_tools
    specs = {s.name for s in get_quiet_hours_tools()}
    assert {"get_quiet_hours", "set_quiet_hours", "disable_quiet_hours"} == specs


# ── is_in_quiet_hours scheduler logic ────────────────────────────────────────

def _make_user(start, end):
    from types import SimpleNamespace
    return SimpleNamespace(quiet_hours_start=start, quiet_hours_end=end, timezone="UTC")


def test_quiet_hours_wrap_around_midnight():
    from assistant.scheduler.jobs import is_in_quiet_hours
    user = _make_user("22:00", "08:00")
    assert is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 23, 0, tzinfo=datetime.timezone.utc))
    assert is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 1, 0, tzinfo=datetime.timezone.utc))
    assert not is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 12, 0, tzinfo=datetime.timezone.utc))


def test_quiet_hours_no_wrap():
    from assistant.scheduler.jobs import is_in_quiet_hours
    user = _make_user("09:00", "17:00")
    assert is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 12, 0, tzinfo=datetime.timezone.utc))
    assert not is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 20, 0, tzinfo=datetime.timezone.utc))


def test_quiet_hours_disabled():
    from assistant.scheduler.jobs import is_in_quiet_hours
    user = _make_user(None, None)
    assert not is_in_quiet_hours(user, datetime.datetime(2025, 4, 14, 2, 0, tzinfo=datetime.timezone.utc))


def test_next_quiet_end():
    from assistant.scheduler.jobs import _next_quiet_end
    user = _make_user("22:00", "08:00")
    now = datetime.datetime(2025, 4, 14, 23, 30, tzinfo=datetime.timezone.utc)
    result = _next_quiet_end(user, now)
    assert result.hour == 8
    assert result.date() == datetime.date(2025, 4, 15)
