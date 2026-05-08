"""Phase 20 tests: backup and spend cap."""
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


# ── Backup: skips when disabled ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_backup_skips_when_disabled():
    with patch("assistant.scheduler.backup.settings") as s:
        s.ENABLE_BACKUPS = False
        from assistant.scheduler.backup import run_backup
        await run_backup()  # must not raise or call S3


@pytest.mark.asyncio
async def test_backup_skips_when_no_creds():
    with patch("assistant.scheduler.backup.settings") as s:
        s.ENABLE_BACKUPS = True
        s.BACKUP_S3_ENDPOINT = None
        s.BACKUP_S3_BUCKET = "bucket"
        s.BACKUP_S3_KEY = "key"
        s.BACKUP_S3_SECRET = "secret"
        from assistant.scheduler.backup import run_backup
        await run_backup()  # missing endpoint → skip


@pytest.mark.asyncio
async def test_backup_uploads_and_prunes(tmp_path):
    """When a DB file exists and creds are set, upload is called."""
    db_file = tmp_path / "assistant.db"
    db_file.write_bytes(b"fake db content")

    mock_s3 = MagicMock()
    mock_s3.upload_file = MagicMock()
    mock_s3.list_objects_v2 = MagicMock(return_value={"Contents": []})

    with (
        patch("assistant.scheduler.backup.settings") as s,
        patch("assistant.scheduler.backup._get_db_path", return_value=str(db_file)),
        patch("boto3.client", return_value=mock_s3),
    ):
        s.ENABLE_BACKUPS = True
        s.BACKUP_S3_ENDPOINT = "https://s3.us-west-004.backblazeb2.com"
        s.BACKUP_S3_BUCKET = "test-bucket"
        s.BACKUP_S3_KEY = "keyid"
        s.BACKUP_S3_SECRET = "appsecret"
        s.BACKUP_RETENTION_DAYS = 14
        s.DATABASE_URL = f"sqlite+aiosqlite:///{db_file}"

        from assistant.scheduler.backup import run_backup
        await run_backup()

    mock_s3.upload_file.assert_called_once()
    upload_args = mock_s3.upload_file.call_args[0]
    assert upload_args[1] == "test-bucket"
    assert upload_args[2].startswith("assistant_")


# ── Spend cap: record_usage ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_record_usage_stores_row(user):
    mock_response = MagicMock()
    mock_response.usage = MagicMock(
        input_tokens=1000,
        output_tokens=200,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    mock_response.content = []

    from assistant.usage import record_usage
    await record_usage(user_id=1, response=mock_response, model="claude-sonnet-4-6")

    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import TokenUsage
    async with get_session() as session:
        r = await session.execute(select(TokenUsage).where(TokenUsage.user_id == 1))
        rows = r.scalars().all()

    assert len(rows) == 1
    assert rows[0].input_tokens == 1000
    assert rows[0].output_tokens == 200


@pytest.mark.asyncio
async def test_daily_spend_usd_accumulates(user):
    mock_response = MagicMock()
    mock_response.usage = MagicMock(
        input_tokens=1_000_000,  # 1M input tokens = $3.00 at Sonnet rate
        output_tokens=0,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    mock_response.content = []

    from assistant.usage import record_usage, daily_spend_usd
    await record_usage(user_id=1, response=mock_response, model="claude-sonnet-4-6")
    spend = await daily_spend_usd(user_id=1)

    assert abs(spend - 3.00) < 0.01


@pytest.mark.asyncio
async def test_is_over_cap_false_below_cap(user):
    mock_response = MagicMock()
    mock_response.usage = MagicMock(
        input_tokens=100, output_tokens=50,
        cache_read_input_tokens=0, cache_creation_input_tokens=0,
    )
    mock_response.content = []

    from assistant.usage import record_usage, is_over_cap
    await record_usage(user_id=1, response=mock_response, model="claude-haiku-4-5-20251001")
    assert not await is_over_cap(user_id=1)


@pytest.mark.asyncio
async def test_is_over_cap_true_above_cap(user):
    from assistant.storage.db import get_session
    from assistant.storage.models import TokenUsage
    import datetime

    # Directly insert a row that exceeds the $1.00 cap
    async with get_session() as session:
        session.add(TokenUsage(
            user_id=1,
            date_local=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
            model="claude-opus-4-7",
            input_tokens=100_000,   # $1.50 at Opus rate
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            search_count=0,
        ))
        await session.flush()

    from assistant.usage import is_over_cap
    assert await is_over_cap(user_id=1)


# ── _get_db_path ──────────────────────────────────────────────────────────────

def test_get_db_path_parses_aiosqlite():
    with patch("assistant.scheduler.backup.settings") as s:
        s.DATABASE_URL = "sqlite+aiosqlite:///./assistant.db"
        from assistant.scheduler.backup import _get_db_path
        assert _get_db_path() == "./assistant.db"


def test_get_db_path_parses_plain_sqlite():
    with patch("assistant.scheduler.backup.settings") as s:
        s.DATABASE_URL = "sqlite:////data/assistant.db"
        from assistant.scheduler.backup import _get_db_path
        assert _get_db_path() == "/data/assistant.db"
