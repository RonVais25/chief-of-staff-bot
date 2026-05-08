"""Phase 17 tests: image and document multimodal handling."""
from __future__ import annotations

import base64
import pytest
from unittest.mock import AsyncMock, MagicMock

from assistant.utils.attachments import build_content_blocks, download_telegram_file, MAX_ATTACHMENT_BYTES


# ── build_content_blocks ──────────────────────────────────────────────────────

def test_text_only_block():
    blocks = build_content_blocks(text="Hello", photos=[], pdfs=[])
    assert blocks == [{"type": "text", "text": "Hello"}]


def test_empty_text_omitted():
    blocks = build_content_blocks(text="", photos=[], pdfs=[])
    assert blocks == []


def test_photo_block_structure():
    raw = b"\xff\xd8\xff"  # minimal JPEG header bytes
    blocks = build_content_blocks(text="", photos=[raw], pdfs=[])
    assert len(blocks) == 1
    b = blocks[0]
    assert b["type"] == "image"
    assert b["source"]["type"] == "base64"
    assert b["source"]["media_type"] == "image/jpeg"
    assert base64.standard_b64decode(b["source"]["data"]) == raw


def test_pdf_block_structure():
    raw = b"%PDF-1.4 ..."
    blocks = build_content_blocks(text="", photos=[], pdfs=[raw])
    assert len(blocks) == 1
    b = blocks[0]
    assert b["type"] == "document"
    assert b["source"]["media_type"] == "application/pdf"
    assert base64.standard_b64decode(b["source"]["data"]) == raw


def test_mixed_blocks_order():
    """Text comes first, then photos, then PDFs."""
    raw_photo = b"\xff\xd8"
    raw_pdf = b"%PDF"
    blocks = build_content_blocks(text="Caption", photos=[raw_photo], pdfs=[raw_pdf])
    assert len(blocks) == 3
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "image"
    assert blocks[2]["type"] == "document"


def test_multiple_photos():
    blocks = build_content_blocks(text="", photos=[b"A", b"B", b"C"], pdfs=[])
    assert len(blocks) == 3
    assert all(b["type"] == "image" for b in blocks)


# ── download_telegram_file ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_download_returns_bytes():
    mock_file = MagicMock()
    mock_file.file_size = 1024
    mock_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"fake data"))

    mock_bot = MagicMock()
    mock_bot.get_file = AsyncMock(return_value=mock_file)

    result = await download_telegram_file(mock_bot, "file123")
    assert result == b"fake data"


@pytest.mark.asyncio
async def test_download_returns_none_over_limit():
    mock_file = MagicMock()
    mock_file.file_size = MAX_ATTACHMENT_BYTES + 1

    mock_bot = MagicMock()
    mock_bot.get_file = AsyncMock(return_value=mock_file)

    result = await download_telegram_file(mock_bot, "bigfile")
    assert result is None


@pytest.mark.asyncio
async def test_download_allows_exact_limit():
    """File exactly at the limit should be downloaded."""
    mock_file = MagicMock()
    mock_file.file_size = MAX_ATTACHMENT_BYTES
    mock_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"ok"))

    mock_bot = MagicMock()
    mock_bot.get_file = AsyncMock(return_value=mock_file)

    result = await download_telegram_file(mock_bot, "borderfile")
    assert result == b"ok"


@pytest.mark.asyncio
async def test_download_no_size_reported():
    """If file_size is None (unknown), proceed with download."""
    mock_file = MagicMock()
    mock_file.file_size = None
    mock_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"data"))

    mock_bot = MagicMock()
    mock_bot.get_file = AsyncMock(return_value=mock_file)

    result = await download_telegram_file(mock_bot, "unknownsize")
    assert result == b"data"
