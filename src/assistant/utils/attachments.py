"""
Telegram attachment download and multimodal content block builder.
Full implementation in Phase 17.
"""
from __future__ import annotations

import base64
import logging

logger = logging.getLogger(__name__)

MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024  # 15 MB


async def download_telegram_file(bot, file_id: str) -> bytes | None:
    """
    Download a file from Telegram. Returns None if file is over 15 MB.
    """
    file = await bot.get_file(file_id)
    # Telegram reports file_size in bytes
    if file.file_size and file.file_size > MAX_ATTACHMENT_BYTES:
        logger.warning("File %s is %s bytes — over 15 MB limit", file_id, file.file_size)
        return None
    data = await file.download_as_bytearray()
    return bytes(data)


def build_content_blocks(
    text: str,
    photos: list[bytes],
    pdfs: list[bytes],
) -> list[dict]:
    """
    Build a list of Anthropic multimodal content blocks from text + attachments.
    """
    blocks: list[dict] = []

    if text:
        blocks.append({"type": "text", "text": text})

    for photo_bytes in photos:
        b64 = base64.standard_b64encode(photo_bytes).decode()
        blocks.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": b64,
            },
        })

    for pdf_bytes in pdfs:
        b64 = base64.standard_b64encode(pdf_bytes).decode()
        blocks.append({
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": b64,
            },
        })

    return blocks
