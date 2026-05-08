"""Nightly SQLite backup to S3-compatible storage (Phase 20).

Compatible with Backblaze B2, Cloudflare R2, AWS S3.
Set BACKUP_S3_ENDPOINT to the B2 S3-compatible endpoint, e.g.:
  https://s3.us-west-004.backblazeb2.com
"""
from __future__ import annotations

import datetime
import logging
import os
import shutil

from assistant.config import settings

logger = logging.getLogger(__name__)

_DB_PATH_FALLBACK = "assistant.db"


def _get_db_path() -> str:
    """Extract the filesystem path from DATABASE_URL."""
    url = settings.DATABASE_URL or ""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if url.startswith(prefix):
            return url[len(prefix):]
    return _DB_PATH_FALLBACK


async def run_backup() -> None:
    if not settings.ENABLE_BACKUPS:
        return
    if not all([
        settings.BACKUP_S3_ENDPOINT,
        settings.BACKUP_S3_BUCKET,
        settings.BACKUP_S3_KEY,
        settings.BACKUP_S3_SECRET,
    ]):
        logger.warning("Backup skipped: S3 credentials not fully configured")
        return

    db_path = _get_db_path()
    if not os.path.exists(db_path):
        logger.warning("Backup skipped: DB file not found at %s", db_path)
        return

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_filename = f"assistant_{ts}.db"
    tmp_path = f"/tmp/{backup_filename}"

    try:
        shutil.copy2(db_path, tmp_path)
        logger.info("Copied DB to %s for backup", tmp_path)
    except Exception as exc:
        logger.error("Backup copy failed: %s", exc)
        return

    try:
        await _upload(tmp_path, backup_filename)
        logger.info("Backup uploaded: %s", backup_filename)
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass

    await _prune_old_backups()


async def _upload(local_path: str, key: str) -> None:
    import asyncio
    import boto3

    def _sync():
        s3 = boto3.client(
            "s3",
            endpoint_url=settings.BACKUP_S3_ENDPOINT,
            aws_access_key_id=settings.BACKUP_S3_KEY,
            aws_secret_access_key=settings.BACKUP_S3_SECRET,
        )
        s3.upload_file(local_path, settings.BACKUP_S3_BUCKET, key)

    await asyncio.to_thread(_sync)


async def _prune_old_backups() -> None:
    """Delete backups older than BACKUP_RETENTION_DAYS from the bucket."""
    import asyncio
    import boto3

    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=settings.BACKUP_RETENTION_DAYS)

    def _sync():
        s3 = boto3.client(
            "s3",
            endpoint_url=settings.BACKUP_S3_ENDPOINT,
            aws_access_key_id=settings.BACKUP_S3_KEY,
            aws_secret_access_key=settings.BACKUP_S3_SECRET,
        )
        resp = s3.list_objects_v2(Bucket=settings.BACKUP_S3_BUCKET, Prefix="assistant_")
        for obj in resp.get("Contents", []):
            last_mod = obj["LastModified"]
            if last_mod.tzinfo is None:
                last_mod = last_mod.replace(tzinfo=datetime.timezone.utc)
            if last_mod < cutoff:
                s3.delete_object(Bucket=settings.BACKUP_S3_BUCKET, Key=obj["Key"])
                logger.info("Pruned old backup: %s", obj["Key"])

    try:
        await asyncio.to_thread(_sync)
    except Exception as exc:
        logger.warning("Backup pruning failed: %s", exc)
