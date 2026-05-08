"""
Voice transcription using faster-whisper (fully local, no third-party API).
Model is downloaded on first use and cached in ~/.cache/huggingface.
"""
from __future__ import annotations

import asyncio
import io
import logging
import tempfile
from pathlib import Path

from assistant.config import settings

logger = logging.getLogger(__name__)

_model = None  # lazy-loaded


def _get_model():
    global _model
    if _model is not None:
        return _model
    try:
        from faster_whisper import WhisperModel
        model_size = settings.WHISPER_MODEL or "base.en"
        logger.info("Loading Whisper model %r (first use — may download)…", model_size)
        _model = WhisperModel(model_size, device="cpu", compute_type="int8")
        logger.info("Whisper model loaded: %s", model_size)
        return _model
    except ImportError:
        raise RuntimeError(
            "faster-whisper is not installed. "
            "Install it with: pip install faster-whisper"
        )


async def transcribe(ogg_bytes: bytes) -> str:
    """
    Transcribe an OGG/Opus voice note (as returned by Telegram) to text.
    Runs in a thread so it doesn't block the event loop.
    """
    return await asyncio.to_thread(_transcribe_sync, ogg_bytes)


def _transcribe_sync(ogg_bytes: bytes) -> str:
    model = _get_model()

    # Write to a temp file — faster-whisper needs a file path or file-like object
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=True) as tmp:
        tmp.write(ogg_bytes)
        tmp.flush()

        segments, info = model.transcribe(tmp.name, beam_size=5)
        text = " ".join(seg.text.strip() for seg in segments).strip()

    logger.debug("Transcribed %d bytes → %r", len(ogg_bytes), text[:80])
    return text
